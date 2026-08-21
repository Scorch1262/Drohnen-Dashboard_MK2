# DroneWatch

![Bild2](Bild2.JPG)

Funktioniert für C1 Klassifizierte Laptops

Getestet mit:
  - DJI Mini 4 Pro (C1)
  - DJI Air 3

![Bild1](Bild1.png)

![Verkabelung](verkabelung.PNG)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Remote-ID (ASTM F3411-22a / OpenDroneID) & ADS-B Intelligence System**

Empfängt und dekodiert Remote-ID Signale von Drohnen via **Wi-Fi Beacon**
und **Bluetooth 4/5 Long Range**, kombiniert mit öffentlichen **ADS-B
Daten** – alles auf einer Echtzeit-Karte im Browser.

---

## Schnellstart

Siehe [ANLEITUNG.md](ANLEITUNG.md) für die vollständige Installation
(inkl. Autostart-Einrichtung auf dem Raspberry Pi).

```bash
python main.py
```

Browser öffnen: `http://<IP-des-Geräts>:8080`

---

## Features

- **Remote-ID Empfang** – Wi-Fi Beacon (ASTM/OpenDroneID) + Bluetooth 4 /
  Bluetooth 5 Long Range
- **DJI-DroneID** – zusätzliche, empirisch entschlüsselte Kennungen
  (Seriennummer, Betreiber-ID, Position) aus dem proprietären DJI-
  Datenblock
- **Vollständige Dekodierung** – UAS-ID, UA-Typ, GPS, Heading, Höhe, Speed,
  V-Speed
- **Piloten-Standort** – aus Remote-ID System-Message auf Karte angezeigt
- **Flugrichtung** – Richtungspfeil auf jedem Drohnen-Marker
- **ADS-B Integration** – OpenSky Network API oder lokaler RTL-SDR Receiver
- **Offline-Karte** – volle Detailtiefe via MBTiles, automatischer Fallback
  ohne Internetverbindung
- **Akustische Warnung** – GPIO-Buzzer am Raspberry Pi bei neuer Drohne
- **Echtzeit-Karte** – WebSocket-Updates, Flugpfad-Trails, Layer-Toggle
- **Demo-Modus** – simulierte Drohnen wenn kein RF-Modul verfügbar

---

## Projektstruktur

```
dronewatch/
├── deploy/                 ← systemd-Autostart, Versions-Deployment,
│                              Offline-Karten-Generator
├── templates/
│   └── index.html          ← Weboberfläche
├── static/                 ← Statische Dateien (Vendor-JS, Offline-Karte)
├── main.py                 ← Hauptprogramm
├── config.yaml             ← Konfiguration
├── requirements.txt        ← Python-Abhängigkeiten
├── test_linux_wifi_parser.py ← Testsuite
└── ANLEITUNG.md            ← Detaillierte Anleitung
```

---

## Lizenz

MIT – siehe [LICENSE](LICENSE)
