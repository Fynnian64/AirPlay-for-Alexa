"""Oberfläche (über Home Assistant Ingress) und interne Hooks (über Unix-Socket)."""

import logging
from pathlib import Path

from aiohttp import web

from .audio import AudioError
from .bluetooth import BluetoothError
from .homeassistant import HomeAssistantError
from .speakers import Speaker, SpeakerManager

log = logging.getLogger(__name__)
INDEX = Path(__file__).with_name("index.html")


def create_app(manager: SpeakerManager, trusted: set[str]) -> web.Application:
    @web.middleware
    async def guard(request: web.Request, handler):
        # Wegen host_network ist der Port im LAN sichtbar, erlaubt ist nur der Ingress-Proxy.
        if request.remote not in trusted:
            raise web.HTTPForbidden
        try:
            return await handler(request)
        except (BluetoothError, AudioError, HomeAssistantError, ValueError, KeyError) as err:
            log.warning("%s %s: %s", request.method, request.path, err)
            return web.json_response({"error": str(err)}, status=400)

    def speaker(request: web.Request) -> Speaker:
        try:
            return manager.speakers[request.match_info["id"]]
        except KeyError:
            raise web.HTTPNotFound from None

    routes = web.RouteTableDef()

    @routes.get("/")
    async def index(_):
        return web.FileResponse(INDEX, headers={"Cache-Control": "no-cache"})

    @routes.get("/api/speakers")
    async def state(_):
        return web.json_response(
            {
                "speakers": [s.as_dict() for s in manager.speakers.values()],
                "error": manager.audio_error,
            }
        )

    @routes.get("/api/echos")
    async def echos(_):
        """Echos in Home Assistant, null ohne Zugang."""
        available = manager.homeassistant.available
        return web.json_response(await manager.homeassistant.echos() if available else None)

    @routes.post("/api/scan")
    async def scan(_):
        known = {s.mac for s in manager.speakers.values()}
        found = await manager.bluetooth.scan()
        return web.json_response(
            [{"mac": d.mac, "name": d.name} for d in found if d.mac not in known]
        )

    @routes.post("/api/speakers")
    async def add(request):
        body = await request.json()
        await manager.add(str(body["mac"]), str(body["name"]))
        return web.json_response({})

    @routes.patch("/api/speakers/{id}")
    async def update(request):
        await manager.update(speaker(request), await request.json())
        return web.json_response({})

    @routes.delete("/api/speakers/{id}")
    async def remove(request):
        await manager.remove(speaker(request))
        return web.json_response({})

    @routes.post("/api/speakers/{id}/test")
    async def test(request):
        await manager.test(speaker(request))
        return web.json_response({})

    app = web.Application(middlewares=[guard])
    app.add_routes(routes)
    return app


def create_hook_app(manager: SpeakerManager) -> web.Application:
    async def hook(request: web.Request):
        speaker = manager.speakers.get(request.match_info["id"])
        if not speaker:
            raise web.HTTPNotFound
        action = manager.started if request.match_info["event"] == "start" else manager.stopped
        await action(speaker)
        return web.Response()

    async def volume(request: web.Request):
        speaker = manager.speakers.get(request.match_info["id"])
        if not speaker:
            raise web.HTTPNotFound
        await manager.volume_changed(speaker, float(await request.text()))
        return web.Response()

    app = web.Application()
    app.add_routes([web.post("/{id}/volume", volume)])
    app.add_routes([web.post("/{id}/{event:start|stop}", hook)])
    return app
