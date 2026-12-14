"""Combined Notifications integration."""
# Integration version: 8.12.7
import logging
import os
import time
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import StaticPathConfig
import voluptuous as vol
from .const import DOMAIN, COLOR_MAP, RELEVANT_DOMAINS
from .helpers import safe_attributes
from .panel_api import async_register_views

_LOGGER = logging.getLogger(__name__)

PANEL_TIMESTAMP = int(time.time())
PANEL_LIT_URL = "/combined_notifications_panel_lit"
PANEL_LIT_FILENAME = "panel_lit.js"



async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old v1 entries to v2 format."""
    _LOGGER.debug("Migrating config entry from version %s", config_entry.version)

    if config_entry.version == 1:
        data = dict(config_entry.data)
        conditions = data.get("conditions", [])

        for condition in conditions:
            if "disabled" in condition and "paused" not in condition:
                condition["paused"] = condition.pop("disabled")
            elif "paused" not in condition:
                condition["paused"] = False

            if "name" not in condition:
                if "entity_id" in condition:
                    condition["name"] = condition["entity_id"]
                elif "entity_filter" in condition:
                    condition["name"] = f"Smart group: {condition['entity_filter']}"
                else:
                    condition["name"] = "unknown"

        hass.config_entries.async_update_entry(
            config_entry, data=data, version=2,
        )
        _LOGGER.info("Migrated Combined Notifications entry %s from v1 → v2", config_entry.entry_id)
        return True

    return False


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Combined Notifications component."""
    hass.data.setdefault(DOMAIN, {})

    # Register the LitElement panel JS as a static path
    panel_path = os.path.join(os.path.dirname(__file__), PANEL_LIT_FILENAME)
    _LOGGER.info("Registering CN LitElement panel from: %s", panel_path)

    if not await hass.async_add_executor_job(os.path.exists, panel_path):
        _LOGGER.error("LitElement panel file not found at %s", panel_path)
        return False

    await hass.http.async_register_static_paths([
        StaticPathConfig(PANEL_LIT_URL + ".js", panel_path, False)
    ])

    return True


async def async_register_cn_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register (or re-register) the CN panel for a given entry.

    Callable directly and awaited from config_flow.py so the panel is
    guaranteed to exist before the frontend navigates to it, instead of
    relying on a background reload finishing first.
    """
    compatibility_mode = entry.options.get("compatibility_mode", False)
    panel_url = f"combined-notifications-{entry.entry_id}"

    # Remove stale panel before re-registering
    try:
        frontend.async_remove_panel(hass, panel_url, warn_if_unknown=False)
    except Exception as err:
        _LOGGER.debug("Panel %s not removed (may not have been registered): %s", panel_url, err)

    if compatibility_mode:
        _LOGGER.info("Combined Notifications: using HTML compatibility panel for entry %s", entry.entry_id)
        frontend.async_register_built_in_panel(
            hass,
            component_name="iframe",
            sidebar_title=None,
            sidebar_icon=None,
            frontend_url_path=panel_url,
            config={"url": f"/api/combined_notifications/panel?entry_id={entry.entry_id}&v={PANEL_TIMESTAMP}"},
            require_admin=True,
        )
    else:
        _LOGGER.info("Combined Notifications: using LitElement panel for entry %s", entry.entry_id)
        frontend.async_register_built_in_panel(
            hass,
            component_name="custom",
            sidebar_title=None,
            sidebar_icon=None,
            frontend_url_path=panel_url,
            config={
                "_panel_custom": {
                    "name": "combined-notifications-panel",
                    "js_url": PANEL_LIT_URL + f".js?v={PANEL_TIMESTAMP}",
                    "embed_iframe": False,
                    "trust_external_script": False,
                    "config": {"entry_id": entry.entry_id},
                }
            },
            require_admin=True,
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Combined Notifications from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    use_attributes = entry.options.get("use_attributes", False)

    # If sensor already loaded, update use_attributes flag live
    sensor = hass.data[DOMAIN].get(entry.entry_id)
    if sensor and hasattr(sensor, "async_update_use_attributes"):
        await sensor.async_update_use_attributes(use_attributes)

    # Register REST API views (needed for HTML mode; idempotent)
    if not hass.data[DOMAIN].get("_views_registered"):
        async_register_views(hass)
        hass.data[DOMAIN]["_views_registered"] = True

    # Register websocket commands once only — avoids duplicate registration warnings on reload
    if not hass.data[DOMAIN].get("_ws_registered"):
        websocket_api.async_register_command(hass, websocket_get_config)
        websocket_api.async_register_command(hass, websocket_get_states)
        websocket_api.async_register_command(hass, websocket_save_config)
        websocket_api.async_register_command(hass, websocket_export_all)
        hass.data[DOMAIN]["_ws_registered"] = True

    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])

    await async_register_cn_panel(hass, entry)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    frontend.async_remove_panel(hass, f"combined-notifications-{entry.entry_id}", warn_if_unknown=False)
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, ["sensor"]):
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)


# ---------------------------------------------------------------------------
# Websocket API
# ---------------------------------------------------------------------------

@websocket_api.websocket_command({
    vol.Required("type"): "combined_notifications/get_config",
    vol.Required("entry_id"): str,
})
@websocket_api.async_response
async def websocket_get_config(hass, connection, msg):
    """Return the current config for an entry. States loaded later."""
    entry_id = msg["entry_id"]
    entry = hass.config_entries.async_get_entry(entry_id)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Config entry not found")
        return

    connection.send_result(msg["id"], {
        "config": dict(entry.data),
        "options": dict(entry.options),
        "states": {}
    })


@websocket_api.websocket_command({
    vol.Required("type"): "combined_notifications/get_states",
    vol.Required("entry_id"): str,
})
@websocket_api.async_response
async def websocket_get_states(hass, connection, msg):
    """Return entity states - called by the panel after it loads."""
    entry_id = msg["entry_id"]
    entry = hass.config_entries.async_get_entry(entry_id)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Config entry not found")
        return

    states = {
        state.entity_id: {
            "state": state.state,
            "attributes": safe_attributes(state.entity_id, state.attributes),
            "friendly_name": state.attributes.get("friendly_name", state.entity_id),
        }
        for state in hass.states.async_all()
        if state.domain in RELEVANT_DOMAINS
    }

    connection.send_result(msg["id"], {"states": states})


@websocket_api.websocket_command({
    vol.Required("type"): "combined_notifications/save_config",
    vol.Required("entry_id"): str,
    vol.Required("data"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_save_config(hass, connection, msg):
    """Save updated config for an entry."""
    entry_id = msg["entry_id"]
    entry = hass.config_entries.async_get_entry(entry_id)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Config entry not found")
        return

    try:
        new_data = {**entry.data, **msg["data"]}
        hass.config_entries.async_update_entry(entry, data=new_data)

        sensor = hass.data.get(DOMAIN, {}).get(entry_id)
        if sensor and hasattr(sensor, "async_update_settings"):
            d = new_data
            settings = {
                "text_all_clear": d.get("text_all_clear", "ALL CLEAR"),
                "friendly_sensor_name": d.get("friendly_sensor_name", ""),
                "icons": {
                    "clear": d.get("icon_all_clear", "mdi:hand-okay"),
                    "alert": d.get("icon_alert", "mdi:alert-circle"),
                },
                "colors": {
                    "clear": COLOR_MAP.get(d.get("background_color_all_clear"), ""),
                    "alert": COLOR_MAP.get(d.get("background_color_alert"), ""),
                },
                "text_colors": {
                    "clear": COLOR_MAP.get(d.get("text_color_all_clear", ""), ""),
                    "alert": COLOR_MAP.get(d.get("text_color_alert", ""), ""),
                },
                "icon_colors": {
                    "clear": COLOR_MAP.get(d.get("icon_color_all_clear", ""), ""),
                    "alert": COLOR_MAP.get(d.get("icon_color_alert", ""), ""),
                },
                "hide_title": d.get("hide_title", False),
                "hide_title_alert": d.get("hide_title_alert", False),
            }
            await sensor.async_update_settings(settings, d.get("conditions", []))

        connection.send_result(msg["id"], {"success": True})
    except Exception as err:
        _LOGGER.exception("Failed to save config")
        connection.send_error(msg["id"], "save_failed", str(err))


@websocket_api.websocket_command({
    vol.Required("type"): "combined_notifications/export_all",
})
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_export_all(hass, connection, msg):
    """Return every Combined Notifications sensor in one export for Advanced Group Sensor."""
    sensors = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        sensors.append({
            "name": entry.data.get("name", ""),
            "title": entry.title,
            "config": dict(entry.data),
            # Only the two display options; never the compatibility-mode key.
            "options": {
                k: entry.options[k]
                for k in ("use_attributes", "compatibility_mode")
                if k in entry.options
            },
        })

    connection.send_result(msg["id"], {
        "format": "combined_notifications_export",
        "format_version": 1,
        "sensors": sensors,
    })
