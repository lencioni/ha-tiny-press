"""Preview image entities: the latest preview per profile."""

from __future__ import annotations

import io

from homeassistant.core import HomeAssistant
from PIL import Image
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.tiny_press.const import DOMAIN

from .fake_printer import FakePrinter

OPTIONS = {
    "profiles": [
        {"id": "rosie", "kind": "kid", "name": "Rosie", "grade": "2"},
        {"id": "sam", "kind": "adult", "name": "Sam"},
    ]
}
ROSIE = "image.tiny_press_rosie_preview"
SAM = "image.tiny_press_sam_preview"
HOUSEHOLD = "image.tiny_press_preview"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(entry, options=OPTIONS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _preview(hass: HomeAssistant, **data: str) -> dict:
    return await hass.services.async_call(
        DOMAIN, "preview", data, blocking=True, return_response=True
    )


async def test_one_image_per_profile_and_one_without(
    hass: HomeAssistant, config_entry: MockConfigEntry, printer: FakePrinter
) -> None:
    await _setup(hass, config_entry)
    for entity_id in (ROSIE, SAM, HOUSEHOLD):
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.state == "unknown"  # nothing previewed yet


async def test_preview_fills_only_its_profile(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    printer: FakePrinter,
    hass_client: ClientSessionGenerator,
) -> None:
    await _setup(hass, config_entry)
    await _preview(hass, type="maze", profile="Rosie")
    await hass.async_block_till_done()

    assert hass.states.get(ROSIE).state != "unknown"
    assert hass.states.get(SAM).state == "unknown"
    assert hass.states.get(HOUSEHOLD).state == "unknown"
    assert printer.jobs == []  # a preview never prints

    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{ROSIE}")
    assert resp.status == 200
    assert resp.content_type == "image/png"
    with Image.open(io.BytesIO(await resp.read())) as img:
        assert img.width == 576

    # Without a profile (the morning slip), the household image gets it.
    await _preview(hass, type="morning_slip")
    await hass.async_block_till_done()
    assert hass.states.get(HOUSEHOLD).state != "unknown"


async def test_image_needs_a_login(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    printer: FakePrinter,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    await _setup(hass, config_entry)
    await _preview(hass, type="maze", profile="Rosie")
    client = await hass_client_no_auth()
    resp = await client.get(f"/api/image_proxy/{ROSIE}")
    assert resp.status in (401, 403)
