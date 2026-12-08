"""Diagnostics support for Smartcar.

A diagnostics dump gets pasted into public issues, so it must not identify the
owner, the vehicle or where the vehicle is. Key based redaction alone cannot do
that here: a webhook body names its VIN under a generic `value` key, the
entry and the coordinators are keyed by vehicle id, and a rejected or
unparsable body is a single string. Each of those is handled below, and a
final pass replaces any string that still contains one of this entry's own
identifiers.
"""

from collections.abc import Mapping
import contextlib
from http import HTTPStatus
import json
from typing import Any, cast

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_WEBHOOK_ID,
)
from homeassistant.core import HomeAssistant

from .const import CONF_APPLICATION_MANAGEMENT_TOKEN
from .coordinator import SmartcarVehicleCoordinator
from .management import webhook_health, webhook_id_matching_url
from .webhooks import redact_webhook_url, webhook_url_from_id

CONF_REFRESH_TOKEN = "refresh_token"  # noqa: S105
CONF_USER_ID = "user_id"
CONF_VIN = "vin"

TO_REDACT = {
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_ACCESS_TOKEN,
    CONF_APPLICATION_MANAGEMENT_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_VIN,
    # the webhook id is the bearer secret that lets anyone post events to this
    # instance; the webhook URL is redacted separately below.
    CONF_WEBHOOK_ID,
    # the Smartcar user id identifies the account that owns the vehicles.
    CONF_USER_ID,
    # the entry's unique id is built from its vehicle ids.
    "unique_id",
    # Smartcar's own id for the webhook, carried in every delivery's meta.
    "webhookId",
}

# Smartcar signal groups whose values identify the vehicle or say where it is.
# Their values sit under generic keys such as `value` or `heading`, which key
# based redaction cannot tell apart from an odometer reading, so these signals
# are matched by their code (`<group>-<name>`) or their group instead. Every
# value is replaced and every key kept, so the dump still shows what arrived.
_PRIVATE_SIGNAL_GROUPS = frozenset({"location", "vehicleidentification"})

# shorter strings are never scrubbed by value, so that a short identifier
# cannot blank out unrelated text. Smartcar ids are UUIDs and a VIN has 17
# characters, so every real identifier is longer than this.
_MIN_SCRUBBED_LENGTH = 8

_RAW_BODY_OMITTED = (
    "The raw body is left out because it carries the VIN, the location and "
    "the account and vehicle ids as one string that cannot be redacted."
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinators: dict[str, SmartcarVehicleCoordinator] = (
        entry.runtime_data.coordinators
    )

    meta_coordinator = entry.runtime_data.meta_coordinator
    metadata = {**meta_coordinator.data}

    if isinstance(response_data := metadata.get("last_webhook_response"), dict):
        # a TEST delivery is answered with the vehicle object it named, which
        # may be a vehicle this entry does not know, so the by-value backstop
        # below cannot catch its id. the response gets the same redaction by
        # meaning as the request it answers.
        with contextlib.suppress(KeyError, TypeError, json.JSONDecodeError):
            metadata["last_webhook_response"] = {
                **response_data,
                "data": _redact_webhook_copy(json.loads(response_data["data"])),
            }

    if "last_webhook_request" in metadata:
        response = metadata.get("last_webhook_response", {})
        request = metadata.pop("last_webhook_request")
        include_raw = response.get("status") == HTTPStatus.UNAUTHORIZED

        try:
            metadata["last_webhook_request"] = _redact_webhook_copy(json.loads(request))
        except json.JSONDecodeError:
            include_raw = True

        if include_raw:
            # a rejected or unparsable body used to be kept verbatim, to debug
            # signatures. its length is all that survives: it still shows an
            # empty or truncated delivery, and it identifies nobody.
            metadata["last_webhook_request_raw"] = {
                "length": len(request),
                "note": _RAW_BODY_OMITTED,
            }

    last_webhook_meta = None
    last_request = metadata.get("last_webhook_request")

    if isinstance(last_request, dict):
        request_meta = last_request.get("meta", {})
        last_webhook_meta = {
            "mode": request_meta.get("mode"),
            "deliveredAt": request_meta.get("deliveredAt"),
            "signalCount": request_meta.get("signalCount"),
            "triggerCodes": [
                trigger_signal.get("code")
                for trigger in last_request.get("triggers", [])
                if isinstance(trigger, dict)
                and isinstance(trigger_signal := trigger.get("signal"), dict)
            ],
        }

    webhook_url = None
    webhook_health_summary = None

    if CONF_WEBHOOK_ID in entry.data:
        webhook_url = (await webhook_url_from_id(hass, entry.data[CONF_WEBHOOK_ID]))[0]
        webhook_health_summary = await _webhook_health_summary(entry, webhook_url)

    # vehicle ids key the entry's vehicles and every per-vehicle section. they
    # are replaced by stable positional keys, in the entry's own order, so the
    # sections still line up with each other.
    vehicle_keys: dict[str, str] = {}

    for vehicle_id in (*entry.data.get("vehicles", {}), *coordinators):
        vehicle_keys.setdefault(vehicle_id, f"vehicle_{len(vehicle_keys) + 1}")

    entry_dict = entry.as_dict()
    entry_dict["data"]["vehicles"] = {
        vehicle_keys[vehicle_id]: details
        for vehicle_id, details in entry_dict["data"].get("vehicles", {}).items()
    }

    redacted = async_redact_data(
        {
            "entry": entry_dict,
            "webhook_url": (redact_webhook_url(webhook_url) if webhook_url else None),
            "webhook_health": webhook_health_summary,
            "last_webhook_meta": last_webhook_meta,
            "data": {
                vehicle_keys[coordinator_name]: _redact_vehicle_data(coordinator.data)
                for coordinator_name, coordinator in coordinators.items()
            },
            "signal_store": {
                vehicle_keys[coordinator_name]: {
                    "totalCount": coordinator.last_poll_total_count,
                    "unmappedCodes": coordinator.last_poll_unmapped_codes,
                }
                for coordinator_name, coordinator in coordinators.items()
            },
            "version": next(
                iter(coordinator.version for coordinator in coordinators.values())
            ),
            "metadata": metadata,
        },
        TO_REDACT,
    )

    return cast(
        "dict[str, Any]",
        _scrub_identifiers(redacted, _entry_identifiers(entry, webhook_url)),
    )


def _is_private_signal(code: object) -> bool:
    """Whether a signal code (`location-preciselocation`) or group is private.

    A suffixed coordinator key such as `location-preciselocation:data_age`
    holds when the value was read, not the value, so it is not private.

    Returns:
        True for a code or group in one of the private signal groups.
    """
    return (
        isinstance(code, str)
        and ":" not in code
        and code.partition("-")[0].lower() in _PRIVATE_SIGNAL_GROUPS
    )


def _mask(value: object) -> object:
    """Replace every value of a mapping and keep its keys.

    Returns:
        The mapping with each value redacted, or the redaction marker when the
        value is not a mapping.
    """
    if isinstance(value, Mapping):
        return dict.fromkeys(value, REDACTED)

    return REDACTED


def _redact_vehicle_data(data: object) -> object:
    """Redact private signals in a coordinator's data, keyed by signal code.

    Returns:
        The data with each private signal's value masked.
    """
    if not isinstance(data, Mapping):
        return data

    return {
        key: _mask(value) if _is_private_signal(key) else value
        for key, value in data.items()
    }


def _redact_webhook_copy(value: object, owner: object = None) -> object:
    """Redact a parsed webhook body by meaning, not only by key.

    The body of a private signal is masked wherever it appears, the `user`
    object is masked whole, and the `vehicle` object loses its id but keeps
    make, model and year. `owner` is the key the value was found under.

    Returns:
        A redacted copy of the value.
    """
    if isinstance(value, list):
        return [_redact_webhook_copy(item, owner) for item in value]

    if not isinstance(value, Mapping):
        return value

    if owner == "user":
        return _mask(value)

    private = _is_private_signal(value.get("code")) or _is_private_signal(
        value.get("group")
    )
    redacted: dict[Any, object] = {}

    for key, item in value.items():
        if private and key == "body":
            redacted[key] = _mask(item)
        elif owner == "vehicle" and key == "id":
            redacted[key] = REDACTED
        else:
            redacted[key] = _redact_webhook_copy(item, key)

    return redacted


def _entry_identifiers(entry: ConfigEntry, webhook_url: str | None) -> frozenset[str]:
    """Collect the identifiers this entry knows, lowercased for matching.

    Returns:
        The vehicle ids, VINs, user id, webhook id and cloudhook id.
    """
    candidates: list[object] = [
        entry.data.get(CONF_WEBHOOK_ID),
        entry.data.get(CONF_USER_ID),
        # a cloudhook URL ends in its own id, which is not the webhook id.
        webhook_url.rstrip("/").rpartition("/")[2] if webhook_url else None,
    ]

    for vehicle_id, details in entry.data.get("vehicles", {}).items():
        candidates.extend((vehicle_id, details.get(CONF_VIN)))

    return frozenset(
        candidate.lower()
        for candidate in candidates
        if isinstance(candidate, str) and len(candidate) >= _MIN_SCRUBBED_LENGTH
    )


def _scrub_identifiers(value: object, identifiers: frozenset[str]) -> object:
    """Redact any string that still contains one of the entry's identifiers.

    This is the backstop for places no rule above anticipated, such as a test
    delivery's response echoing the vehicle it named.

    Returns:
        A copy of the value with each such string redacted.
    """
    if isinstance(value, str):
        lowered = value.lower()
        return REDACTED if any(item in lowered for item in identifiers) else value

    if isinstance(value, Mapping):
        return {
            key: _scrub_identifiers(item, identifiers) for key, item in value.items()
        }

    if isinstance(value, list):
        return [_scrub_identifiers(item, identifiers) for item in value]

    return value


async def _webhook_health_summary(
    entry: ConfigEntry, webhook_url: str
) -> dict[str, Any] | None:
    """Best effort webhook health, for a diagnostics dump only.

    Never allowed to fail the diagnostics download over a Management API
    hiccup, so any error here is swallowed and reported as `None` instead.

    Returns:
        The health summary, or None if it could not be read.
    """
    try:
        management = entry.runtime_data.management
        webhooks = await management.async_list_webhooks()
        target_webhook = webhook_id_matching_url(webhooks, webhook_url)

        if target_webhook is None:
            return {"matched": False}

        health = webhook_health(webhooks, target_webhook)
    except Exception:  # noqa: BLE001
        return None

    if health is None:
        return {"matched": True, "found": False}

    return {
        "matched": True,
        "found": True,
        "isEnabled": health.is_enabled,
        "triggerCount": health.trigger_count,
        "dataCount": health.data_count,
        "isHealthy": health.is_healthy,
    }
