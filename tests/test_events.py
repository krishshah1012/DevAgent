"""Tests — Event Emitter (FR-EVENT-01, FR-EVENT-05)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from devagent.events import EventEmitter
from devagent.models import Event


def _make_event(name: str = "test.event") -> Event:
    return Event(
        name=name,
        turn=1,
        timestamp=datetime.now(timezone.utc).isoformat(),
        payload={"key": "value"},
    )


class TestEventEmitter:
    def test_single_listener_called(self):
        emitter = EventEmitter()
        received = []
        emitter.on("test.event", received.append)
        ev = _make_event("test.event")
        emitter.emit(ev)
        assert received == [ev]

    def test_two_listeners_on_same_event_both_called(self):
        """Two listeners on the same event are both called (FR-EVENT-01)."""
        emitter = EventEmitter()
        log = []
        emitter.on("test.event", lambda e: log.append("first"))
        emitter.on("test.event", lambda e: log.append("second"))
        emitter.emit(_make_event("test.event"))
        assert log == ["first", "second"]

    def test_listeners_called_in_registration_order(self):
        emitter = EventEmitter()
        order = []
        for i in range(5):
            n = i  # capture
            emitter.on("test.event", lambda e, n=n: order.append(n))
        emitter.emit(_make_event("test.event"))
        assert order == [0, 1, 2, 3, 4]

    def test_listener_exception_does_not_stop_delivery(self):
        """A listener that raises must not stop delivery to subsequent listeners (FR-EVENT-05)."""
        emitter = EventEmitter()
        log = []

        def bad_listener(e: Event) -> None:
            raise RuntimeError("boom")

        emitter.on("test.event", bad_listener)
        emitter.on("test.event", lambda e: log.append("after"))
        emitter.emit(_make_event("test.event"))  # must not raise
        assert log == ["after"]

    def test_listener_exception_does_not_propagate(self):
        """emit() must not propagate listener exceptions (FR-EVENT-05)."""
        emitter = EventEmitter()
        emitter.on("test.event", lambda e: 1 / 0)
        # Must not raise
        emitter.emit(_make_event("test.event"))

    def test_no_listeners_is_fine(self):
        """Emitting with no listeners registered is a no-op."""
        emitter = EventEmitter()
        emitter.emit(_make_event("unknown.event"))  # must not raise

    def test_listener_for_different_event_not_called(self):
        emitter = EventEmitter()
        log = []
        emitter.on("event.a", lambda e: log.append("a"))
        emitter.on("event.b", lambda e: log.append("b"))
        emitter.emit(_make_event("event.a"))
        assert log == ["a"]

    def test_event_payload_passed_through(self):
        emitter = EventEmitter()
        received = []
        emitter.on("test.event", received.append)
        ev = Event(
            name="test.event",
            turn=3,
            timestamp="2026-01-01T00:00:00+00:00",
            payload={"foo": "bar", "n": 42},
        )
        emitter.emit(ev)
        assert received[0].payload["foo"] == "bar"
        assert received[0].turn == 3

