import asyncio
import json
import logging
import os
import signal
from pathlib import Path

from aiohttp import web

from .bluetooth import Bluetooth
from .homeassistant import HomeAssistant
from .process import Supervised
from .speakers import SpeakerManager
from .web import create_app, create_hook_app

PORT = 8766
INGRESS_PROXY = "172.30.32.2"

# Avahi braucht einen Systembus, darf auf dem des Hosts aber keinen Namen belegen.
# Deshalb bekommt es einen eigenen; nur BlueZ läuft über den Bus des Hosts.
DBUS_CONFIG = """\
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <listen>unix:path={socket}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow user="*"/>
    <allow own="*"/>
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
  </policy>
</busconfig>
"""

AVAHI_CONFIG = """\
[server]
host-name=airplay-for-alexa
deny-interfaces=docker0,hassio
[publish]
publish-workstation=no
publish-hinfo=no
"""


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    data = Path(os.environ.get("DATA_DIR", "/data"))
    run = Path("/run/airplay")
    run.mkdir(parents=True, exist_ok=True)
    options_file = data / "options.json"
    options = json.loads(options_file.read_text()) if options_file.exists() else {}

    bus_socket = run / "dbus.sock"
    bus_socket.unlink(missing_ok=True)
    (run / "dbus.conf").write_text(DBUS_CONFIG.format(socket=bus_socket))
    (run / "avahi.conf").write_text(AVAHI_CONFIG)
    env = {"DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={bus_socket}"}
    services = [
        Supervised("D-Bus", "dbus-daemon", f"--config-file={run}/dbus.conf", "--nofork", "--nopidfile"),
        Supervised(
            "Avahi", "avahi-daemon", "-f", f"{run}/avahi.conf", "--no-drop-root", "--no-chroot",
            "--no-rlimits", env=env,
        ),
    ]  # fmt: skip
    services[0].start()
    while not bus_socket.exists():
        await asyncio.sleep(0.05)
    services[1].start()

    manager = SpeakerManager(
        Bluetooth(options.get("adapter")), HomeAssistant(), options, data, run, env
    )
    manager.load()

    trusted = {INGRESS_PROXY, *os.environ.get("TRUSTED_PEERS", "").split()}
    runners = [
        web.AppRunner(create_app(manager, trusted)),
        web.AppRunner(create_hook_app(manager)),
    ]
    for runner in runners:
        await runner.setup()
    await web.TCPSite(runners[0], port=PORT).start()
    manager.hook_socket.unlink(missing_ok=True)
    await web.UnixSite(runners[1], str(manager.hook_socket)).start()

    loop_task = asyncio.create_task(manager.run_forever())
    stop = asyncio.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, stop.set)
    logging.info("Bereit, %d Lautsprecher eingerichtet", len(manager.speakers))
    await stop.wait()

    loop_task.cancel()
    await manager.close()
    for service in reversed(services):
        await service.stop()
    for runner in runners:
        await runner.cleanup()


asyncio.run(main())
