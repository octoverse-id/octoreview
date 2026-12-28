"""Shared input rules (docs/spec.md sections 1 and 3)."""

from __future__ import annotations

import json
import re

from octoreview.core.models import SCOPE_ID_PATTERN

ENTITY_TYPE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,99}$")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_TEXT_FORBIDDEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# What a JSON column cannot hold: PostgreSQL's jsonb refuses NUL and unpaired surrogates.
_JSON_FORBIDDEN = re.compile(r"[\x00\ud800-\udfff]")

JSON_MAX_BYTES = 16 * 1024
JSON_MAX_DEPTH = 5


def external_id_error(value) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 255:
        return "Must be 1-255 characters."
    if _CONTROL_CHARS.search(value):
        return "Control characters are not allowed."
    return None


def entity_type_error(value) -> str | None:
    if not isinstance(value, str) or not ENTITY_TYPE_PATTERN.fullmatch(value):
        return "Must match ^[a-z0-9][a-z0-9_.-]{0,99}$."
    return None


def scope_id_error(value) -> str | None:
    """Tenant and application ids (docs/spec.md section 1). No model or service checks them: the
    auth layer refuses any other value, so a row written with one is unreachable through the API."""

    if not isinstance(value, str) or not SCOPE_ID_PATTERN.fullmatch(value):
        return "Must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$."
    return None


def avatar_url_error(author_metadata: dict) -> str | None:
    """`author_metadata.avatar_url`, when present, is an https URL (docs/spec.md section 3)."""

    avatar = author_metadata.get("avatar_url")
    if avatar is not None and (not isinstance(avatar, str) or not avatar.startswith("https://")):
        return "avatar_url must be an https URL."
    return None


def plain_text_error(value: str) -> str | None:
    """Review text is plain text: no NUL or C0 controls except newline and tab."""

    if _TEXT_FORBIDDEN.search(value):
        return "Control characters other than newline and tab are not allowed."
    return None


def _too_deep(value, levels: int = JSON_MAX_DEPTH) -> bool:
    """Whether objects and lists nest past `levels`; stops there, so it cannot exhaust the stack."""

    if not isinstance(value, dict | list):
        return False
    items = value.values() if isinstance(value, dict) else value
    return levels == 0 or any(_too_deep(item, levels - 1) for item in items)


def _has_forbidden_text(value) -> bool:
    if isinstance(value, str):
        return bool(_JSON_FORBIDDEN.search(value))
    if isinstance(value, dict):
        return any(_has_forbidden_text(part) for item in value.items() for part in item)
    return isinstance(value, list) and any(_has_forbidden_text(item) for item in value)


def json_object_error(value) -> str | None:
    """JSON columns hold an object of at most 16 KiB and 5 levels (docs/spec.md section 3)."""

    if not isinstance(value, dict):
        return "Must be a JSON object."
    # First: the two checks below recurse, and only a shallow value is safe to walk.
    if _too_deep(value):
        return f"Must be at most {JSON_MAX_DEPTH} levels deep."
    if _has_forbidden_text(value):
        return "NUL characters and unpaired surrogates are not allowed."
    if len(json.dumps(value, separators=(",", ":")).encode("utf-8")) > JSON_MAX_BYTES:
        return f"Must be at most {JSON_MAX_BYTES} bytes when encoded."
    return None
