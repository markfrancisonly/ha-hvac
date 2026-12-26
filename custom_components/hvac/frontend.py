"""The thermostat card: served by the integration and loaded with the frontend."""

from __future__ import annotations

import hashlib
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

CARD = "hvac-thermostat-card.js"
URL = f"/{DOMAIN}/{CARD}"


async def async_register_card(hass: HomeAssistant) -> None:
    """Once for a run of Home Assistant: a reload of the entry finds the card already there."""
    if hass.data.get(URL):
        return
    hass.data[URL] = True
    card = Path(__file__).parent / "www" / CARD
    await hass.http.async_register_static_paths([StaticPathConfig(URL, str(card), False)])
    # The address carries the file's own fingerprint: a changed card is a new address, which no cache holds.
    mark = await hass.async_add_executor_job(lambda: hashlib.sha256(card.read_bytes()).hexdigest()[:10])
    add_extra_js_url(hass, f"{URL}?v={mark}")
