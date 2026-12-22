"""Preview images: the latest preview for each profile.

For dashboards and phone notifications (``/api/image_proxy/image.…``, which
needs a login).
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TinyPressConfigEntry, TinyPressCoordinator
from .entity import TinyPressEntity
from .profiles import load_profiles

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TinyPressConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one preview image for prints without a profile and one per profile."""
    coordinator = entry.runtime_data
    entities = [TinyPressPreview(hass, coordinator, "preview", None)]
    entities.extend(
        TinyPressPreview(hass, coordinator, f"preview_{profile.id}", profile.name)
        for profile in load_profiles(dict(entry.options))
    )
    async_add_entities(entities)


class TinyPressPreview(TinyPressEntity, ImageEntity):
    """The latest preview rendered for one profile (empty until the first)."""

    _attr_content_type = "image/png"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TinyPressCoordinator,
        key: str,
        profile: str | None,
    ) -> None:
        """Set up for one profile name (None: prints without a profile)."""
        TinyPressEntity.__init__(self, coordinator, key)
        ImageEntity.__init__(self, hass)
        self._profile = profile
        if profile is not None:
            self._attr_translation_key = "profile_preview"
            self._attr_translation_placeholders = {"name": profile}

    @property
    def available(self) -> bool:
        """Previews don't need the printer, so they stay available."""
        return True

    @property
    def image_last_updated(self) -> datetime | None:
        """When the shown preview was made."""
        if found := self.coordinator.previews.get(self._profile):
            return found[1]
        return None

    async def async_image(self) -> bytes | None:
        """Return the PNG of the latest preview."""
        if found := self.coordinator.previews.get(self._profile):
            return found[0]
        return None
