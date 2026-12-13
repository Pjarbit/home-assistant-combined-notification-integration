"""Shared helpers."""
# Integration version: 8.12.7
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from homeassistant.helpers.json import json_bytes

_LOGGER = logging.getLogger(__name__)


def safe_attributes(entity_id: str, attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Return the attributes that can be serialized to JSON.

    The panel loads every entity's attributes in one message. If any single
    value cannot be serialized (for example an Undefined sentinel from another
    integration), Home Assistant drops the whole message and the panel gets no
    states at all. This drops only the bad values so the rest still loads.
    """
    attrs = dict(attributes)
    try:
        json_bytes(attrs)
        return attrs
    except (TypeError, ValueError):
        pass

    safe: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in attrs.items():
        try:
            json_bytes(value)
            safe[key] = value
        except (TypeError, ValueError):
            dropped.append(key)
    if dropped:
        _LOGGER.debug(
            "Dropped unserializable attributes %s from %s", dropped, entity_id
        )
    return safe
