^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package eventdispatch_python
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

0.3.2 (2026-11-28)
------------------
* Fix: a CSWait rejected for overlapping a live CSWait no longer blocks the drain
* Fix: CSWait / CSBQCVED hold both cs_registry_l and cs_cv_l when updating the CS registry
* SimClockCSBQCVED reads cs_set under cs_cv_l
* CSWaits never overlap: the CS gate also rejects overlap with an earlier CSWait in the same batch; one hash lookup per left
* Fix: an empty queue item on a CS dispatch is skipped instead of raising
* Fix: the drain loop releases the queue lock on shutdown and on a hook exception
* Refactor: one run() for every queue dispatch, with idle() / drain() / after_drain() hooks; SimClockCSBQCVED overrides hooks instead of run()
* Fix: a failed dispatch still releases its event; a failing finish or run_outcome no longer kills the sim driver
* Fix: SimClockCSBQCVED.cancel of an id that is not pending is a no-op
* Fix: two TimerWaits on the same key no longer clobber each other
* Fix: the dispatch switch guard releases its lock when the guarded call raises; EventThread uses is_set()
* The drain takes the queue a batch at a time (was pop(0) per item, n^2)
* Fix: a completing CompositeSemaphore round swaps its rights out in O(1) (was a race that wedged the semaphore); released rights are forgotten
* Fix: SimClockCSBQCVED.cancel is safe from any thread (a cancel could kill the driver); no PREEMPTED record for an event that then fires
* Fix: the CS gate opens only once each CSWait is waiting on its semaphore, and never misses a CSWait that finished before it looked
* Fix: only the last CSWait using a semaphore removes its registration (a late joiner was orphaned)
* Contributors: Charlie Yan

0.3.1 (2026-11-28)
------------------
* Breaking: eventdispatch.learning renamed eventdispatch.recording (no alias)
* example_learning renamed example_recording
* Class names, the recordings field and the recording protocol are unchanged
* Docstrings describe the recording surface in neutral terms
* Contributors: Charlie Yan

0.3.0 (2026-11-23)
------------------
* Breaking: the learning surface is rebuilt on recording
* RecordingEvent replaces TrainingEvent; a sibling of SimEvent (both ClockedEvent)
* SimClockRecordingDispatch replaces TrainingDispatch; settling raises when step_world() drives an engine
* New WallClockRecordingDispatch: recording events run run_outcome() on their own thread, in real time
* Recordings field (key "recordings", RecordingLog) replaces the completions field; PREEMPTED records, on_preempt hook
* Removed TrainingEvent, TrainingDispatch, LearningEvent, LearningDispatch, CompletionLog, COMPLETIONS_KEY
* example_learning rewritten for both clocks; test/test_recording.py added
* Contributors: Charlie Yan

0.2.28 (2026-04-03)
------------------
* Event baseclass daemon=True
* Contributors: Charlie Yan

0.2.26 (2025-12-14)
------------------
* ROSEvents msg / srv
* Contributors: Charlie Yan

0.2.25 (2025-12-08)
------------------
* bugfix
* Contributors: Charlie Yan

0.2.24 (2025-12-06)
------------------
* initial commit
* Contributors: Charlie Yan
