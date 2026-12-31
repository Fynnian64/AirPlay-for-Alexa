"""Kleiner BlueZ-Client: suchen, koppeln, verbinden, trennen."""

import asyncio
import logging
from dataclasses import dataclass

from dbus_fast import BusType, DBusError, Message, MessageType, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method

log = logging.getLogger(__name__)

A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
AGENT_PATH = "/airplay_for_alexa/agent"
PLAYER_PATH = "/airplay_for_alexa/player"

FRIENDLY = {
    "org.bluez.Error.AuthenticationFailed": "Kopplung abgelehnt. Ist der Echo im Kopplungsmodus?",
    "org.bluez.Error.AuthenticationTimeout": "Der Echo hat nicht auf die Kopplung reagiert.",
    "org.bluez.Error.ConnectionAttemptFailed": "Echo nicht erreichbar. Ist er in Reichweite?",
    "br-connection-profile-unavailable": "Das Audiosystem bietet kein Bluetooth-Audio an.",
    "br-connection-create-socket": "Der Echo hat die Audioverbindung abgelehnt.",
    "br-connection-unknown": "Der Echo hat die Audioverbindung abgelehnt.",
    "br-connection-busy": "Der Bluetooth-Dienst hängt. Bitte das Gerät (oder den Dienst) neu starten.",
    "br-connection-page-timeout": "Echo nicht erreichbar. Ist er in Reichweite?",
}


class BluetoothError(Exception):
    def __init__(self, text: str, code: str = "") -> None:
        super().__init__(text)
        self.code = code


@dataclass
class Device:
    path: str
    mac: str
    name: str
    paired: bool
    connected: bool
    is_speaker: bool
    reversed: bool  # der Echo spielt auf uns, statt wir auf ihm

    @property
    def is_echo(self) -> bool:
        return "echo" in self.name.lower()


class _Agent(ServiceInterface):
    """Bestätigt nur Kopplungen, die wir gerade selbst angestoßen haben."""

    def __init__(self) -> None:
        super().__init__("org.bluez.Agent1")

    @method()
    def Release(self):
        pass

    @method()
    def Cancel(self):
        pass

    @method()
    def RequestConfirmation(self, device: "o", passkey: "u"):
        pass

    @method()
    def RequestAuthorization(self, device: "o"):
        pass

    @method()
    def AuthorizeService(self, device: "o", uuid: "s"):
        # Echos wollen uns nach dem Koppeln sofort als ihren Lautsprecher benutzen.
        raise DBusError("org.bluez.Error.Rejected", "Nur ausgehende Verbindungen")


class _Player(ServiceInterface):
    """Meldet dem Echo über AVRCP, dass wir abspielen. Ohne das bleiben manche Echos stumm."""

    def __init__(self) -> None:
        super().__init__("org.mpris.MediaPlayer2.Player")
        self.playing = False

    def update(self, playing: bool) -> None:
        self.playing = playing
        self.emit_properties_changed({"PlaybackStatus": self.PlaybackStatus})

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> "s":
        return "Playing" if self.playing else "Paused"

    @method()
    def Play(self):
        pass

    @method()
    def Pause(self):
        pass

    @method()
    def Stop(self):
        pass

    @method()
    def Next(self):
        pass

    @method()
    def Previous(self):
        pass


class Bluetooth:
    def __init__(self, adapter: str | None = None) -> None:
        self._wanted = adapter
        self._bus: MessageBus | None = None
        self._bus_lock = asyncio.Lock()
        self._pair_lock = asyncio.Lock()
        self._player = _Player()

    async def _call(
        self, path: str, interface: str, member: str, signature: str = "", *body, timeout: float = 10
    ):
        async with self._bus_lock:
            if self._bus is None or not self._bus.connected:
                try:
                    self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
                except Exception as err:
                    raise BluetoothError(f"Kein Zugriff auf D-Bus: {err}") from err
                self._bus.export(AGENT_PATH, _Agent())
                self._bus.export(PLAYER_PATH, self._player)
            bus = self._bus
        message = Message(
            destination="org.bluez",
            path=path,
            interface=interface,
            member=member,
            signature=signature,
            body=list(body),
        )
        try:
            reply = await asyncio.wait_for(bus.call(message), timeout)
        except TimeoutError:
            raise BluetoothError("Bluetooth antwortet nicht.") from None
        except (EOFError, OSError) as err:
            raise BluetoothError(f"D-Bus-Verbindung verloren: {err}") from err
        if reply.message_type is MessageType.ERROR:
            detail = str(reply.body[0]) if reply.body else ""
            log.debug("%s: %s %s", member, reply.error_name, detail)
            raise BluetoothError(
                FRIENDLY.get(detail) or FRIENDLY.get(reply.error_name) or detail or reply.error_name,
                reply.error_name,
            )
        return reply.body[0] if reply.body else None

    async def _objects(self) -> tuple[str, list[Device]]:
        """Liefert den Adapterpfad und alle Geräte, die er kennt."""
        tree = await self._call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
        adapters = sorted(path for path, ifaces in tree.items() if "org.bluez.Adapter1" in ifaces)
        adapter = next(
            (a for a in adapters if not self._wanted or a.endswith(f"/{self._wanted}")), None
        )
        if not adapter:
            raise BluetoothError(f"Kein Bluetooth-Adapter gefunden ({self._wanted or 'hci*'}).")
        if not tree[adapter]["org.bluez.Adapter1"]["Powered"].value:
            await self._set(adapter, "org.bluez.Adapter1", "Powered", Variant("b", True))

        # Ein Transport trägt die Rolle unserer Seite: Sind wir die Senke, läuft er falsch herum.
        reversed_paths = [
            path
            for path, ifaces in tree.items()
            if "org.bluez.MediaTransport1" in ifaces
            and ifaces["org.bluez.MediaTransport1"]["UUID"].value.lower() == A2DP_SINK
        ]
        devices = []
        for path, ifaces in tree.items():
            if not path.startswith(adapter + "/") or "org.bluez.Device1" not in ifaces:
                continue
            props = {key: variant.value for key, variant in ifaces["org.bluez.Device1"].items()}
            major_class = props.get("Class", 0) >> 8 & 0x1F
            devices.append(
                Device(
                    path=path,
                    mac=props["Address"],
                    name=props.get("Alias") or props["Address"],
                    paired=props.get("Paired", False),
                    connected=props.get("Connected", False),
                    is_speaker=A2DP_SINK in props.get("UUIDs", []) or major_class == 4,
                    reversed=any(p.startswith(path + "/") for p in reversed_paths),
                )
            )
        return adapter, devices

    async def _set(self, path: str, interface: str, name: str, value: Variant) -> None:
        await self._call(
            path, "org.freedesktop.DBus.Properties", "Set", "ssv", interface, name, value
        )

    async def _device(self, mac: str) -> Device:
        _, devices = await self._objects()
        for device in devices:
            if device.mac == mac:
                return device
        raise BluetoothError("Gerät nicht gefunden. Bitte erneut suchen.")

    async def scan(self, seconds: float = 12) -> list[Device]:
        adapter, _ = await self._objects()
        await self._call(
            adapter,
            "org.bluez.Adapter1",
            "SetDiscoveryFilter",
            "a{sv}",
            {"Transport": Variant("s", "bredr")},
        )
        await self._call(adapter, "org.bluez.Adapter1", "StartDiscovery")
        try:
            await asyncio.sleep(seconds)
            _, devices = await self._objects()
        finally:
            try:
                await self._call(adapter, "org.bluez.Adapter1", "StopDiscovery")
            except BluetoothError as err:
                log.warning("Suche ließ sich nicht beenden: %s", err)
        found = [d for d in devices if d.is_speaker or d.is_echo]
        return sorted(found, key=lambda d: (not d.is_echo, d.name.lower()))

    async def pair(self, mac: str) -> None:
        device = await self._device(mac)
        if not device.paired:
            async with self._pair_lock:
                manager = ("/org/bluez", "org.bluez.AgentManager1")
                await self._call(*manager, "RegisterAgent", "os", AGENT_PATH, "NoInputNoOutput")
                try:
                    await self._call(device.path, "org.bluez.Device1", "Pair", timeout=40)
                finally:
                    await self._call(*manager, "UnregisterAgent", "o", AGENT_PATH)
        await self._refuse_incoming(device)
        await self.disconnect(mac)

    async def _refuse_incoming(self, device: Device) -> None:
        """Nicht vertrauenswürdige Geräte dürfen sich nicht von sich aus als Tonquelle verbinden."""
        await self._set(device.path, "org.bluez.Device1", "Trusted", Variant("b", False))

    async def set_playing(self, playing: bool) -> None:
        """Bei „True“ wird immer gemeldet, auch wenn es schon galt: der Echo kann neu sein."""
        if playing:
            adapter, _ = await self._objects()
            properties = {"PlaybackStatus": Variant("s", self._player.PlaybackStatus)}
            try:
                await self._call(
                    adapter, "org.bluez.Media1", "RegisterPlayer", "oa{sv}", PLAYER_PATH, properties
                )
            except BluetoothError as err:
                if err.code != "org.bluez.Error.AlreadyExists":
                    raise
            self._player.update(False)
        if self._bus:
            self._player.update(playing)

    async def connect(self, mac: str) -> bool:
        """Verbindet den Echo als Lautsprecher. True, wenn die Verbindung neu ist."""
        device = await self._device(mac)
        was_connected = device.connected and not device.reversed
        await self._refuse_incoming(device)
        if device.reversed:
            log.info("%s: Verbindung läuft falsch herum, verbinde neu", device.name)
            await self.disconnect(mac)
        try:
            await self._connect_profile(device)
        except BluetoothError:
            # Steht die Funkverbindung, hängt nur der Audioteil: einmal sauber neu aufbauen.
            if not (await self._device(mac)).connected:
                raise
            await self.disconnect(mac)
            await self._connect_profile(device)
        return not was_connected

    async def _connect_profile(self, device: Device) -> None:
        # Gezielt nur A2DP-Sink: Connect() könnte den Rechner auch zum Lautsprecher des Echos machen.
        await self._call(
            device.path, "org.bluez.Device1", "ConnectProfile", "s", A2DP_SINK, timeout=25
        )

    async def disconnect(self, mac: str) -> None:
        device = await self._device(mac)
        if not device.connected:
            return
        await self._call(device.path, "org.bluez.Device1", "Disconnect")
        for _ in range(25):
            if not (await self._device(mac)).connected:
                break
            await asyncio.sleep(0.2)
        await asyncio.sleep(1)  # der Echo braucht einen Moment, bis er wieder annimmt

    async def forget(self, mac: str) -> None:
        adapter, devices = await self._objects()
        for device in devices:
            if device.mac == mac:
                await self._call(adapter, "org.bluez.Adapter1", "RemoveDevice", "o", device.path)
