def test_a_hanging_feed_stop_is_abandoned_not_waited_on() -> None:
    """2026-12-02: the order socket's close blocked forever and no manifest was written."""
    import threading
    import time

    from engine.plumbing.recorder_service import _bounded_stop

    class Hang:
        def stop(self) -> None:
            threading.Event().wait(60)

    class Ok:
        def stop(self) -> None:
            pass

    t0 = time.monotonic()
    assert _bounded_stop(Hang(), 0.2) is False
    assert time.monotonic() - t0 < 2
    assert _bounded_stop(Ok(), 1.0) is True
