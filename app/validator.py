"""Request validation contract for Night Watch events (owned by feat/validator-tests)."""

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
    """Validate an event payload against Problem Statement §7 & §8.4."""
    raise NotImplementedError("Implemented on feat/validator-tests")
