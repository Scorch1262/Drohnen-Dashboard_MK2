#!/usr/bin/env bash
# DroneWatch – Pi 5 Preflight-Check für den Wi-Fi-NAN-Erkennungstest
#
# Prüft NUR (verändert nichts am System), ob die Grundvoraussetzungen für
# den Linux-WiFi-Raw-Socket-Scan gegeben sind, bevor Zeit in den eigentlichen
# Drohnentest investiert wird. Siehe HANDOFF.md Abschnitt 3 + 7.
#
# Aufruf: bash scripts/pi5_preflight.sh [interface]
# Ohne Argument werden alle mit `iw dev` gefundenen Interfaces geprüft.

set -u
FAIL=0

echo "== DroneWatch Pi-5 Preflight-Check =="
echo

# ── 1. iw vorhanden? ─────────────────────────────────────────────
if ! command -v iw >/dev/null 2>&1; then
    echo "[FEHLER] 'iw' ist nicht installiert. Installieren mit:"
    echo "         sudo apt update && sudo apt install -y iw"
    FAIL=1
else
    echo "[OK] 'iw' ist installiert ($(iw --version 2>&1 | head -1))"
fi

# ── 2. Python-Version ────────────────────────────────────────────
if command -v python3 >/dev/null 2>&1; then
    PYVER=$(python3 --version 2>&1)
    echo "[INFO] $PYVER"
    PYMAJOR=$(python3 -c 'import sys;print(sys.version_info[0])')
    PYMINOR=$(python3 -c 'import sys;print(sys.version_info[1])')
    if [ "$PYMAJOR" -lt 3 ] || { [ "$PYMAJOR" -eq 3 ] && [ "$PYMINOR" -lt 9 ]; }; then
        echo "[WARNUNG] Python < 3.9 – manylinux-Wheels für sgp4/bleak könnten fehlen."
    fi
else
    echo "[FEHLER] python3 nicht gefunden."
    FAIL=1
fi

# ── 3. Architektur (für Wheel-Verfügbarkeit relevant) ────────────
echo "[INFO] Architektur: $(uname -m)"

# ── 4. Interfaces + Monitor-Mode-Fähigkeit ───────────────────────
if command -v iw >/dev/null 2>&1; then
    if [ $# -ge 1 ]; then
        IFACES="$1"
    else
        IFACES=$(iw dev 2>/dev/null | awk '/Interface/{print $2}')
    fi

    if [ -z "$IFACES" ]; then
        echo "[FEHLER] Keine WLAN-Interfaces gefunden (iw dev liefert nichts)."
        FAIL=1
    fi

    for IF in $IFACES; do
        echo
        echo "-- Interface: $IF --"
        PHY=$(iw dev "$IF" info 2>/dev/null | awk '/wiphy/{print $2}')
        CURTYPE=$(iw dev "$IF" info 2>/dev/null | awk '/type/{print $2}')
        echo "   Aktueller Modus: ${CURTYPE:-unbekannt}"

        if [ -n "$PHY" ]; then
            MODES=$(iw phy "phy${PHY}" info 2>/dev/null | \
                    sed -n '/Supported interface modes/,/^\s*$/p')
            if echo "$MODES" | grep -q '\* monitor'; then
                echo "   [OK] Monitor-Mode wird von diesem Chip unterstützt."
            else
                echo "   [FEHLER] Monitor-Mode wird NICHT unterstützt."
                echo "            -> externen USB-Adapter nötig (z.B. Alfa AWUS036ACS)."
                FAIL=1
            fi
        else
            echo "   [WARNUNG] Konnte phy-Index nicht ermitteln, Modi-Check übersprungen."
        fi

        # NetworkManager kann ein manuell gesetztes Monitor-Mode-
        # Interface nach Neustart/Neueinstecken automatisch wieder auf
        # 'managed' zurücksetzen (beobachtet 15.08.2026, dreimal in
        # Folge -- DroneWatch startete den Scan dadurch nie). Proaktiv
        # warnen, BEVOR Zeit in einen erneuten Testlauf investiert wird.
        if command -v nmcli >/dev/null 2>&1; then
            NM_MANAGED=$(nmcli -t -f GENERAL.STATE device show "$IF" 2>/dev/null)
            if [ -n "$NM_MANAGED" ] && ! echo "$NM_MANAGED" | grep -qi "unmanaged"; then
                echo "   [WARNUNG] NetworkManager verwaltet '$IF' aktiv -- kann den"
                echo "             Monitor-Mode nach Neustart/Neueinstecken automatisch"
                echo "             zurücksetzen. Dauerhaft ausschließen (siehe ANLEITUNG.md,"
                echo "             Abschnitt 'Monitor-Mode geht nach jedem Neustart..."
                echo "             verloren?'):"
                echo "             sudo nmcli device set $IF managed no"
            fi
        fi
    done
fi

# ── 5. Root / CAP_NET_RAW / CAP_NET_ADMIN (für Kanal-Hopping) ────
if [ "$(id -u)" -eq 0 ]; then
    echo
    echo "[OK] Läuft als root."
else
    CAP_PY=$(getcap "$(command -v python3)" 2>/dev/null)
    echo
    if echo "$CAP_PY" | grep -q cap_net_raw; then
        echo "[OK] python3 hat CAP_NET_RAW gesetzt: $CAP_PY"
    else
        echo "[WARNUNG] Kein root, kein CAP_NET_RAW auf python3 gesetzt."
        echo "          DroneWatch entweder mit sudo starten, oder:"
        echo "          sudo setcap cap_net_raw+ep \$(which python3)"
    fi

    # Kanal-Hopping (seit 1.3.0) ruft 'iw' als eigenen Unterprozess auf.
    # CAP_NET_RAW auf Python reicht dafür NICHT (andere Capability nötig,
    # UND Capabilities vererben sich nicht an Kindprozesse) -- separat
    # geprüft, siehe Session-Fund vom 14.08.2026 (manueller 'sudo iw ...'
    # funktionierte, derselbe Aufruf aus DroneWatch heraus nicht).
    if command -v iw >/dev/null 2>&1; then
        CAP_IW=$(getcap "$(command -v iw)" 2>/dev/null)
        if echo "$CAP_IW" | grep -q cap_net_admin; then
            echo "[OK] iw hat CAP_NET_ADMIN gesetzt: $CAP_IW"
        else
            echo "[WARNUNG] Kein root, kein CAP_NET_ADMIN auf iw gesetzt."
            echo "          Kanal-Hopping wird sonst mit Exit-Code 255 fehlschlagen."
            echo "          sudo setcap cap_net_admin+ep \$(which iw)"
        fi
    fi
fi

echo
if [ "$FAIL" -eq 0 ]; then
    echo "== Ergebnis: Grundvoraussetzungen erfüllt. =="
    echo "   Nächster Schritt: Interface in Monitor-Mode setzen (siehe ANLEITUNG.md)"
    echo "   und DroneWatch mit --no-bt --no-adsb --no-starlink starten."
    exit 0
else
    echo "== Ergebnis: Mindestens ein Problem gefunden (siehe [FEHLER] oben). =="
    exit 1
fi
