"""Request validation types and JSON parser helpers for Night Watch events.

Live request validation is executed directly inside ``app/session.py`` via
``_strict_parse_raw_json`` and ``_fallback_validate_event``.
"""

import json


class ValidationError(Exception):
    """Raised when an incoming /decide request fails schema or field validation."""

    def __init__(self, status_code: int, code: str) -> None:
        self.status_code = status_code
        self.code = code
        super().__init__(code)


def validate_raw_json(raw_bytes: bytes) -> dict:
    """Parse raw request bytes into a JSON object or raise MALFORMED_JSON."""
    try:
        data = json.loads(raw_bytes)
    except Exception as exc:
        raise ValidationError(400, "MALFORMED_JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError(400, "MALFORMED_JSON")
    return data


def validate_event(payload: dict, known_sessions: dict[str, set[str]]) -> None:
    """Stub placeholder; live event validation runs directly in ``app/session.py``."""
    raise NotImplementedError("Live event validation runs in app/session.py (_fallback_validate_event)")
