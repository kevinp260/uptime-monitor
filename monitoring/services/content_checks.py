"""Optional response-content checks: catch pages that return 200 but are broken.

Pure functions with no I/O, so they are easy to test and reuse. The checker reads a
capped prefix of the body only for monitors that configure at least one check.
"""

import json
import re
from dataclasses import dataclass


_PATH_SEGMENT = re.compile(r"^[^.\s]+$")
_SHOWN_VALUE_CHARS = 80


@dataclass(frozen=True)
class ContentResult:
    ok: bool
    message: str = ""


def has_content_checks(monitor):
    return bool(
        getattr(monitor, "keyword_present", "")
        or getattr(monitor, "keyword_absent", "")
        or getattr(monitor, "json_path", "")
    )


def parse_json_path(path):
    """Split ``checks.database`` / ``items.0.status`` into segments, or raise ValueError."""
    path = (path or "").strip()
    if path.startswith("$."):
        path = path[2:]
    if not path:
        raise ValueError("Enter a field path such as status or checks.database.")
    segments = path.split(".")
    for segment in segments:
        if not segment or not _PATH_SEGMENT.match(segment):
            raise ValueError("Use dot-separated field names without spaces, e.g. checks.database or items.0.status.")
    return segments


def json_lookup(data, segments):
    """Return (found, value). Numeric segments index into lists."""
    current = data
    for segment in segments:
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.lstrip("-").isdigit():
            index = int(segment)
            if not -len(current) <= index < len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


def _show(value):
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if len(text) > _SHOWN_VALUE_CHARS:
        text = text[: _SHOWN_VALUE_CHARS - 1] + "…"
    return f'"{text}"' if isinstance(value, str) else text


def json_value_matches(value, expected):
    """Compare a JSON value with the expected text typed into the form.

    Strings compare exactly; true/false/null case-insensitively; numbers numerically
    (so 1 matches "1.0"); objects and arrays by their compact JSON form.
    """
    expected = expected.strip()
    if isinstance(value, str):
        return value == expected
    if value is None or isinstance(value, bool):
        return json.dumps(value) == expected.lower()
    if isinstance(value, (int, float)):
        try:
            return float(expected) == float(value)
        except ValueError:
            return False
    try:
        return json.loads(expected) == value
    except ValueError:
        return False


def _size_label(max_bytes):
    return f"{max_bytes // 1024} KB" if max_bytes >= 1024 else f"{max_bytes} bytes"


def evaluate_content(monitor, body, *, truncated, max_bytes, encoding=None):
    """Run the monitor's keyword and JSON checks against the (possibly capped) body."""
    try:
        text = body.decode(encoding or "utf-8", errors="replace")
    except LookupError:  # unknown charset declared by the server
        text = body.decode("utf-8", errors="replace")
    folded = text.casefold()

    present = (monitor.keyword_present or "").strip()
    if present and present.casefold() not in folded:
        where = f" in the first {_size_label(max_bytes)}" if truncated else ""
        return ContentResult(False, f'Expected text "{present}" not found{where}')

    absent = (monitor.keyword_absent or "").strip()
    if absent and absent.casefold() in folded:
        return ContentResult(False, f'Unwanted text "{absent}" found')

    path = (monitor.json_path or "").strip()
    if path:
        if truncated:
            return ContentResult(False, f"JSON response is larger than {_size_label(max_bytes)}")
        try:
            data = json.loads(text)
        except ValueError:
            return ContentResult(False, "Response is not valid JSON")
        try:
            segments = parse_json_path(path)
        except ValueError:
            return ContentResult(False, f"Invalid JSON field path {path}")
        found, value = json_lookup(data, segments)
        if not found:
            return ContentResult(False, f"JSON field {path} is missing")
        expected = monitor.json_expected or ""
        if expected.strip():
            if not json_value_matches(value, expected):
                return ContentResult(False, f'JSON field {path} is {_show(value)}, expected "{expected.strip()}"')
        elif value is None:
            return ContentResult(False, f"JSON field {path} is null")
    return ContentResult(True)
