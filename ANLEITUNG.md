# DroneWatch – Installationsanleitung
## Remote-ID, DroneID & ADS-B Intelligence System

---

## Systemübersicht

DroneWatch empfängt Remote-ID-Signale (ASTM F3411-22a / OpenDroneID) von
Drohnen über **Wi-Fi Beacon** und **Bluetooth 4/5 Long Range**, dekodiert
alle enthaltenen Daten (UAS-ID, Position, Heading, Piloten-Standort,
EU-Klasse usw.) und ergänzt das um zwei weitere Erkennungswege:

- **DJI-DroneID** – ein zusätzlicher, proprietärer Datenblock, den DJI-
  Drohnen neben dem Standard-Remote-ID senden. Enthält u.a. Seriennummer,
  EU-Betreiber-ID und GPS-Position. Die Feldbedeutung wurde empirisch
  ermittelt (keine offizielle Spezifikation verfügbar), ist aber gegen
  reale Testflüge verifiziert.
- **SSID-Heuristik** – erkennt anhand des WLAN-Namens mögliche Drohnen,
  die kein Remote-ID senden (z.B. C0-Klasse-Drohnen ohne Kennzeichnungs-
  pflicht). Reine Namens-Heuristik, kein Nachweis.

Alles wird zusammen mit öffentlichen **ADS-B**- und **Starlink**-Daten
auf einer Echtzeit-Karte im Browser angezeigt.

---

## 1. Benötigte Hardware

| Hardware | Zweck | Hinweise |
|---|---|---|
| WLAN-Adapter | Remote-ID/DroneID über Wi-Fi Beacon | **Windows:** normaler eingebauter Adapter genügt (native WLAN-API). **Linux:** Adapter mit Monitor-Mode-Unterstützung nötig – siehe Abschnitt 1a |
| Bluetooth-Adapter | BT4/BT5 Long Range Remote-ID | Integrierter Adapter oder USB-Dongle. BT5 Long Range benötigt einen BT5.0-fähigen Adapter mit passendem Treiber |
| ADS-B Receiver (optional) | Lokaler ADS-B-Empfang | RTL-SDR-Stick + dump1090/readsb. Alternativ: kostenlose Cloud-APIs (siehe Abschnitt 4) |
| GPIO-Buzzer (optional, nur Pi) | Akustische Warnung bei neuer Drohne | Passiver Buzzer an GPIO22 (physischer Pin 15) – siehe Abschnitt 3c |

### Plattform-Unterschiede bei der Remote-ID-Erkennung

| | Windows | Linux |
|---|---|---|
| Wi-Fi Beacon Methode | ✅ native WLAN-API, keine Zusatzsoftware | ✅ Raw-Socket im Monitor-Mode |
| Admin/Root-Rechte nötig | Nein | Ja (`CAP_NET_RAW`/`CAP_NET_ADMIN` oder `sudo`) |
| Bluetooth LE (BT4/BT5) | ✅ via bleak/WinRT | ✅ via bleak/BlueZ |

**Empfehlung für den produktiven Dauerbetrieb: Raspberry Pi (Linux).**
Der Monitor-Mode-Pfad auf Linux erfasst zuverlässig sowohl Standard-
Remote-ID als auch den DJI-DroneID-Block; unter Windows ist bislang nur
der Standard-Pfad getestet.

### 1a. Linux: Geeigneten WLAN-Adapter finden

Nicht jeder WLAN-Chip unterstützt Monitor-Mode. Vorab prüfen:

```bash
iw list | grep -A15 "Supported interface modes"
# Muss "* monitor" in der Liste enthalten
```

Interne WLAN-Chips (z.B. der eingebaute Broadcom-Chip im Raspberry Pi 5)
unterstützen das häufig **nicht**. In dem Fall wird ein externer
USB-Adapter mit bestätigter Linux-Monitor-Mode-Unterstützung benötigt –
getestet und empfohlen: **Alfa AWUS036ACS** (Chipsatz Realtek RTL8811AU).

#### Treiber-Installation für Alfa AWUS036ACS (RTL8811AU) auf Raspberry Pi OS

Der RTL8811AU-Chipsatz ist nicht als fertiger In-Kernel-Treiber in
Raspberry Pi OS enthalten – einmalige Installation, danach dauerhaft
nutzbar:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y raspberrypi-kernel-headers build-essential dkms git
git clone https://github.com/morrownr/8821au-20210708.git
cd 8821au-20210708
sudo ./install-driver.sh
# Adapter einmal ab- und wieder anstecken, damit der Treiber greift
```

Ein Hilfsskript für den kompletten Vorab-Check liegt unter
`scripts/pi5_preflight.sh` – prüft automatisch alle gefundenen
Interfaces und meldet pro Interface, ob Monitor-Mode unterstützt wird.

---

## 2. Python-Pakete

Die vollständige Liste mit exakt gepinnten Versionen (inkl.
Transitiv-Abhängigkeiten) steht in `requirements.txt`.

### 2a. Installation

```bash
python --version    # 3.10 oder höher erforderlich

python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

pip install -r requirements.txt
```

### 2b. Wichtigste Pakete

| Paket | Funktion |
|---|---|
| flask, flask-socketio | Web-Server + Echtzeit-Updates zur Webseite |
| requests | HTTP-Client für ADS-B-API-Abrufe |
| pyyaml | Liest `config.yaml` |
| bleak | Bluetooth LE (plattformübergreifend) |
| sgp4 | Bahnberechnung für den Starlink-Tracker |
| gpiozero, lgpio | GPIO-Buzzer-Ansteuerung (nur Linux, siehe Abschnitt 3c) |

---

## 3. Manueller Start (Entwicklung/Tests)

```bash
python main.py                       # Standard: Port 8080, alle Scanner aktiv, nur echte Daten
python main.py --port 9090           # anderer Port
python main.py --wifi-iface wlan1    # WLAN-Interface manuell wählen (Linux)
python main.py --no-wifi             # ohne WiFi-Scanner
python main.py --no-bt               # ohne Bluetooth-Scanner
python main.py --no-adsb             # ohne ADS-B
python main.py --no-starlink         # ohne Starlink-Tracker
python main.py --demo                # simulierte Test-Drohnen (siehe unten)
python main.py --debug               # ausführliches Diagnose-Logging
python main.py --version             # Version + geladene Config-Pfade anzeigen, dann beenden
```

Der Browser öffnet sich **nicht** automatisch – Adresse manuell eingeben,
z.B. `http://192.168.1.100:8080`.

### Demo-Modus

DroneWatch zeigt standardmäßig **nur echte** Daten. Simulierte
Test-Drohnen müssen explizit aktiviert werden (`--demo` oder
`demo.enabled: true` in `config.yaml`) – im aktiven Zustand erscheint
eine deutliche `[DEMO-MODUS AKTIV]`-Warnung im Log, damit das nicht
versehentlich im Produktivbetrieb übersehen wird. Sobald echte Signale
empfangen werden, blenden sich simulierte Drohnen automatisch aus.

### 3a. Windows

Wi-Fi-Beacon-Scan (native WLAN-API) und Bluetooth-Scan (WinRT via
`bleak`) laufen **ohne Administratorrechte und ohne Zusatzsoftware**:

```cmd
python main.py
```

### 3b. Linux: Berechtigungen

```bash
# Variante 1: Mit sudo starten (einfachste Lösung)
sudo python main.py

# Variante 2: Gezielte Capabilities statt sudo
sudo setcap cap_net_raw+ep $(which python3)
sudo setcap cap_net_admin+ep $(which iw)    # nötig für Kanal-Hopping
python main.py

# Bluetooth: Nutzer zur bluetooth-Gruppe hinzufügen (einmalig, danach neu einloggen)
sudo usermod -aG bluetooth $USER
```

### Monitor-Mode setzen (Linux, Pflicht für WiFi-Erkennung)

Der Raw-Socket-Scan sieht fremde 802.11-Frames **nur**, wenn das
WLAN-Interface im Monitor-Mode läuft. DroneWatch prüft das selbst und
bricht mit einer klaren Fehlermeldung ab, falls nicht:

```bash
sudo ip link set <interface> down
sudo iw dev <interface> set type monitor
sudo ip link set <interface> up

# Zur Kontrolle:
iw dev <interface> info | grep type   # muss 'monitor' zeigen
```

> **Bei WLAN-basiertem Zugriff (SSH über WLAN):** Wird dasselbe
> Interface, über das die SSH-Verbindung läuft, in den Monitor-Mode
> versetzt, bricht die Verbindung ab. Für diesen Fall ein zweites
> Interface (z.B. externer USB-Adapter) fürs Scanning verwenden, oder
> per LAN-Kabel zugreifen (dann kann das interne WLAN-Interface
> gefahrlos exklusiv fürs Scanning genutzt werden).

**Monitor-Mode geht nach Neustart/Neueinstecken verloren:** Auf
aktuellem Raspberry Pi OS übernimmt NetworkManager WLAN-Interfaces
standardmäßig selbst und setzt den Modus dabei zurück. Dauerhafte
Lösung – das Scan-Interface aus der NetworkManager-Verwaltung nehmen:

```bash
sudo mkdir -p /etc/NetworkManager/conf.d
sudo tee /etc/NetworkManager/conf.d/99-unmanaged-wlan1.conf > /dev/null << 'EOF'
[keyfile]
unmanaged-devices=interface-name:wlan1
EOF
sudo systemctl restart NetworkManager
```

*(Übersteht weiterhin keinen Neustart des Pi selbst, da der Kernel/
Treiber dann neu initialisiert – nach jedem Boot einmalig erneut in
Monitor-Mode setzen, oder die Autostart-Lösung aus Abschnitt 3d nutzen,
die das automatisch erledigt.)*

**Falls das WLAN-Interface trotz korrektem Monitor-Mode nicht
funktioniert:** RF-Kill kann es unabhängig davon blockieren:

```bash
rfkill list
sudo rfkill unblock wifi
```

### 3c. GPIO-Buzzer (akustische Warnung, nur Raspberry Pi)

Ein passiver Buzzer an **GPIO22 (physischer Pin 15)** gibt einen
zweitönigen Warnton aus, sobald DroneWatch eine Drohne erkennt – bei
JEDER Sichtung, nicht nur beim allerersten Mal (auch bereits bekannte
Drohnen lösen bei jedem weiteren Signal erneut einen Ton aus) –
unabhängig davon, ob und mit welchem Gerät gerade die Web-UI angezeigt
wird. Steuerung über `gpiozero.TonalBuzzer` (PWM-Frequenzsteuerung für
echte Tonhöhen).

**Voraussetzung:** Die Pakete `python3-gpiozero` und `python3-lgpio`
über `apt` (nicht über pip – das Kompilieren aus Quellcode braucht
zusätzlich `swig` und die C-Bibliothek `liblgpio`, die auf einem frisch
aufgesetzten Pi i.d.R. fehlen). Wird bei Verwendung von
`deploy/install.sh` bzw. `deploy/deploy_new_version.sh` automatisch
erledigt (inkl. nachträglichem Öffnen des venv für System-Pakete, falls
nötig). Manuell:

```bash
sudo apt install -y python3-gpiozero python3-lgpio
# venv muss System-Pakete sehen können:
python3 -m venv --system-site-packages venv
```

Konfiguration in `config.yaml`:

```yaml
buzzer:
  enabled: true
  gpio_pin: 22
```

Fehlt die Hardware oder läuft der Prozess nicht auf echter Pi-Hardware,
deaktiviert sich die Warnung automatisch (klare Log-Meldung, kein
Absturz) – der Rest von DroneWatch funktioniert davon unabhängig
normal weiter.

### 3d. Autostart & Versionswechsel im Hintergrund (empfohlen für Dauerbetrieb)

Für einen Raspberry Pi, der dauerhaft im Hintergrund laufen und bei
jedem Neustart automatisch wieder starten soll, gibt es ein separates
Deployment-Verfahren unter `deploy/` – persistenter Installationspfad,
gemeinsam genutztes venv, systemd-Autostart und ein Skript für den
Versionswechsel ohne erneutes WLAN-Setup.

**Einmalige Erstinstallation:**

```bash
cd DroneWatch                          # entpackter Ordner mit main.py
sudo bash deploy/install.sh wlan1      # wlan1 = dein Scan-Interface
```

Das Skript erledigt automatisch:
- Kopiert die aktuelle Version nach `/opt/dronewatch/releases/DroneWatch-X.X.X/`
- Legt `/opt/dronewatch/config.yaml`, `known_drones.json` und (falls
  vorhanden) `germany.mbtiles` als **dauerhafte** Dateien an (überleben
  jeden künftigen Versionswechsel)
- Legt ein gemeinsames Python-venv mit Zugriff auf System-Pakete an
  (`--system-site-packages`, nötig für den GPIO-Buzzer, siehe 3c)
- Installiert bei Bedarf `python3-gpiozero`/`python3-lgpio` über apt
- Trägt das Scan-Interface dauerhaft als von NetworkManager ignoriert ein
- Installiert und startet den systemd-Dienst `dronewatch` (läuft
  automatisch bei jedem Boot, startet bei Absturz automatisch neu)

**Wichtige Befehle im laufenden Betrieb:**

```bash
sudo systemctl status dronewatch     # Läuft er gerade?
sudo journalctl -u dronewatch -f     # Live-Log mitlesen
sudo systemctl restart dronewatch    # Neustart erzwingen
```

**Neue Version einspielen** (kein erneutes WLAN-Setup/Capabilities nötig):

```bash
sudo bash /opt/dronewatch/current/deploy/deploy_new_version.sh /pfad/zur/DroneWatch-NEU.zip
```

Verlinkt automatisch die bestehende `config.yaml`/`known_drones.json`/
Offline-Karte in die neue Version (Einstellungen bleiben erhalten),
stellt den `current`-Symlink um und startet den Dienst neu. **Startet
die neue Version nicht sauber, wird automatisch auf die vorherige
Version zurückgerollt.**

**Warum läuft der Autostart-Dienst als root?** Das automatische
WLAN-Setup vor jedem Start braucht ohnehin volle Rechte für Monitor-
Mode/RF-Kill – root vereinfacht das gegenüber einzelnen Capabilities.
Für interaktive manuelle Starts (Abschnitt 3b) bleibt der schlankere
venv+setcap-Weg weiterhin nutzbar, beide Wege schließen sich nicht aus.

**Standard-Funktionsumfang ändern:** Der Autostart-Dienst startet
standardmäßig mit allen Funktionen (WiFi + Bluetooth + ADS-B +
Starlink). Anpassen mit:

```bash
sudo systemctl edit dronewatch --full
# ExecStart=-Zeile um gewünschte Flags ergänzen, speichern
sudo systemctl daemon-reload
sudo systemctl restart dronewatch
```

### 3e. Herunterfahren-Button in der Web-UI

Die Web-Oberfläche hat oben rechts einen Button, der den Host (Pi)
herunterfährt (mit Bestätigungsdialog). Läuft DroneWatch über den
systemd-Autostart-Dienst (als root), funktioniert das ohne weitere
Einrichtung.

**Nur beim manuellen, interaktiven Start** (nicht als root) ist einmalig
eine eng begrenzte, passwortlose sudo-Berechtigung nötig – bewusst NUR
für den `shutdown`-Befehl:

```bash
echo "$USER ALL=(ALL) NOPASSWD: /sbin/shutdown, /usr/sbin/shutdown" | \
  sudo tee /etc/sudoers.d/dronewatch-shutdown
sudo chmod 440 /etc/sudoers.d/dronewatch-shutdown
```

Ohne diese Berechtigung liefert der Button eine klare Fehlermeldung
statt an einem Passwort-Prompt hängen zu bleiben.

### 3f. Eigenes WLAN mit Web-UI-Zugriff (Hotspot über eingebautes WLAN)

Für Zugriff auf die Web-UI ohne bestehendes Netzwerk kann das
**eingebaute** WLAN-Modul des Pi (nicht der Scan-Adapter!) als
eigenständiger Access Point mit eigenem DHCP eingerichtet werden – über
NetworkManager, komplett unabhängig vom LAN-Interface und vom
Scan-Adapter.

```bash
# AP-Fähigkeit des eingebauten Chips prüfen (nicht zu verwechseln mit
# Monitor-Mode-Unterstützung – eine andere Fähigkeit):
iw list | grep -A15 "Supported interface modes"   # muss "* AP" enthalten

# Falls WLAN global deaktiviert ist:
nmcli radio wifi
sudo nmcli radio wifi on

# Hotspot-Profil anlegen:
sudo nmcli connection add type wifi ifname wlan0 con-name DroneWatch-Hotspot \
  autoconnect yes ssid DroneWatch
sudo nmcli connection modify DroneWatch-Hotspot 802-11-wireless.mode ap
sudo nmcli connection modify DroneWatch-Hotspot 802-11-wireless.band bg
sudo nmcli connection modify DroneWatch-Hotspot ipv4.method shared
sudo nmcli connection modify DroneWatch-Hotspot wifi-sec.key-mgmt wpa-psk
sudo nmcli connection modify DroneWatch-Hotspot wifi-sec.psk "SicheresPasswort123"
sudo nmcli connection up DroneWatch-Hotspot
```

`ipv4.method shared` richtet einen eigenen, in sich geschlossenen
DHCP-Server nur für dieses Interface ein (üblicherweise `10.42.0.1`) –
strukturell getrennt von LAN (`eth0`, unverändert per Router-DHCP
erreichbar) und vom Scan-Adapter (bleibt `unmanaged`, siehe oben).
`autoconnect yes` sorgt für automatischen Neustart des Hotspots bei
jedem Boot. Web-UI danach erreichbar unter `http://10.42.0.1:8080`.

**Hinweis:** Der Hotspot hat i.d.R. keine eigene Internet-Route – für
darüber verbundene Geräte greift automatisch die Offline-Karte
(Abschnitt 3g), sobald online nicht erreichbar ist.

### 3g. Offline-Karte in voller Detailtiefe (optional)

Standardmäßig zeigt DroneWatch bei fehlender Internetverbindung nur
vereinfachte Bundesländer-Umrisse als Fallback. Für eine Offline-Karte
mit dem **gleichen Detailgrad wie online** lässt sich einmalig ein
Kachel-Paket erzeugen – DroneWatch selbst lädt keine Kartenkacheln in
großem Stil automatisiert herunter (Nutzungsbedingungen der
Kachel-Anbieter erlauben kein automatisiertes Massen-Herunterladen).

**Läuft auf dem Mac/PC (nicht auf dem Pi)** – braucht mehr Rechenleistung/
Speicher, als ein Pi bietet. Voraussetzung: Docker Desktop mit
mindestens 4–8 GB zugewiesenem RAM.

```bash
cd DroneWatch/deploy
bash download_offline_map.sh              # Standard: 4000 MB Limit, Region NRW
# bash download_offline_map.sh 2000        # anderes Größenlimit (MB)
```

Zielregion ist standardmäßig Nordrhein-Westfalen (nicht ganz
Deutschland – für gängige SD-Kartengrößen auf dem Pi zu groß). Innerhalb
des Größenlimits ermittelt das Skript automatisch die höchstmögliche
Zoomstufe, die noch lückenlos hineinpasst. Realistischer Zeitaufwand:
Datenimport 20–90 Minuten, Kachel-Rendering je nach erreichter Zoomstufe
bis zu mehrere Stunden (läuft automatisch bis zum Limit).

Ergebnis-Datei auf den Pi übertragen:

```bash
scp dronewatch-offline-map/nrw.mbtiles pi@<PI-IP>:~/
ssh pi@<PI-IP>
sudo mkdir -p /opt/dronewatch/offline_tiles
sudo mv ~/nrw.mbtiles /opt/dronewatch/germany.mbtiles
sudo ln -sf /opt/dronewatch/germany.mbtiles /opt/dronewatch/current/offline_tiles/germany.mbtiles
sudo systemctl restart dronewatch
```

*(Dateiname `germany.mbtiles` bleibt aus historischen Gründen bestehen –
DroneWatch prüft nur, ob die Datei existiert, nicht ihren Namen. Für
eine andere Region: `deploy/build_mbtiles.py --help`.)*

Läuft DroneWatch nicht über systemd, reicht es, die Datei nach
`DroneWatch/offline_tiles/germany.mbtiles` zu kopieren. Die Web-UI
erkennt automatisch, welche Karte verfügbar ist, und schaltet bei
fehlender Internetverbindung automatisch um – ohne manuelles Zutun.

---

## 4. ADS-B Konfiguration

Umschaltbar über `adsb.provider` in `config.yaml`.

### Option A: Community-Anbieter ohne Account (Standard, empfohlen)

```yaml
adsb:
  provider: "adsbfi"          # oder: "airplaneslive" / "adsblol"
  radius_nm: 30
```

| Provider-Wert | Dienst |
|---|---|
| `adsbfi` | adsb.fi |
| `airplaneslive` | airplanes.live |
| `adsblol` | adsb.lol |

Drittanbieter-Dienste, keine Garantie auf Verfügbarkeit – bei
dauerhaften Fehlern einfach einen anderen aus der Liste probieren.

### Option B: OpenSky Network (mit optionalem Account)

```yaml
adsb:
  provider: "opensky"
  radius_deg: 0.5
```

Anonyme Zugriffe werden aktuell stark limitiert (häufig HTTP 429). Für
höheres Limit kostenlosen Account anlegen auf opensky-network.org:

```yaml
adsb:
  provider: "opensky"
  opensky:
    username: "dein-username"
    password: "dein-passwort"
```

### Option C: Lokaler ADS-B Receiver (RTL-SDR + dump1090)

Hat immer Vorrang vor `provider`, wenn aktiviert:

```bash
# Linux:
sudo apt install dump1090-fa
sudo systemctl start dump1090-fa

# Windows: dump1090.exe von https://github.com/flightaware/dump1090
dump1090.exe --interactive --net
```

```yaml
adsb:
  local_receiver:
    enabled: true
    host: "localhost"
    port: 8080
    endpoint: "/data/aircraft.json"
```

---

## 5. Starlink-Satelliten-Tracker

Zeigt Live-Positionen von Starlink-Satelliten, berechnet aus
öffentlichen Bahnelementen (TLE) via SGP4-Modell – kein Account nötig.

```yaml
starlink:
  enabled: true
  tle_refresh_hours: 6
  position_update_sec: 5
  max_displayed: 300
```

Bahnelemente kommen standardmäßig von CelesTrak (begrenzt Anfragen pro
IP recht streng). Alternative bei dauerhafter Sperre: Space-Track.org
(kostenloser Account):

```yaml
starlink:
  spacetrack:
    username: "deine-email@example.com"
    password: "dein-passwort"
```

Space-Track wird dann zuerst probiert, CelesTrak bleibt als Fallback.
Deaktivieren mit `python main.py --no-starlink` oder
`starlink.enabled: false`.

Angezeigte Positionen sind berechnet (SGP4), keine Live-Telemetrie –
typische Abweichung wenige Kilometer, für eine Gesamtübersicht der
Konstellation mehr als ausreichend genau.

---

## 6. Weboberfläche bedienen

| Element | Funktion |
|---|---|
| Linkes Panel, Tabs | Drohnen (RID) / Luftverkehr (ADS-B) / Starlink / mögliche Drohnen-WLANs (SSID-Heuristik) |
| Klick auf Eintrag in Liste | Karte zentriert, Detail-Panel öffnet |
| Detail-Panel | Alle Remote-ID-Felder, DJI-DroneID-Kandidaten (falls vorhanden), "Weitere Felder" (aufklappbar) |
| Drohnentyp-Feld | Manuelle Typ-Zuweisung; wird gespeichert und bei ähnlichen künftigen Seriennummern automatisch vorgeschlagen |
| Status-Punkt oben rechts | Grün (blinkend) = aktiver Empfang, Gelb = Scanner aktiv ohne Signal, Grau = kein Scanner aktiv, Rot = Verbindung zum Server verloren |
| Kartenmodus-Badge | Zeigt an, wenn die Offline-Karte statt der Online-Karte aktiv ist |
| Herunterfahren-Button | Fährt den Host herunter (mit Bestätigung, siehe 3e) |

### Standort-Button – Einschränkung

Nutzt die Browser-Geolocation-API, die nur in sicherem Kontext
funktioniert:
- ✅ `http://localhost:8080` / `http://127.0.0.1:8080`
- ✅ HTTPS
- ❌ Zugriff über die Netzwerk-IP (`http://192.168.x.x:8080`) von einem
  anderen Gerät – vom Browser grundsätzlich blockiert, unabhängig von
  DroneWatch-Einstellungen (Button zeigt dann einen erklärenden Hinweis).

### ADS-B/Starlink folgen dem Kartenausschnitt automatisch

Beim Verschieben/Zoomen wird nach kurzer Verzögerung automatisch der
neue sichtbare Bereich abgefragt – kein manuelles Klicken nötig. Kleine
Verschiebungen lösen keine neue Anfrage aus (Schwellenwerte verhindern
unnötige Last auf den teils rate-limitierten APIs).

---

## 7. Remote-ID- und DroneID-Felder – Erklärung

| Feld | Quelle | Bedeutung |
|---|---|---|
| UAS ID | Basic ID | Eindeutige Kennung der Drohne (z.B. Seriennummer) |
| ID Typ / UA Typ | Basic ID | Art der ID / Luftfahrzeugtyp |
| Status / Heading / Speed / V-Speed | Location | Flugstatus, Richtung, Geschwindigkeit |
| Höhe geodätisch/Luftdruck | Location | Höhenangaben in Metern |
| Pilot Lat/Lon/Höhe | System | Position des Piloten/Fernsteuerers (falls vom Hersteller gesendet) |
| EU Kategorie/Klasse | System | EU-Drohnenklassifizierung (C1–C6) |
| Pilot-ID | Operator ID | Registrierter Betreiber-Identifier |
| Bezeichnung | Self ID | Freitext-Beschreibung |
| DJI-DroneID-Kandidaten | proprietärer DJI-Block | Seriennummer, EU-Betreiber-ID, Position – heuristisch extrahiert, unverifizierte Feldstruktur (siehe Systemübersicht) |
| RSSI | Empfänger | Signalstärke in dBm |
| Quelle | Intern | Wi-Fi Beacon oder Bluetooth 4/5 LR |

---

## 8. Fehlerbehebung

### Erster Schritt bei jedem Problem: Version prüfen

```bash
python3 main.py --version
```

Zeigt Versionsnummer und den absoluten Pfad der geladenen `main.py`/
`config.yaml`. Dieselben Infos stehen auch ganz oben in
`dronewatch.log` bei jedem normalen Start. Weicht das von der Version
ab, die gerade bearbeitet/aktualisiert werden sollte, läuft nicht die
erwartete Datei – dann dort zuerst nachsehen.

### Status-Punkt zeigt Grau oder Gelb – ist das ein Fehler?

Nicht unbedingt:
- **Grau** = kein Scanner aktiv (deaktiviert per Flag, oder Fehler beim
  Start – siehe Log)
- **Gelb (blinkend)** = Scanner läuft, hat aber noch kein Signal
  empfangen – normal, solange keine Drohne in Reichweite aktiv sendet
- **Grün (blinkend)** = aktiver Empfang innerhalb der letzten 30 Sekunden
- **Rot** = Verbindung zum Server verloren (WebSocket getrennt)

### Eine bekannte Drohne wird trotz Nähe nicht erkannt

1. **Die Drohne muss meist tatsächlich fliegen/armiert sein.** Viele
   Remote-ID-Implementierungen senden nur während des Flugs.
2. **Kanal-Abdeckung prüfen** (Linux): DroneWatch scannt standardmäßig
   nur 2,4 GHz. Eine Drohne, die ausschließlich auf 5 GHz sendet, wird
   dadurch nicht erfasst.
3. **Debug-Logging aktivieren** für Rohdaten-Einblick:
   ```bash
   python main.py --debug
   # oder in config.yaml: logging.level: DEBUG
   ```
   Zeigt u.a. jedes empfangene Bluetooth-Advertisement und WLAN-Vendor-IEs.

### ADS-B/Starlink-Badge zeigt Fehler

Mit Mauszeiger über dem Badge den genauen Fehlertext als Tooltip
anzeigen. Häufige Ursachen:
- HTTP 403/Firewall blockiert den gewählten Provider
- HTTP 429 Rate-Limit (bei `opensky` ohne Account) – anderen Provider
  wählen oder Account eintragen
- 0 Ergebnisse trotz erfolgreichem Abruf: kein Fehler, schlicht kein
  Verkehr im eingestellten Radius gerade

### Webseite nicht erreichbar von anderen Geräten

Firewall für den gewählten Port öffnen, `server.host: "0.0.0.0"` in
`config.yaml` sicherstellen.

### Bluetooth-Scanner findet nichts

BT5 Long Range benötigt einen BT5.0-fähigen Adapter mit passendem
Treiber – rein systemabhängig. Bluetooth-Dienst prüfen:
`systemctl status bluetooth` (Linux) bzw. Geräte-Manager (Windows).
