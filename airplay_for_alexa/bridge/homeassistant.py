"""Stellt die echte Lautstärke der Echos über Home Assistant, denn über Bluetooth lassen sie das nicht zu."""

import json
import os

import aiohttp

# Offizielle Integration und die ältere aus HACS.
ECHOS = """
{%- set found = namespace(echos=[]) -%}
{%- for e in integration_entities('alexa_devices') + integration_entities('alexa_media')
      if e.startswith('media_player.') -%}
  {%- set found.echos = found.echos + [{'id': e, 'name': state_attr(e, 'friendly_name') or e}] -%}
{%- endfor -%}
{{ found.echos | to_json }}
"""


class HomeAssistantError(Exception):
    pass


class HomeAssistant:
    def __init__(self) -> None:
        # In der App liefert der Supervisor den Zugang, HA_URL und HA_TOKEN sind für Tests am PC.
        self._url = os.environ.get("HA_URL", "http://supervisor/core").rstrip("/") + "/api/"
        self._token = os.environ.get("HA_TOKEN") or os.environ.get("SUPERVISOR_TOKEN")
        self._session: aiohttp.ClientSession | None = None

    @property
    def available(self) -> bool:
        return bool(self._token)

    async def _request(self, method: str, path: str, body: dict | None = None) -> str:
        if not self._session:
            self._session = aiohttp.ClientSession(
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=aiohttp.ClientTimeout(total=10),
            )
        try:
            async with self._session.request(method, self._url + path, json=body) as response:
                if response.status >= 400:
                    raise HomeAssistantError(f"Home Assistant meldet Fehler {response.status}")
                return await response.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError("Home Assistant ist nicht erreichbar") from err

    async def echos(self) -> list[dict]:
        return json.loads(await self._request("POST", "template", {"template": ECHOS}))

    async def set_volume(self, entity: str, percent: int) -> int | None:
        """Stellt den Echo und liefert, wie laut er vorher war (None, wenn unbekannt)."""
        # Nicht verfügbare Geräte überspringt Home Assistant stillschweigend, deshalb vorher fragen.
        state = json.loads(await self._request("GET", f"states/{entity}"))
        if state["state"] in ("unavailable", "unknown"):
            raise HomeAssistantError("Der Echo ist in Home Assistant nicht verfügbar")
        before = state["attributes"].get("volume_level")
        await self._request(
            "POST",
            "services/media_player/volume_set",
            {"entity_id": entity, "volume_level": percent / 100},
        )
        return None if before is None else round(before * 100)

    async def close(self) -> None:
        if self._session:
            await self._session.close()
