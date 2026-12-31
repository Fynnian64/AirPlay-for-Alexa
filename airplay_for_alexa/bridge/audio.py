"""PulseAudio über pactl: Echo-Ausgänge finden und Streams dorthin umhängen."""

import asyncio
import io
import json
import math
import re
import struct
import wave
from dataclasses import dataclass

# Stummer Ausgang, auf dem AirPlay-Streams liegen, solange ihr Echo nicht verbunden ist.
PARKING = "airplay_parking"


class AudioError(Exception):
    pass


async def _run(*command: str, stdin: bytes | None = None, timeout: float = 5) -> str:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as err:
        raise AudioError(str(err)) from err
    try:
        out, err = await asyncio.wait_for(process.communicate(stdin), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise AudioError("Das Audiosystem antwortet nicht") from None
    if process.returncode:
        raise AudioError(err.decode(errors="replace").strip() or f"{command[0]} fehlgeschlagen")
    return out.decode(errors="replace")


async def _list(kind: str) -> list[dict]:
    return json.loads(await _run("pactl", "-f", "json", "list", kind) or "[]")


def belongs_to(entry: dict, mac: str) -> bool:
    """PulseAudio und PipeWire benennen Bluetooth-Geräte unterschiedlich, die MAC steckt immer drin."""
    props = entry.get("properties", {})
    text = " ".join(
        [entry.get("name", ""), props.get("device.string", ""), props.get("api.bluez5.address", "")]
    )
    return re.sub(r"[^0-9a-f]", "", mac.lower()) in re.sub(r"[:_\-]", "", text.lower())


@dataclass
class Snapshot:
    sinks: list[dict]
    streams: list[dict]

    def sink_for(self, mac: str) -> dict | None:
        return next((s for s in self.sinks if belongs_to(s, mac)), None)

    def named(self, name: str) -> dict | None:
        return next((s for s in self.sinks if s["name"] == name), None)

    def stream_of(self, app: str) -> dict | None:
        return next(
            (s for s in self.streams if s.get("properties", {}).get("application.name") == app),
            None,
        )


async def snapshot() -> Snapshot:
    sinks, streams = await asyncio.gather(_list("sinks"), _list("sink-inputs"))
    return Snapshot(sinks, streams)


async def ensure_parking(snap: Snapshot) -> bool:
    """True, wenn der Ausgang fehlte, das Audiosystem also neu gestartet ist."""
    if snap.named(PARKING):
        return False
    await _run("pactl", "load-module", "module-null-sink", f"sink_name={PARKING}")
    return True


async def move(stream: dict, sink: dict) -> None:
    await _run("pactl", "move-sink-input", str(stream["index"]), sink["name"])


async def set_delay(sink: dict, mac: str, milliseconds: int) -> None:
    """Sagt dem Audiosystem, wie lange der Echo selbst noch braucht. Wirkt sofort."""
    card = next((c for c in await _list("cards") if belongs_to(c, mac)), None)
    if card and sink.get("active_port"):
        await _run(
            "pactl", "--", "set-port-latency-offset", card["name"], sink["active_port"],
            str(milliseconds * 1000),
        )  # fmt: skip


async def set_volume(sink: dict, percent: int) -> None:
    await _run("pactl", "set-sink-volume", sink["name"], f"{percent}%")


async def enable_playback_profile(mac: str) -> None:
    """Echos können Bluetooth in beide Richtungen; wir wollen sie als Lautsprecher."""
    for card in await _list("cards"):
        if not belongs_to(card, mac):
            continue
        profile = next(
            (p for p in card.get("profiles", {}) if re.fullmatch(r"a2dp[-_]sink", p)), None
        )
        if profile and card.get("active_profile") != profile:
            await _run("pactl", "set-card-profile", card["name"], profile)


def _chime() -> bytes:
    rate, notes, length = 44100, (523.25, 659.25, 783.99), 0.35
    frames = bytearray()
    for note in notes:
        for i in range(int(rate * length)):
            t = i / rate
            fade = min(1, t * 100) * (1 - t / length)
            frames += struct.pack("<h", int(9000 * fade * math.sin(2 * math.pi * note * t)))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)
    return buffer.getvalue()


async def play_chime(sink: dict) -> None:
    await _run("paplay", f"--device={sink['name']}", "/dev/stdin", stdin=_chime(), timeout=15)
