#! /usr/bin/env python3

import os, sys, time
import threading, signal

from .core import *
from .common1 import *

# from core import *
# from common1 import *

class CompositeSemaphore(object):
    '''
    a thread-safe semaphore with named lefts and many rights

    left: a dynamic set of keys. release(k) ticks one key down;
    when every key has been ticked in the current round, all
    waiting rights are released and the round resets (O(1)).
    Keys can be added / cleared between rounds, not mid-round.

    right: any number of acquirers, each with its own semaphore;
    before releasing it, the releaser writes the outcome into
    the acquirer's mutable_shared (the status). A completed round
    releases exactly the rights waiting when it completes and
    forgets them: a right that acquires after waits for the next
    round, and the same identifier may acquire again then.
    '''
    # not really colloidal
    def __init__(self, initial_keys):
        self.left_lock = threading.Lock()

        self.counters = { k : [0, None] for k in initial_keys }

        self.rollover = 100
        self.tick = 1
        self.key_count = len(initial_keys)

        self.right_lock = threading.Lock()
        # semaphores change based on # of clients, not on fixed int
        # key: requester, value: (mutable_shared, semaphore)
        # you update the mutable_shared with result, before you
        # release the semaphore
        # this way, clients that are 'acquiring' you
        # you can unblock in different ways
        self.semaphores = {}

        self.semaphore_lock = threading.Lock()

        # how many CSWaits use this semaphore (created or joined it),
        # guarded by the CS registry lock: its registration is removed
        # only when the last one cleans up
        self.users = 0

        self.mutable_hb = {
            "hb" : True,
            "hb_lock" : threading.Lock()
        }

    def add_left(self, k):
        '''add a key to the left set (between rounds)'''
        with self.semaphore_lock:
            if not self.mutable_hb["hb"]:
                # print("cs killed")
                return

            if k not in self.counters:
                initial_value = (self.tick - 1) % (self.rollover)
                self.counters[k] = [initial_value, None]
                self.key_count += 1

    def clear_left(self, k):
        '''remove a key from the left set (between rounds)'''
        with self.semaphore_lock:
            if not self.mutable_hb["hb"]:
                # print("cs killed")
                return

            self.counters.pop(k)
            self.key_count -= 1

    def wraparound_idempotent_increment(
        self, k, identifier=None):
        '''advance k's counter to this round's tick; False if already ticked'''
        if self.tick > self.counters[k][0]:
            self.counters[k][0] += 1
            self.counters[k][1] = identifier
            return True
        elif self.tick < self.counters[k][0]:
            # the only time tick < counters[k]
            # is when:
            # counters[k]: MAX-1 -> MAX
            # tick from MAX -> 0
            self.counters[k][0] = 0
            self.counters[k][1] = identifier
            return True
        else:
            # noop if tick == counters[k]
            return False

    def release(self, k, identifier=None):
        '''
        tick key k down (once per round). When the last key
        ticks, write the status into every right's mutable_shared,
        release them all, and reset the round.
        '''
        go = True
        with self.mutable_hb["hb_lock"]:
            if not self.mutable_hb["hb"]:
                # print("cs dead")
                go = False
        if not go:
            return

        with self.left_lock:
            if k in self.counters:
                # print("counter", self.counters, self.key_count, k)
                if (self.wraparound_idempotent_increment(k, identifier)):
                    # semaphore_lock is locked between
                    # when it is decrementing and reaches 0
                    # this 'frame' is when you cannot edit
                    # the left
                    if not self.semaphore_lock.locked():
                        self.semaphore_lock.acquire()

                    self.key_count = max(0, self.key_count - 1)
                    # print("key_count", self.key_count)

                    if self.key_count == 0:
                        # signal acquire(s)!
                        # consider counters tuple[1]
                        status = identifier if identifier is not None else 1
                        # take this round's rights by swapping in an
                        # empty dict: O(1), no copy. A right that
                        # acquires before the swap is released by this
                        # round; one that acquires after waits for the
                        # next. Nothing else touches `rights`, so it is
                        # safe to iterate while acquire() goes on.
                        with self.right_lock:
                            rights, self.semaphores = self.semaphores, {}
                        for mutable_shared, sem in rights.values():
                            mutable_shared["status"] = status
                            sem.release()
                        self.semaphore_lock.release()

                        # 'reset' the semaphore bookkeeping
                        self.tick = (self.tick + 1) % (self.rollover)
                        self.key_count = len(self.counters.keys())
                        # print("DONE!")
                # else:
                    # print("dead", k)
            # else:
            #     print("not found", k)

    def acquire(self, identifier, mutable_shared, on_registered=None):
        '''
        register (identifier, mutable_shared) and block until a
        full round of lefts releases it.
        An identifier may acquire only once at a time.

        on_registered, if given, is called once the right is
        waiting -- registered, about to block -- so a round that
        completes after it releases this right. If the semaphore is
        dead, acquire returns at once and calls it first.
        '''
        # decorator?
        go = True
        with self.mutable_hb["hb_lock"]:
            if not self.mutable_hb["hb"]:
                print("cs dead")
                go = False
        if not go:
            if on_registered is not None:
                on_registered()
            return

        with self.right_lock:
            # this prevents rights from getting
            # overwritten and hanging forever
            # handle appropriately at Event level
            if identifier in self.semaphores:
                raise Exception(
                    "right identifier already exists: {}".format(
                        identifier))

            sem = threading.Semaphore(1)
            sem.acquire()   # drain it, it must be re-released
            self.semaphores[identifier] = (mutable_shared, sem)

        if on_registered is not None:
            on_registered()

        # block on our own semaphore: a completing round may already
        # have swapped self.semaphores out, so never look it up again
        sem.acquire()

#######################################

def produce_target(sem, x, e, c):
    e.wait(x)

    if not c.heartbeat:
        print("p shutdown")
        return

    print("{} producing {}! ".format(x, x % 9))
    sem.release(x % 9, "producer_{x}")

def consume_target(sem, x, delay, c, e):
    if delay > 0:
        e.wait(delay * 5)

    if not c.heartbeat:
        print("c shutdown")
        return

    print("registering {}".format(x))
    mutable_shared = {"status" : 0}

    with c.update2:
        c.count += 1
        c.cv.notify_all()

    sem.acquire(x, mutable_shared)

    print("consumer woken! ",
        mutable_shared["status"])

    with c.update2:
        c.count -= 1
        c.cv.notify_all()

    c.update2.acquire()
    while c.count > 0:
        c.cv.wait()
    c.update2.release()

    if not c.heartbeat:
        print("conumer shutdown")
        return

    if len(c.l) > 0:
        k = c.l.pop(0)
        print("adding key {}".format(k))
        sem.add_left(k)
        c.r.append(k)

    # do not clear until all consumers woken again
    elif len(c.r) > 0:

        k = c.r.pop(0)
        print("clearing key {}".format(k))
        sem.clear_left(k)
        c.s.append(k)


class Collector(object):
    '''shared bookkeeping for main()'s producer / consumer demo'''
    def __init__(self, l):
        self.heartbeat = True

        self.count = 0
        self.update2 = threading.Lock()
        self.cv = threading.Condition(self.update2)

        self.l = l
        self.r = []
        self.s = []

#######################################

def _cs_registered(volatile, identifier):
    '''
    count one CSWait on `identifier` as registered (its right is
    waiting), or as never going to register; wake the CS gate.
    '''
    with volatile["cs_cv_l"]:
        pending = volatile["cs_pending"]
        if pending.get(identifier, 0) > 0:
            pending[identifier] -= 1
            if pending[identifier] == 0:
                del pending[identifier]
        volatile["cs_cv"].notify_all()

class CSWait(CommonEvent):
    '''
    wait for a set of left tokens before a pending event may run:
    dispatch finds / creates the CompositeSemaphore for its lefts
    and blocks its own thread acquiring it; finish then enqueues
    the pending event (it never dispatches it directly).

    args: [lefts csv, requester name, <pending event serialization>]
    lefts must not overlap another live CSWait's.
    '''
    debug_color = bcolors.BLUE

    def prior_cb(self, args):
        '''
        override for your use case
        '''
        pass

    def get_pending(self, args):
        '''
        override for your use case
        '''
        self.internal_log("args {}".format(args))
        return list(args[2:])

    def post_cb(self, args):
        '''
        override for your use case
        '''
        pass

    @staticmethod
    def parse_lefts(s):
        '''
        "b,a,b" -> (["a", "b"], "a,b"): deduped, sorted.
        The identifier is just the joined serialization, not a new thing.
        '''
        tokens = sorted(list(set(s.split(","))))

        # return tokens
        return tokens, ",".join(tokens)

    def dispatch(self, event_dispatch, *args, **kwargs):
        # only CmdEvent takes the a non-blocking-post-dispatch-throttled semaphore
        # CSWaits are not throttled, by design choice

        '''
        args[0]:
        int(s), signals

        args[1]:
        unique identifier for this CSWait (requester)

        args[2:]
        arguments for waiting event
        '''
        self.mutable_shared = {"status" : 0}
        self._signalled = False   # counted as registered by the gate
        self._using = False       # holds a share of self.cs
        self._cleaned = False

        ls, identifier = CSWait.parse_lefts(args[0])

        # ls = CSWait.parse_lefts(args[0])
        # identifier = args[1]
        # this must be consistent with dispatch and with CSRelease

        self.ls = ls
        self.identifier = identifier

        try:
            if len(ls) == 0:
                self.internal_log("no left cs keys!? bypassing")
                self.mutable_shared["status"] = 2
                return

            #######################

            # must be unique
            with self.blackboard["volatile"]["cs_registry_l"], self.blackboard["volatile"]["cs_cv_l"]:
                if identifier in self.blackboard["volatile"]["cs_set"]: # implicit no-overlap (black/white matching TODO?)
                    self.internal_log("cs exists")
                    self.cs = self.blackboard["volatile"]["cs_registry"][self.ls[0]]
                else:
                    self.internal_log("making new cs")
                    #######################

                    # we use the 'identifier' in cs_set because
                    # for now, CSWaits must be non-overlapping
                    # as in, 2 CSWaits will never share any lefts
                    # and, you can only dispatch a CSWaits of *exactly* the same lefts
                    self.blackboard["volatile"]["cs_set"].update([identifier])

                    self.cs = CompositeSemaphore(ls)

                    for li in ls:
                        # all the lefts point to the same cs
                        self.blackboard["volatile"]["cs_registry"][li] = self.cs

                # created or joined: this CSWait holds a share until
                # it cleans up, so the registration outlives it only
                # while another CSWait still uses the semaphore
                self.cs.users += 1
                self._using = True

            #######################

            self.prior_cb(args)

            self.instance = args[1]

            self.internal_log("{} cs init + acquiring".format(
                identifier))

            # this is the core mechanism: the gate is told this wait
            # is registered only once its right is waiting
            self.cs.acquire(
                self.instance,
                # separate from what ie release'd, left and right are totally different
                self.mutable_shared,
                on_registered=self._registered
            )
        except Exception:
            # failed before or while acquiring: give the share back
            # (finish will not run)
            self.cleanup()
            raise
        finally:
            # however dispatch ends, the gate must not wait for it
            self._registered()

    def _registered(self):
        '''tell the CS gate this wait is waiting (once)'''
        if self._signalled:
            return
        self._signalled = True
        _cs_registered(self.blackboard["volatile"], self.identifier)

    def cleanup(self):
        '''
        give back this wait's share of its semaphore (once). The last
        CSWait using a semaphore removes its registration: its lefts
        (only those still pointing at it) and its identifier.
        '''
        if self._cleaned or not self._using:
            return
        self._cleaned = True
        self.internal_log("cleaning up {}".format(self.ls))
        volatile = self.blackboard["volatile"]
        with volatile["cs_registry_l"], volatile["cs_cv_l"]:
            self.cs.users -= 1
            if self.cs.users > 0:
                # a CSWait joined this semaphore after our round: it
                # stays registered, or no CSRelease could reach it
                return
            registry = volatile["cs_registry"]
            owned = registry.get(self.ls[0]) is self.cs
            for l in self.ls:
                if registry.get(l) is self.cs:
                    registry.pop(l)
            # we use the 'identifier' in cs_set because
            # for now, CSWaits must be non-overlapping
            # as in, 2 CSWaits will never share any lefts
            # and, you can only dispatch a CSWaits of *exactly* the same lefts
            if owned:
                volatile["cs_set"].discard(self.identifier)

            self.internal_log("after {}, cs_set {}".format(
                registry.keys(), volatile["cs_set"]))

    def finish(self, event_dispatch, *args, **kwargs):
        '''cleanup, then enqueue the pending event (status -1: noop)'''
        # if self.exception:
        #     self.internal_log("noop")
        #     return

        self.cleanup()

        if self.mutable_shared["status"] == -1:
            self.internal_log("CSWait noop")
            return

        pending = self.get_pending(args)
        self.internal_log(
            "CSWait unblocking {} on {}".format(
            self.mutable_shared["status"],
            pending))

        self.post_cb(args)

        self.blackboard[event_dispatch.cv_name].acquire()
        self.blackboard[event_dispatch.queue_name].append(
            list(pending)
        )
        self.blackboard[event_dispatch.cv_name].notify(1)
        self.blackboard[event_dispatch.cv_name].release()

        self.internal_log("CSWait done!")

class CSRelease(CommonEvent):
    '''
    release some tokens, possibly unblocking CSWaits.
    The release happens entirely in dispatch; finish is a noop.

    example:
    ["CSRelease", "0,1,2", 0, 0]
    the last 2 indices don't really matter
    '''

    debug_color = bcolors.MAGENTA

    def get_release_status(self, args):
        '''
        override for your use case
        '''
        self.internal_log("releasing on {}, {}".format(args[0], args[2]))
        return int(args[2])

    def prior_cb(self, args):
        '''
        override for your use case
        '''
        if len(args) != (2+1):
            self.internal_log("ARGS {}".format(len(args)))
            return False

        return True

    def dispatch(self, event_dispatch, *args, **kwargs):
        if not self.prior_cb(args):
            return

        ls, identifier = CSWait.parse_lefts(args[0])

        # ls = CSWait.parse_lefts(args[0])
        # identifier = args[1]

        with self.blackboard["volatile"]["cs_registry_l"]:
            for l in ls:
                if l not in self.blackboard["volatile"]["cs_registry"]:
                    continue
                self.blackboard["volatile"]["cs_registry"][l].release(
                    l,
                    (self.instance, self.get_release_status(args)))

        self.internal_log("CSRelease dispatch done!")

    def finish(self, event_dispatch, *args, **kwargs):
        '''noop: CSRelease is a signal, not a process'''
        pass

#######################################

class CSBQCVED(BlackboardQueueCVED):
    '''
    Of all the events flowing through
    CS* events will be dispatched prior to any
    of its peers
    '''
    def register_blackboard_assets(self, blackboard, name):
        '''the queue assets, plus the volatile cs registry / set / cv'''
        super(CSBQCVED, self).register_blackboard_assets(
            blackboard, name)

        blackboard["volatile"] = {}

        # every left token is mapped to a CS through cs_registry
        blackboard["volatile"]["cs_registry_l"] = threading.Lock()
        blackboard["volatile"]["cs_registry"] = {}

        # the set of unique left tokens
        blackboard["volatile"]["cs_set"] = set()

        # cs_set is signaled via cs_cv
        blackboard["volatile"]["cs_cv_l"] = threading.Lock()
        blackboard["volatile"]["cs_cv"] = threading.Condition(
            blackboard["volatile"]["cs_cv_l"])

        # identifier -> number of dispatched CSWaits not yet waiting
        # (under cs_cv_l). The CS gate waits on this, not on cs_set:
        # cleanup never touches it, so a CSWait that registers and
        # finishes before the gate looks cannot be missed.
        blackboard["volatile"]["cs_pending"] = {}

    def _dispatch_cs_waits(self, blackboard):
        '''partition the queue and dispatch this batch's CSWaits

        The CS partition, shared by the blocking prior_cb below
        and by subclasses that gate instead of blocking
        (SimClockCSBQCVED): a CSWait whose identifier is already
        registered, or whose lefts do not overlap a live
        semaphore, is dispatched -- always on the threaded
        vehicle (BlackboardQueueCVED.do_dispatch), never a
        subclass's do_dispatch override. A CSWait whose lefts
        overlap a live semaphore is rejected. The rest of the
        queue is left in place.

        Returns (cs_instances, accepted_ids, expected_ids):
        the identifiers the blocking prior_cb waits on. Rejected
        waits are in neither set (they never register); expected
        equals accepted, and is kept for compatibility.
        '''
        cs_instances = []
        accepted_ids = set()
        expected_cs_ids = set()
        non_cs_instances = []

        # CSWaits must not overlap: two CSWaits share a left only if
        # they have exactly the same lefts (then the later one joins
        # the earlier one's semaphore). A CSWait is rejected if any
        # of its lefts is held by a live CSWait (cs_registry) or by
        # an earlier CSWait in this batch (claimed). Every check is
        # a hash lookup per left, so a batch costs its total number
        # of lefts, whatever the registry's size.
        claimed = set()      # lefts of CSWaits accepted in this batch
        batch_ids = set()    # their identifiers
        volatile = blackboard["volatile"]
        with volatile["cs_registry_l"], volatile["cs_cv_l"]:
            registry = volatile["cs_registry"]
            cs_set = volatile["cs_set"]
            for instance in blackboard[self.queue_name]:
                if len(instance) == 0 or instance[0] != "CSWait":
                    non_cs_instances.append(instance)
                    continue

                try:
                    ids, identifier = CSWait.parse_lefts(instance[1])
                except Exception as e:
                    self.internal_log(
                        "malformed CSWait {}: {}".format(instance, e))
                    continue
                if identifier in cs_set or identifier in batch_ids:
                    pass  # exactly the same lefts: joins
                elif any(l in registry or l in claimed for l in ids):
                    self.internal_log(
                        "left overlap caught, rejecting CSWait {}".format(
                            identifier))
                    continue
                else:
                    claimed.update(ids)
                    batch_ids.add(identifier)

                # a rejected CSWait is never dispatched, so it never
                # registers: only accepted ones are expected, or the
                # blocking prior_cb would wait for it forever
                cs_instances.append(instance)
                accepted_ids.add(identifier)
                expected_cs_ids.add(identifier)

        blackboard[self.queue_name] = non_cs_instances

        for cs_instance in cs_instances:
            _, identifier = CSWait.parse_lefts(cs_instance[1])
            with volatile["cs_cv_l"]:
                pending = volatile["cs_pending"]
                pending[identifier] = pending.get(identifier, 0) + 1
            if not BlackboardQueueCVED.do_dispatch(
                    self, blackboard, cs_instance):
                # never started: it will never register
                _cs_registered(volatile, identifier)

        return cs_instances, accepted_ids, expected_cs_ids

    def prior_cb(self, blackboard):
        '''
        avoid overriding this

        partition the queue: CSWaits dispatch first (CSWaits
        whose lefts overlap a live semaphore are rejected), and
        the rest of the queue waits until every expected CSWait
        has registered its semaphore.
        '''
        self.internal_log("CSBQCVED: prior_cb")

        cs_instances, _, expected_cs_ids = self._dispatch_cs_waits(blackboard)

        if len(cs_instances) == 0:
            # self.internal_log("prior_cb DONE!!!!")
            return

        self.internal_log("expected_cs_ids {}!!!!!".format(expected_cs_ids))
        if len(expected_cs_ids) > 0:
            # wait until every CSWait this batch dispatched is waiting
            # on its semaphore (or has failed): only then may a
            # CSRelease in the batch run
            volatile = blackboard["volatile"]
            with volatile["cs_cv_l"]:
                while any(volatile["cs_pending"].get(i, 0) > 0
                          for i in expected_cs_ids):
                    volatile["cs_cv"].wait()

        self.internal_log("prior_cb DONE!!!!")

    def post_cb(self, blackboard):
        '''
        override for your use case
        '''
        self.internal_log("POST_CB!")

    # convienence function
    def clear_cs_waits(self, blackboard, key=None):
        '''force-release waiting CSWaits (status -1: aborted); all, or one key'''
        if "volatile" not in blackboard:
            self.internal_log("blackboard missing volatile, noop")
            return

        if "cs_registry" not in blackboard["volatile"]:
            self.internal_log("blackboard volatile missing cs_registry")
            return

        with blackboard["volatile"]["cs_registry_l"]:
            for k, v in blackboard["volatile"]["cs_registry"].items():
                if key is not None:
                    if k != key:
                        continue

                self.internal_log("k {}, v {}".format(k, v))
                # swap the waiting rights out (O(1)); a CS registered
                # under several lefts is swapped once, released once
                with v.right_lock:
                    rights, v.semaphores = v.semaphores, {}
                for mutable_shared, sem in rights.values():
                    mutable_shared["status"] = -1
                    sem.release()

def main():
    '''standalone produce / consume demo of CompositeSemaphore'''
    s = 4

    sem1 = CompositeSemaphore([x for x in range(s)])

    keys_to_add = Collector([4,5,6,7,8])

    c_events = [threading.Event() for x in range(s*4)]
    c_threads = [threading.Thread(
        target=lambda sem1=sem1, add=keys_to_add, x=x: consume_target(sem1, x, x // 5, add, c_events[x]))\
        for x in range(s*4)] # s*3:
    for th in c_threads:
        th.start()

    events = [threading.Event() for x in range(s*6)]
    p_threads = [threading.Thread(
        target=lambda sem1=sem1, x=x: produce_target(sem1, x, events[x], keys_to_add))\
        for x in range(s*6)] # s*4, s*2:
    for th in p_threads:
        th.start()

    def signal_handler(signal, frame):
        print("killing all threads")

        with sem1.mutable_hb["hb_lock"]:
            sem1.mutable_hb["hb"] = False

        keys_to_add.heartbeat = False

        #############################

        for e in c_events:
            e.set()

        for e in events:
            e.set()

        print("notifying all")
        for s in sem1.semaphores.values():
            s[0]["status"] = -1
            s[1].release()

        with keys_to_add.update2:
            keys_to_add.cv.notify_all()

        #############################

        print("shutting down")
        sys.exit(0)
    signal.signal(signal.SIGINT, signal_handler)

    for th in c_threads:
        th.join()
    for th in p_threads:
        th.join()

if __name__ == "__main__":
    main()