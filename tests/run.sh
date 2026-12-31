#!/bin/sh
# Baut das Add-on und testet den ganzen Weg AirPlay -> Bluetooth-Ausgang im Container.
# Ohne Netzwerk, im LAN taucht dabei nichts auf.
set -e
cd "$(dirname "$0")/.."
docker build --network host -t airplay-for-alexa airplay_for_alexa
docker build --network host -t airplay-for-alexa-test tests
# Beide Betriebsarten gleichzeitig, jede in ihrem eigenen Container.
docker run --rm --network none airplay-for-alexa-test /venv/bin/python /tests/e2e.py airplay2 &
docker run --rm --network none airplay-for-alexa-test
wait $!
