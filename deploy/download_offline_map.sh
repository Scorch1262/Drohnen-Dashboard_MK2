#!/usr/bin/env bash
# DroneWatch -- Offline-Karten-Generator (Teil 1/2: Orchestrierung)
#
# AUF DEINEM MAC (oder einem anderen Rechner mit vollem Internetzugang
# und Docker) ausführen, NICHT auf dem Raspberry Pi -- der Vorgang
# braucht deutlich mehr Rechenleistung/Speicher, als ein Pi bieten kann.
#
# SEIT 16.08.2026 (Nutzer-Anpassung): Zielgebiet standardmäßig
# Nordrhein-Westfalen statt ganz Deutschland (spart Import-Zeit UND
# Speicherplatz auf dem Mac) -- UND ein festes Größenlimit von 4GB für
# die fertige Kartendatei, damit sie sicher auf die 16GB-SD-Karte des
# Ziel-Pi passt. Innerhalb dieses Limits wird automatisch die höchst-
# mögliche Zoomstufe (=Detailtiefe) ermittelt, die noch lückenlos passt.
#
# Baut eine vollständige, im Detailgrad identische Offline-Kartendatei
# über einen selbst gehosteten OSM-Tile-Server (Docker,
# Overv/openstreetmap-tile-server -- etabliertes Open-Source-Projekt,
# keine Nutzungsbedingungen fremder Kachel-Server verletzt, da alles
# lokal auf dem eigenen Rechner läuft).
#
# ACHTUNG -- REALISTISCHER ZEIT-/RESSOURCENAUFWAND (Region NRW):
#   - Datenimport (NRW-Extrakt von Geofabrik, deutlich kleiner als ganz
#     Deutschland): typischerweise 20-90 Minuten, abhängig von
#     Rechenleistung. Mehrere GB freien Speicher UND mindestens 4-8 GB
#     RAM für Docker Desktop einplanen (siehe Docker Desktop ->
#     Settings -> Resources -> Memory).
#   - Kachel-Rendering + Download bis zum 4GB-Limit: kann trotzdem
#     mehrere Stunden dauern, je nachdem wie hoch die erreichbare
#     Zoomstufe ausfällt -- das Skript zeigt den Fortschritt live an
#     und stoppt automatisch, bevor die Datei zu groß wird.
#
# Aufruf: bash download_offline_map.sh [max_size_mb] [max_zoom_versuch]
#   max_size_mb      optional, Standard: 4000 (4 GB)
#   max_zoom_versuch optional, Standard: 16 (wird durch das Größenlimit
#                    ohnehin meist vorher automatisch begrenzt)
set -euo pipefail

MAX_SIZE_MB="${1:-4000}"
MAX_ZOOM_ATTEMPT="${2:-16}"
MIN_ZOOM=6
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKDIR="$(pwd)/dronewatch-offline-map"
CONTAINER_NAME="dronewatch-tile-server"
NRW_PBF_URL="https://download.geofabrik.de/europe/germany/nordrhein-westfalen-latest.osm.pbf"

echo "== DroneWatch Offline-Karten-Generator =="
echo "Zielgebiet: Nordrhein-Westfalen"
echo "Größenlimit: ${MAX_SIZE_MB} MB (für die 16GB-SD-Karte des Pi)"
echo "Arbeitsverzeichnis: $WORKDIR"
echo

if ! command -v docker &>/dev/null; then
    echo "FEHLER: Docker ist nicht installiert."
    echo "Installieren: https://www.docker.com/products/docker-desktop/"
    exit 1
fi
if ! docker info &>/dev/null; then
    echo "FEHLER: Docker läuft nicht. Docker Desktop starten und erneut versuchen."
    exit 1
fi
if ! command -v python3 &>/dev/null; then
    echo "FEHLER: python3 wird für den MBTiles-Aufbau benötigt (auf macOS i.d.R. vorinstalliert)."
    exit 1
fi

echo "WICHTIG: In Docker Desktop -> Settings -> Resources -> Memory sollten"
echo "mindestens 4-8 GB zugewiesen sein, sonst kann der Import mit einem"
echo "Speicherfehler abbrechen (bei ganz Deutschland war das der Auslöser für"
echo "diese NRW-Anpassung; NRW braucht deutlich weniger, aber Reserve schadet nicht)."
read -p "Weiter? [Enter zum Fortfahren, Strg+C zum Abbrechen] " _

mkdir -p "$WORKDIR"

echo
echo "[1/4] Docker-Volume für die OSM-Datenbank anlegen (falls noch nicht vorhanden)..."
docker volume create osm-data-nrw >/dev/null
echo "[OK]"
echo

echo "[2/4] NRW-Datenextrakt importieren (Quelle: Geofabrik)."
echo "      Typischerweise 20-90 Minuten -- bitte Geduld."
docker run --rm \
    -e DOWNLOAD_PBF="$NRW_PBF_URL" \
    -v osm-data-nrw:/data/database/ \
    overv/openstreetmap-tile-server \
    import
echo "[OK] Import abgeschlossen."
echo

echo "[3/4] Lokalen Kachel-Server starten..."
docker rm -f "$CONTAINER_NAME" &>/dev/null || true
docker run -d --name "$CONTAINER_NAME" \
    -p 8080:80 \
    -v osm-data-nrw:/data/database/ \
    overv/openstreetmap-tile-server \
    run >/dev/null
echo "Warte 20s, bis der Server bereit ist..."
sleep 20
if ! curl -sf "http://localhost:8080/tile/1/0/0.png" -o /dev/null; then
    echo "FEHLER: Kachel-Server antwortet nicht. Prüfen mit:"
    echo "  docker logs $CONTAINER_NAME"
    exit 1
fi
echo "[OK] Kachel-Server läuft und antwortet."
echo

echo "[4/4] Kacheln für NRW rendern und zu MBTiles zusammenfassen..."
echo "      Ziel-Zoomstufe bis $MAX_ZOOM_ATTEMPT, aber begrenzt auf ${MAX_SIZE_MB} MB --"
echo "      das Skript ermittelt automatisch die höchste Zoomstufe, die noch"
echo "      VOLLSTÄNDIG (ohne Lücken) in dieses Limit passt."
python3 "$SCRIPT_DIR/build_mbtiles.py" \
    --tile-url "http://localhost:8080/tile/{z}/{x}/{y}.png" \
    --min-zoom "$MIN_ZOOM" --max-zoom "$MAX_ZOOM_ATTEMPT" \
    --max-size-mb "$MAX_SIZE_MB" \
    --output "$WORKDIR/nrw.mbtiles" \
    --workers 4 \
    --bbox nrw

echo
echo "== Fertig =="
echo "Datei: $WORKDIR/nrw.mbtiles"
echo
echo "Kachel-Server wird nicht mehr benötigt, anhalten mit:"
echo "  docker stop $CONTAINER_NAME && docker rm $CONTAINER_NAME"
echo "(Das Docker-Volume 'osm-data-nrw' kannst du behalten, falls du später"
echo " mit anderem Größenlimit erneut Kacheln generieren willst -- Schritt 2"
echo " (Import) entfällt dann, nur 3+4 sind erneut nötig.)"
echo
echo "Datei auf den Pi kopieren und dauerhaft einrichten:"
echo "  scp \"$WORKDIR/nrw.mbtiles\" pi@<PI-IP>:~/"
echo "  ssh pi@<PI-IP>"
echo "  sudo mkdir -p /opt/dronewatch/offline_tiles"
echo "  sudo mv ~/nrw.mbtiles /opt/dronewatch/germany.mbtiles"
echo "  sudo ln -sf /opt/dronewatch/germany.mbtiles /opt/dronewatch/current/offline_tiles/germany.mbtiles"
echo "  sudo systemctl restart dronewatch"
echo
echo "(Der Dateiname 'germany.mbtiles' auf dem Pi bleibt aus historischen"
echo " Gründen bestehen, der Inhalt ist jetzt NRW -- DroneWatch prüft nur,"
echo " ob die Datei existiert, nicht ihren Namen.)"
echo
echo "(Bei künftigen Versions-Updates über deploy_new_version.sh wird dieser"
echo " Symlink automatisch mit übernommen -- die Karte bleibt erhalten.)"
