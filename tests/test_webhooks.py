"""Test webhook authentication and logging."""

import json
import logging
from unittest.mock import patch

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    load_json_object_fixture,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.smartcar import webhooks as webhooks_module
from custom_components.smartcar.const import (
    CONF_APPLICATION_MANAGEMENT_TOKEN,
    CONF_POLL_PROFILE,
    DOMAIN,
)
from custom_components.smartcar.polling import PollProfile
from custom_components.smartcar.util import hmac_sha256_hexdigest

from . import setup_added_integration


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "http://10.10.10.10:8123/api/webhook/abc123",
            "http://10.10.10.10:8123/api/webhook/**REDACTED**",
        ),
        ("https://hooks.nabu.casa/abc123", "https://hooks.nabu.casa/**REDACTED**"),
        (
            "https://hooks.nabu.casa/abc123/",
            "https://hooks.nabu.casa/**REDACTED**",
        ),
        (
            "https://user:pass@example.com/api/webhook/abc123?x=secret#frag",
            "https://example.com/api/webhook/**REDACTED**",
        ),
        ("/api/webhook/abc123", "/api/webhook/**REDACTED**"),
        ("abc123", "/**REDACTED**"),
        ("https://example.com", "https://example.com/**REDACTED**"),
    ],
    ids=[
        "local",
        "cloudhook",
        "trailing_slash",
        "userinfo_query_fragment",
        "relative",
        "bare_id",
        "no_path",
    ],
)
def test_redact_webhook_url(url: str, expected: str) -> None:
    """The secret last path segment never survives redaction."""
    redacted = webhooks_module.redact_webhook_url(url)
    assert redacted == expected
    assert "abc123" not in redacted
    assert "secret" not in redacted
    assert "pass" not in redacted


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
@pytest.mark.parametrize("valid_signature", [True, False])
async def test_webhook_does_not_log_management_token(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    vehicle_attributes: dict,
    caplog: pytest.LogCaptureFixture,
    valid_signature: bool,
) -> None:
    """Never log the signing secret, even for an invalid signature."""
    token = "synthetic-management-token-for-log-regression"  # noqa: S105
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_log_test",
            CONF_APPLICATION_MANAGEMENT_TOKEN: token,
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    body = json.dumps(
        {
            "eventType": "VEHICLE_STATE",
            "data": {"vehicle": {"id": vehicle_attributes["id"]}, "signals": []},
        }
    )
    signature = hmac_sha256_hexdigest(token, body) if valid_signature else "invalid"
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="custom_components.smartcar.webhooks"):
        client = await hass_client()
        response = await client.post(
            "/api/webhook/smartcar_log_test",
            data=body,
            headers={"Content-Type": "application/json", "SC-Signature": signature},
        )
        await hass.async_block_till_done()

    assert response.status == (204 if valid_signature else 401)
    assert "Validating" in caplog.text
    assert token not in caplog.text


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
async def test_dashboard_sample_test_mode_is_acknowledged_without_a_state_change(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    vehicle_attributes: dict,
) -> None:
    """A dashboard "Send test event" (`meta.mode: TEST`) never touches state.

    This is the exact payload shape Sean's Smartcar dashboard sends: unix
    millisecond timestamps, a top level `triggers` array shaped
    `{type, signal: {name, code, group}}` rather than the flat `{type,
    signal}` the prose docs show, and `body.values` (plural, an array) on
    `vehicleuseraccount-permissions`.
    """
    token = "dashboard-sample-management-token"  # noqa: S105
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_dashboard_sample_test",
            CONF_APPLICATION_MANAGEMENT_TOKEN: token,
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    payload = dict(
        load_json_object_fixture("webhooks/dashboard_sample_state.json", DOMAIN)
    )
    payload["data"]["vehicle"]["id"] = vehicle_attributes["id"]
    body = json.dumps(payload)
    signature = hmac_sha256_hexdigest(token, body)

    battery_before = hass.states.get("sensor.vw_id_4_battery")

    client = await hass_client()
    response = await client.post(
        "/api/webhook/smartcar_dashboard_sample_test",
        data=body,
        headers={"Content-Type": "application/json", "SC-Signature": signature},
    )
    await hass.async_block_till_done()

    assert response.status == 202
    assert hass.states.get("sensor.vw_id_4_battery") == battery_before


@pytest.mark.usefixtures("enable_all_entities")
@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
async def test_dashboard_sample_live_delivery_updates_entities(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    vehicle_attributes: dict,
) -> None:
    """The same sample payload, delivered live, must actually update state."""
    token = "dashboard-sample-management-token-live"  # noqa: S105
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_dashboard_sample_live",
            CONF_APPLICATION_MANAGEMENT_TOKEN: token,
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    payload = dict(
        load_json_object_fixture("webhooks/dashboard_sample_state.json", DOMAIN)
    )
    payload["data"]["vehicle"]["id"] = vehicle_attributes["id"]
    payload["meta"] = {**payload["meta"], "mode": "LIVE"}
    body = json.dumps(payload)
    signature = hmac_sha256_hexdigest(token, body)

    client = await hass_client()
    response = await client.post(
        "/api/webhook/smartcar_dashboard_sample_live",
        data=body,
        headers={"Content-Type": "application/json", "SC-Signature": signature},
    )
    await hass.async_block_till_done()

    assert response.status == 204

    battery = hass.states.get("sensor.vw_id_4_battery")
    assert battery is not None
    assert battery.state == "78"

    lock = hass.states.get("lock.vw_id_4_door_lock")
    assert lock is not None
    assert lock.state == "locked"

    odometer = hass.states.get("sensor.vw_id_4_odometer")
    assert odometer is not None
    assert odometer.state == "78432"

    # oemUpdatedAt: 0 on the VIN signal is Smartcar's own "no data" marker,
    # not epoch. It must never surface as an `age` attribute anywhere, which
    # it would if 0 were parsed as 1970-01-01 instead of treated as missing.
    assert not any(
        state.attributes.get("age") == "1970-01-01T00:00:00+00:00"
        for entity_id in hass.states.async_entity_ids()
        if (state := hass.states.get(entity_id)) is not None
    )


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
async def test_dashboard_sample_vehicle_error_is_accepted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    vehicle_attributes: dict,
) -> None:
    """A VEHICLE_ERROR event carries `data.errors`, no top level `triggers`.

    It must be accepted like any other signed delivery rather than rejected
    for lacking the shape a VEHICLE_STATE event has.
    """
    token = "dashboard-sample-management-token-error"  # noqa: S105
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: "smartcar_dashboard_sample_error",
            CONF_APPLICATION_MANAGEMENT_TOKEN: token,
        },
    )
    await setup_added_integration(hass, mock_config_entry)

    payload = dict(
        load_json_object_fixture("webhooks/dashboard_sample_error.json", DOMAIN)
    )
    payload["data"]["vehicle"]["id"] = vehicle_attributes["id"]
    payload["meta"] = {**payload["meta"], "mode": "LIVE"}
    body = json.dumps(payload)
    signature = hmac_sha256_hexdigest(token, body)

    client = await hass_client()
    response = await client.post(
        "/api/webhook/smartcar_dashboard_sample_error",
        data=body,
        headers={"Content-Type": "application/json", "SC-Signature": signature},
    )
    await hass.async_block_till_done()

    assert response.status == 204


_VERIFY_TOKEN = "synthetic-management-token-for-verify"  # noqa: S105


async def _setup_verify_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, webhook_id: str
) -> None:
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_WEBHOOK_ID: webhook_id,
            CONF_APPLICATION_MANAGEMENT_TOKEN: _VERIFY_TOKEN,
        },
    )
    await setup_added_integration(hass, mock_config_entry)


def _forged_live_delivery(vehicle_id: str) -> str:
    """A delivery body an attacker would like Home Assistant to accept.

    It is the dashboard sample, switched to LIVE and pointed at the configured
    vehicle, which is exactly the body that does update entities when Smartcar
    signs it (see `test_dashboard_sample_live_delivery_updates_entities`).
    """
    payload = dict(
        load_json_object_fixture("webhooks/dashboard_sample_state.json", DOMAIN)
    )
    payload["data"]["vehicle"]["id"] = vehicle_id
    payload["meta"] = {**payload["meta"], "mode": "LIVE"}
    return json.dumps(payload)


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
@pytest.mark.parametrize(
    "challenge",
    [
        # the example challenge in Smartcar's VERIFY event reference.
        "3a5c8f72-e6d9-4b1a-9f2e-8c7d6a5b4e3f",
        "challenge_Ab9-z",
        "x" * 128,
    ],
    ids=["documented_uuid", "token", "longest"],
)
async def test_verify_answers_a_well_formed_challenge(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    challenge: str,
) -> None:
    """A challenge shaped like the ones Smartcar sends is still answered."""
    await _setup_verify_entry(hass, mock_config_entry, "smartcar_verify_ok")

    client = await hass_client()
    response = await client.post(
        "/api/webhook/smartcar_verify_ok",
        data=json.dumps({"eventType": "VERIFY", "data": {"challenge": challenge}}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status == 200
    assert await response.json() == {
        "challenge": hmac_sha256_hexdigest(_VERIFY_TOKEN, challenge)
    }


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
async def test_verify_refuses_to_sign_a_json_shaped_challenge(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    vehicle_attributes: dict,
) -> None:
    """VERIFY must not hand out a signature for a body of the caller's choosing.

    The challenge answer and SC-Signature are the same HMAC under the same
    key, so answering this challenge would sign the forged delivery.
    """
    await _setup_verify_entry(hass, mock_config_entry, "smartcar_verify_forged")
    forged = _forged_live_delivery(vehicle_attributes["id"])

    client = await hass_client()
    response = await client.post(
        "/api/webhook/smartcar_verify_forged",
        data=json.dumps({"eventType": "VERIFY", "data": {"challenge": forged}}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status == 400
    assert hmac_sha256_hexdigest(_VERIFY_TOKEN, forged) not in await response.text()
    assert await response.json() == {
        "error": {
            "code": "invalid_challenge",
            "message": "missing or malformed challenge",
        }
    }


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
async def test_signature_obtained_from_verify_cannot_sign_a_delivery(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    vehicle_attributes: dict,
) -> None:
    """The full attack: ask VERIFY to sign a body, then deliver that body."""
    await _setup_verify_entry(hass, mock_config_entry, "smartcar_verify_oracle")
    forged = _forged_live_delivery(vehicle_attributes["id"])
    battery_before = hass.states.get("sensor.vw_id_4_battery")

    client = await hass_client()
    oracle = await client.post(
        "/api/webhook/smartcar_verify_oracle",
        data=json.dumps({"eventType": "VERIFY", "data": {"challenge": forged}}),
        headers={"Content-Type": "application/json"},
    )
    obtained = (await oracle.json()).get("challenge") or "no-signature-obtained"

    delivery = await client.post(
        "/api/webhook/smartcar_verify_oracle",
        data=forged,
        headers={"Content-Type": "application/json", "SC-Signature": obtained},
    )
    await hass.async_block_till_done()

    assert delivery.status == 401
    assert hass.states.get("sensor.vw_id_4_battery") == battery_before


@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
@pytest.mark.parametrize(
    "payload",
    [
        {"eventType": "VERIFY"},
        {"eventType": "VERIFY", "data": {}},
        {"eventType": "VERIFY", "data": "any-abcd"},
        {"eventType": "VERIFY", "data": {"challenge": None}},
        {"eventType": "VERIFY", "data": {"challenge": 1234}},
        {"eventType": "VERIFY", "data": {"challenge": ["any-abcd"]}},
        {"eventType": "VERIFY", "data": {"challenge": {"any": "abcd"}}},
        {"eventType": "VERIFY", "data": {"challenge": ""}},
        {"eventType": "VERIFY", "data": {"challenge": "x" * 129}},
        {"eventType": "VERIFY", "data": {"challenge": "any-abcd\n"}},
        {"eventType": "VERIFY", "data": {"challenge": "any abcd"}},
        {"eventType": "VERIFY", "data": {"challenge": '"any-abcd"'}},
    ],
    ids=[
        "no_data",
        "no_challenge",
        "data_not_an_object",
        "null",
        "number",
        "list",
        "object",
        "empty",
        "too_long",
        "trailing_newline",
        "space",
        "json_string",
    ],
)
async def test_verify_rejects_a_missing_or_malformed_challenge(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    payload: dict,
) -> None:
    """A malformed VERIFY is a client error, answered without any digest."""
    await _setup_verify_entry(hass, mock_config_entry, "smartcar_verify_bad")

    client = await hass_client()
    response = await client.post(
        "/api/webhook/smartcar_verify_bad",
        data=json.dumps(payload),
        headers={"Content-Type": "application/json"},
    )

    assert response.status == 400
    body = await response.json()
    assert "challenge" not in body
    assert body["error"]["code"] == "invalid_challenge"
    assert "malformed VERIFY challenge" in caplog.text


def test_log_webhook_summary_skips_non_dict_errors() -> None:
    """A malformed `errors` entry must not crash the summary logger."""
    webhooks_module._log_webhook_summary(
        {
            "eventType": "VEHICLE_ERROR",
            "data": {
                "vehicle": {"id": "veh_1"},
                "errors": [
                    None,
                    {
                        "type": "COMPATIBILITY",
                        "code": "VEHICLE_NOT_CAPABLE",
                        "resolution": {"type": None},
                        "signals": [{"code": "closure-islocked"}],
                    },
                ],
            },
            "meta": {},
        }
    )


@pytest.mark.usefixtures("current_request_with_host", "vehicle")
@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
async def test_rotation_through_configure_revokes_the_old_url(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The rotation procedure in SECURITY.md must stop the old URL working.

    Turning Use webhooks off drops the webhook id from entry.data before the
    reload, so unload cannot find the old id there. If the id registered at
    setup is not the one unloaded, the old URL keeps answering VERIFY and
    accepting signed deliveries after the user believes it was rotated.
    """
    await _setup_verify_entry(hass, mock_config_entry, "smartcar_old_hook")

    async def configure(user_input: dict) -> None:
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_POLL_PROFILE: PollProfile.TWICE_DAILY.value},
        )
        assert result["step_id"] == "webhooks"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input=user_input
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    with patch(
        "homeassistant.components.webhook.async_generate_id",
        return_value="smartcar_new_hook",
    ):
        await configure({"use_webhooks": False})
        await configure(
            {"use_webhooks": True, CONF_APPLICATION_MANAGEMENT_TOKEN: _VERIFY_TOKEN}
        )

    assert mock_config_entry.data[CONF_WEBHOOK_ID] == "smartcar_new_hook"

    client = await hass_client()
    challenge = "3a5c8f72-e6d9-4b1a-9f2e-8c7d6a5b4e3f"
    verify = json.dumps({"eventType": "VERIFY", "data": {"challenge": challenge}})
    answer = hmac_sha256_hexdigest(_VERIFY_TOKEN, challenge)

    # Home Assistant answers an unregistered webhook id with an empty 200 and
    # hands the request to nobody.
    old = await client.post(
        "/api/webhook/smartcar_old_hook",
        data=verify,
        headers={"Content-Type": "application/json"},
    )
    assert old.status == 200
    assert answer not in await old.text()

    new = await client.post(
        "/api/webhook/smartcar_new_hook",
        data=verify,
        headers={"Content-Type": "application/json"},
    )
    assert new.status == 200
    assert await new.json() == {"challenge": answer}
