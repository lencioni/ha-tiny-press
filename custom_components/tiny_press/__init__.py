"""Tiny Press: a household fun-printer on an Epson receipt printer."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .card import async_register_card, async_unregister_card
from .const import DOMAIN
from .coordinator import TinyPressConfigEntry, TinyPressCoordinator
from .feed_watch import FeedWatcher
from .generators.data import preload
from .meal_plan import MealPlanWatcher
from .recipes import tandoor_configured
from .repairs import async_clear_offline_issue
from .services import async_setup_services
from .slips import async_setup_slips
from .spelling_watch import SpellingWatcher
from .store import TinyPressStore
from .voice import async_setup_voice_service

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.IMAGE,
    Platform.SELECT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _platforms(entry: TinyPressConfigEntry) -> list[Platform]:
    """Return the platforms; the meal plan calendar only with Tandoor set up."""
    if getattr(entry, "runtime_data", None) and entry.runtime_data.meal_plan:
        return [*PLATFORMS, Platform.CALENDAR]
    return PLATFORMS


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once for all printers."""
    async_setup_services(hass)
    async_setup_voice_service(hass)
    # Read the bundled word lists, jokes and facts once, off the event loop.
    await hass.async_add_executor_job(preload)
    await async_setup_slips(hass)
    await async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TinyPressConfigEntry) -> bool:
    """Set up a printer."""
    store = TinyPressStore(hass, entry.entry_id)
    await store.async_load()
    coordinator = TinyPressCoordinator(hass, entry, store)
    if tandoor_configured(entry.options):
        coordinator.meal_plan = MealPlanWatcher(hass, coordinator)
    # An offline printer is a normal state (it's switched off at night), so
    # setup never fails on it: the entities report it instead.
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    # Auto-print for feeds that have it on (does nothing otherwise).
    entry.async_on_unload(FeedWatcher(hass, coordinator).async_start())
    # Spelling-crossword clues written ahead (only with an AI task).
    entry.async_on_unload(SpellingWatcher(hass, coordinator).async_start())
    # Tandoor's meal plan: read on start and every 15 min; auto-print if on.
    if coordinator.meal_plan is not None:
        entry.async_on_unload(coordinator.meal_plan.async_start())
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TinyPressConfigEntry) -> bool:
    """Unload a printer."""
    if unloaded := await hass.config_entries.async_unload_platforms(
        entry, _platforms(entry)
    ):
        await entry.runtime_data.store.async_flush()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: TinyPressConfigEntry) -> None:
    """Delete stored data and any open issue when a printer is removed."""
    await TinyPressStore(hass, entry.entry_id).async_remove()
    async_clear_offline_issue(hass, entry.entry_id)
    remaining = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id
    ]
    if not remaining:
        await async_unregister_card(hass)
