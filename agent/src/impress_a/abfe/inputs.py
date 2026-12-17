"""What `abfe_label` measures, resolved from a real `md_label` holo leg -- or refused by name.

**Every refusal here names the file and the fix.** That is not politeness: this tool declares
**18 GPU-h a ligand** (`abfe_label/spec.yaml`), and a `KeyError` three frames down from a
missing `inpcrd` is a bill as well as a confusing message. `md_label` learned the same lesson in
`_require_design_dir`/`_require_structure`, whose comments say what a root tool costs when
nothing upstream checks its input.

**What a holo leg carries, measured rather than assumed.** Every one of the 114 `md_label` legs
on disk (2026-12-14) holds exactly this, which is why the ABFE precondition *"an equilibrated
holo frame from `md_label`"* is satisfied today:

=================== =========================================================
``system.prmtop``   the parameterised solvated complex
``system.inpcrd``   its coordinates as built
``equilibrated.pdb``the equilibrated frame, as a complex PDB
``equilibrated.xml``the equilibrated **`State`** -- positions, velocities, box
=================== =========================================================

**The ligand's resname is READ, never hardcoded**, which `abfe_label/spec.yaml` states as a
requirement of the parameter itself: *"read the resname from it, never hardcode"*. It comes from
the K1 artifact through `LigandParameters.alias(LIGAND_CONTEXT)` -- the project's "two names"
determination in one call -- and is then **cross-checked against the prmtop's own
`RESIDUE_LABEL` block**. The two can disagree, and when they do, one of the files is not the leg
it is claimed to be; that is worth a refusal rather than a measurement of the wrong residue.

**AND THE SPEC NAMES THE WRONG PARAMETER FOR IT, WHICH IS RECORDED AND NOT FIXED HERE**
(asteer row 206, found 2026-12-14). `abfe_label/spec.yaml` declares exactly one parameter for
this -- ``ligand_params_path``, *"the ligand's own .params; read the resname from it"* -- and
`md_label`'s spec declares **two**, because they are not the same file:

* ``ligand_params_path`` is a **Rosetta** ``.params``: atom types and charges for Rosetta's
  scoring function, *"from which nothing transfers to an MD force field"*
  (`_require_md_params`);
* ``md_params_dir`` is **K1's artifact** -- ``ligand_parameters.json``, ``ligand.mol2``,
  ``ligand.frcmod`` -- which is what carries the alias registry and the force field, and the
  committed one is ``campaigns/data/alr/md``.

ABFE needs the second. The spec offers only the first, and *"a disagreement between this file
and that table is a finding about the table, not a local fix"* (`abfe_label/spec.yaml`), so the
spec is left alone and `resolve` **accepts either**: ``md_params_dir`` when a caller passes it,
and ``ligand_params_path`` when the directory it names actually holds K1's artifact. When
neither does, it refuses and says which file it needed.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

__all__ = ["AbfeInputs", "AbfeInputsMissing", "resolve"]

#: The files a holo leg must carry, and what each is for in the message when it is absent.
_REQUIRED = (
    ("prmtop", "system.prmtop", "the parameterised solvated complex"),
    ("inpcrd", "system.inpcrd", "the coordinates the leg was built with"),
    ("equilibrated_pdb", "equilibrated.pdb", "the equilibrated frame as a complex PDB"),
    ("equilibrated_xml", "equilibrated.xml",
     "the equilibrated OpenMM State, which carries the box ATM must fit in"),
)


class AbfeInputsMissing(RuntimeError):
    """A holo leg is absent, incomplete, or disagrees with its own ligand artifact."""


@dataclass
class AbfeInputs:
    """One resolved holo leg, with everything the ATM build needs and nothing it does not."""

    source_leg: str = ""
    prmtop: str = ""
    inpcrd: str = ""
    equilibrated_pdb: str = ""
    equilibrated_xml: str = ""
    #: Read from the K1 artifact and confirmed against the prmtop. Never defaulted.
    ligand_resname: str = ""
    #: K1's parameter directory, carried so `solvate` can rebuild from the same parameters.
    params_dir: str = ""
    ligand_mol2: str = ""
    #: The nonbonded treatment the leg was BUILT under, when the leg recorded it. The cutoff in
    #: here is what `box` applies; see `box.cutoff_from`.
    nonbonded: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _holo_dir(structure: str) -> str:
    """Find the holo leg, accepting the several things a caller legitimately has.

    `abfe_label` is wired two ways on purpose (decision L1): the typed `structure` port when it
    is composed behind `md_label`, and `structure_path` when it is a campaign of its own. Those
    two hand over different things -- a leg directory, the work directory above it, or one of
    the files inside it -- and all three are the same leg. Guessing between them is cheap;
    refusing a caller who had the right leg is not.
    """
    path = os.path.abspath(structure)
    if os.path.isfile(path):
        path = os.path.dirname(path)
    if os.path.basename(path) == "holo":
        return path
    nested = os.path.join(path, "holo")
    if os.path.isdir(nested):
        return nested
    return path


def _prmtop_residue_names(prmtop: str) -> List[str]:
    """The prmtop's own `RESIDUE_LABEL` block.

    `md/freeenergy.py` already parses prmtop flag blocks for MM/GBSA (`_prmtop_block`), and this
    is the same parse. It is repeated here rather than imported because importing it would pull
    the MM/GBSA module -- and its OpenMM and tleap expectations -- into a path whose whole point
    is to fail early on files, before any engine is involved.
    """
    names: List[str] = []
    collecting = False
    with open(prmtop) as handle:
        for line in handle:
            if line.startswith("%FLAG "):
                collecting = line[6:].strip() == "RESIDUE_LABEL"
                continue
            if line.startswith(("%FORMAT", "%VERSION", "%COMMENT")):
                continue
            if collecting:
                names.extend(line.split())
    return names


#: K1's artifact is identified by the file that actually carries the alias registry, not by
#: which parameter name a spec happened to use. See row 206.
_ARTIFACT = "ligand_parameters.json"


def _params_dir(md_params_dir: str, ligand_params_path: str) -> str:
    """Whichever argument holds K1's artifact, preferring the correctly named one.

    Accepts a path to the artifact itself as well as its directory, because a caller who has
    `ligand_parameters.json` has the thing being asked for.
    """
    candidates = [
        ("md_params_dir", str(md_params_dir or "").strip()),
        ("ligand_params_path", str(ligand_params_path or "").strip()),
    ]
    tried: List[str] = []
    for name, raw in candidates:
        if not raw:
            continue
        directory = os.path.dirname(raw) if os.path.isfile(raw) else raw
        if os.path.isdir(directory) and os.path.exists(os.path.join(directory, _ARTIFACT)):
            return directory
        tried.append(f"{name}={raw!r}")

    raise AbfeInputsMissing(
        "abfe_label: no K1 ligand artifact. The ligand's resname is READ from it and never "
        f"hardcoded (spec.yaml: \"read the resname from it, never hardcode\"), so a directory "
        f"holding {_ARTIFACT} is required -- the committed one is "
        "IMPRESS/agent/campaigns/data/alr/md. "
        + (f"Tried {', '.join(tried)}, and none holds it. " if tried else "Nothing was given. ")
        + "NOTE (asteer row 206): abfe_label's spec declares only `ligand_params_path`, which "
        "in md_label's spec is a ROSETTA .params -- atom types and charges from which nothing "
        "transfers to an MD force field. The parameter this tool actually needs is md_label's "
        "`md_params_dir`. That is a finding about item 36's table rather than something to fix "
        "locally, so either parameter is accepted here when it names the artifact."
    )


def resolve(
    structure: str,
    *,
    md_params_dir: str = "",
    ligand_params_path: str = "",
) -> AbfeInputs:
    """Resolve a holo leg into `AbfeInputs`, or refuse by name.

    `structure` is the wired port's value or `structure_path`. **The parameters come from
    whichever of the two arguments actually holds K1's artifact**, for the reason in the module
    docstring: `abfe_label`'s spec declares only `ligand_params_path`, which in `md_label`'s
    spec is a Rosetta `.params` and not this (asteer row 206). `md_params_dir` is preferred
    because it is the one that is named correctly.
    """
    if not str(structure or "").strip():
        raise AbfeInputsMissing(
            "abfe_label: no structure to resolve. Wire the `structure` port from md_label when "
            "the two are one graph, or set `structure_path` when this runs as its own campaign "
            "(decision L1)."
        )

    leg = _holo_dir(str(structure).strip())
    if not os.path.isdir(leg):
        raise AbfeInputsMissing(
            f"abfe_label: no holo leg at {leg!r}. Expected md_label's `holo` directory, the "
            "work directory containing it, or a file inside it."
        )

    found: Dict[str, str] = {}
    for attr, filename, purpose in _REQUIRED:
        candidate = os.path.join(leg, filename)
        if not os.path.exists(candidate):
            raise AbfeInputsMissing(
                f"abfe_label: {leg} carries no {filename} ({purpose}). Every md_label holo leg "
                f"writes it, so a leg without it did not finish -- re-run the label rather than "
                f"measuring a partial one at 18 declared GPU-h."
            )
        found[attr] = candidate

    params_dir = _params_dir(md_params_dir, ligand_params_path)

    from ..md.params import LigandParameters  # noqa: PLC0415
    from ..md.transcode import LIGAND_CONTEXT  # noqa: PLC0415

    try:
        artifact = LigandParameters.load(params_dir)
    except Exception as exc:  # noqa: BLE001 -- re-raised by name, with the path
        raise AbfeInputsMissing(
            f"abfe_label: could not read the ligand parameters at {params_dir!r}: {exc}"
        ) from exc

    resname = artifact.alias(LIGAND_CONTEXT)
    if not resname:
        raise AbfeInputsMissing(
            f"abfe_label: the ligand artifact at {params_dir!r} names no residue in the "
            f"{LIGAND_CONTEXT!r} context. The MD build's name is what the prmtop carries, and "
            "without it nothing can say which residue to displace."
        )

    labels = _prmtop_residue_names(found["prmtop"])
    if not labels:
        raise AbfeInputsMissing(
            f"abfe_label: {found['prmtop']} carries no RESIDUE_LABEL block; it is not a prmtop."
        )
    if resname not in labels and resname[:3] not in labels:
        raise AbfeInputsMissing(
            f"abfe_label: the ligand artifact says the residue is {resname!r}, and "
            f"{os.path.basename(found['prmtop'])} has no such residue among its "
            f"{len(labels)} labels. One of the two is not the leg it is claimed to be -- the "
            "params and the topology must come from the same md_label run."
        )

    mol2 = ""
    for candidate in ("ligand.mol2", f"{resname}.mol2"):
        path = os.path.join(params_dir, candidate)
        if os.path.exists(path):
            mol2 = path
            break

    return AbfeInputs(
        source_leg=leg,
        prmtop=found["prmtop"],
        inpcrd=found["inpcrd"],
        equilibrated_pdb=found["equilibrated_pdb"],
        equilibrated_xml=found["equilibrated_xml"],
        ligand_resname=resname,
        params_dir=params_dir,
        ligand_mol2=mol2,
        nonbonded=_leg_nonbonded(leg),
    )


def _leg_nonbonded(leg: str) -> Dict[str, Any]:
    """The nonbonded block `md_label` recorded for this leg, when it recorded one.

    Read from the label's own artifact rather than re-derived, for the reason `LegPaths` gives:
    it is a property of the parameters in this prmtop, not of whatever the module constants say
    later. An older leg that predates the field returns ``{}``, and `box.cutoff_from` then
    applies the Amber family's documented default.
    """
    import json  # noqa: PLC0415

    for candidate in (
        os.path.join(os.path.dirname(leg), "md_label.json"),
        os.path.join(leg, "md_label.json"),
    ):
        if not os.path.exists(candidate):
            continue
        try:
            with open(candidate) as handle:
                blob = json.load(handle)
        except (OSError, ValueError):
            return {}
        stack: List[Any] = [blob]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if "cutoff_nm" in node:
                    return dict(node)
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    return {}


def rebind(inputs: AbfeInputs, leg: Any) -> AbfeInputs:
    """The same leg, pointed at an ATM-sized rebuild of it.

    **Everything that came from K1 is carried unchanged** -- the ligand resname, the parameter
    directory, the mol2 -- because re-solvating changes the water around the complex and
    nothing about the ligand. Only the files move, and `nonbonded` moves with them: it is a
    property of the parameters in THIS prmtop, and re-deriving it from module constants is how
    a system would quietly acquire the wrong cutoffs (`md.system.equilibrate` carries the same
    note).

    `source_leg` keeps naming the ORIGINAL leg, because that is the measurement this label is
    about; the rebuild is an implementation detail of hosting the displacement, and
    `LegPaths.notes` already records the padding it was rebuilt at.
    """
    return AbfeInputs(
        source_leg=inputs.source_leg,
        prmtop=str(getattr(leg, "prmtop", "") or inputs.prmtop),
        inpcrd=str(getattr(leg, "inpcrd", "") or inputs.inpcrd),
        equilibrated_pdb=str(getattr(leg, "equilibrated_pdb", "") or inputs.equilibrated_pdb),
        equilibrated_xml=str(getattr(leg, "state_xml", "") or inputs.equilibrated_xml),
        ligand_resname=inputs.ligand_resname,
        params_dir=inputs.params_dir,
        ligand_mol2=inputs.ligand_mol2,
        nonbonded=dict(getattr(leg, "nonbonded", None) or inputs.nonbonded),
    )
