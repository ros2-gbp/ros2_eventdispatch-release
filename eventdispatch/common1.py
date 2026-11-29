'''
Created on 2025-05-23

@author: Charlie Yan

Copyright (c) 2025, Charlie Yan
License: Apache-2.0 (see LICENSE for details)
'''

from .core import *

# from core import *

def python2_makedirs_wrapper(path):
    try:
        os.makedirs(path)
    except OSError as e:
        if e.errno != errno.EEXIST:
            raise

def python3_makedirs_wrapper(path):
    os.makedirs(
        path,
        exist_ok=True)

PYTHON2 = False
makedirs_wrapper = python3_makedirs_wrapper
if sys.version_info.major == 2:
    PYTHON2 = True
    import errno
    makedirs_wrapper = python2_makedirs_wrapper

class bcolors:
    '''ANSI color constants, for colored logs'''
    # https://godoc.org/github.com/whitedevops/colors
    DEFAULT = "\033[39m"
    BLACK = "\033[30m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    LGRAY = "\033[37m"
    DARKGRAY = "\033[90m"
    FAIL = "\033[91m"
    OKGREEN = '\033[92m'
    WARNING = '\033[93m'
    OKBLUE = '\033[94m'
    HEADER = '\033[95m'
    LIGHTCYAN = '\033[96m'
    WHITE = "\033[97m"

    ENDC = '\033[0m'
    BOLD = '\033[1m'
    DIM = "\033[2m"
    UNDERLINE = '\033[4m'
    BLINK = "\033[5m"
    REVERSE = "\033[7m"
    HIDDEN = "\033[8m"

    BG_DEFAULT = "\033[49m"
    BG_BLACK = "\033[40m"
    BG_RED = "\033[41m"
    BG_GREEN = "\033[42m"
    BG_YELLOW = "\033[43m"
    BG_BLUE = "\033[44m"
    BG_MAGENTA = "\033[45m"
    BG_CYAN = "\033[46m"
    BG_GRAY = "\033[47m"
    BG_DKGRAY = "\033[100m"
    BG_LRED = "\033[101m"
    BG_LGREEN = "\033[102m"
    BG_LYELLOW = "\033[103m"
    BG_LBLUE = "\033[104m"
    BG_LMAGENTA = "\033[105m"
    BG_LCYAN = "\033[106m"
    BG_WHITE = "\033[107m"

def nonempty_queue_exists(
    blackboard,
    admissible_nonempty_keys,
    verbose = False):
    '''True if any *_queue on the blackboard, outside the admissible set, is nonempty'''
    for k in blackboard.keys():
        if k[-6:] == "_queue":
            mutex_k = k[:-6] + "_mutex"
            blackboard[mutex_k].acquire()
            queue_size = len(blackboard[k])
            blackboard[mutex_k].release()
            if verbose:
                print("%s queue_size %d" % (k, queue_size))
                print(blackboard[k])

            if queue_size > 0:
                if verbose:
                    print("nonempty k: ", k, queue_size)
                if k not in admissible_nonempty_keys:
                    return True
    return False

def wrap_with_prints(pre_msg, post_msg):
    '''useful for for example printing with color'''
    def decorator(func):
        def wrapper(*args, **kwargs):
            print(pre_msg, end="")
            res = func(*args, **kwargs)
            print(post_msg, end="")
            return res
        return wrapper
    return decorator

def replace_with_func(other_func):
    '''decorator: swap the wrapped function for other_func'''
    def decorator(func):
        def wrapper(*args, **kwargs):
            other_func(*args, **kwargs)
        return wrapper
    return decorator

class CommonEvent(Event):
    '''
    an Event with the conventions BlackboardQueueCVED expects:
    the constructor's first arg after event_id is the blackboard,
    and deserialize() (below) is how a queue item becomes one.
    log / internal_log print in debug_color.
    '''
    debug_color = bcolors.LIGHTCYAN

    def __init__(self, event_id, *args, **kwargs):
        super(CommonEvent, self).__init__(
            event_id, *args, **kwargs)
        self._exception = False
        self.blackboard = args[0]
        self.instance = ""

        wrap_instance_method(self, 'log',
            wrap_with_prints(self.debug_color, bcolors.ENDC))

        wrap_instance_method(self, 'internal_log',
            wrap_with_prints(self.debug_color, bcolors.ENDC))

    def log(self, *args):
        print(*args)

    def internal_log(self, *args):
        print(*args)

    @staticmethod
    def deserialize(ed, blackboard, *args, **kwargs):
        '''[class name, *tokens] -> ((event_id, blackboard), tokens)'''
        tokens = args[0]
        # ed.log("TOKENS! {}".format(tokens))
        if len(tokens) < 1:
            raise Exception("BlackboardQueueCVED: not enough tokens", len(tokens))

        return (ed.reserve_event_id(), blackboard), tuple(tokens)

class ClockedEvent(CommonEvent):
    '''
    a CommonEvent that reads its dispatch's clock.

    The shared base of SimEvent (eventdispatch.sim) and
    RecordingEvent (eventdispatch.recording): the time stamps and
    clock helpers both need, independent of how time passes.

    The running dispatch provides the clock as its `now`
    attribute: simulated time on SimClockCSBQCVED, monotonic
    wall time on WallClockRecordingDispatch. The dispatch stamps
    started_at when the event starts; quoted_duration is stamped
    only by a dispatch that schedules on quotes (the sim clock).
    '''
    def __init__(self, event_id, *args, **kwargs):
        super(ClockedEvent, self).__init__(event_id, *args, **kwargs)
        # stamped by the running dispatch
        self.started_at = None
        self.quoted_duration = None

    def now(self):
        '''current time on the running dispatch's clock'''
        if self.event_dispatch is None:
            raise RuntimeError(
                "{}.now(): event has not been dispatched".format(
                    type(self).__name__))
        return self.event_dispatch.now

    def elapsed(self):
        '''time since this event started, or None before it starts'''
        if self.started_at is None:
            return None
        return self.now() - self.started_at

    def progress(self):
        '''elapsed fraction of the quoted duration, in [0, 1] at
        completion; None when the duration is 0 or unset (always
        None on a wall clock, which takes no quote)'''
        if not self.quoted_duration:
            return None
        return self.elapsed() / self.quoted_duration

TIMERWAIT_TIMEOUT = -1
TIMERWAIT_BAILED = 1

class TimerWait(CommonEvent):
    '''
    sleeps args[0] seconds on its own thread; on timeout, finish
    enqueues the pending events (a timed CSRelease). An actor can
    set the blackboard status to TIMERWAIT_BAILED to make the
    finish a noop instead.

    The entry lives at blackboard["<key>_timer"]. Each TimerWait
    keeps a reference to its own entry: if a second TimerWait on the
    same key replaces it, the first still reads its own status and
    never removes the second's entry. An actor bailing
    "<key>_timer" bails the most recent TimerWait on that key.
    '''
    debug_color = bcolors.CYAN

    def get_pending(self, args):
        '''
        override for your use case
        '''
        self.internal_log("args {}".format(args))
        return list(args[2:])

    def dispatch(self, event_dispatch, *args, **kwargs):
        '''
        <duration>, <csrelease key>
        TODO, generalize this to be like CSWait
        '''
        self.instance = "{}_{}".format(
            self.__class__.__name__, self.event_id)

        self.right_k = args[1] # csrelease key to release
        self.k = "{}_timer".format(self.right_k)
        self.entry = {
            'timer' : threading.Event(),
            'status' : TIMERWAIT_TIMEOUT # this is default
        }
        self.blackboard[self.k] = self.entry

        self.log("TimerWait sleeping for {} to CSRelease {}".format(
            args[0], args[1]))

        self.entry['timer'].wait(args[0])

    def finish(self, event_dispatch, *args, **kwargs):
        if self.entry['status'] == TIMERWAIT_TIMEOUT:
            pending = self.get_pending(args)
            self.internal_log(
                "TimerWait unblocking {}".format(
                pending))

            self.blackboard[event_dispatch.cv_name].acquire()
            self.blackboard[event_dispatch.queue_name].append(
                list(pending)
            )
            self.blackboard[event_dispatch.cv_name].notify(1)
            self.blackboard[event_dispatch.cv_name].release()

        elif self.entry['status'] == TIMERWAIT_BAILED:
            self.log("TimerWait bailed! noop")

        # remove the entry only if it is still this TimerWait's
        if self.blackboard.get(self.k) is self.entry:
            self.blackboard.pop(self.k, None)

class BlackboardQueueCVED(EventDispatch):
    '''
    a buffer-and-drain dispatch: producers append serialized
    [class name, *args] items to <name>_queue on the blackboard
    and notify <name>_cv; run() (a thread target) drains the
    queue completely each wake, deserializing and dispatching
    every item.

    subclass hooks: prior_cb / post_cb around each drain.
    do_dispatch is the funnel from the queue to dispatch().
    event ids cycle % 30000; release_event_id is a no-op here.
    '''
    def __init__(self, blackboard, name):
        super(BlackboardQueueCVED, self).__init__(
            blackboard, name + "_dispatch")

        self.register_blackboard_assets(
            blackboard, name)

        self.event_id_max = 0

    def prior_cb(self, blackboard):
        '''
        override for your use case
        '''
        pass

    def post_cb(self, blackboard):
        '''
        override for your use case
        '''
        self.internal_log("BlackboardQueueCVED: post_cb!!! {}".format(
            len(blackboard[self.queue_name])))

    def register_blackboard_assets(self, blackboard, name):
        '''create (if absent) <name>_hb / _mutex / _cv / _queue on the blackboard'''
        self.name = name

        self.hb_key = name + "_hb"
        if self.hb_key not in blackboard:
            blackboard[self.hb_key] = True
        # assert(self.hb_key in blackboard)

        self.mutex_name = name + "_mutex"
        if self.mutex_name not in blackboard:
            # without creating one explicitly
            # condition has underlying mutex
            blackboard[self.mutex_name] = Lock()
        # assert(self.mutex_name in blackboard)

        self.cv_name = name + "_cv"
        if self.cv_name not in blackboard:
            blackboard[self.cv_name] = Condition(
                blackboard[self.mutex_name])
        # assert(self.cv_name in blackboard)

        self.queue_name = name + "_queue"
        if self.queue_name not in blackboard:
            blackboard[self.queue_name] = []
        # assert(self.queue_name in blackboard)

    def internal_log(self, msg, params = None):
        print(msg)

    def log(self, *args):
        print(*args)

    def reserve_event_id(self):
        x = self.event_id_max
        self.event_id_max = (self.event_id_max + 1) % (30000)
        return x

    def release_event_id(self, event_id):
        '''
        free event_id
        override your use case
        '''
        pass

    def do_dispatch(self, blackboard, serialized_class_args):
        '''
        stubbed out to support CSBQCVED

        avoid overriding this

        deserialize one queue item and dispatch it;
        True on success, False (logged) on any failure
        '''

        # s (serialized_event) expected to be
        # array of [<class>, args]
        if len(serialized_class_args) == 0:
            return False

        # deserialize & dispatch
        try:
            constructor_args, dispatch_args = blackboard[
                serialized_class_args[0]].deserialize(
                    self,
                    blackboard,
                    serialized_class_args[1:])
            # mechanism
            self.dispatch(
                blackboard[serialized_class_args[0]](
                *constructor_args),
                *dispatch_args)
        except Exception as e:
            self.internal_log(self.ed_id
                + " BlackboardQueueCVED: failed dispatch %s, exception %s" % (
                str(serialized_class_args), str(e)))
            return False

        return True

    # -- the drain loop: one run(), shared by every queue dispatch ----
    # Subclasses change what idle means, what a drain cycle does
    # after the drain, and whether the CS gate opens -- through the
    # hooks below -- never by rewriting run().

    def idle(self, blackboard):
        '''
        hook: True when there is no work, so run() may wait on the
        queue cv. Called with the queue lock held.
        Base: the queue is empty.
        '''
        return len(blackboard[self.queue_name]) == 0

    def drain(self, blackboard):
        '''take every queued item, in order, and dispatch it;
        failed items are logged and skipped'''
        # take the queue a batch at a time and clear it in place
        # (pop(0) per item shifts the whole list: n^2 for n items);
        # loop in case dispatching an item appended more
        queue = blackboard[self.queue_name]
        while len(queue) > 0: # buffer and [drain]
            batch = list(queue)
            del queue[:]
            for serialized_class_args in batch:
                if not self.do_dispatch(blackboard, serialized_class_args):
                    self.internal_log(self.name + " failed dispatching something: {}".format(
                        serialized_class_args))

    def after_drain(self, blackboard, gate_open):
        '''
        hook: runs once per cycle, after the drain, with the queue
        lock released. gate_open is prior_cb's verdict.
        Base: nothing.
        '''
        pass

    def run(self, blackboard, # expected, dict
        prefix, # expected, str
        empty_cv_name = None, # expected, str
        debug_color = None):
        '''
        thread target: wait on the cv while idle(), then run one
        cycle -- prior_cb, drain, post_cb under the queue lock,
        then after_drain outside it -- and notify empty_cv_name
        when the queue is empty. Exits when <name>_hb goes False
        and the cv is notified with no work left.

        prior_cb may return False to close the CS gate for this
        cycle: the drain and post_cb are skipped, and the queue
        stays queued. Any other return (the base returns None)
        leaves the gate open.
        '''
        assert(blackboard is not None)

        if (debug_color is not None):
            wrap_instance_method(self, 'log',
                wrap_with_prints(debug_color, bcolors.ENDC))
            # [example] decorator

            wrap_instance_method(self, 'internal_log',
                wrap_with_prints(debug_color, bcolors.ENDC))
            # [example] decorator

        while(blackboard[self.hb_key]):
            # the queue lock is held for the wait and the whole drain;
            # `with` releases it on every exit: the shutdown break,
            # and an exception in a hook
            with blackboard[self.mutex_name]:
                # the predicate guards against spurious wakeups
                while blackboard[self.hb_key] and self.idle(blackboard):
                    blackboard[self.cv_name].wait()

                # woken by the shutdown procedure, with no work left
                if self.idle(blackboard):
                    self.internal_log(self.name + ": woken from shutdown")
                    break

                ##### core ED logic, done while self.mutex_name is held ####
                gate_open = self.prior_cb(blackboard) is not False
                if gate_open:
                    self.drain(blackboard)
                    self.post_cb(blackboard)
                ############################################################

            self.after_drain(blackboard, gate_open)

            # ED tries to 'cleanup'
            if empty_cv_name is not None:
                if len(blackboard[self.queue_name]) == 0 and\
                    empty_cv_name in blackboard:
                    self.internal_log(self.name + ": notifying " + empty_cv_name)
                    blackboard[empty_cv_name].acquire()
                    blackboard[empty_cv_name].notify_all()
                    blackboard[empty_cv_name].release()

        self.internal_log(self.name + " shutdown")

    def cleanup(self):
        pass
