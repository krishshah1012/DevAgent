"""DevAgent — Logger Listener (complete implementation, FR-LOG-01..04).

Writes one JSON line per event to config.log_file.
  • Each line contains: timestamp, event name, turn, payload (FR-LOG-02).
  • Tool events include full args and results (FR-LOG-03).
  • I/O errors are caught; a one-time warning goes to stderr; the agent
    continues (FR-LOG-04, NFR-REL-01).
  • The API key is never in any event payload (NFR-SAFE-02); we do not
    need to scrub it here because the loop never puts it in payloads.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from devagent.models import Config, Event


class LoggerListener:
    """Appends one JSON line per event to the configured log file.

    Fully implemented in Task 1.  Later tasks need not modify this class.
    """

    def __init__(self, config: Config) -> None:
        self._log_path = Path(config.working_dir) / config.log_file
        self._warned = False      # only warn once per session about I/O errors
        self._file = None
        self._open_log()

    def _open_log(self) -> None:
        """Open the log file for appending.  Silently skips on failure."""
        try:
            self._file = open(self._log_path, "a", encoding="utf-8")
        except OSError as exc:
            self._warn(f"cannot open log file {self._log_path}: {exc}")

    def _warn(self, msg: str) -> None:
        """Print a one-time warning to stderr (FR-LOG-04)."""
        if not self._warned:
            print(f"[devagent] logger warning: {msg}", file=sys.stderr)
            self._warned = True

    def handle(self, event: Event) -> None:
        """Write the event as a JSON line.  Catches all I/O errors (FR-LOG-04)."""
        if self._file is None:
            return

        line_dict = {
            "timestamp": event.timestamp,
            "event": event.name,
            "turn": event.turn,
            "payload": event.payload,
        }

        try:
            line = json.dumps(line_dict, default=str)
            self._file.write(line + "\n")
            self._file.flush()
        except OSError as exc:
            self._warn(f"failed to write to log file {self._log_path}: {exc}")

    def close(self) -> None:
        """Flush and close the log file.  Called by the CLI at shutdown."""
        if self._file is not None:
            try:
                self._file.flush()
                self._file.close()
            except OSError:
                pass
            finally:
                self._file = None

