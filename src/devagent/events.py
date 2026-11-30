"""DevAgent — Event Emitter.

Delivers events synchronously in registration order (FR-EVENT-01).
Exceptions from listeners are caught, printed to stderr, and delivery
continues to the next listener — the loop never sees listener errors
(FR-EVENT-05, NFR-PERF-02).
"""

from __future__ import annotations

import sys
import threading
import traceback
from collections import defaultdict
from typing import Callable

from devagent.models import Event

# Type alias for a listener callable
Listener = Callable[[Event], None]


class EventEmitter:
    """Register observers and deliver events to them.

    Usage::

        emitter = EventEmitter()
        emitter.on("loop.turn_started", my_listener)
        emitter.emit(Event(name="loop.turn_started", turn=1, ...))
    """

    def __init__(self) -> None:
        # Maps event name → ordered list of listeners; lock prevents interleaved
        # delivery across concurrent sub-agent threads (Decision 20).
        self._listeners: dict[str, list[Listener]] = defaultdict(list)
        self._lock = threading.RLock()

    def on(self, event_name: str, listener: Listener) -> None:
        """Register a listener for a named event type.

        Multiple listeners on the same event are called in registration order.
        """
        with self._lock:
            self._listeners[event_name].append(listener)

    def emit(self, event: Event) -> None:
        """Deliver event to all registered listeners for its name.

        Catches all exceptions from each listener, prints the traceback to
        stderr, and continues to the next listener.  The emitter itself
        never raises (FR-EVENT-05).
        """
        with self._lock:
            listeners = list(self._listeners.get(event.name, []))
            for listener in listeners:
                try:
                    listener(event)
                except Exception:
                    # Print to stderr without crashing the loop (FR-EVENT-05)
                    print(
                        f"[devagent] listener error for event '{event.name}':",
                        file=sys.stderr,
                    )
                    traceback.print_exc(file=sys.stderr)

