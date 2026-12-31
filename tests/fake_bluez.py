"""Nachgebautes BlueZ mit einem Echo. Verbinden legt einen Ausgang in PulseAudio an, wie in echt."""

import asyncio
import subprocess

from dbus_fast import BusType, DBusError, Message, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method

MAC = "AA:BB:CC:DD:EE:FF"
SINK = f"bluez_sink.{MAC.replace(':', '_')}.a2dp_sink"
PATH = "/org/bluez/hci0/dev_" + MAC.replace(":", "_")


class Adapter(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.Adapter1")
        self.powered = False

    @dbus_property()
    def Powered(self) -> "b":
        return self.powered

    @Powered.setter
    def Powered(self, value: "b"):
        self.powered = value

    @method()
    def SetDiscoveryFilter(self, properties: "a{sv}"):
        pass

    @method()
    def StartDiscovery(self):
        pass

    @method()
    def StopDiscovery(self):
        pass

    @method()
    def RemoveDevice(self, device: "o"):
        pass


class Media(ServiceInterface):
    """Fragt wie ein Echo den angemeldeten Player, ob gerade etwas läuft."""

    def __init__(self, bus):
        super().__init__("org.bluez.Media1")
        self.bus = bus
        self.owner = self.path = None
        bus.add_message_handler(self._remember_owner)

    def _remember_owner(self, message):
        if message.member == "RegisterPlayer":
            self.owner = message.sender

    @method()
    def RegisterPlayer(self, player: "o", properties: "a{sv}"):
        if self.path:
            raise DBusError("org.bluez.Error.AlreadyExists", "Already Exists")
        self.path = player

    @method()
    async def Status(self) -> "s":
        """Nur für den Test."""
        if not self.path:
            return "kein Player"
        reply = await self.bus.call(
            Message(
                destination=self.owner,
                path=self.path,
                interface="org.freedesktop.DBus.Properties",
                member="Get",
                signature="ss",
                body=["org.mpris.MediaPlayer2.Player", "PlaybackStatus"],
            )
        )
        return reply.body[0].value


class AgentManager(ServiceInterface):
    registered = False

    def __init__(self):
        super().__init__("org.bluez.AgentManager1")

    @method()
    def RegisterAgent(self, agent: "o", capability: "s"):
        AgentManager.registered = True

    @method()
    def UnregisterAgent(self, agent: "o"):
        AgentManager.registered = False


class ReversedTransport(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.MediaTransport1")

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return "0000110b-0000-1000-8000-00805f9b34fb"


class Echo(ServiceInterface):
    """Verhält sich wie ein Echo Show 5: spielt nach dem Koppeln erst einmal auf uns."""

    def __init__(self, bus):
        super().__init__("org.bluez.Device1")
        self.bus = bus
        self.reversed = False
        self.paired = self.trusted = self.connected = False
        self.module = None

    @dbus_property(access=PropertyAccess.READ)
    def Address(self) -> "s":
        return MAC

    @dbus_property(access=PropertyAccess.READ)
    def Alias(self) -> "s":
        return "Echo-TEST"

    @dbus_property(access=PropertyAccess.READ)
    def Paired(self) -> "b":
        return self.paired

    @dbus_property(access=PropertyAccess.READ)
    def Connected(self) -> "b":
        return self.connected

    @dbus_property()
    def Trusted(self) -> "b":
        return self.trusted

    @Trusted.setter
    def Trusted(self, value: "b"):
        self.trusted = value

    @method()
    async def Pair(self):
        if not AgentManager.registered:
            raise DBusError("org.bluez.Error.AuthenticationFailed", "no agent")
        self.paired = True
        self._grab()

    def _grab(self):
        if not self.reversed:
            self.bus.export(PATH + "/fd0", ReversedTransport())
        self.reversed = self.connected = True

    @method()
    def Grab(self):
        """Nur für den Test: Echo verbindet sich von sich aus falsch herum."""
        self._grab()

    @method()
    async def ConnectProfile(self, uuid: "s"):
        if not self.paired or self.trusted or not uuid.startswith("0000110b"):
            raise DBusError("org.bluez.Error.Failed", "br-connection-refused")
        if self.reversed:
            raise DBusError("org.bluez.Error.Failed", "br-connection-create-socket")
        await asyncio.sleep(1)
        if not self.connected:
            self.module = subprocess.check_output(
                ["pactl", "load-module", "module-null-sink", f"sink_name={SINK}"], text=True
            ).strip()
        self.connected = True

    @method()
    def Disconnect(self):
        if self.reversed:
            self.bus.unexport(PATH + "/fd0")
            self.reversed = False
        elif self.connected:
            subprocess.run(["pactl", "unload-module", self.module])
        self.connected = False


async def main():
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    bus.export("/org/bluez", AgentManager())
    bus.export("/org/bluez/hci0", Adapter())
    bus.export("/org/bluez/hci0", Media(bus))
    bus.export(PATH, Echo(bus))
    await bus.request_name("org.bluez")
    await asyncio.Event().wait()


asyncio.run(main())
