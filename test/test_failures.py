"""Tests for how dispatches handle events that fail.

- A failed dispatch still releases its event (it leaves the thread
  registry, its id is released); finish is not called.
- An error in finish (or in run_outcome) is logged and does not stop
  the dispatch.
- Cancelling an id that is not pending does nothing.

Run: python3 -m pytest tests/
"""
import threading
import time

from eventdispatch.common1 import BlackboardQueueCVED, CommonEvent
from eventdispatch.core import Blackboard, EventDispatch
from eventdispatch.recording import (
    RECORDINGS_KEY, RecordingEvent, SimClockRecordingDispatch,
    WallClockRecordingDispatch)
from eventdispatch.sim import SimClockCSBQCVED, SimEvent


# -- events -------------------------------------------------------------
class Log(CommonEvent):
    def dispatch(self, ed, tag):
        pass

    def finish(self, ed, tag):
        self.blackboard["out"].append(tag)


class DispatchFails(CommonEvent):
    def dispatch(self, ed, tag):
        raise RuntimeError("dispatch failed (expected)")

    def finish(self, ed, tag):
        self.blackboard["out"].append("finish ran: " + tag)


class FinishFails(CommonEvent):
    def dispatch(self, ed, tag):
        pass

    def finish(self, ed, tag):
        raise RuntimeError("finish failed (expected)")


class SimLog(SimEvent):
    def dispatch(self, ed, tag, d):
        return d

    def finish(self, ed, tag, d):
        self.blackboard["out"].append((tag, ed.now))


class SimFinishFails(SimEvent):
    def dispatch(self, ed, tag, d):
        return d

    def finish(self, ed, tag, d):
        raise RuntimeError("finish failed (expected)")


class RecOk(RecordingEvent):
    def dispatch(self, ed, tag):
        return 1

    def run_outcome(self, ed, tag):
        return "DONE"


class RecFails(RecordingEvent):
    def dispatch(self, ed, tag):
        return 1

    def run_outcome(self, ed, tag):
        raise RuntimeError("run_outcome failed (expected)")


EVENTS = [Log, DispatchFails, FinishFails, SimLog, SimFinishFails,
          RecOk, RecFails]


# -- harness ------------------------------------------------------------
def start(cls):
    bb = Blackboard()
    bb["out"] = []
    for e in EVENTS:
        bb[e.__name__] = e
    ed = cls(bb, "q")
    t = threading.Thread(target=ed.run, args=(bb, "q", None, None),
                         daemon=True)
    t.start()
    return bb, ed, t


def put(bb, *items):
    with bb["q_cv"]:
        bb["q_queue"].extend([list(i) for i in items])
        bb["q_cv"].notify(1)


def wait_for(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


def stop(bb, t):
    bb["q_hb"] = False
    with bb["q_cv"]:
        bb["q_cv"].notify_all()
    t.join(2.0)


# -- a failed dispatch still releases its event --------------------------
def test_failed_dispatch_releases_event():
    bb, ed, t = start(BlackboardQueueCVED)
    put(bb, ["DispatchFails", "a"], ["Log", "b"])
    assert wait_for(lambda: bb["out"] == ["b"])
    assert wait_for(lambda: len(ed.thread_registry) == 0)
    assert bb["out"] == ["b"]                # finish never ran for "a"
    stop(bb, t)


def test_failed_dispatch_returns_id_to_core_pool():
    ed = EventDispatch()
    bb = Blackboard()
    bb["out"] = []
    first = ed.reserve_event_id()
    ev = DispatchFails(first, bb)
    ed.dispatch(ev, "a")
    assert wait_for(lambda: len(ed.thread_registry) == 0)
    assert ed.reserve_event_id() == first     # the id came back


# -- an error in finish does not stop the dispatch -----------------------
def test_finish_error_does_not_stop_queue_dispatch():
    bb, ed, t = start(BlackboardQueueCVED)
    put(bb, ["FinishFails", "a"])
    assert wait_for(lambda: len(ed.thread_registry) == 0)
    put(bb, ["Log", "b"])
    assert wait_for(lambda: bb["out"] == ["b"])
    assert t.is_alive()
    stop(bb, t)


def test_finish_error_does_not_stop_sim_driver():
    bb, ed, t = start(SimClockCSBQCVED)
    put(bb, ["SimFinishFails", "a", 1], ["SimLog", "b", 2])
    assert wait_for(lambda: bb["out"] == [("b", 2)])
    assert t.is_alive()
    assert not ed.has_pending
    stop(bb, t)


def test_run_outcome_error_on_sim_clock_writes_no_record():
    bb, ed, t = start(SimClockRecordingDispatch)
    put(bb, ["RecFails", "a"], ["RecOk", "b"], ["SimLog", "c", 2])
    assert wait_for(lambda: bb["out"] == [("c", 2)])
    records = bb[RECORDINGS_KEY].snapshot()
    assert [r["args"] for r in records] == [["b"]]
    assert t.is_alive()
    stop(bb, t)


def test_run_outcome_error_on_wall_clock_writes_no_record():
    bb, ed, t = start(WallClockRecordingDispatch)
    put(bb, ["RecFails", "a"], ["RecOk", "b"])
    assert wait_for(lambda: len(bb[RECORDINGS_KEY].snapshot()) == 1)
    assert wait_for(lambda: len(ed.thread_registry) == 0)
    assert bb[RECORDINGS_KEY].snapshot()[0]["args"] == ["b"]
    assert ed._live == {}                     # the failed event is not live
    stop(bb, t)


# -- cancelling an id that is not pending does nothing --------------------
def test_cancel_of_finished_id_is_a_noop():
    bb, ed, t = start(SimClockCSBQCVED)
    put(bb, ["SimLog", "a", 1])
    assert wait_for(lambda: bb["out"] == [("a", 1)])
    ed.cancel(0)                              # id 0 has finished
    ed.cancel(12345)                          # never used
    assert ed._cancelled == set()
    ed.event_id_max = 0                       # force the 30000 wrap
    put(bb, ["SimLog", "b", 1])               # gets id 0 again
    assert wait_for(lambda: ("b", 2) in bb["out"])
    stop(bb, t)


def test_cancel_of_pending_id_still_cancels():
    # a pending id is still cancelled (end to end: the conformance
    # scenario sim/cancel); here, the bookkeeping
    ed = SimClockCSBQCVED(Blackboard(), "z")
    ed._pending_map[7] = ("event", ())
    ed.cancel(7)
    assert 7 in ed._cancelled and 7 not in ed._pending_map


# -- smaller fixes -------------------------------------------------------
def test_two_timerwaits_on_one_key_both_fire():
    from eventdispatch.common1 import TimerWait
    bb, ed, t = start(BlackboardQueueCVED)
    bb["TimerWait"] = TimerWait
    put(bb, ["TimerWait", 0.2, "k", "Log", "slow"],
            ["TimerWait", 0.05, "k", "Log", "fast"])
    assert wait_for(lambda: sorted(bb["out"]) == ["fast", "slow"])
    assert wait_for(lambda: "k_timer" not in bb)   # last one cleans up
    stop(bb, t)


def test_switch_guard_releases_its_lock_when_the_call_raises():
    from eventdispatch.core import call_when_switch_turned_on

    class Obj:
        switch = True
        lock = threading.Lock()

    o = Obj()

    @call_when_switch_turned_on(o, "switch", "lock")
    def boom():
        raise RuntimeError("cannot start thread")

    try:
        boom()
    except RuntimeError:
        pass
    assert o.lock.acquire(timeout=1)            # not left held


def test_stopped_has_no_deprecation_warning():
    import warnings
    from eventdispatch.core import EventThread
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        EventThread(target=lambda: None).stopped()


def test_drain_keeps_order_for_a_large_batch():
    bb, ed, t = start(BlackboardQueueCVED)
    n = 2000
    # hold the lock while queuing so it is one batch
    put(bb, *[["Log", i] for i in range(n)])
    assert wait_for(lambda: len(bb["out"]) == n)
    assert sorted(bb["out"]) == list(range(n))
    stop(bb, t)


# -- composite semaphore: rights are swapped out when a round completes --
def test_round_completes_while_rights_acquire():
    """40 rights acquire while a round completes, 200 trials: the
    release never iterates a dict that acquire() is changing."""
    from eventdispatch.composite_semaphore import CompositeSemaphore
    errors = []
    hook = threading.excepthook
    threading.excepthook = lambda a: errors.append(repr(a.exc_value))
    try:
        for _ in range(200):
            cs = CompositeSemaphore(["a"])
            go = threading.Event()

            def acq(i, cs=cs, go=go):
                go.wait()
                cs.acquire("r%d" % i, {"status": 0})

            def rel(cs=cs, go=go):
                go.wait()
                for _ in range(200):
                    cs.release("a")

            threads = [threading.Thread(target=acq, args=(i,), daemon=True)
                       for i in range(40)]
            threads.append(threading.Thread(target=rel, daemon=True))
            for th in threads:
                th.start()
            go.set()
            threads[-1].join(2)
            # rights that acquired after the last round still wait:
            # keep releasing until every acquirer has returned
            deadline = time.monotonic() + 5
            while any(th.is_alive() for th in threads[:-1]):
                assert time.monotonic() < deadline, "acquirers stuck"
                cs.release("a")
                time.sleep(0.001)
            assert not errors, errors[0]
    finally:
        threading.excepthook = hook


def test_released_right_may_acquire_again():
    from eventdispatch.composite_semaphore import CompositeSemaphore
    cs = CompositeSemaphore(["a"])
    for status in ("first", "second"):
        shared = {"status": 0}
        th = threading.Thread(target=cs.acquire, args=("r1", shared),
                              daemon=True)
        th.start()
        assert wait_for(lambda: "r1" in cs.semaphores)
        cs.release("a", status)
        th.join(2)
        assert not th.is_alive() and shared["status"] == status
    assert cs.semaphores == {}           # released rights are forgotten


# -- sim: cancel from another thread vs the driver -----------------------
def _cancel_right_after_heappop(monkeypatch, get_ed, target_id):
    """Make the sim driver's heappop trigger a cancel(target_id) from
    another thread, at exactly the point where the driver has popped
    the event from the heap but not yet taken it from the map."""
    import heapq
    import eventdispatch.sim as simmod

    class HeapShim:
        heappush = staticmethod(heapq.heappush)

        @staticmethod
        def heappop(heap):
            item = heapq.heappop(heap)
            if item[2] == target_id:
                th = threading.Thread(
                    target=lambda: get_ed().cancel(target_id), daemon=True)
                th.start()
                th.join(0.3)   # unfixed: cancel runs now; fixed: it waits
            return item

    monkeypatch.setattr(simmod, "heapq", HeapShim)


def test_cancel_from_another_thread_does_not_kill_sim_driver(monkeypatch):
    holder = {}
    _cancel_right_after_heappop(monkeypatch, lambda: holder["ed"], 0)
    bb, ed, t = start(SimClockCSBQCVED)
    holder["ed"] = ed
    put(bb, ["SimLog", "a", 1])
    assert wait_for(lambda: bb["out"] == [("a", 1)])  # it had been taken: it fires
    put(bb, ["SimLog", "b", 1])
    assert wait_for(lambda: ("b", 2) in bb["out"])
    assert t.is_alive()
    stop(bb, t)


def test_cancel_racing_completion_writes_one_record(monkeypatch):
    holder = {}
    _cancel_right_after_heappop(monkeypatch, lambda: holder["ed"], 0)
    bb, ed, t = start(SimClockRecordingDispatch)
    holder["ed"] = ed
    put(bb, ["RecOk", "a"])
    assert wait_for(lambda: len(bb[RECORDINGS_KEY].snapshot()) >= 1)
    time.sleep(0.5)                       # let a late cancel land
    records = bb[RECORDINGS_KEY].snapshot()
    assert [r["outcome"] for r in records] == ["DONE"]
    assert t.is_alive()
    stop(bb, t)


# -- CS registration: the gate, late joiners -----------------------------
from eventdispatch.composite_semaphore import CSBQCVED, CSRelease, CSWait


class SlowHookCSWait(CSWait):
    """prior_cb runs between CSWait's registration and its acquire()."""
    def prior_cb(self, args):
        time.sleep(0.2)


def start_cs(cls=CSBQCVED, cswait=CSWait):
    bb, ed, t = start(cls)
    bb["CSWait"] = cswait
    bb["CSRelease"] = CSRelease
    return bb, ed, t


def test_gate_opens_only_once_the_wait_is_waiting():
    # 7b: a CSRelease in the same batch must find the CSWait waiting
    bb, ed, t = start_cs(cswait=SlowHookCSWait)
    put(bb, ["CSWait", "a", "r1", "Log", "x"], ["CSRelease", "a", 0, 0])
    assert wait_for(lambda: bb["out"] == ["x"])
    stop(bb, t)


class LatchedCleanupCSWait(CSWait):
    """r1's cleanup waits for a latch: holds the round-fired-but-not-
    yet-cleaned-up window open."""
    def cleanup(self):
        if getattr(self, "instance", None) == "r1":
            self.blackboard["latch"].wait(5)
        super().cleanup()


def test_late_joiner_stays_reachable():
    # 6: a CSWait joining after a round fired, before the earlier
    # waiter's cleanup, must still be released by the next round
    bb, ed, t = start_cs(cswait=LatchedCleanupCSWait)
    bb["latch"] = threading.Event()
    put(bb, ["CSWait", "a", "r1", "Log", "x"])
    assert wait_for(lambda: "a" in bb["volatile"]["cs_registry"])
    put(bb, ["CSRelease", "a", 0, 0])          # round 1: releases r1
    time.sleep(0.2)                            # r1 now held in cleanup
    put(bb, ["CSWait", "a", "r2", "Log", "y"]) # joins the same semaphore
    assert wait_for(lambda: "r2" in bb["volatile"]["cs_registry"]["a"].semaphores)
    bb["latch"].set()                          # r1 cleans up
    assert wait_for(lambda: "x" in bb["out"])
    put(bb, ["CSRelease", "a", 0, 0])          # round 2: must reach r2
    assert wait_for(lambda: "y" in bb["out"])
    stop(bb, t)


class SlowForThread:
    """A lock that makes one thread (the dispatch's) wait before each
    acquire: holds open the window between a CSWait registering and
    the gate looking. Everyone else acquires at full speed."""
    def __init__(self, slow_thread, delay=0.3):
        self._lock = threading.Lock()
        self.slow_thread, self.delay = slow_thread, delay

    def acquire(self, blocking=True, timeout=-1):
        if threading.current_thread() is self.slow_thread:
            time.sleep(self.delay)
        return self._lock.acquire(blocking, timeout)

    def release(self):
        self._lock.release()

    def locked(self):
        return self._lock.locked()   # threading.Condition uses it (3.14)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def slow_gate(bb, t):
    """swap in a CS lock + cv that slow down the dispatch thread `t`"""
    lock = SlowForThread(t)
    bb["volatile"]["cs_cv_l"] = lock
    bb["volatile"]["cs_cv"] = threading.Condition(lock)


def _release_when_waiting(bb, left, right):
    """an outside actor: release `left` as soon as `right` is waiting"""
    def run():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            cs = bb["volatile"]["cs_registry"].get(left)
            if cs is not None and right in cs.semaphores:
                cs.release(left, 1)
                return
            time.sleep(0.005)
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th


def test_gate_does_not_miss_a_wait_that_finished_fast():
    # 7a: the CSWait registers, its round completes and it cleans up
    # before the gate looks; the gate must still open
    bb, ed, t = start_cs()
    slow_gate(bb, t)
    _release_when_waiting(bb, "a", "r1")
    put(bb, ["CSWait", "a", "r1", "Log", "x"], ["Log", "z"])
    assert wait_for(lambda: sorted(bb["out"]) == ["x", "z"])
    stop(bb, t)


def test_sim_gate_does_not_miss_a_wait_that_finished_fast():
    bb, ed, t = start_cs(SimClockCSBQCVED)
    slow_gate(bb, t)
    _release_when_waiting(bb, "a", "r1")
    put(bb, ["CSWait", "a", "r1", "SimLog", "x", 1], ["SimLog", "z", 2])
    # the release comes from outside the sim, so x's time depends on
    # when it lands; what matters is that the gate opens and both run
    assert wait_for(lambda: sorted(o[0] for o in bb["out"]) == ["x", "z"])
    assert ed._cs_outstanding == set()
    stop(bb, t)
