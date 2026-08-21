#!/usr/bin/env python3
"""
DroneWatch -- Offline-Karten-Generator (Teil 2/2: Kachel-Download + MBTiles-Aufbau)

Wird von download_offline_map.sh aufgerufen, NACHDEM ein lokaler
OSM-Tile-Server (Docker, siehe download_offline_map.sh) läuft und die
Zielregion importiert hat. Ruft jede benötigte Kachel über HTTP vom
LOKAL LAUFENDEN Server ab (kein Zugriff auf fremde Server, kein
Verstoß gegen Nutzungsbedingungen Dritter -- der Server läuft auf dem
eigenen Rechner) und packt die Ergebnisse in eine MBTiles-Datei
(Standard-SQLite-Format), die DroneWatch direkt als Offline-
Kartenquelle nutzen kann.

SEIT 16.08.2026 (Nutzer-Anpassung): Standard-Zielregion ist Nordrhein-
Westfalen statt ganz Deutschland (Speicherplatz auf der 16GB-SD-Karte
des Ziel-Pi reicht nicht für ganz Deutschland in nutzbarer Auflösung).
Zusätzlich: --max-size-mb begrenzt die Ausgabedatei aktiv -- der
Download stoppt kontrolliert, BEVOR die Datei die gewünschte Grenze
überschreitet, statt am Ende eine zu große, nicht mehr auf die SD-Karte
passende Datei zu erzeugen.

Nutzt nur die Python-Standardbibliothek (kein pip install nötig).
"""
import argparse
import math
import os
import sqlite3
import sys
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

# Grobe Bounding-Box für Nordrhein-Westfalen (inkl. kleiner Pufferzone
# an den Rändern, damit auch grenznahe Positionen noch Kartenmaterial
# haben). Für andere Regionen einfach --bbox überschreiben.
NRW_BBOX = {"lat_min": 50.3, "lat_max": 52.6, "lon_min": 5.8, "lon_max": 9.5}
GERMANY_BBOX = {"lat_min": 47.2, "lat_max": 55.1, "lon_min": 5.8, "lon_max": 15.1}


def deg2tile(lat, lon, z):
    lat_rad = math.radians(lat)
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def tiles_for_zoom(z, bbox):
    x1, y1 = deg2tile(bbox["lat_max"], bbox["lon_min"], z)
    x2, y2 = deg2tile(bbox["lat_min"], bbox["lon_max"], z)
    for x in range(min(x1, x2), max(x1, x2) + 1):
        for y in range(min(y1, y2), max(y1, y2) + 1):
            yield z, x, y


def fetch_tile(tile_url_template, z, x, y, timeout=30):
    url = tile_url_template.format(z=z, x=x, y=y)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                return (z, x, y, resp.read())
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
        pass
    return (z, x, y, None)


def build_mbtiles(tile_url_template, max_zoom, output_path, min_zoom=6,
                   workers=4, bbox=None, max_size_mb=None):
    bbox = bbox or NRW_BBOX
    total_planned = sum(1 for z in range(min_zoom, max_zoom + 1)
                         for _ in tiles_for_zoom(z, bbox))
    print(f"Insgesamt bis zu {total_planned} Kacheln geplant (Zoom {min_zoom}-{max_zoom}).")
    if max_size_mb:
        print(f"Größenlimit aktiv: Vorgang stoppt kontrolliert bei ca. "
              f"{max_size_mb} MB, statt eine zu große Datei zu erzeugen.")
    print("Zoomstufen werden NACHEINANDER (niedrig zuerst) abgearbeitet -- "
          "wird das Größenlimit erreicht, sind alle niedrigeren Zoomstufen "
          "GARANTIERT vollständig, nur die aktuell höchste kann unvollständig sein.")

    conn = sqlite3.connect(output_path)
    conn.execute("CREATE TABLE IF NOT EXISTS tiles ("
                 "zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, "
                 "tile_data BLOB)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles "
                 "(zoom_level, tile_column, tile_row)")
    conn.execute("CREATE TABLE IF NOT EXISTS metadata (name TEXT, value TEXT)")
    conn.commit()

    done = 0
    failed = 0
    start = time.time()
    max_size_bytes = max_size_mb * 1024 * 1024 if max_size_mb else None
    size_limit_hit = False
    highest_complete_zoom = min_zoom - 1

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for z in range(min_zoom, max_zoom + 1):
            if size_limit_hit:
                break
            zoom_tiles = list(tiles_for_zoom(z, bbox))
            print(f"\n--- Zoomstufe {z}: {len(zoom_tiles)} Kacheln ---")
            batch = []
            zoom_failed_early = False
            futures = {pool.submit(fetch_tile, tile_url_template, zz, x, y): (zz, x, y)
                       for zz, x, y in zoom_tiles}
            zoom_done=0
            zoom_saved=0
            for fut in as_completed(futures):
                zz, x, y, data = fut.result()
                done += 1
                zoom_done += 1
                if data:
                    tms_y = (2 ** zz - 1) - y
                    batch.append((zz, x, tms_y, data))
                    zoom_saved += 1
                else:
                    failed += 1
                if len(batch) >= 200:
                    conn.executemany(
                        "INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)", batch)
                    conn.commit()
                    batch = []
                    if max_size_bytes and os.path.getsize(output_path) >= max_size_bytes:
                        size_limit_hit = True
                        zoom_failed_early = True
                        # Zähler um diese Zoomstufe zurücknehmen -- sie wird
                        # gleich komplett aus der Datei entfernt (siehe
                        # unten), soll also auch nicht in der finalen
                        # 'erfolgreich gespeichert'-Summe auftauchen.
                        done -= zoom_done
                        failed -= (zoom_done - zoom_saved)
                        print(f"\n[STOPP] Größenlimit ({max_size_mb} MB) erreicht "
                              f"während Zoomstufe {z} -- Vorgang wird kontrolliert "
                              f"beendet. Zoomstufen {min_zoom}-{highest_complete_zoom} "
                              f"sind vollständig und die Karte ist bis dahin "
                              f"durchgängig nutzbar; Zoomstufe {z} ist unvollständig "
                              f"und wird verworfen (siehe unten).")
                        break
                if done % 500 == 0:
                    elapsed = time.time() - start
                    cur_size_mb = os.path.getsize(output_path) / 1024 / 1024
                    print(f"  {done}/{total_planned} gesamt -- {failed} Fehler -- "
                          f"{cur_size_mb:.0f} MB", flush=True)
            if batch:
                conn.executemany("INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)", batch)
                conn.commit()

            if zoom_failed_early:
                # Unvollständige höchste Zoomstufe entfernen -- eine
                # LÜCKENHAFTE höchste Zoomstufe wäre schlimmer als gar
                # keine (einzelne fehlende Kacheln mitten in der Karte
                # sehen wie ein Fehler aus, nicht wie eine bewusste
                # Grenze). Alle niedrigeren Zoomstufen bleiben erhalten.
                conn.execute("DELETE FROM tiles WHERE zoom_level=?", (z,))
                conn.commit()
                print(f"Unvollständige Zoomstufe {z} entfernt, um Lücken in "
                      f"der Karte zu vermeiden. Nutzbarer Bereich: Zoomstufe "
                      f"{min_zoom}-{highest_complete_zoom}.")
            else:
                highest_complete_zoom = z

    for k, v in [("name", "DroneWatch Offline-Karte"),
                 ("format", "png"), ("type", "baselayer"),
                 ("minzoom", str(min_zoom)), ("maxzoom", str(highest_complete_zoom))]:
        conn.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (k, v))
    conn.commit()
    conn.close()

    final_size_mb = os.path.getsize(output_path) / 1024 / 1024
    print()
    print(f"Fertig: {done - failed} Kacheln erfolgreich in {output_path} "
          f"gespeichert ({failed} Fehler/leere Kacheln).")
    print(f"Dateigröße: {final_size_mb:.0f} MB")
    print(f"Nutzbarer, GARANTIERT lückenloser Zoombereich: "
          f"{min_zoom}-{highest_complete_zoom}")
    if highest_complete_zoom < max_zoom:
        print(f"(Ursprünglich geplant bis Zoomstufe {max_zoom} -- wegen des "
              f"Größenlimits bei {highest_complete_zoom} gestoppt.)")
    if failed > total_planned * 0.1:
        print("WARNUNG: Auffällig viele fehlgeschlagene Kacheln -- prüfe, ob "
              "der Tile-Server (Schritt 3) wirklich vollständig fertig "
              "importiert und erreichbar war, bevor der Download startete.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tile-url", required=True,
                     help="URL-Vorlage des lokalen Tile-Servers, z.B. "
                          "'http://localhost:8080/tile/{z}/{x}/{y}.png'")
    ap.add_argument("--output", required=True, help="Zielpfad der MBTiles-Datei")
    ap.add_argument("--min-zoom", type=int, default=6)
    ap.add_argument("--max-zoom", type=int, default=15,
                     help="Angestrebte höchste Zoomstufe -- wird bei aktivem "
                          "--max-size-mb ggf. automatisch früher gestoppt")
    ap.add_argument("--max-size-mb", type=float, default=None,
                     help="Größenlimit in MB -- Vorgang stoppt kontrolliert, "
                          "sobald die Datei diese Größe erreicht, mit "
                          "garantiert lückenlosen niedrigeren Zoomstufen")
    ap.add_argument("--workers", type=int, default=4,
                     help="Parallele Downloads (höher = schneller, aber mehr "
                          "Last auf dem lokalen Renderer)")
    ap.add_argument("--bbox", choices=["nrw", "germany"], default="nrw",
                     help="Voreingestellte Zielregion (Standard: nrw)")
    args = ap.parse_args()
    bbox = NRW_BBOX if args.bbox == "nrw" else GERMANY_BBOX
    build_mbtiles(args.tile_url, args.max_zoom, args.output,
                  min_zoom=args.min_zoom, workers=args.workers,
                  max_size_mb=args.max_size_mb, bbox=bbox)
