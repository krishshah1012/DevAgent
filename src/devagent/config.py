"""DevAgent — Config Loader.

Reads TOML config file (optional), merges CLI overrides, validates all
values, reads the API key from the environment, and returns a frozen Config.

Search order (FR-CFG-01):
  1. --config <path>  (must exist; error if not)
  2. devagent.toml in cwd
  3. ~/.config/devagent/config.toml
  4. all built-in defaults if none found

Priority (FR-CFG-05): CLI flag > config file > built-in default.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

from devagent.models import Config

# ── built-in defaults (FR-CFG-02) ───────────────────────────────────────────

_DEFAULTS: dict[str, Any] = {
    "model": "claude-sonnet-4-5",
    "max_turns": 50,
    "context_window": 200_000,
    "max_output_tokens_reserved": 8_192,
    "context_warn_pct": 75.0,
    "context_stop_pct": 95.0,
    "tool_output_cap_chars": 20_000,
    "shell_output_cap_bytes": 51_200,
    "shell_timeout_seconds": 60,
    "summarization_keep_turns": 4,
    "max_subagent_concurrency": 5,
    "skip_approval": False,
    "approval_required": ["write_file", "run_shell_command"],
    "log_file": "devagent.log",
    "shell_blocklist": [],
}

# ── helpers ──────────────────────────────────────────────────────────────────


def _error(msg: str) -> None:
    """Print a startup error and exit 1 (FR-CFG-04, NFR-USE-01)."""
    print(f"devagent: error: {msg}", file=sys.stderr)
    sys.exit(1)


def _find_config_file(explicit_path: str | None) -> Path | None:
    """Return the config file to load, or None if none found."""
    if explicit_path is not None:
        p = Path(explicit_path)
        if not p.exists():
            _error(
                f"config file not found at the given path: {explicit_path}\n"
                "  Fix: check the --config path and try again."
            )
        return p

    # Search default locations
    cwd_cfg = Path.cwd() / "devagent.toml"
    if cwd_cfg.exists():
        return cwd_cfg

    home_cfg = Path.home() / ".config" / "devagent" / "config.toml"
    if home_cfg.exists():
        return home_cfg

    return None


def _load_toml(path: Path) -> dict[str, Any]:
    """Parse TOML from path; exit 1 on parse error."""
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        _error(
            f"config file parse error in {path}:\n  {exc}\n"
            "  Fix: correct the TOML syntax and try again."
        )


def validate_model(value: Any) -> str:
    """Validate the model setting; raise ValueError naming 'model' on failure."""
    if not isinstance(value, str):
        raise ValueError(
            f"config field 'model' must be a string, got {type(value).__name__!r}.\n"
            "  Fix: set 'model' to a non-empty model name string."
        )
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(
            "config field 'model' must be a non-empty string.\n"
            "  Fix: provide a valid model name."
        )
    return cleaned


def validate_max_turns(value: Any) -> int:
    """Validate max_turns (>= 1 integer); raise ValueError naming 'max_turns' on failure."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(
            f"config field 'max_turns' must be an integer, got {type(value).__name__!r}.\n"
            "  Fix: set 'max_turns' to a whole number >= 1."
        )
    if value < 1:
        raise ValueError(
            f"config field 'max_turns' must be >= 1, got {value}.\n"
            "  Fix: set 'max_turns' to 1 or higher."
        )
    return value


def _validate(cfg: dict[str, Any]) -> None:
    """Validate types and ranges; exit 1 with a named field on any violation."""

    def require_int(key: str, min_val: int | None = None) -> None:
        v = cfg[key]
        if not isinstance(v, int) or isinstance(v, bool):
            _error(
                f"config field '{key}' must be an integer, got {type(v).__name__!r}.\n"
                "  Fix: set it to a valid integer in your config file."
            )
        if min_val is not None and v < min_val:
            _error(
                f"config field '{key}' must be >= {min_val}, got {v}.\n"
                f"  Fix: set '{key}' to {min_val} or higher."
            )

    def require_float_or_int(key: str) -> None:
        v = cfg[key]
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            _error(
                f"config field '{key}' must be a number, got {type(v).__name__!r}.\n"
                "  Fix: set it to a numeric value in your config file."
            )

    def require_bool(key: str) -> None:
        if not isinstance(cfg[key], bool):
            _error(
                f"config field '{key}' must be true or false, "
                f"got {type(cfg[key]).__name__!r}.\n"
                "  Fix: use 'true' or 'false' (no quotes) in your config file."
            )

    def require_str(key: str) -> None:
        if not isinstance(cfg[key], str):
            _error(
                f"config field '{key}' must be a string, got {type(cfg[key]).__name__!r}.\n"
                "  Fix: wrap the value in quotes in your config file."
            )

    def require_list_of_str(key: str) -> None:
        v = cfg[key]
        if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
            _error(
                f"config field '{key}' must be a list of strings.\n"
                f"  Fix: use [\"item1\", \"item2\"] syntax in your config file."
            )

    try:
        cfg["model"] = validate_model(cfg["model"])
        cfg["max_turns"] = validate_max_turns(cfg["max_turns"])
    except ValueError as exc:
        _error(str(exc))

    require_int("context_window", min_val=1)
    require_int("max_output_tokens_reserved", min_val=1)
    require_float_or_int("context_warn_pct")
    require_float_or_int("context_stop_pct")
    require_int("tool_output_cap_chars", min_val=1)
    require_int("shell_output_cap_bytes", min_val=1)
    require_int("shell_timeout_seconds", min_val=1)
    require_int("summarization_keep_turns", min_val=1)
    require_int("max_subagent_concurrency", min_val=1)
    require_bool("skip_approval")
    require_list_of_str("approval_required")
    require_str("log_file")
    require_list_of_str("shell_blocklist")

    # Cross-field validation: warn must be strictly below stop (FR-CFG-04)
    warn = float(cfg["context_warn_pct"])
    stop = float(cfg["context_stop_pct"])
    if warn >= stop:
        _error(
            f"context_warn_pct ({warn}) must be strictly less than "
            f"context_stop_pct ({stop}).\n"
            "  Fix: lower context_warn_pct or raise context_stop_pct."
        )


# ── public API ───────────────────────────────────────────────────────────────


def load_config(
    *,
    config_path: str | None = None,
    model: str | None = None,
    max_turns: int | None = None,
    skip_approval: bool = False,
) -> Config:
    """Load, merge, validate, and return an immutable Config.

    CLI overrides are passed as keyword arguments.  Missing values fall back
    to the config file, then to built-in defaults.

    Reads ANTHROPIC_API_KEY from the environment (FR-CFG-03).
    Checks Python >= 3.11 (C2).
    """
    # Python version check must come first (C2)
    if sys.version_info < (3, 11):
        _error(
            f"Python 3.11 or later is required; this process is running "
            f"{sys.version_info.major}.{sys.version_info.minor}.\n"
            "  Fix: upgrade Python and re-run."
        )

    # Load file (may be None → all defaults)
    cfg_file = _find_config_file(config_path)
    file_values: dict[str, Any] = _load_toml(cfg_file) if cfg_file else {}

    # Merge: defaults ← file values ← CLI overrides
    merged: dict[str, Any] = dict(_DEFAULTS)
    merged.update(file_values)

    # Apply CLI overrides (only override if the caller explicitly provided them)
    if model is not None:
        merged["model"] = model
    if max_turns is not None:
        merged["max_turns"] = max_turns
    if skip_approval:
        # --yes is additive; it can enable skip_approval but not disable it
        merged["skip_approval"] = True

    # Validate after all merges so we report field names correctly
    _validate(merged)

    # API key — environment only, never config file (FR-CFG-03, NFR-SAFE-02)
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        _error(
            "ANTHROPIC_API_KEY environment variable is not set.\n"
            "  Fix: export ANTHROPIC_API_KEY=<your-key> and re-run."
        )

    return Config(
        model=str(merged["model"]),
        max_turns=int(merged["max_turns"]),
        context_window=int(merged["context_window"]),
        max_output_tokens_reserved=int(merged["max_output_tokens_reserved"]),
        context_warn_pct=float(merged["context_warn_pct"]),
        context_stop_pct=float(merged["context_stop_pct"]),
        tool_output_cap_chars=int(merged["tool_output_cap_chars"]),
        shell_output_cap_bytes=int(merged["shell_output_cap_bytes"]),
        shell_timeout_seconds=int(merged["shell_timeout_seconds"]),
        summarization_keep_turns=int(merged["summarization_keep_turns"]),
        max_subagent_concurrency=int(merged["max_subagent_concurrency"]),
        skip_approval=bool(merged["skip_approval"]),
        approval_required=tuple(merged["approval_required"]),
        log_file=str(merged["log_file"]),
        shell_blocklist=tuple(merged["shell_blocklist"]),
        working_dir=Path(os.path.realpath(os.getcwd())),
        api_key=api_key,
    )

