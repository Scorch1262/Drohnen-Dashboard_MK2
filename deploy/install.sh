#!/usr/bin/env bash
# DroneWatch -- Erstinstallation mit persistentem Deployment-Layout und
# systemd-Autostart.
#
# EINMALIG ausführen, aus dem entpackten DroneWatch-X.X.X-Ordner heraus
# (also aus dem Ordner, der dieses deploy/-Unterverzeichnis enthält):
#
#   sudo bash deploy/install.sh [interface]
#
# [interface] optional, Default: wlan1 (externer Scan-Adapter)
#
# Danach reicht für jede künftige Version:
#   sudo bash /opt/dronewatch/current/deploy/deploy_new_version.sh <neue.zip>
# -- kein erneutes WLAN-Setup, keine erneute Capability-Vergabe, kein
# systemd-Unit-Editieren nötig. Siehe ANLEITUNG.md, Abschnitt
# "Autostart & Versionswechsel im Hintergrund".
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(dirname "$SCRIPT_DIR")"   # .../DroneWatch (enthält main.py)
BASE=/opt/dronewatch
IFACE="${1:-wlan1}"

if [ "$EUID" -ne 0 ]; then
    echo "Bitte mit sudo ausführen: sudo bash deploy/install.sh [interface]"
    exit 1
fi
if [ ! -f "$SOURCE_DIR/main.py" ]; then
    echo "FEHLER: main.py nicht gefunden unter $SOURCE_DIR -- Skript muss"
    echo "aus dem DroneWatch-Ordner heraus als 'deploy/install.sh' gestartet werden."
    exit 1
fi

VERSION=$(grep -oP 'DRONEWATCH_VERSION = "\K[^"]+' "$SOURCE_DIR/main.py")
echo "== DroneWatch $VERSION -- Erstinstallation (Scan-Interface: $IFACE) =="
echo

mkdir -p "$BASE/releases"

RELEASE_DIR="$BASE/releases/DroneWatch-$VERSION"
if [ -d "$RELEASE_DIR" ]; then
    echo "[INFO] Release $VERSION existiert bereits unter $RELEASE_DIR, wird ersetzt."
    rm -rf "$RELEASE_DIR"
fi
mkdir -p "$RELEASE_DIR"
cp -r "$SOURCE_DIR" "$RELEASE_DIR/DroneWatch"
echo "[OK] Release nach $RELEASE_DIR/DroneWatch kopiert"

# ── Persistente Dateien EINMALIG anlegen (überleben jeden künftigen
#    Versionswechsel, siehe deploy_new_version.sh) ──────────────────
if [ ! -f "$BASE/config.yaml" ]; then
    cp "$RELEASE_DIR/DroneWatch/config.yaml" "$BASE/config.yaml"
    echo "[OK] Persistente config.yaml angelegt: $BASE/config.yaml"
else
    echo "[INFO] Persistente config.yaml existiert bereits, wird beibehalten"
    echo "       (deine bisherigen Einstellungen bleiben erhalten)."
fi
[ -f "$BASE/known_drones.json" ] || echo '{}' > "$BASE/known_drones.json"
touch "$BASE/dronewatch.log"
mkdir -p "$RELEASE_DIR/DroneWatch/offline_tiles"
if [ -f "$BASE/germany.mbtiles" ]; then
    ln -sf "$BASE/germany.mbtiles" "$RELEASE_DIR/DroneWatch/offline_tiles/germany.mbtiles"
    echo "[OK] Vorhandene Offline-Kartendatei verlinkt: $BASE/germany.mbtiles"
else
    echo "[INFO] Noch keine Offline-Kartendatei vorhanden -- siehe ANLEITUNG.md,"
    echo "       Abschnitt 'Offline-Karte in voller Detailtiefe', für die Einrichtung."
fi

# Persistente Dateien in den Release symlinken, damit main.py sie
# automatisch findet -- main.py sucht diese Dateien relativ zu seinem
# eigenen Verzeichnis; durch den Symlink zeigt das transparent auf die
# EINE, dauerhafte Instanz, unabhängig davon, welche Version gerade
# über den 'current'-Symlink aktiv ist.
rm -f "$RELEASE_DIR/DroneWatch/config.yaml" "$RELEASE_DIR/DroneWatch/known_drones.json"
ln -s "$BASE/config.yaml" "$RELEASE_DIR/DroneWatch/config.yaml"
ln -s "$BASE/known_drones.json" "$RELEASE_DIR/DroneWatch/known_drones.json"

# ── GPIO-Support (Buzzer) über vorkompilierte System-Pakete ─────────
# Zwei fehlgeschlagene Versuche, gpiozero/lgpio per pip aus Quellcode zu
# bauen (fehlendes 'swig', danach fehlende C-Bibliothek 'liblgpio' beim
# Linken) -- Raspberry Pi OS liefert beides bereits fertig kompiliert
# über apt. Deutlich robuster als der pip-Build-Weg.
if ! dpkg -s python3-gpiozero >/dev/null 2>&1 || ! dpkg -s python3-lgpio >/dev/null 2>&1; then
    echo "[INFO] Installiere GPIO-Support für den Buzzer über apt..."
    apt-get update -qq
    apt-get install -y -qq python3-gpiozero python3-lgpio
fi

# ── venv EINMALIG anlegen (wird von jeder künftigen Version mitgenutzt,
#    Capabilities darauf müssen dadurch nur einmal gesetzt werden) ──
# --system-site-packages: macht die soeben per apt installierten
# python3-gpiozero/python3-lgpio-Pakete im venv sichtbar, ohne sie
# nochmal per pip bauen zu müssen.
if [ ! -f "$BASE/venv/bin/python3" ]; then
    python3 -m venv --system-site-packages "$BASE/venv"
    echo "[OK] Neues venv angelegt (mit Zugriff auf System-Pakete): $BASE/venv"
else
    echo "[INFO] venv existiert bereits unter $BASE/venv, wird weiterverwendet"
    # Bereits vorhandenes venv nachträglich für System-Pakete öffnen,
    # falls es (wie bei einer älteren Installation) ohne dieses Flag
    # angelegt wurde -- funktioniert nachträglich durch einfaches
    # Umschreiben der venv-Konfigurationsdatei, kein Neuanlegen nötig.
    if ! grep -q "include-system-site-packages = true" "$BASE/venv/pyvenv.cfg" 2>/dev/null; then
        sed -i 's/include-system-site-packages = false/include-system-site-packages = true/' \
            "$BASE/venv/pyvenv.cfg"
        echo "[OK] Bestehendes venv nachträglich für System-Pakete geöffnet"
    fi
fi

"$BASE/venv/bin/pip" install --upgrade pip -q
"$BASE/venv/bin/pip" install -r "$RELEASE_DIR/DroneWatch/requirements.txt" -q
echo "[OK] Python-Abhängigkeiten installiert"

# ── NetworkManager soll das Scan-Interface dauerhaft in Ruhe lassen ──
mkdir -p /etc/NetworkManager/conf.d
cat > "/etc/NetworkManager/conf.d/99-unmanaged-$IFACE.conf" << EOF
[keyfile]
unmanaged-devices=interface-name:$IFACE
EOF
systemctl restart NetworkManager 2>/dev/null || true
echo "[OK] NetworkManager ignoriert $IFACE dauerhaft (siehe ANLEITUNG.md)"

# ── "current"-Symlink auf diese Version setzen ───────────────────────
ln -sfn "$RELEASE_DIR/DroneWatch" "$BASE/current"
echo "[OK] $BASE/current -> $RELEASE_DIR/DroneWatch"

# ── WLAN-Setup-Skript + systemd-Unit installieren ────────────────────
# HINWEIS: Der systemd-Dienst läuft bewusst als root (kein User=-Eintrag
# in der Unit) -- das vereinfacht die Rechteverwaltung erheblich
# (ExecStartPre braucht ohnehin Root für Monitor-Mode/RF-Kill, und root
# hat automatisch alle nötigen Capabilities, ganz ohne setcap). Für den
# INTERAKTIVEN Start per Hand (python main.py, siehe ANLEITUNG.md)
# bleibt der schlankere venv+setcap-Weg weiterhin dokumentiert und
# nutzbar -- beide Wege schließen sich nicht gegenseitig aus.
sed "s/__IFACE__/$IFACE/g" "$SCRIPT_DIR/wlan_setup.sh.template" > "$BASE/wlan_setup.sh"
chmod +x "$BASE/wlan_setup.sh"
echo "[OK] $BASE/wlan_setup.sh installiert (läuft vor jedem Dienst-Start)"

cp "$SCRIPT_DIR/dronewatch.service.template" /etc/systemd/system/dronewatch.service
systemctl daemon-reload
systemctl enable dronewatch.service
systemctl restart dronewatch.service
echo "[OK] systemd-Dienst 'dronewatch' installiert, aktiviert und gestartet"

sleep 2
echo
if systemctl is-active --quiet dronewatch.service; then
    echo "== Installation abgeschlossen -- DroneWatch $VERSION läuft =="
else
    echo "== ACHTUNG: Dienst ist nach der Installation nicht aktiv =="
    echo "Details ansehen mit: sudo journalctl -u dronewatch -n 50"
fi
echo
echo "Nützliche Befehle:"
echo "  Status:        sudo systemctl status dronewatch"
echo "  Live-Log:      sudo journalctl -u dronewatch -f"
echo "  Neustart:      sudo systemctl restart dronewatch"
echo "  Stoppen:       sudo systemctl stop dronewatch"
echo "  Neue Version:  sudo bash $BASE/current/deploy/deploy_new_version.sh <neue.zip>"
