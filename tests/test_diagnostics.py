"""Test Smartcar diagnostics."""

import json
from unittest.mock import AsyncMock, patch

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    load_json_object_fixture,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from custom_components.smartcar import diagnostics as diagnostics_module
from custom_components.smartcar.const import CONF_APPLICATION_MANAGEMENT_TOKEN, DOMAIN
from custom_components.smartcar.util import hmac_sha256_hexdigest
from custom_components.smartcar.webhooks import webhook_url_from_id

from . import setup_added_integration, setup_integration


@pytest.mark.usefixtures("enable_all_entities")
async def test_entry_diagnostics(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    vehicle: AsyncMock,
) -> None:
    """Test config entry diagnostics."""
    await setup_integration(hass, mock_config_entry)
    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(
        exclude=props(
            "entry_id", "webhook_id", "created_at", "modified_at", "expires_at"
        )
    )


@pytest.mark.usefixtures("enable_all_entities")
@pytest.mark.parametrize(
    ("vehicle_fixture", "webhook_body", "webhook_status"),
    [
        ("jaguar_ipace", "all", 204),
        ("jaguar_ipace", "all", 401),
        ("vw_id_4", b"invalid_json", 204),
    ],
    indirect=["webhook_body"],
    ids=[
        "location_redaction",
        "signature_validation_failure",  # keeps raw response
        "invalid_json",
    ],
)
async def test_entry_diagnostics_metadata(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    vehicle_fixture: str,
    webhook_body: str | bytes,
    webhook_status: int,
) -> None:
    """Test config entry diagnostics."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_test",
            CONF_APPLICATION_MANAGEMENT_TOKEN: "test_amt",
        },
    )

    await setup_added_integration(hass, mock_config_entry)

    if isinstance(webhook_body, bytes):
        webhook_body = webhook_body.decode("utf-8")

    meta_coordinator = mock_config_entry.runtime_data.meta_coordinator
    meta_coordinator.async_set_updated_data(
        {
            "last_webhook_response": {
                "status": webhook_status,
            },
            "last_webhook_request": webhook_body,
        }
    )

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(
        exclude=props(
            "entry_id", "webhook_id", "created_at", "modified_at", "expires_at"
        )
    )


@pytest.mark.usefixtures("enable_all_entities")
@pytest.mark.parametrize("vehicle_fixture", ["jaguar_ipace"])
@pytest.mark.parametrize(
    ("delivery", "expected_status"),
    [
        ("accepted", 204),
        ("bad_signature", 401),
        ("invalid_json", 400),
        ("test_mode_other_vehicle", 202),
    ],
)
async def test_entry_diagnostics_carry_no_identifiers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    vehicle_attributes: dict,
    delivery: str,
    expected_status: int,
) -> None:
    """A diagnostics dump is pasted into public issues, whatever arrived last.

    The delivery goes through the real webhook endpoint, so the dump holds
    exactly what the integration recorded: the parsed copy, the raw body when
    it kept one, and whatever the delivery wrote into the vehicle data.
    """
    token = "synthetic-management-token-for-diagnostics"  # noqa: S105
    webhook_id = "smartcar_diag_privacy_test"
    payload = dict(load_json_object_fixture("webhooks/jaguar_ipace_all.json", DOMAIN))
    location = next(
        signal["body"]
        for signal in payload["data"]["signals"]
        if signal["code"] == "location-preciselocation"
    )
    user_id = payload["data"]["user"]["id"]
    # a vehicle id this entry does not know, so the by-value backstop, which
    # only knows the entry's own identifiers, cannot catch it.
    other_vehicle_id = "00000000-0000-4000-8000-0000000000aa"

    if delivery == "test_mode_other_vehicle":
        # a TEST delivery is answered with the vehicle object it named, and
        # that response is kept in the diagnostics metadata.
        payload["meta"] = {**payload["meta"], "mode": "TEST"}
        payload["data"]["vehicle"] = {
            **payload["data"]["vehicle"],
            "id": other_vehicle_id,
        }

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: webhook_id,
            CONF_APPLICATION_MANAGEMENT_TOKEN: token,
            # a v3 entry keeps the Smartcar user id it read from Connect.
            "user_id": user_id,
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    body = json.dumps(payload)
    signature = hmac_sha256_hexdigest(token, body)

    if delivery == "bad_signature":
        signature = "invalid"
    elif delivery == "invalid_json":
        # a truncated delivery still carries every identifier in its text.
        body = body[:-1]

    # creating the client freezes the HTTP router, so the diagnostics
    # component has to register its views before the delivery is posted.
    assert await async_setup_component(hass, "diagnostics", {})
    client = await hass_client()
    response = await client.post(
        f"/api/webhook/{webhook_id}",
        data=body,
        headers={"Content-Type": "application/json", "SC-Signature": signature},
    )
    await hass.async_block_till_done()
    assert response.status == expected_status

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    dumped = json.dumps(diagnostics)
    webhook_url, _ = await webhook_url_from_id(hass, webhook_id)

    for identifier in (
        vehicle_attributes["vin"],
        vehicle_attributes["id"],
        user_id,
        payload["meta"]["webhookId"],
        json.dumps(location["latitude"]),
        json.dumps(location["longitude"]),
        other_vehicle_id,
        webhook_id,
        webhook_url,
    ):
        assert identifier not in dumped

    # still useful for troubleshooting: what came back, and what was sent.
    metadata = diagnostics["metadata"]
    assert metadata["last_webhook_response"]["status"] == expected_status

    if delivery == "invalid_json":
        assert metadata["last_webhook_request_raw"]["length"] == len(body)
    else:
        assert len(metadata["last_webhook_request"]["data"]["signals"]) == len(
            payload["data"]["signals"]
        )


def test_private_signals_are_masked_whatever_their_shape() -> None:
    """A private signal loses its value by code or group, whatever its body."""
    redacted = "**REDACTED**"

    assert diagnostics_module._redact_webhook_copy(
        {
            "signals": [
                {"code": "vehicleidentification-nickname", "body": "synthetic-name"},
                {"group": "Location", "name": "IsAtHome", "body": {"value": True}},
                {"code": "odometer-traveleddistance", "body": {"value": 1}},
            ]
        }
    ) == {
        "signals": [
            {"code": "vehicleidentification-nickname", "body": redacted},
            {"group": "Location", "name": "IsAtHome", "body": {"value": redacted}},
            {"code": "odometer-traveleddistance", "body": {"value": 1}},
        ]
    }

    # coordinator data: when a value was read is kept, the value is not.
    assert diagnostics_module._redact_vehicle_data(
        {
            "vehicleidentification-vin": "synthetic-vin-value",
            "location-preciselocation:data_age": "2026-01-01T00:00:00+00:00",
            "odometer-traveleddistance": {"value": 1},
        }
    ) == {
        "vehicleidentification-vin": redacted,
        "location-preciselocation:data_age": "2026-01-01T00:00:00+00:00",
        "odometer-traveleddistance": {"value": 1},
    }


def test_strings_naming_an_entry_identifier_are_redacted() -> None:
    """The backstop catches an identifier inside text no rule anticipated.

    A dashboard test delivery's response, for one, echoes the vehicle it named.
    """
    vehicle_id = "00000000-0000-4000-8000-000000000001"
    response = json.dumps({"vehicle": {"id": vehicle_id.upper()}})

    assert diagnostics_module._scrub_identifiers(
        {"response": {"data": response}, "other": [1, "unrelated text"]},
        frozenset({vehicle_id}),
    ) == {"response": {"data": "**REDACTED**"}, "other": [1, "unrelated text"]}


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
@pytest.mark.parametrize("client_id_version", ["v3"])
@pytest.mark.parametrize(
    ("webhooks", "expected"),
    [
        ([], {"matched": False}),
        (
            [{"id": "wh_1", "attributes": {"callbackUri": "REPLACE"}}],
            {"matched": True, "found": True, "isEnabled": False, "isHealthy": False},
        ),
        (
            [
                {
                    "id": "wh_1",
                    "attributes": {
                        "callbackUri": "REPLACE",
                        "isEnabled": True,
                        "triggers": ["closure-islocked"],
                        "data": ["closure-islocked"],
                    },
                }
            ],
            {"matched": True, "found": True, "isEnabled": True, "isHealthy": True},
        ),
    ],
    ids=["no_match", "matched_unhealthy", "matched_healthy"],
)
async def test_entry_diagnostics_webhook_health(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    vehicle: AsyncMock,
    webhooks: list[dict],
    expected: dict,
) -> None:
    """The webhook health summary reflects what the Management API reports."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_diag_test",
            CONF_APPLICATION_MANAGEMENT_TOKEN: "test_amt",
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    callback_url, _ = await webhook_url_from_id(hass, "smartcar_diag_test")

    for webhook in webhooks:
        if webhook["attributes"].get("callbackUri") == "REPLACE":
            webhook["attributes"]["callbackUri"] = callback_url

    with patch.object(
        mock_config_entry.runtime_data.management,
        "async_list_webhooks",
        AsyncMock(return_value=webhooks),
    ):
        diagnostics = await get_diagnostics_for_config_entry(
            hass, hass_client, mock_config_entry
        )

    for key, value in expected.items():
        assert diagnostics["webhook_health"][key] == value

    # the webhook id is a bearer secret: matching uses the full URL, but the
    # dump carries neither the id nor a URL that contains it.
    assert (
        diagnostics["webhook_url"] == "http://10.10.10.10:8123/api/webhook/**REDACTED**"
    )
    assert diagnostics["entry"]["data"][CONF_WEBHOOK_ID] == "**REDACTED**"
    assert "smartcar_diag_test" not in json.dumps(diagnostics)


async def test_entry_diagnostics_webhook_health_failure_is_swallowed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    vehicle: AsyncMock,
) -> None:
    """A Management API hiccup must not break the diagnostics download."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_diag_test_2",
            CONF_APPLICATION_MANAGEMENT_TOKEN: "test_amt",
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    with patch.object(
        mock_config_entry.runtime_data.management,
        "async_list_webhooks",
        AsyncMock(side_effect=RuntimeError("boom")),
    ):
        diagnostics = await get_diagnostics_for_config_entry(
            hass, hass_client, mock_config_entry
        )

    assert diagnostics["webhook_health"] is None


async def test_webhook_health_summary_handles_a_vanished_webhook(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    vehicle: AsyncMock,
) -> None:
    """The webhook can disappear between the URL match and the health read."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_diag_test_3",
            CONF_APPLICATION_MANAGEMENT_TOKEN: "test_amt",
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    with (
        patch.object(
            mock_config_entry.runtime_data.management,
            "async_list_webhooks",
            AsyncMock(return_value=[{"id": "wh_1", "attributes": {}}]),
        ),
        patch.object(
            diagnostics_module, "webhook_id_matching_url", return_value="wh_1"
        ),
        patch.object(diagnostics_module, "webhook_health", return_value=None),
    ):
        summary = await diagnostics_module._webhook_health_summary(
            mock_config_entry, "http://example/webhook"
        )

    assert summary == {"matched": True, "found": False}
