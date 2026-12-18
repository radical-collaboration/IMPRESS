"""The `local` route's pool reports its own saturation (asteer row 198).

Every node's adapter is a function task on `local`, and asyncflow runs one as `asyncio.run(coro)`
on a pool thread, so it holds that thread for its whole life. `LOCAL_WORKERS` is therefore the
campaign's ceiling on concurrent tool adapters, and in job `25179321` four stuck `preorg_score`
adapters filled it for 22 minutes while the log kept growing. These tests pin that a full pool
SAYS so - once on entry, once on clear - and that the pool a campaign actually builds is this
one, which is the half a fixture cannot answer (the lesson row 192 shape A and the ddict bound
each paid for: a test can pass against an object production never reads).
"""
from __future__ import annotations

import json
import logging
import threading
import time

from impress_a.compose.composer import Composer
from impress_a.core.decision import ExperimentIntent
from impress_a.exec import backend as backend_mod
from impress_a.exec.backend import LOCAL, SaturationPool, local_queued_s, make_engine
from impress_a.exec.stage import StageExecutor
from impress_a.tools.registry import Registry


def _named(name: str, gate: threading.Event, seen: dict | None = None):
    def fn():
        if seen is not None:
            seen[name] = local_queued_s()
        assert gate.wait(10), "the test never released its gate"
        return name
    fn.__name__ = name
    return fn


def _until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


def _lines(caplog, word):
    return [r.getMessage() for r in caplog.records if f"local pool {word}" in r.getMessage()]


def test_a_full_pool_says_so_once_on_entry_and_once_on_clear(caplog, tmp_path):
    """Pool of 2, four tasks. Edge-triggered: a level-triggered report would log again on the
    fourth submit, and again on every start while the queue drains."""
    caplog.set_level(logging.WARNING, logger=backend_mod.__name__)
    gate = threading.Event()
    pool = SaturationPool(2, state_path=str(tmp_path / "pool.json"), clear_hold_s=0)
    try:
        futs = [pool.submit(_named("first", gate)), pool.submit(_named("second", gate))]
        assert _until(lambda: pool.saturation_snapshot()["busy"] == 2)
        assert not _lines(caplog, "SATURATED"), "busy but nothing waiting is not saturated"
        futs += [pool.submit(_named("third", gate)), pool.submit(_named("fourth", gate))]

        snap = pool.saturation_snapshot()
        assert snap["saturated"] and snap["queued"] == 2 and snap["busy"] == 2
        (entry,) = _lines(caplog, "SATURATED")
        assert "workers=2 busy=2" in entry and "oldest=first@" in entry, entry

        gate.set()
        assert [f.result(5) for f in futs] == ["first", "second", "third", "fourth"]
    finally:
        pool.shutdown(wait=True)

    assert len(_lines(caplog, "SATURATED")) == 1, _lines(caplog, "SATURATED")
    (clear,) = _lines(caplog, "CLEAR")
    assert "peak_queued=2" in clear, clear
    assert pool.saturations == 1


def test_a_long_queue_draining_one_task_at_a_time_does_not_flap(caplog):
    """The real shape: completions are staggered and the queue stays long. Between a task ending
    and its worker taking the next, `busy` is one short - a `busy == workers` definition read
    that as CLEAR and re-saturated a moment later, once per completion. Found by the smoke check
    that wrote this pool's file and read it through the watchdog, not by the test above, which
    releases every task at once."""
    caplog.set_level(logging.WARNING, logger=backend_mod.__name__)
    gates = {n: threading.Event() for n in "abcde"}
    seen: dict = {}
    pool = SaturationPool(2, state_path="", clear_hold_s=0)
    try:
        futs = [pool.submit(_named(n, gates[n], seen)) for n in "ab"]
        assert _until(lambda: pool.saturation_snapshot()["busy"] == 2)
        futs += [pool.submit(_named(n, gates[n], seen)) for n in "cde"]
        for done, starts in (("a", "c"), ("b", "d")):
            gates[done].set()
            assert _until(lambda: starts in seen), starts
        assert len(_lines(caplog, "SATURATED")) == 1 and not _lines(caplog, "CLEAR"), \
            [r.getMessage() for r in caplog.records]
        for g in gates.values():
            g.set()
        [f.result(5) for f in futs]
    finally:
        pool.shutdown(wait=True)
    assert len(_lines(caplog, "SATURATED")) == 1 and len(_lines(caplog, "CLEAR")) == 1


def test_the_state_file_names_the_oldest_task_with_an_absolute_start(tmp_path):
    """The watchdog reads this file from another process and computes the age live, because
    during a wedge nothing starts or ends to rewrite it."""
    path = tmp_path / "pool.json"
    gate = threading.Event()
    pool = SaturationPool(1, state_path=str(path))
    try:
        before = time.time()
        a = pool.submit(_named("held", gate))
        assert _until(lambda: pool.saturation_snapshot()["busy"] == 1)
        b = pool.submit(_named("behind", gate))
        state = json.loads(path.read_text())
        assert len(path.read_text().splitlines()) == 1, "one line, so a reader never sees half"
        assert state["saturated"] is True and state["queued"] == 1
        # Rounded to 1 ms and rebuilt from a monotonic delta, so it may read up to ~1 ms early
        # (measured: 0.13 ms before `before` in 3 of 8 runs without this allowance).
        assert state["oldest"] == "held"
        assert before - 0.01 <= state["oldest_started_at"] <= time.time() + 0.01
        gate.set()
        a.result(5), b.result(5)
    finally:
        pool.shutdown(wait=True)
    state = json.loads(path.read_text())
    assert state["saturated"] is False and state["busy"] == 0 and state["queued"] == 0
    assert state["peak_queued"] == 1 and state["saturations"] == 1
    assert not list(tmp_path.glob("*.tmp")), "the atomic write leaves no temp file behind"


def test_a_task_learns_how_long_it_queued_and_the_pool_keeps_the_record():
    gate = threading.Event()
    seen: dict = {}
    pool = SaturationPool(1, state_path="")
    try:
        a = pool.submit(_named("held", gate, seen))
        assert _until(lambda: "held" in seen)
        b = pool.submit(_named("waited", gate, seen))
        time.sleep(0.2)
        gate.set()
        a.result(5), b.result(5)
    finally:
        pool.shutdown(wait=True)
    assert seen["waited"] >= 0.15, seen
    assert local_queued_s() is None, "outside a pool task there is no queue time"
    rec = {r["name"]: r for r in pool.records}
    assert rec["waited"]["queued_s"] >= 0.15 and rec["held"]["ran_s"] >= 0.15


def test_an_unwritable_state_path_never_fails_the_task(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger=backend_mod.__name__)
    pool = SaturationPool(1, state_path=str(tmp_path / "missing-dir" / "pool.json"))
    try:
        assert pool.submit(lambda: 7).result(5) == 7
    finally:
        pool.shutdown(wait=True)
    assert any("could not write" in m for m in (r.getMessage() for r in caplog.records))


# -- production, not a fixture --------------------------------------------------------------


async def test_the_engine_a_campaign_builds_routes_every_node_adapter_through_this_pool(tmp_path):
    """Builds the engine the way a campaign does and runs a real composed graph through
    `StageExecutor` -> `dispatch.node_task`. Asserts the `local` route's executor is a
    `SaturationPool`, that the node adapters are what it ran, and that each one's usage carries
    the local queue wait - which nothing measured before row 198."""
    reg = Registry().load()
    g = Composer(reg).compose(ExperimentIntent(goal="g", stages=["mock_generate"], replicas=3),
                              "r0001")
    flow, _ = await make_engine("concurrent", {"workers": 2}, work_dir=str(tmp_path))
    try:
        pool = flow._backends[LOCAL].executor
        assert isinstance(pool, SaturationPool), type(pool)
        assert pool.workers == backend_mod.LOCAL_WORKERS
        d = StageExecutor(flow, reg, "concurrent", gpus_per_node=1, threads=1)
        res = await d.collect(d.submit(g, run_id="r0001"))
    finally:
        await flow.shutdown()

    assert not res.failures, res.failures
    ran = {r["name"] for r in pool.records}
    assert set(res.per_task) <= ran, (sorted(res.per_task), sorted(ran))
    for payload in res.per_task.values():
        assert payload.usage.phases.get("local_queued", -1) >= 0, payload.usage.phases


# -- hysteresis on the episode (asteer Q3a) -------------------------------------------------

def _threshold_dip(pool, gates, seen):
    """Q3's shape on a pool of 2: two running and one queued, then one completes and its slot is
    refilled from the queue (demand falls to exactly the width), then a new task arrives a moment
    later (demand back above it). Returns the futures."""
    futs = [pool.submit(_named(n, gates[n], seen)) for n in "ab"]
    assert _until(lambda: pool.saturation_snapshot()["busy"] == 2)
    futs.append(pool.submit(_named("c", gates["c"], seen)))
    gates["a"].set()
    assert _until(lambda: "c" in seen)
    assert _until(lambda: not pool.saturation_snapshot()["saturated"]), "the dip never happened"
    futs.append(pool.submit(_named("d", gates["d"], seen)))
    return futs


def test_without_a_hold_a_dip_at_the_threshold_flaps_as_q3_logged(caplog):
    """The control: at `clear_hold_s=0` this shape logs a CLEAR and a second SATURATED for one
    hand-off - which is what job `25249809` logged 38 times in 28 minutes. If this ever stops
    flapping, the test below proves nothing."""
    caplog.set_level(logging.WARNING, logger=backend_mod.__name__)
    gates = {n: threading.Event() for n in "abcd"}
    pool = SaturationPool(2, state_path="", clear_hold_s=0)
    try:
        futs = _threshold_dip(pool, gates, {})
        assert len(_lines(caplog, "SATURATED")) == 2 and len(_lines(caplog, "CLEAR")) == 1
        for g in gates.values():
            g.set()
        [f.result(5) for f in futs]
    finally:
        pool.shutdown(wait=True)


def test_with_a_hold_the_same_dip_is_one_episode(caplog, tmp_path):
    """Same shape, default-style hold: one SATURATED, no CLEAR, one episode. And the state file's
    `saturated` is the instantaneous FACT - it reads false inside the dip - so a reader that wants
    the level never gets a lagged one; only the episode is held."""
    caplog.set_level(logging.WARNING, logger=backend_mod.__name__)
    gates = {n: threading.Event() for n in "abcd"}
    path = tmp_path / "pool.json"
    pool = SaturationPool(2, state_path=str(path), clear_hold_s=30)
    try:
        futs = _threshold_dip(pool, gates, {})
        assert len(_lines(caplog, "SATURATED")) == 1 and not _lines(caplog, "CLEAR"), \
            [r.getMessage() for r in caplog.records]
        assert pool.saturations == 1
        snap = pool.saturation_snapshot()
        assert snap["saturated"] and snap["episode_open"] and snap["clearing_since"] is None
        for g in gates.values():
            g.set()
        [f.result(5) for f in futs]
        state = json.loads(path.read_text())
        assert state["saturated"] is False, "the fact must not lag behind a drained pool"
        assert state["episode_open"] is True and state["clearing_since"] is not None
    finally:
        pool.shutdown(wait=True)
    assert not _lines(caplog, "CLEAR"), "a hold not yet served must not close the episode"


def test_a_real_lull_closes_the_episode_and_times_it_to_the_fall(caplog):
    """Demand stays down past the hold: the next event closes the episode, and its duration runs
    to when demand FELL, not to the event that confirmed it. A later saturation is a second
    episode."""
    caplog.set_level(logging.WARNING, logger=backend_mod.__name__)
    gate = threading.Event()
    hold = 0.2
    pool = SaturationPool(1, state_path="", clear_hold_s=hold)
    try:
        futs = [pool.submit(_named(n, gate)) for n in ("p", "q")]
        time.sleep(0.1)                               # the episode lasts ~0.1 s
        gate.set()
        [f.result(5) for f in futs]
        time.sleep(hold + 0.3)                        # a lull longer than the hold
        assert not _lines(caplog, "CLEAR"), "no event yet, so nothing can confirm the close"
        pool.submit(_named("r", gate)).result(5)      # the confirming event
        (clear,) = _lines(caplog, "CLEAR")
        snap = pool.saturation_snapshot()
        assert not snap["episode_open"] and snap["clearing_since"] is None
        took = float(clear.split("saturated for ")[1].split("s")[0])
        below = float(clear.split("threshold for ")[1].split("s")[0])
        assert 0.05 <= took < 0.5, clear              # to the fall, not to the confirmation
        assert below >= hold + 0.2, clear

        gate.clear()
        futs = [pool.submit(_named(n, gate)) for n in ("s", "t")]
        assert pool.saturations == 2 and len(_lines(caplog, "SATURATED")) == 2
        gate.set()
        [f.result(5) for f in futs]
    finally:
        pool.shutdown(wait=True)


def test_production_pool_holds_by_default():
    """The pool `_routes` builds uses the module's hold, so a campaign gets the fix without
    configuration."""
    assert backend_mod.SATURATION_CLEAR_HOLD_S > 0
    pool = SaturationPool(2, state_path="")
    try:
        assert pool.clear_hold_s == backend_mod.SATURATION_CLEAR_HOLD_S
    finally:
        pool.shutdown(wait=True)
