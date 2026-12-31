"""Spielt per AirPlay einen Ton und misst, was am Bluetooth-Ausgang ankommt."""

import array
import asyncio
import json
import math
import os
import signal
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import aiohttp
from aiohttp import web
import pyatv
from pyatv.conf import AppleTV, ManualService
from pyatv.const import Protocol
from pyatv.protocols.raop.protocols.airplayv1 import AirPlayV1
from pyatv.support import rtsp

MAC = "AA:BB:CC:DD:EE:FF"
ID = MAC.replace(":", "").lower()
SINK = f"bluez_sink.{MAC.replace(':', '_')}.a2dp_sink"
AIRPLAY2 = "airplay2" in sys.argv
API = "http://127.0.0.1:8766/"
RATE, TONE = 44100, 1000

os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/tmp/host-dbus.sock"
os.environ["PULSE_SERVER"] = "unix:/tmp/pulse.sock"
os.environ["HA_URL"], os.environ["HA_TOKEN"] = "http://127.0.0.1:8123", "geheim"
os.environ["TRUSTED_PEERS"] = "127.0.0.1"
os.environ["DATA_DIR"] = "/tmp/data"
CHILDREN = []


def spawn(*command, **kwargs):
    process = subprocess.Popen(command, **kwargs)
    CHILDREN.append(process)
    return process


def pulse():
    return spawn(
        "pulseaudio", "-n", "--exit-idle-time=-1", "--disallow-exit", "--log-level=error",
        "-L", "module-native-protocol-unix auth-anonymous=1 socket=/tmp/pulse.sock",
        "-L", "module-always-sink",
    )  # fmt: skip


def bridge():
    return spawn("python3", "-m", "bridge", cwd="/app")


def sinks():
    out = subprocess.run(["pactl", "-f", "json", "list", "sinks"], capture_output=True, text=True)
    return {s["name"]: s["index"] for s in json.loads(out.stdout or "[]")}


def stream_sink():
    out = subprocess.run(
        ["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, text=True
    )
    for stream in json.loads(out.stdout or "[]"):
        if stream["properties"].get("application.name") == f"airplay-{ID}":
            return next((n for n, i in sinks().items() if i == stream["sink"]), None)


def echo_call(method):
    subprocess.run(
        ["dbus-send", f"--bus={os.environ['DBUS_SYSTEM_BUS_ADDRESS']}", "--print-reply",
         "--dest=org.bluez", "/org/bluez/hci0/dev_" + MAC.replace(":", "_"),
         f"org.bluez.Device1.{method}"], check=True, capture_output=True,
    )  # fmt: skip


def playback_status():
    return subprocess.run(
        ["dbus-send", f"--bus={os.environ['DBUS_SYSTEM_BUS_ADDRESS']}", "--print-reply=literal",
         "--dest=org.bluez", "/org/bluez/hci0", "org.bluez.Media1.Status"],
        capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def listening():
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", 5100)) == 0


def idle():
    """Mit AirPlay 2 gibt es den Stream erst ab der ersten Wiedergabe."""
    return listening() if AIRPLAY2 else stream_sink() == "airplay_parking"


def advertised():
    out = subprocess.run(
        ["avahi-browse", "-rtp", "_airplay._tcp"], capture_output=True, text=True, timeout=10,
        env={**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/run/airplay/dbus.sock"},
    ).stdout  # fmt: skip
    return any(line.startswith("=") and ";5100;" in line for line in out.splitlines())


async def until(what, check, timeout=20):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if check():
            print(f"ok   {what} ({time.monotonic() - start:.1f}s)", flush=True)
            return
        await asyncio.sleep(0.2)
    raise AssertionError(f"Zeitüberschreitung: {what}")


def check(what, passed):
    assert passed, what
    print(f"ok   {what}", flush=True)


def tone_share(pcm):
    """Anteil der Energie bei 1 kHz (Goertzel), 1.0 = reiner Ton, 0 = Stille/Rauschen."""
    samples = array.array("h", pcm)[: RATE // 2]
    energy = sum(s * s for s in samples)
    if len(samples) < RATE // 2 or energy / len(samples) < 100:
        return 0.0
    re = sum(s * math.cos(2 * math.pi * TONE * i / RATE) for i, s in enumerate(samples))
    im = sum(s * math.sin(2 * math.pi * TONE * i / RATE) for i, s in enumerate(samples))
    return 2 * (re * re + im * im) / (len(samples) * energy)


async def record(sink):
    process = await asyncio.create_subprocess_exec(
        "parec", f"--device={sink}.monitor", "--format=s16le", f"--rate={RATE}", "--channels=1",
        stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    try:
        return await asyncio.wait_for(process.stdout.readexactly(RATE), 5)
    finally:
        process.kill()
        await process.wait()


async def hears_tone(sink, timeout=10):
    deadline = time.monotonic() + timeout
    share = 0
    while time.monotonic() < deadline:
        share = tone_share(await record(sink))
        if share > 0.95:
            break
    check(f"1-kHz-Ton am Echo gemessen (Reinheit {share:.3f})", share > 0.95)


def alac(pcm):
    """Verpackt PCM (big endian, stereo) als unkomprimierten ALAC-Frame."""
    bits = (0b001 << 20 | 1 << 3 | 1) << 32 | len(pcm) // 4  # Stereo, mit Länge, unkomprimiert
    bits = (bits << len(pcm) * 8 | int.from_bytes(pcm, "big")) << 3 | 0b111
    size = 23 + 32 + len(pcm) * 8 + 3
    padding = -size % 8
    return (bits << padding).to_bytes((size + padding) // 8, "big")


# pyatv sendet rohes PCM, iPhones senden ALAC. Der Test soll sich wie ein iPhone verhalten.
rtsp.ANNOUNCE_PAYLOAD = rtsp.ANNOUNCE_PAYLOAD.replace("L16/44100/2", "AppleLossless")
send_pcm = AirPlayV1.send_audio_packet
AirPlayV1.send_audio_packet = lambda self, transport, header, audio: send_pcm(
    self, transport, header, alac(audio)
)


def volume():
    out = subprocess.run(["pactl", "get-sink-volume", SINK], capture_output=True, text=True).stdout
    return int(out.split("%")[0].split()[-1]) if out else None


SENDER = None


async def airplay(path):
    """Echter AirPlay-Sender."""
    config = AppleTV("127.0.0.1", "Test")
    config.add_service(
        ManualService("test", Protocol.RAOP, 5100, {"et": "0,1", "cn": "0,1", "ss": "16", "sr": "44100", "ch": "2", "tp": "UDP", "md": "0,1,2"})
    )  # fmt: skip
    global SENDER
    atv = SENDER = await pyatv.connect(config, asyncio.get_running_loop())
    try:
        await atv.stream.stream_file(path)
    finally:
        await asyncio.gather(*atv.close())


class FakeHomeAssistant:
    """Beantwortet die drei Anfragen, die die App stellt."""

    def __init__(self):
        self.volumes = []
        self.state = "idle"
        self.volume = 70

    async def start(self):
        app = web.Application()
        app.add_routes([
            web.post("/api/template", self.template),
            web.get("/api/states/media_player.kueche", self.get_state),
            web.post("/api/services/media_player/volume_set", self.volume_set),
        ])  # fmt: skip
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 8123).start()

    async def template(self, request):
        assert request.headers["Authorization"] == "Bearer geheim"
        return web.Response(text='[{"id": "media_player.kueche", "name": "Echo Küche"}]')

    async def get_state(self, _):
        return web.json_response({"state": self.state, "attributes": {"volume_level": self.volume / 100}})

    async def volume_set(self, request):
        body = await request.json()
        assert body["entity_id"] == "media_player.kueche"
        self.volume = round(body["volume_level"] * 100)
        self.volumes.append(self.volume)
        return web.json_response([])


async def main():
    home = FakeHomeAssistant()
    await home.start()
    data = Path(os.environ["DATA_DIR"])
    data.mkdir()
    (data / "options.json").write_text('{"disconnect_after": 4}')
    with wave.open("/tmp/tone.wav", "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(RATE)
        tone = [int(12000 * math.sin(2 * math.pi * TONE * i / RATE)) for i in range(RATE)]
        out.writeframes(array.array("h", [s for v in tone for s in (v, v)]).tobytes() * 60)

    Path("/tmp/dbus.conf").write_text(
        '<busconfig><listen>unix:path=/tmp/host-dbus.sock</listen><auth>EXTERNAL</auth>'
        '<policy context="default"><allow user="*"/><allow own="*"/>'
        '<allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>'
    )
    spawn("dbus-daemon", "--config-file=/tmp/dbus.conf", "--nofork", "--nopidfile")
    audio = pulse()
    await until("PulseAudio läuft", sinks)
    spawn(sys.executable, "/tests/fake_bluez.py")
    app = bridge()

    async with aiohttp.ClientSession(API) as http:

        async def call(method, path, body=None, status=200):
            async with http.request(method, path, json=body) as response:
                text = await response.text()
                assert response.status == status, f"{method} {path}: {response.status} {text}"
                return json.loads(text) if "json" in response.content_type else text

        await until("Park-Ausgang angelegt", lambda: "airplay_parking" in sinks())
        check("Oberfläche wird ausgeliefert", "<title>" in await call("GET", "/"))

        found = await call("POST", "/api/scan")
        check("Suche findet den Echo", found == [{"mac": MAC, "name": "Echo-TEST"}])
        await call("POST", "/api/speakers", {"mac": MAC, "name": " "}, status=400)
        await call("POST", "/api/speakers", {"mac": MAC, "name": 'Küche "Süd"'})
        await until("Empfänger wartet stumm", idle)
        if AIRPLAY2:
            await call("PATCH", f"/api/speakers/{ID}", {"airplay2": True, "delay_ms": 5000})
            await until("Als AirPlay-2-Lautsprecher im Netz angekündigt", advertised, 25)
            state = (await call("GET", "/api/speakers"))["speakers"][0]
            check("Versatz wird begrenzt", state["airplay2"] and state["delay_ms"] == 1000)
        check("Echo bleibt im Leerlauf getrennt", SINK not in sinks())

        await call("POST", f"/api/speakers/{ID}/test")
        check("Testton gespielt, Echo noch verbunden", SINK in sinks())
        await until("Echo nach Testton getrennt", lambda: SINK not in sinks())

        echo_call("Grab")
        sender = asyncio.create_task(airplay("/tmp/tone.wav"))
        await until("Falsch herum verbundenen Echo umgedreht", lambda: stream_sink() == SINK)
        await hears_tone(SINK)
        state = (await call("GET", "/api/speakers"))["speakers"][0]
        check("Status zeigt Wiedergabe", state["playing"] and state["connected"])

        await until("Echo erfährt, dass Musik läuft", lambda: playback_status() == "Playing", 5)
        await SENDER.audio.set_volume(50)
        await until("Regler am Sender stellt den Echo", lambda: volume() == 50, 5)
        echo_call("Disconnect")
        await until("Nach Verbindungsabbruch neu verbunden", lambda: stream_sink() == SINK)
        await hears_tone(SINK)

        check("Lautstärke nach neuem Verbinden erhalten", volume() == 50)

        check("Echos aus Home Assistant gelistet", (await call("GET", "/api/echos"))[0]["name"] == "Echo Küche")
        await call("PATCH", f"/api/speakers/{ID}", {"volume_entity": "light.x"}, status=400)
        await call("PATCH", f"/api/speakers/{ID}", {"volume_entity": "media_player.kueche"})
        await until("Echo übernimmt die Lautstärke, Ton geht voll raus", lambda: volume() == 100, 5)
        check("Echo selbst steht auf 50 %", home.volumes == [50])
        for step in (45, 40, 35, 30):
            await SENDER.audio.set_volume(step)
        await until("Regler stellt den echten Echo", lambda: home.volumes[-1] == 30, 5)
        check(f"Schnelles Schieben gebündelt ({len(home.volumes) - 1} Anfragen)", len(home.volumes) <= 3)
        check("Ton bleibt dabei unverändert", volume() == 100)
        await SENDER.audio.set_volume(0)
        await until("Stumm schaltet nur den Ton stumm", lambda: volume() == 0, 5)
        check("Alexa bleibt hörbar", home.volumes[-1] == 30)
        home.state = "unavailable"
        await SENDER.audio.set_volume(40)
        await until("Ohne Home Assistant regelt wieder der Ton", lambda: volume() == 40, 5)
        state = (await call("GET", "/api/speakers"))["speakers"][0]
        check("Oberfläche zeigt den Grund", "nicht verfügbar" in state["volume_error"])
        home.state = "idle"
        check("Während der Musik bleibt die Lautstärke vom iPhone", home.volume == 30)
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)
        await until("Alte Lautstärke des Echos wiederhergestellt", lambda: home.volume == 70, 8)
        check("Echo dabei noch verbunden", SINK in sinks())
        await until("Echo nach Wiedergabeende getrennt", lambda: SINK not in sinks())
        check("Echo erfährt das Ende", playback_status() == "Paused")
        await until("Stream wieder geparkt", lambda: stream_sink() == "airplay_parking")

        audio.terminate()
        audio.wait()
        audio = pulse()
        await until("Neustart von PulseAudio überstanden", idle, 40)
        if AIRPLAY2:
            await until("Alter Empfänger beendet", lambda: not listening())
            await until("Neuer Empfänger bereit", listening)
            sender = asyncio.create_task(airplay("/tmp/tone.wav"))
            await until("Danach wieder verbunden", lambda: stream_sink() == SINK)
            await hears_tone(SINK)
            await until("Neue Wiedergabe stellt den Echo wieder", lambda: home.volume != 70, 5)
            await call("PATCH", f"/api/speakers/{ID}", {"name": "Bad"})
            await until("Auch nach Abbruch des Empfängers zurückgesetzt", lambda: home.volume == 70, 5)
        else:
            await call("PATCH", f"/api/speakers/{ID}", {"name": "Bad"})
            await until("Umbenannter Empfänger bereit", idle, 25)
            sender = asyncio.create_task(airplay("/tmp/tone.wav"))
            await until("Neue Wiedergabe stellt den Echo wieder", lambda: home.volume != 70, 15)

        app.send_signal(signal.SIGTERM)
        # Nicht blockieren, das nachgebaute Home Assistant läuft in diesem Prozess.
        check("Sauber beendet", await asyncio.to_thread(app.wait, 15) == 0)
        check("Auch beim Beenden zurückgesetzt", home.volume == 70)
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)
        app = bridge()
        await until("Nach Neustart wieder bereit", idle)
        state = await call("GET", "/api/speakers")
        check("Lautsprecher und Name gespeichert", state["speakers"][0]["name"] == "Bad")

        await call("DELETE", f"/api/speakers/{ID}")
        check("Entfernt", (await call("GET", "/api/speakers"))["speakers"] == [])
        await until("Empfänger beendet", lambda: stream_sink() is None and not listening())
    print("ALLES OK")


try:
    asyncio.run(asyncio.wait_for(main(), 120))
finally:
    for child in reversed(CHILDREN):
        child.terminate()
