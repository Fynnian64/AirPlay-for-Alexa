# AirPlay for Alexa

> **Hobbyprojekt, per Vibecoding entstanden:** Den Code hat größtenteils eine KI (Claude) geschrieben.
> Er ist nur mit wenigen Geräten getestet. Nutzung auf eigene Gefahr, ohne Garantie und ohne festen Support.

Home-Assistant-App (früher „Add-on“), die Amazon Echos zu AirPlay-Lautsprechern macht.
Ohne Cloud, ohne Alexa-Skill, ohne eigenen Server. Nur wer die echte Lautstärke des Echos vom iPhone aus
stellen will, braucht dafür zusätzlich die Alexa-Integration von Home Assistant.

```
iPhone ──AirPlay──▶ Home Assistant ──Bluetooth──▶ Echo
```

Jeder Echo erscheint als eigener Lautsprecher in der AirPlay-Liste. Wählst du ihn aus, verbindet
sich Home Assistant per Bluetooth mit ihm. Einige Minuten nach dem Ende der Wiedergabe trennt es ihn wieder.

Auf Wunsch spricht ein Echo AirPlay 2 und spielt dann synchron mit anderen Lautsprechern.

Einrichtung und Grenzen: [airplay_for_alexa/DOCS.md](airplay_for_alexa/DOCS.md)

## Aufbau

| Datei in `airplay_for_alexa/bridge/` | Aufgabe |
| --- | --- |
| `speakers.py` | Ablauf: ein Empfänger pro Echo, verbinden, umleiten, trennen |
| `bluetooth.py` | BlueZ über D-Bus |
| `audio.py` | PulseAudio über `pactl` |
| `homeassistant.py` | stellt die Lautstärke des Echos über Home Assistant |
| `process.py` | hält shairport-sync, nqptp, Avahi und D-Bus am Leben |
| `web.py`, `index.html` | Oberfläche und interne Hooks |

shairport-sync öffnet seinen Audiostream nur einmal, ein Echo ist aber nur zeitweise da.
Die Streams liegen deshalb auf einem stummen Ausgang (`airplay_parking`) und werden bei Bedarf auf
den Echo umgehängt. Das geschieht auch nach Verbindungsabbrüchen.

## Test

```bash
./tests/run.sh
```

Schickt in einem Container ohne Netzwerk einen Ton per AirPlay los und misst ihn am Bluetooth-Ausgang.
Bluetooth selbst ist dabei nachgebaut (`tests/fake_bluez.py`).

Mit echtem Echo, aber ohne Home Assistant, direkt auf einem Linux-PC mit Bluetooth:

```bash
./tests/local.sh
```

Danach <http://127.0.0.1:8766> öffnen.

Soll dabei auch die Lautstärke über Home Assistant laufen, vorher `tests/local.env` anlegen:

```
HA_URL=http://homeassistant.local:8123
HA_TOKEN=<langlebiges Zugriffstoken aus deinem Home-Assistant-Profil>
```
