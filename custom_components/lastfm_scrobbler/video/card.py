"""Serve the dashboard card and add it to the dashboards resources."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .const import OLD_DOMAIN

_LOGGER = logging.getLogger(__name__)

URL = f"/{DOMAIN}/trakt-card.js"
VERSION = "2.0.0"
SERVED = f"{DOMAIN}_card_served"


async def async_register_card(hass: HomeAssistant) -> None:
    """Make `custom:trakt-card` available. Never worth failing a setup."""
    try:
        if "http" not in hass.config.components:
            return
        if not hass.data.get(SERVED):
            from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415

            file = Path(__file__).parent / "frontend" / "trakt-card.js"
            await hass.http.async_register_static_paths(
                [StaticPathConfig(URL, str(file), False)]
            )
            hass.data[SERVED] = True
        await _async_set_resource(hass, f"{URL}?v={VERSION}")
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Dashboard card not registered", exc_info=True)


async def async_unregister_card(hass: HomeAssistant) -> None:
    """Remove the card from the resources once nothing uses it."""
    try:
        await _async_set_resource(hass, None)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Dashboard card not removed", exc_info=True)


async def _async_set_resource(hass: HomeAssistant, url: str | None) -> None:
    resources = getattr(hass.data.get("lovelace"), "resources", None)
    if resources is None or not hasattr(resources, "async_create_item"):
        # Resources written in YAML are the user's business.
        return
    await resources.async_get_info()
    ours = None
    for item in resources.async_items():
        if item["url"].startswith(URL):
            ours = item
        elif (
            item["url"].startswith(f"/{OLD_DOMAIN}/trakt-card.js")
            and OLD_DOMAIN not in hass.config.components
        ):
            # Left by Trakt Scrobbler, which no longer serves it.
            await resources.async_delete_item(item["id"])
    if url is None:
        if ours:
            await resources.async_delete_item(ours["id"])
    elif ours is None:
        await resources.async_create_item({"res_type": "module", "url": url})
    elif ours["url"] != url:
        await resources.async_update_item(ours["id"], {"res_type": "module", "url": url})
