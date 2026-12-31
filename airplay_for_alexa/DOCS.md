# AirPlay for Alexa

## Voraussetzungen

- Home Assistant OS auf einem Gerät mit Bluetooth (64 Bit)
- Echos in Bluetooth-Reichweite

## Installation

Entweder dieses Repository unter **Einstellungen → Apps → App Store → ⋮ → Repositories** eintragen
oder den Ordner `airplay_for_alexa` nach `/addons` auf dem Home-Assistant-Gerät kopieren.
Danach installieren und starten.

## Echo einrichten

1. Die Oberfläche der App öffnen.
2. Zum Echo sagen: „Alexa, Bluetooth koppeln“.
3. **Echo suchen**, dann **Hinzufügen** und einen Namen vergeben.
4. Mit **Testton** prüfen, ob er zu hören ist.

## Optionen

- **Trennen nach**: So viele Sekunden bleibt der Echo nach der Wiedergabe verbunden.
  Bei jedem neuen Verbinden sagt der Echo an, wer abspielt.
- **Bluetooth-Adapter**: Zum Beispiel `hci1`, falls mehrere vorhanden sind.

## Lautstärke

Der Regler am iPhone macht zunächst nur den gesendeten Ton leiser. Der Echo behält zusätzlich seine
eigene Lautstärke, denn über Bluetooth lässt sie sich zum Beispiel beim Echo Show 5 nicht verstellen.
Ist es zu leise, hilft „Alexa, Lautstärke 6“.

Soll der Regler die echte Lautstärke des Echos stellen, geht das über Home Assistant:

1. Unter **Einstellungen → Geräte & Dienste** die Integration **Alexa Devices** einrichten. Sie braucht
   dein Amazon-Konto mit einer Authenticator-App. Die ältere Integration **Alexa Media Player** geht auch.
2. In der Oberfläche der App bei **Lautstärke stellen an** den passenden Echo auswählen.

Diese Befehle laufen über Amazon, die Musik weiterhin nicht. Auch Alexas Stimme wird dabei lauter und
leiser. Ganz auf null wird nur die Musik stumm, Alexa bleibt hörbar. Ist Amazon nicht erreichbar,
regelt die App wieder den gesendeten Ton. Andersherum geht es nicht: „Alexa, lauter“ bewegt den
Regler am iPhone nicht.

Etwa zehn Sekunden nach dem Ende der Musik stellt die App die Lautstärke wieder her, die der Echo vorher
hatte. Spielst du nach einer Pause weiter, gilt wieder der Stand vom iPhone.

## Multiroom mit AirPlay 2

Mit dem Haken **AirPlay 2 (Multiroom)** lässt sich ein Echo am iPhone zusammen mit anderen
AirPlay-2-Lautsprechern auswählen. Das geht für jeden Echo einzeln.

Der Echo hinkt durch Bluetooth meist etwas hinterher. So gleichst du ihn an:

1. Musik mit klarem Takt auf dem Echo und einem zweiten Lautsprecher abspielen.
2. **Echo früher abspielen** nach rechts schieben, bis beide gleichzeitig klingen. Der Regler wirkt
   sofort, kurze Aussetzer beim Verstellen sind normal.

Der Regler hilft auch ohne Multiroom, falls der Ton bei Videos hinterherhinkt. AirPlay 2 braucht die
UDP-Ports 319 und 320. Das erste Installieren dauert auf einem Raspberry Pi länger, weil der
Empfänger dort übersetzt wird.

## Grenzen

- AirPlay 2 ist inoffiziell nachgebaut, ein iOS-Update kann es stören. Dann hilft es, den Haken zu
  entfernen: Klassisches AirPlay läuft unabhängig davon.
- Bluetooth schafft meist nur ein bis zwei Echos gleichzeitig pro Adapter.
- Multiroom-Gruppen aus der Alexa-App lassen sich nicht als Ganzes ansprechen.

## Wenn etwas nicht klappt

- **Ton stottert:** Nutzt Home Assistant denselben Adapter für Bluetooth-Sensoren, stören sich beide.
  Ein eigener USB-Bluetooth-Stick für diese App hilft.
- **„Das Audiosystem bietet kein Bluetooth-Audio an“:** Home Assistant neu starten.
- **„Kein Zugriff auf D-Bus“:** Vermutlich blockiert AppArmor den Zugriff. Zum Eingrenzen den Ordner
  nach `/addons` kopieren, in `config.yaml` die Zeile `apparmor: false` ergänzen und neu installieren.
- **Echo steht doppelt in der AirPlay-Liste:** Nach dem Wechsel zwischen AirPlay 1 und 2 merkt sich das
  iPhone manchmal noch den alten Eintrag. Flugmodus kurz ein- und ausschalten hilft meist.
- **Die ersten Sekunden fehlen:** Der Echo braucht zum Verbinden zu lange. Ein höherer Wert bei
  „Trennen nach“ hilft zwischen zwei Wiedergaben.
