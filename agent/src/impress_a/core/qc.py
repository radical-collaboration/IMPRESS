"""QC reports as first-class campaign state.

Part A's dominant finding was that the toolkit fails *silently*. A node whose QC verdict
is FAIL is never eligible for the Pareto front, whatever its scores - that coupling is
the main structural consequence of Part A (Part B doc 03).
"""
from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class GateOutcome(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    NOT_RUN = "not_run"


class GateResult(BaseModel):
    gate: str
    outcome: GateOutcome
    observed: Any = None
    threshold: Any = None
    detail: str = ""
    # What a FAIL means. "integrity": the tool or the pipeline broke - the evidence the
    # trust ledger counts. "acceptance": the tool worked and the design fell short - it
    # still fails the node, but says nothing about whether the pattern is sound. Stamped
    # from the spec by `gates.evaluate`; defaults to the conservative reading.
    role: str = "integrity"


class QCVerdict(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    SUSPECT = "suspect"  # surfaced to the policy, never silently promoted


class QCReport(BaseModel):
    """What is known about one lineage's quality, and how complete the knowing is.

    **`verdict` is a claim about the RECORD, not about the design** (decided 2026-12-07,
    backlog 163). FAIL means *this lineage is incomplete or out of bounds and is not
    rankable, whatever the reason* - it does NOT mean the design was judged and fell short.
    A lineage with a failed gate and one whose task RAISED both read FAIL, and the second
    has no gate to show for it; `failed()` being empty on a FAIL report is therefore normal
    and is not a defect to be repaired here. Which of the two happened is carried by
    `DesignNode.status` and written to the node's provenance row by `_absorb`.
    """

    gates: list[GateResult] = Field(default_factory=list)
    verdict: QCVerdict = QCVerdict.PASS
    notes: list[str] = Field(default_factory=list)

    @property
    def eligible_for_front(self) -> bool:
        """FAIL is never rankable. SUSPECT is rankable but carries its flag.

        **This is not the only gate, and for a lineage whose task raised it is not the
        operative one.** `CampaignTree.live()` requires `status is LIVE` AND this, so a node
        whose task raised is already excluded by `NodeStatus.FAILED` before the verdict is
        consulted. Anything meant to make such a node rankable is a decision about `status`,
        and changing this property alone would not do it.
        """
        return self.verdict is not QCVerdict.FAIL

    def add(self, r: GateResult) -> QCReport:
        self.gates.append(r)
        if r.outcome is GateOutcome.FAIL:
            self.verdict = QCVerdict.FAIL
        return self

    @property
    def integrity_ok(self) -> bool:
        """No integrity gate failed. What a clean run means to the trust ledger (0013)."""
        return not any(g.outcome is GateOutcome.FAIL and g.role == "integrity"
                       for g in self.gates)

    def failed(self) -> list[dict[str, Any]]:
        """The failed gates, in the form provenance records them."""
        return [{"gate": g.gate, "role": g.role, "observed": g.observed,
                 "threshold": g.threshold, "detail": g.detail}
                for g in self.gates if g.outcome is GateOutcome.FAIL]

    def mark_suspect(self, why: str) -> QCReport:
        if self.verdict is not QCVerdict.FAIL:
            self.verdict = QCVerdict.SUSPECT
        self.notes.append(why)
        return self
