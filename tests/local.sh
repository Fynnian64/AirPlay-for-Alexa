#!/bin/sh
# Startet die App ohne Home Assistant direkt auf diesem Linux-PC, mit dessen Bluetooth und Audio.
# Oberfläche: http://127.0.0.1:8766 - Beenden mit Strg+C.
set -e
set --
cd "$(dirname "$0")/.."
docker build --network host -q -t airplay-for-alexa airplay_for_alexa

cleanup() {
    # Den stummen Park-Ausgang wieder aus der Lautsprecherliste des PCs nehmen.
    pactl list short modules | grep airplay_parking | cut -f1 | xargs -r -n1 pactl unload-module
}
trap cleanup EXIT
trap 'docker stop airplay-local >/dev/null 2>&1 || true' INT TERM

# Optional: Home Assistant für die Lautstärke, mit HA_URL=... und HA_TOKEN=... in tests/local.env
[ -f tests/local.env ] && set -- --env-file tests/local.env

docker run "$@" --rm --name airplay-local --network host \
    -v airplay-local-data:/data \
    -v /run/dbus:/run/dbus \
    -v "${XDG_RUNTIME_DIR}/pulse/native:/tmp/pulse.sock" \
    -e PULSE_SERVER=unix:/tmp/pulse.sock \
    -e TRUSTED_PEERS=127.0.0.1 \
    airplay-for-alexa &
wait $! || true
wait
