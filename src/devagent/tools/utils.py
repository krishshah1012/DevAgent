"""DevAgent — shared tool output utilities (Task 2).

Used by every tool that returns variable-length text to enforce the
tool_output_cap_chars limit (FR-CTX-04).
"""

from __future__ import annotations


def truncate_output(text: str, cap_chars: int) -> tuple[str, int]:
    """Cap text at cap_chars characters and append a truncation suffix if needed.

    Returns (possibly_truncated_text, chars_omitted).
    If the text fits within cap_chars, chars_omitted is 0 and text is unchanged.
    If truncated, appends '\n[... N characters truncated]' so the model always
    knows output was cut (FR-CTX-04).
    """
    if len(text) <= cap_chars:
        return text, 0

    omitted = len(text) - cap_chars
    suffix = f"\n[... {omitted:,} characters truncated]"
    # Trim to cap_chars first, then append suffix — the suffix itself may push
    # slightly past cap_chars, but that is intentional (suffix is metadata, not
    # tool output, and is small).
    truncated = text[:cap_chars] + suffix
    return truncated, omitted

