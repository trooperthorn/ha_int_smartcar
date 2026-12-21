"""Support for the Smartcar services."""

from functools import partial
import logging
from typing import Final, Literal, cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    selector,
)
from homeassistant.helpers.entity_component import DATA_INSTANCES
import probatio

from .const import DOMAIN, EntityDescriptionKey
from .entity import SmartcarEntityDescription, async_send_command, inject_raw_value
from .lock import ENTITY_DESCRIPTIONS as LOCK_ENTITY_DESCRIPTIONS

_LOGGER = logging.getLogger(__name__)

SERVICE_NAME_LOCK_DOORS: Final = "lock_doors"
SERVICE_NAME_UNLOCK_DOORS: Final = "unlock_doors"
SERVICE_NAME_REFRESH: Final = "refresh_vehicle"
ATTR_CONFIG_ENTRY: Final = "config_entry"
ATTR_VIN: Final = "vin"
ATTR_FORCE: Final = "force"


_SERVICE_SCHEMA_DOORS_SECURITY: Final = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY): selector.ConfigEntrySelector(
            {
                "integration": DOMAIN,
            },
        ),
        probatio.Optional(ATTR_VIN): cv.string,
    },
)
SERVICE_SCHEMA_LOCK_DOORS: Final = _SERVICE_SCHEMA_DOORS_SECURITY
SERVICE_SCHEMA_UNLOCK_DOORS: Final = _SERVICE_SCHEMA_DOORS_SECURITY

SERVICE_SCHEMA_REFRESH: Final = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY): selector.ConfigEntrySelector(
            {"integration": DOMAIN},
        ),
        probatio.Optional(ATTR_VIN): cv.string,
        probatio.Optional(ATTR_FORCE, default=False): cv.boolean,
    },
)


def _async_write_entity_state(hass: HomeAssistant, entity_id: str) -> None:
    """Write entity state for a specific entity.

    This looks up the entity in the system in the same way that
    `async_update_entity` does, but only writes out the change to the state
    machine. It does not request that the entity's device/coordinator perform
    an update.

    It's based a little on internal knowledge of the HA entity component, and
    could be rewritten to register/store entity instances on a data key or the
    runtime data for this integration if needed in the future.
    """
    domain = entity_id.partition(".")[0]
    entity_comp = hass.data.get(DATA_INSTANCES, {}).get(domain)
    assert entity_comp is not None
    entity_obj = entity_comp.get_entity(entity_id)
    assert entity_obj is not None
    entity_obj.async_write_ha_state()


async def _send_security_command(
    call: ServiceCall,
    action: Literal["LOCK", "UNLOCK"],
    *,
    hass: HomeAssistant,
) -> None:
    entry_id: str = call.data[ATTR_CONFIG_ENTRY]
    entry: ConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    vin: str | None = call.data.get(ATTR_VIN)

    if not entry:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_config_entry",
            translation_placeholders={
                "config_entry": entry_id,
            },
        )

    if not vin:
        vin = next(
            iter(
                coordinator.vin
                for coordinator in entry.runtime_data.coordinators.values()
            )
        )

    coordinator = next(
        iter(
            coordinator
            for coordinator in entry.runtime_data.coordinators.values()
            if coordinator.vin == vin
        )
    )
    description = next(
        description
        for description in LOCK_ENTITY_DESCRIPTIONS
        if description.key == EntityDescriptionKey.DOOR_LOCK
    )

    version = coordinator.auth.version
    command = f"/security/{action.lower()}"
    payload = None

    if version == "v2":
        command = "/security"
        payload = {"action": action}

    if await async_send_command(coordinator, command, payload, command=action.lower()):
        inject_raw_value(
            coordinator,
            cast("SmartcarEntityDescription", description),
            value=action == "LOCK",
        )

        entities: list[er.RegistryEntry] = er.async_entries_for_config_entry(
            er.async_get(hass), entry_id
        )

        for entity in entities:
            _, key = entity.unique_id.split("_", 1)
            if key == EntityDescriptionKey.DOOR_LOCK:
                _async_write_entity_state(hass, entity.entity_id)


async def _lock_doors(
    call: ServiceCall,
    *,
    hass: HomeAssistant,
) -> ServiceResponse:
    await _send_security_command(call, "LOCK", hass=hass)

    return None


async def _unlock_doors(
    call: ServiceCall,
    *,
    hass: HomeAssistant,
) -> ServiceResponse:
    await _send_security_command(call, "UNLOCK", hass=hass)

    return None


@callback
async def _refresh_vehicle(call: ServiceCall, *, hass: HomeAssistant) -> None:
    """Refresh one vehicle, or every vehicle in the entry.

    This is the action blueprints call. It exists so that a user can decide for
    themselves what is worth an API call, rather than paying a fixed schedule
    for readings nobody asked for.

    Raises:
        ServiceValidationError: If the config entry or VIN does not exist.
        HomeAssistantError: If the vehicle's allowance is already spent.
    """
    entry_id: str = call.data[ATTR_CONFIG_ENTRY]
    entry: ConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    vin: str | None = call.data.get(ATTR_VIN)
    force: bool = call.data[ATTR_FORCE]

    if not entry:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_config_entry",
            translation_placeholders={"config_entry": entry_id},
        )

    coordinators = [
        coordinator
        for coordinator in entry.runtime_data.coordinators.values()
        if vin is None or coordinator.vin == vin
    ]

    if not coordinators:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_vin",
            translation_placeholders={"vin": vin or ""},
        )

    for coordinator in coordinators:
        if not force and not coordinator.budget_allows_poll():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="budget_exhausted",
                translation_placeholders={
                    "used": str(
                        coordinator.budget.used(coordinator.vehicle_id)
                        if coordinator.budget
                        else 0
                    ),
                    "budget": str(coordinator.monthly_budget),
                    "reserve": str(coordinator.budget_reserve),
                },
            )

        await coordinator.async_request_manual_refresh(force=force)


def async_setup_services(hass: HomeAssistant) -> None:
    """Set up Smartcar services."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_NAME_LOCK_DOORS,
        partial(_lock_doors, hass=hass),
        schema=SERVICE_SCHEMA_LOCK_DOORS,
        supports_response=SupportsResponse.NONE,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_NAME_UNLOCK_DOORS,
        partial(_unlock_doors, hass=hass),
        schema=SERVICE_SCHEMA_UNLOCK_DOORS,
        supports_response=SupportsResponse.NONE,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_NAME_REFRESH,
        partial(_refresh_vehicle, hass=hass),
        schema=SERVICE_SCHEMA_REFRESH,
        supports_response=SupportsResponse.NONE,
    )
