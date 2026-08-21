#!/usr/bin/env bash
# DroneWatch -- neue Version im laufenden Betrieb einspielen.
#
# Anders als eine komplette Neuinstallation: KEIN erneutes WLAN-Setup,
# KEINE erneute Capability-Vergabe, KEIN systemd-Unit-Editieren nötig --
# das alles wurde einmalig in install.sh erledigt und bleibt unverändert
# (venv-Pfad, NetworkManager-Konfiguration, systemd-Unit ändern sich
# nicht). Persistente Daten (config.yaml, known_drones.json) bleiben
# automatisch erhalten, da jeder Release-Ordner nur einen Symlink auf
# dieselbe, dauerhafte Datei enthält (siehe install.sh).
#
# Aufruf: sudo bash deploy_new_version.sh /pfad/zur/DroneWatch-X.X.X.zip
set -euo pipefail
BASE=/opt/dronewatch

if [ "$EUID" -ne 0 ]; then
    echo "Bitte mit sudo ausführen"; exit 1
fi
if [ $# -lt 1 ] || [ ! -f "$1" ]; then
    echo "Aufruf: sudo bash deploy_new_version.sh /pfad/zur/DroneWatch-X.X.X.zip"
    exit 1
fi
ZIP_PATH="$1"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
unzip -q "$ZIP_PATH" -d "$TMP"

# Erwartet Struktur wie im ausgelieferten ZIP: ein Ordner mit main.py
# irgendwo (üblicherweise DroneWatch-X.X.X/DroneWatch/main.py)
SRC_DIR=$(find "$TMP" -maxdepth 3 -type f -name main.py -exec dirname {} \; | head -1)
if [ -z "$SRC_DIR" ]; then
    echo "FEHLER: Keine main.py im ZIP gefunden -- falsches Archiv?"
    exit 1
fi

VERSION=$(grep -oP 'DRONEWATCH_VERSION = "\K[^"]+' "$SRC_DIR/main.py")

# ── Selbstaktualisierung ─────────────────────────────────────────────
# Gefunden 16.08.2026: Wird dieses Skript über den 'current'-Symlink
# aufgerufen (z.B. 'sudo bash /opt/dronewatch/current/deploy/deploy_
# new_version.sh <neue.zip>'), zeigt 'current' zum Aufrufzeitpunkt noch
# auf die ALTE Version -- es läuft also die ALTE Deploy-Logik, obwohl
# eine NEUE Version installiert wird. Folge: neu hinzugekommene Deploy-
# Schritte (z.B. das offline_tiles-Symlink-Handling aus 1.7.3) fehlten
# beim Deployen von 1.7.4, weil das 1.7.0-Skript sie noch nicht kannte.
#
# Fix: Erkennt, ob eine AKTUELLERE Kopie dieses Skripts im gerade
# entpackten neuen Release existiert, und reicht die Ausführung
# automatisch daran weiter -- garantiert, dass IMMER die zur neuen
# Version passende Deploy-Logik läuft, unabhängig davon, über welchen
# (ggf. veralteten) Pfad das Skript ursprünglich aufgerufen wurde.
FRESH_SCRIPT="$SRC_DIR/deploy/deploy_new_version.sh"
SELF_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
if [ -z "${DRONEWATCH_DEPLOY_REFRESHED:-}" ] && [ -f "$FRESH_SCRIPT" ] && \
   [ "$(readlink -f "$FRESH_SCRIPT")" != "$SELF_PATH" ]; then
    echo "[INFO] Über eine ggf. veraltete Kopie dieses Skripts aufgerufen "
    echo "       ($SELF_PATH) -- wechsle zur aktuellen Version aus dem "
    echo "       neuen Release ($FRESH_SCRIPT), damit garantiert die "
    echo "       richtige Deploy-Logik für Version $VERSION verwendet wird."
    NEW_TMP_SCRIPT_DIR=$(mktemp -d)
    cp -r "$SRC_DIR/deploy/." "$NEW_TMP_SCRIPT_DIR/"
    rm -rf "$TMP"
    # DRONEWATCH_DEPLOY_REFRESHED verhindert einen zweiten Sprung: die
    # neu gestartete Kopie entpackt das ZIP erneut in ein FRISCHES
    # mktemp-Verzeichnis, dessen Pfad sich vom eigenen SELF_PATH
    # zwangsläufig unterscheidet, selbst wenn der Dateiinhalt identisch
    # ist -- ohne diese Sperre würde jeder Sprung einen weiteren Sprung
    # auslösen (Endlosrekursion).
    exec env DRONEWATCH_DEPLOY_REFRESHED=1 \
        bash "$NEW_TMP_SCRIPT_DIR/deploy_new_version.sh" "$ZIP_PATH"
fi

RELEASE_DIR="$BASE/releases/DroneWatch-$VERSION"
echo "== Installiere DroneWatch $VERSION =="

if [ -d "$RELEASE_DIR" ]; then
    echo "[INFO] Release $VERSION existiert bereits, wird ersetzt."
    rm -rf "$RELEASE_DIR"
fi
mkdir -p "$RELEASE_DIR"
cp -r "$SRC_DIR" "$RELEASE_DIR/DroneWatch"

# Persistente Dateien verlinken statt kopieren (siehe install.sh)
rm -f "$RELEASE_DIR/DroneWatch/config.yaml" "$RELEASE_DIR/DroneWatch/known_drones.json"
ln -s "$BASE/config.yaml" "$RELEASE_DIR/DroneWatch/config.yaml"
ln -s "$BASE/known_drones.json" "$RELEASE_DIR/DroneWatch/known_drones.json"
mkdir -p "$RELEASE_DIR/DroneWatch/offline_tiles"
if [ -f "$BASE/germany.mbtiles" ]; then
    ln -sf "$BASE/germany.mbtiles" "$RELEASE_DIR/DroneWatch/offline_tiles/germany.mbtiles"
fi
echo "[OK] Release nach $RELEASE_DIR/DroneWatch entpackt, persistente Dateien verlinkt"

# ── GPIO-Support (Buzzer) über vorkompilierte System-Pakete ─────────
# Muss hier GENAUSO wie in install.sh erledigt werden -- deploy_new_
# version.sh legt zwar kein neues venv an, aber ein VORHANDENES venv
# (aus einer Installation vor diesem Fix) hat evtl. noch KEINEN Zugriff
# auf System-Pakete (--system-site-packages fehlt in seiner pyvenv.cfg).
# Ohne diesen Block bricht 'pip install -r requirements.txt' weiter
# NICHT ab (gpiozero/lgpio stehen absichtlich nicht mehr in
# requirements.txt, siehe dort) -- aber der Buzzer bliebe ohne dies
# unbenutzbar, da gpiozero dann schlicht fehlt.
if ! dpkg -s python3-gpiozero >/dev/null 2>&1 || ! dpkg -s python3-lgpio >/dev/null 2>&1; then
    echo "[INFO] Installiere GPIO-Support für den Buzzer über apt..."
    apt-get update -qq
    apt-get install -y -qq python3-gpiozero python3-lgpio
fi
if ! grep -q "include-system-site-packages = true" "$BASE/venv/pyvenv.cfg" 2>/dev/null; then
    sed -i 's/include-system-site-packages = false/include-system-site-packages = true/' \
        "$BASE/venv/pyvenv.cfg"
    echo "[OK] Bestehendes venv nachträglich für System-Pakete geöffnet (GPIO-Buzzer)"
fi

# Abhängigkeiten aktualisieren (schadet nicht, falls unverändert)
"$BASE/venv/bin/pip" install -r "$RELEASE_DIR/DroneWatch/requirements.txt" -q
echo "[OK] Python-Abhängigkeiten geprüft/aktualisiert"

# Symlink umstellen + Dienst neu starten, mit automatischem Rollback
# falls die neue Version nicht sauber hochkommt.
OLD_TARGET=""
[ -L "$BASE/current" ] && OLD_TARGET=$(readlink -f "$BASE/current")
ln -sfn "$RELEASE_DIR/DroneWatch" "$BASE/current"
echo "[OK] $BASE/current -> $RELEASE_DIR/DroneWatch"

systemctl restart dronewatch.service
sleep 3

if systemctl is-active --quiet dronewatch.service; then
    echo
    echo "== DroneWatch $VERSION läuft =="
    echo "Alte Releases liegen weiterhin unter $BASE/releases/ (nicht"
    echo "automatisch gelöscht) -- bei Bedarf manuell aufräumen."
else
    echo
    echo "== FEHLER: Dienst startet mit Version $VERSION nicht =="
    if [ -n "$OLD_TARGET" ] && [ -d "$OLD_TARGET" ]; then
        echo "Automatischer Rollback auf vorherige Version..."
        ln -sfn "$OLD_TARGET" "$BASE/current"
        systemctl restart dronewatch.service
        sleep 2
        if systemctl is-active --quiet dronewatch.service; then
            echo "[OK] Rollback erfolgreich, vorherige Version läuft wieder."
        else
            echo "[FEHLER] Auch die vorherige Version startet nicht -- manuell prüfen."
        fi
    else
        echo "Kein Rollback möglich (keine vorherige Version bekannt)."
    fi
    echo "Details: sudo journalctl -u dronewatch -n 50"
    exit 1
fi
