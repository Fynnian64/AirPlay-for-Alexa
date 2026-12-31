"""Das Herzstück: ein AirPlay-Empfänger pro Echo, Bluetooth nur bei Bedarf."""

import asyncio
import json
import logging
import re
import time
from pathlib import Path

from . import audio
from .audio import AudioError
from .bluetooth import Bluetooth, BluetoothError
from .homeassistant import HomeAssistant, HomeAssistantError
from .process import Supervised

log = logging.getLogger(__name__)

BASE_PORT = 5100
BASE_UDP_PORT = 6100
SINK_TIMEOUT = 10  # so lange darf der Ausgang nach dem Verbinden auf sich warten lassen
STREAM_TIMEOUT = 5  # so lange suchen wir nach dem Start den Stream des Empfängers
DELAY_RANGE = (-300, 1000)
VOLUME_SETTLE = 0.3  # erst senden, wenn der Regler kurz still steht
PLAYBACK_END = 10  # so lange Stille gilt noch als Pause zwischen zwei Liedern
HOOK_TIMEOUT = 5
ANNOUNCEMENT = 4  # so lange sagt der Echo nach dem Verbinden an, wer jetzt abspielt


def clean_name(name: str) -> str:
    # shairport-sync ersetzt %-Platzhalter und erlaubt höchstens 50 Byte.
    name = re.sub(r"[\x00-\x1f\x7f%]", "", name).strip()
    name = name.encode()[:50].decode(errors="ignore").strip()
    if not name:
        raise ValueError("Bitte einen Namen angeben.")
    return name


class Speaker:
    def __init__(
        self,
        mac: str,
        name: str,
        slot: int,
        airplay2: bool = False,
        delay_ms: int = 0,
        volume_entity: str | None = None,
    ) -> None:
        self.mac = mac
        self.name = clean_name(name)
        self.slot = slot
        self.airplay2 = airplay2
        self.delay_ms = delay_ms  # wie viel der Echo den anderen hinterherhinkt
        self.volume_entity = volume_entity  # media_player in Home Assistant
        self.id = mac.replace(":", "").lower()
        self.app = f"airplay-{self.id}"
        self.receiver: Supervised | None = None
        self.lock = asyncio.Lock()
        self.playing = False
        self.connected = False
        self.we_connected = False
        self.release_at: float | None = None  # wann trennen
        self.volume: int | None = None  # Regler am iPhone in Prozent
        self.echo_volume: int | None = None  # zuletzt über Home Assistant gesetzt
        self.volume_error: str | None = None
        self.volume_task: asyncio.Task | None = None
        self.volume_lock = asyncio.Lock()
        # Gerät und Lautstärke vor der Wiedergabe, bekommt der Echo danach zurück.
        self.volume_before: tuple[str, int] | None = None
        self.applied_volume: tuple | None = None
        self.applied_delay: tuple | None = None
        self.announced = False  # hat der Echo erfahren, dass wir abspielen?
        self.error: str | None = None
        self.failures = 0
        self.retry_at = 0.0

    @property
    def digital_volume(self) -> int | None:
        """Wie laut wir den Ton selbst senden. Regelt der Echo, bekommt er ihn unverändert."""
        if self.volume and self.volume_entity and self.echo_volume is not None:
            return 100
        return self.volume

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "airplay2": self.airplay2,
            "delay_ms": self.delay_ms,
            "volume_entity": self.volume_entity,
            "volume_error": self.volume_error,
            "playing": self.playing,
            "connected": self.connected,
            "error": self.error,
        }


def silence_timeouts(options: dict) -> tuple[float, float]:
    """Sekunden Stille bis zum Ende der Wiedergabe und danach bis zum Trennen."""
    total = float(options.get("disconnect_after", 300))
    end = min(PLAYBACK_END, total / 2)
    return end, total - end


def render_config(speaker: Speaker, hook_socket: Path, options: dict) -> str:
    name = speaker.name.replace("\\", "\\\\").replace('"', '\\"')
    # Der iPhone-Regler stellt direkt den Echo. Sonst würden beide nacheinander leiser machen.
    hook = (
        f"/usr/bin/curl -s -o /dev/null --max-time {HOOK_TIMEOUT} -X POST "
        f"--unix-socket {hook_socket} http://bridge/{speaker.id}"
    )
    backend = "pulseaudio" if speaker.airplay2 else "pa"
    # Festes Format, damit der Stream zwischen zwei Liedern nicht neu aufgebaut wird.
    fixed_format = 'output_rate = 48000;\n  output_format = "S16_LE";' if speaker.airplay2 else ""
    nametag = f'dbus_nametag = "echo_{speaker.id}";' if speaker.airplay2 else ""
    return f"""\
general = {{
  name = "{name}";
  output_backend = "{backend}";
  {nametag}
  port = {BASE_PORT + speaker.slot};
  udp_port_base = {BASE_UDP_PORT + speaker.slot * 10};
  udp_port_range = 10;
  ignore_volume_control = "yes";
  run_this_when_volume_is_set = "{hook}/volume --data-raw"; // der Wert wird angehängt
  audio_backend_buffer_desired_length_in_seconds = 1.0; // Bluetooth verzögert mehr, als der Standard (0,35) puffert
}};
sessioncontrol = {{
  run_this_before_entering_active_state = "{hook}/start";
  run_this_after_exiting_active_state = "{hook}/stop";
  active_state_timeout = {silence_timeouts(options)[0]:.1f};
  wait_for_completion = "no"; // Anhalten bringt den Zeitplan des Senders durcheinander
  allow_session_interruption = "yes";
}};
{backend} = {{
  {fixed_format}
  application_name = "{speaker.app}";
  sink = "{audio.PARKING}";
}};
"""


class SpeakerManager:
    def __init__(
        self,
        bluetooth: Bluetooth,
        homeassistant: HomeAssistant,
        options: dict,
        data: Path,
        run: Path,
        env: dict[str, str],
    ) -> None:
        self.bluetooth = bluetooth
        self.homeassistant = homeassistant
        self.options = options
        self.store = data / "speakers.json"
        self.run = run
        self.hook_socket = run / "hook.sock"
        self.env = env
        self.speakers: dict[str, Speaker] = {}
        self.audio_error: str | None = None
        self._clock: Supervised | None = None
        self._tasks: set[asyncio.Task] = set()

    # --- Verwaltung ---

    def load(self) -> None:
        if self.store.exists():
            for entry in json.loads(self.store.read_text()):
                speaker = Speaker(**entry)
                self.speakers[speaker.id] = speaker

    def _save(self) -> None:
        fields = ("mac", "name", "slot", "airplay2", "delay_ms", "volume_entity")
        entries = [{f: getattr(s, f) for f in fields} for s in self.speakers.values()]
        temporary = self.store.with_suffix(".tmp")
        temporary.write_text(json.dumps(entries, ensure_ascii=False, indent=2))
        temporary.replace(self.store)

    async def add(self, mac: str, name: str) -> None:
        mac = mac.upper()
        if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
            raise ValueError("Ungültige Bluetooth-Adresse.")
        name = clean_name(name)
        await self.bluetooth.pair(mac)
        if any(s.mac == mac for s in self.speakers.values()):
            return
        used = {s.slot for s in self.speakers.values()}
        slot = next(n for n in range(len(used) + 1) if n not in used)
        speaker = Speaker(mac, name, slot)
        self.speakers[speaker.id] = speaker
        self._save()
        self._start_receiver(speaker)

    async def update(self, speaker: Speaker, changes: dict) -> None:
        name = clean_name(str(changes.get("name", speaker.name)))
        airplay2 = bool(changes.get("airplay2", speaker.airplay2))
        entity = changes.get("volume_entity", speaker.volume_entity) or None
        if entity and not re.fullmatch(r"media_player\.[a-z0-9_]+", entity):
            raise ValueError("Ungültiger Lautsprecher in Home Assistant.")
        low, high = DELAY_RANGE
        speaker.delay_ms = max(low, min(high, int(changes.get("delay_ms", speaker.delay_ms))))
        restart = (name, airplay2) != (speaker.name, speaker.airplay2)
        speaker.name, speaker.airplay2 = name, airplay2
        if entity != speaker.volume_entity:
            speaker.volume_entity = entity
            speaker.echo_volume = speaker.volume_error = None
            await self._restore_volume(speaker)
            await self._volume_updated(speaker)
        self._save()
        if speaker.connected:
            await self._apply_delay(speaker, (await audio.snapshot()).sink_for(speaker.mac))
        if not restart:
            return
        if speaker.receiver:
            await speaker.receiver.stop()
        self._receiver_exited(speaker)
        self._start_receiver(speaker)

    async def remove(self, speaker: Speaker) -> None:
        self.speakers.pop(speaker.id, None)
        self._save()
        if speaker.receiver:
            await speaker.receiver.stop()
        speaker.playing = False
        await self._restore_volume(speaker)
        async with speaker.lock:
            await self.bluetooth.forget(speaker.mac)

    # --- Empfänger ---

    def _start_receiver(self, speaker: Speaker) -> None:
        if speaker.airplay2 and not self._clock:
            # Gemeinsame Uhr mit den anderen AirPlay-2-Lautsprechern, eine für alle Echos.
            self._clock = Supervised("nqptp", "nqptp")
            self._clock.start()
        config = self.run / f"{speaker.id}.conf"
        config.write_text(render_config(speaker, self.hook_socket, self.options))
        speaker.receiver = Supervised(
            f"AirPlay „{speaker.name}“",
            "shairport-sync-airplay2" if speaker.airplay2 else "shairport-sync",
            "-c",
            str(config),
            env=self.env,
            on_exit=lambda: self._receiver_exited(speaker),
        )
        speaker.receiver.start()

    def _receiver_exited(self, speaker: Speaker) -> None:
        # Ein abgestürzter Empfänger meldet kein Ende mehr, das holen wir hier nach.
        if speaker.playing:
            self._background(self.stopped(speaker))

    def _background(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # --- Wiedergabe ---

    async def started(self, speaker: Speaker) -> None:
        """AirPlay beginnt. Läuft zu Ende, auch wenn der Hook vorher aufgibt."""
        log.info("%s: Wiedergabe beginnt", speaker.name)
        speaker.playing = True
        speaker.failures, speaker.retry_at = 0, 0
        speaker.release_at = None
        await self._volume_updated(speaker)
        await asyncio.shield(self._background(self._begin(speaker)))

    async def _begin(self, speaker: Speaker) -> None:
        await self._sync(speaker)
        # Mit AirPlay 2 entsteht der Stream erst jetzt, also gleich einfangen statt beim Abgleich.
        deadline = time.monotonic() + STREAM_TIMEOUT
        while speaker.playing and time.monotonic() < deadline:
            try:
                async with speaker.lock:
                    if await self._route(speaker):
                        return
            except AudioError:
                return
            await asyncio.sleep(0.2)

    async def stopped(self, speaker: Speaker) -> None:
        log.info("%s: Wiedergabe beendet", speaker.name)
        speaker.playing = speaker.announced = False
        speaker.error = None
        # Noch verbunden bleiben, sonst sagt sich der Echo nach jeder Pause neu an.
        linger = silence_timeouts(self.options)[1]
        speaker.release_at = time.monotonic() + linger
        self._background(self._restore_volume(speaker))
        await self._announce_silence()
        if not linger:
            async with speaker.lock:
                await self._release(speaker)

    async def _announce_silence(self) -> None:
        if not any(s.playing for s in self.speakers.values()):
            await self.bluetooth.set_playing(False)

    async def volume_changed(self, speaker: Speaker, airplay_volume: float) -> None:
        """AirPlay meldet -30 (leise) bis 0 (laut) und -144 für stumm."""
        speaker.volume = round(max(0, min(1, (airplay_volume + 30) / 30)) * 100)
        await self._volume_updated(speaker)

    async def _volume_updated(self, speaker: Speaker) -> None:
        wanted = speaker.playing and speaker.volume_entity and speaker.volume
        if wanted and self.homeassistant.available:
            if not speaker.volume_task or speaker.volume_task.done():
                speaker.volume_task = self._background(self._push_volume(speaker))
            if speaker.echo_volume is not None:
                return  # der Echo zieht gleich nach
        await self._refresh_volume(speaker)

    async def _push_volume(self, speaker: Speaker) -> None:
        """Stellt den Echo selbst. Danach erst senden wir den Ton voll, sonst würde es kurz laut."""

        def goal() -> tuple:
            return speaker.playing, speaker.volume_entity, speaker.volume

        async with speaker.volume_lock:
            try:
                while all(goal()) and speaker.volume != speaker.echo_volume:
                    wanted = goal()
                    await asyncio.sleep(VOLUME_SETTLE)
                    if wanted != goal():
                        continue
                    _, entity, volume = wanted
                    before = await self.homeassistant.set_volume(entity, volume)
                    if not speaker.volume_before and before is not None:
                        speaker.volume_before = entity, before
                    if entity == speaker.volume_entity:
                        speaker.echo_volume, speaker.volume_error = volume, None
            except HomeAssistantError as err:
                log.warning("%s: Lautstärke: %s", speaker.name, err)
                speaker.echo_volume, speaker.volume_error = None, str(err)
        await self._refresh_volume(speaker)

    async def _restore_volume(self, speaker: Speaker) -> None:
        """Gibt dem Echo die Lautstärke zurück, die er vor der Wiedergabe hatte."""
        async with speaker.volume_lock:
            if not speaker.volume_before:
                return
            entity, volume = speaker.volume_before
            if speaker.playing and entity == speaker.volume_entity:
                return  # es geht schon weiter
            # Erst den Ton wieder selbst regeln, sonst würde es beim Weiterspielen kurz laut.
            speaker.echo_volume = None
            await self._refresh_volume(speaker)
            try:
                await self.homeassistant.set_volume(entity, volume)
                log.info("%s: Lautstärke wieder auf %d %%", speaker.name, volume)
            except HomeAssistantError as err:
                log.warning("%s: Lautstärke nicht zurückgesetzt: %s", speaker.name, err)
                return  # gemerkt lassen, die nächste Wiedergabe holt es nach
            if not speaker.playing or entity != speaker.volume_entity:
                speaker.volume_before = None

    async def _refresh_volume(self, speaker: Speaker) -> None:
        try:
            if speaker.connected:
                await self._apply_volume(speaker, (await audio.snapshot()).sink_for(speaker.mac))
        except AudioError as err:
            log.warning("%s: Lautstärke: %s", speaker.name, err)

    async def _apply_volume(self, speaker: Speaker, sink: dict | None) -> None:
        # Nur bei Änderungen, damit „Alexa, lauter“ nicht gleich wieder überschrieben wird.
        volume = speaker.digital_volume
        wanted = sink and volume is not None and (sink["index"], volume)
        if wanted and wanted != speaker.applied_volume:
            await audio.set_volume(sink, volume)
            speaker.applied_volume = wanted

    async def _apply_delay(self, speaker: Speaker, sink: dict | None) -> None:
        wanted = sink and (sink["index"], speaker.delay_ms)
        if wanted and wanted != speaker.applied_delay:
            await audio.set_delay(sink, speaker.mac, speaker.delay_ms)
            speaker.applied_delay = wanted

    async def _release(self, speaker: Speaker) -> None:
        """Trennt den Echo, aber nur, wenn wir ihn selbst verbunden haben."""
        if speaker.playing or not speaker.we_connected:
            return
        speaker.we_connected = False
        speaker.release_at = None
        try:
            await self.bluetooth.disconnect(speaker.mac)
        except BluetoothError as err:
            log.warning("%s: Trennen fehlgeschlagen: %s", speaker.name, err)

    async def _connect(self, speaker: Speaker) -> dict:
        """Verbindet den Echo und wartet auf seinen Audio-Ausgang."""
        if sink := (await audio.snapshot()).sink_for(speaker.mac):
            return sink
        if await self.bluetooth.connect(speaker.mac):
            speaker.we_connected = True
        deadline = time.monotonic() + SINK_TIMEOUT
        while time.monotonic() < deadline:
            await audio.enable_playback_profile(speaker.mac)
            if sink := (await audio.snapshot()).sink_for(speaker.mac):
                log.info("%s: Echo verbunden", speaker.name)
                return sink
            await asyncio.sleep(0.3)
        raise AudioError("Echo verbunden, aber das Audiosystem zeigt keinen Ausgang.")

    async def _sync(self, speaker: Speaker) -> None:
        """Bringt Bluetooth und Audio-Weg in den Zustand, den die Wiedergabe braucht."""
        async with speaker.lock:
            try:
                if speaker.playing and time.monotonic() >= speaker.retry_at:
                    was_connected = speaker.connected
                    await self._connect(speaker)
                    if not was_connected or not speaker.announced:
                        await self.bluetooth.set_playing(True)
                        speaker.announced = True
                    speaker.failures, speaker.error = 0, None
            except (BluetoothError, AudioError) as err:
                speaker.failures += 1
                speaker.retry_at = time.monotonic() + min(5 * speaker.failures, 60)
                speaker.error = str(err)
                log.warning("%s: %s", speaker.name, err)
            if speaker.release_at and time.monotonic() >= speaker.release_at:
                await self._release(speaker)
            try:
                await self._route(speaker)
            except AudioError as err:
                log.warning("%s: Umleiten fehlgeschlagen: %s", speaker.name, err)

    async def _route(self, speaker: Speaker) -> bool:
        """Hängt den Stream an den richtigen Ausgang. False, wenn es noch keinen gibt."""
        snap = await audio.snapshot()
        echo = snap.sink_for(speaker.mac)
        speaker.connected = echo is not None
        target = echo or snap.named(audio.PARKING)
        stream = snap.stream_of(speaker.app)
        if speaker.playing:
            await self._apply_volume(speaker, echo)
        await self._apply_delay(speaker, echo)
        if stream and target and stream["sink"] != target["index"]:
            await audio.move(stream, target)
        return stream is not None

    async def test(self, speaker: Speaker) -> None:
        async with speaker.lock:
            already_there = speaker.connected
            sink = await self._connect(speaker)
            speaker.connected = True
            # Verbunden lassen: Sofortiges Trennen schneidet den Ton ab, und jedes neue
            # Verbinden löst am Echo wieder eine Ansage aus.
            keep = max(float(self.options.get("disconnect_after", 300)), 3)
            speaker.release_at = time.monotonic() + ANNOUNCEMENT + keep
            if not already_there:
                await asyncio.sleep(ANNOUNCEMENT)
            await self.bluetooth.set_playing(True)
            await audio.play_chime(sink)
            await self._announce_silence()

    async def run_forever(self) -> None:
        """Gleicht laufend ab: verlorene Verbindungen, neu gestartetes PulseAudio usw."""
        while True:
            try:
                audio_restarted = await audio.ensure_parking(await audio.snapshot())
                self.audio_error = None
                for speaker in self.speakers.values():
                    if not speaker.receiver:
                        self._start_receiver(speaker)
                    elif audio_restarted:
                        # Die Empfänger verbinden sich nicht von selbst neu mit PulseAudio.
                        log.warning("%s: Audiosystem neu gestartet, Empfänger auch", speaker.name)
                        speaker.receiver.restart()
                    elif not speaker.lock.locked():
                        self._background(self._sync(speaker))
            except AudioError as err:
                if not self.audio_error:
                    log.error("Audiosystem nicht erreichbar: %s", err)
                self.audio_error = str(err)
            except Exception:
                log.exception("Unerwarteter Fehler beim Abgleich")
            busy = self.audio_error or any(s.playing for s in self.speakers.values())
            await asyncio.sleep(2 if busy else 6)

    async def close(self) -> None:
        for speaker in self.speakers.values():
            speaker.playing = False
        restore = [self._restore_volume(s) for s in self.speakers.values()]
        await asyncio.wait([asyncio.ensure_future(asyncio.gather(*restore))], timeout=4)
        await self.homeassistant.close()
        if self._clock:
            await self._clock.stop()
        for speaker in self.speakers.values():
            if speaker.receiver:
                await speaker.receiver.stop()
            speaker.playing = False
            async with speaker.lock:
                await self._release(speaker)
