#!/usr/bin/env python3
"""
Synthetischer Test für _LinuxWiFiScanner (main.py, Version 1.2.0+).

Ab 1.2.0 nutzt der Parser echte IE-Struktur-Validierung (Tag 0xDD +
ASTM-OUI FA:0B:BC) statt blinder Byte-Paar-Suche -- siehe
_find_astm_ie_payload(). Dieser Test baut deshalb vollständige,
struktur-korrekte Beacon-Frames (Radiotap + 802.11-Header + fester
12-Byte-Block + echte IE-Liste), keine bloßen Marker-Bytes irgendwo im
Frame.

Wird als eigenständiges Skript ausgeführt (kein pytest nötig):
    python3 test_linux_wifi_parser.py
"""
import struct, sys, os, time, subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import main as dw  # noqa: E402
sys.excepthook = sys.__excepthook__  # main.py's Crash-Handler ruft input()
                                      # auf -- im Test wollen wir stattdessen
                                      # einen normalen Traceback + Exit-Code.


def build_radiotap(length=8):
    assert length >= 4
    header = struct.pack('<BBH', 0, 0, length)
    return header + bytes(length - len(header))


def build_80211_header(frame_type, subtype, ta_mac_bytes, ra_mac_bytes=b'\xff'*6):
    fc0 = (subtype << 4) | (frame_type << 2)
    fc1 = 0x00
    duration = b'\x00\x00'
    addr1 = ra_mac_bytes
    addr2 = ta_mac_bytes
    addr3 = b'\xAA'*6
    seqctl = b'\x00\x00'
    return bytes([fc0, fc1]) + duration + addr1 + addr2 + addr3 + seqctl


def build_beacon_fixed_fields():
    # Timestamp(8) + Beacon-Interval(2) + Capability-Info(2) = 12 Byte
    return bytes(8) + b'\x64\x00' + b'\x01\x04'


def build_ssid_ie(ssid=b'TestAP'):
    return bytes([0x00, len(ssid)]) + ssid  # Tag 0 = SSID


def build_astm_vendor_ie(odid_payload: bytes, app_code=0x0D, oui_type=0x0D):
    # Tag 0xDD (Vendor Specific) + Länge + OUI(3) + OUI-Type(1) + App-Code(1) + Payload
    oui = dw._LinuxWiFiScanner._ASTM_OUI
    body = oui + bytes([oui_type]) + bytes([app_code]) + odid_payload
    return bytes([0xDD, len(body)]) + body


def build_foreign_vendor_ie(odid_looking_payload: bytes):
    # Vendor-IE mit ANDERER OUI (z.B. Microsoft WMM) -- darf NICHT als
    # ODID gewertet werden, selbst wenn der Payload zufällig wie eine
    # gültige ASTM-Nachricht aussieht.
    foreign_oui = bytes([0x00, 0x50, 0xF2])
    body = foreign_oui + bytes([0x02]) + odid_looking_payload
    return bytes([0xDD, len(body)]) + body


def build_basic_id_payload():
    header = bytes([(0x0 << 4) | 0x2])  # msg_type=0 (Basic ID), proto=2
    rest = bytes(24)
    return header + rest  # 25 Byte


def build_message_pack_looking_payload():
    # msg_type=0xF (Message Pack) mit count=0 -> deckt exakt das
    # beobachtete Fehlalarm-Muster ab (Feld nach dem ersten Byte fast
    # beliebig, nur High-Nibble 0xF nötig)
    header = bytes([(0xF << 4) | 0x2])
    rest = bytes(24)
    return header + rest


def run():
    updates = []
    orig_update = dw.drone_db.update
    dw.drone_db.update = lambda mac, msgs, source: updates.append((mac, msgs, source))
    try:
        scanner = dw._LinuxWiFiScanner(iface="wlan1", demo_gen=None)
        ta = bytes.fromhex('58B8583A6AF4')   # DJI Mini 4 Pro MAC aus Handoff
        ta2 = bytes.fromhex('E47A2CD5295F')  # DJI Neo MAC aus Handoff

        def make_beacon_frame(ta_mac, ies: bytes, radiotap_len=8, subtype=0x8):
            rt = build_radiotap(radiotap_len)
            hdr = build_80211_header(0, subtype, ta_mac)
            body = build_beacon_fixed_fields() + ies
            return rt + hdr + body

        # -- Test 1: Beacon mit echter ASTM-Vendor-IE + Basic-ID --------
        ies = build_ssid_ie() + build_astm_vendor_ie(build_basic_id_payload())
        frame = make_beacon_frame(ta, ies)

        updates.clear()
        scanner._parse_frame(frame, "wlan1")
        assert len(updates) == 1, f"Erwartete 1 Erkennung, bekam {len(updates)}"
        mac, msgs, source = updates[0]
        expected_mac = ':'.join(f'{b:02X}' for b in ta)
        assert mac == expected_mac, f"MAC falsch: {mac} != {expected_mac}"
        assert msgs[0]["type"] == "Basic ID"
        print(f"[OK] Test 1: Beacon mit echter ASTM-Vendor-IE (Basic ID) erkannt, MAC={mac}")

        # -- Test 2: Probe-Response (subtype 0x5) wird ebenfalls geprüft -
        ies2 = build_astm_vendor_ie(build_basic_id_payload())
        frame2 = make_beacon_frame(ta2, ies2, radiotap_len=16, subtype=0x5)

        updates.clear()
        scanner._parse_frame(frame2, "wlan1")
        assert len(updates) == 1, f"Probe-Response: erwartete 1 Erkennung, bekam {len(updates)}"
        mac2 = updates[0][0]
        expected_mac2 = ':'.join(f'{b:02X}' for b in ta2)
        assert mac2 == expected_mac2, f"MAC falsch: {mac2} != {expected_mac2}"
        print(f"[OK] Test 2: Probe-Response + 16B-Radiotap korrekt erkannt, MAC={mac2}")

        # -- Test 3: Data-Frame wird ignoriert ---------------------------
        rt3 = build_radiotap(8)
        hdr3 = build_80211_header(2, 0x0, ta)  # type=2 = Data
        frame3 = rt3 + hdr3 + build_beacon_fixed_fields() + ies
        updates.clear()
        scanner._parse_frame(frame3, "wlan1")
        assert len(updates) == 0, "Data-Frame hätte NICHT als ODID erkannt werden dürfen"
        print("[OK] Test 3: Data-Frame korrekt ignoriert")

        # -- Test 4 (REGRESSIONSTEST): der real beobachtete Fehlalarm ---
        # Szenario aus dem Pi-5-Log vom 14.08.2026: ein Beacon OHNE
        # ASTM-Vendor-IE, aber mit anderem Inhalt, der (bei der alten
        # blinden Marker-Suche) zufällig als "Message Pack" durchging.
        # Wir bilden das Muster direkt nach: SSID-IE + fremde Vendor-IE
        # mit einem Payload, der wie eine gültige Message-Pack-Nachricht
        # aussieht (High-Nibble 0xF), aber unter der FALSCHEN OUI liegt.
        ies4 = build_ssid_ie(b'HomeRouter') + build_foreign_vendor_ie(
            build_message_pack_looking_payload())
        frame4 = make_beacon_frame(ta, ies4)

        updates.clear()
        scanner._parse_frame(frame4, "wlan1")
        assert len(updates) == 0, (
            "REGRESSION: Beacon ohne echte ASTM-OUI wurde trotzdem als "
            "ODID gewertet -- genau der Fehlalarm vom 14.08.2026!")
        print("[OK] Test 4 (Regression): Fremde Vendor-IE mit "
              "'Message-Pack-artigem' Inhalt korrekt verworfen (kein Fehlalarm mehr)")

        # -- Test 5: NAN-artiger Vendor-Action-Frame wird klassifiziert,
        #    aber NICHT als ODID dekodiert (Action-Frames bewusst ohne
        #    Payload-Extraktion, siehe main.py-Kommentar) --------------
        rt5 = build_radiotap(8)
        hdr5 = build_80211_header(0, 0xD, ta2)  # Action
        nan_body = bytes([0x04, 0x09]) + dw._LinuxWiFiScanner._WFA_OUI + bytes([0x13]) + b'\x00'*10
        frame5 = rt5 + hdr5 + nan_body

        scanner._stats["action_nan_vendor"] = 0
        updates.clear()
        scanner._parse_frame(frame5, "wlan1")
        assert scanner._stats["action_nan_vendor"] == 1, "NAN-Vendor-Action-Frame nicht erkannt"
        assert len(updates) == 0, "Action-Frame hätte NICHT als ODID dekodiert werden dürfen"
        print("[OK] Test 5: NAN-Vendor-Action-Frame klassifiziert, "
              "keine (verfrühte) ODID-Dekodierung")

        # -- Test 6: IFF_UP-Bit-Logik (reine Funktion, kein /sys nötig) -
        assert dw._LinuxWiFiScanner._flags_indicate_up('0x1003') is True
        assert dw._LinuxWiFiScanner._flags_indicate_up('0x1002') is False
        assert dw._LinuxWiFiScanner._flags_indicate_up('0x1') is True
        assert dw._LinuxWiFiScanner._flags_indicate_up('0x0') is False
        print("[OK] Test 6: IFF_UP-Flag-Erkennung (0x1003->up, 0x1002->down) korrekt")

        print("\nALLE TESTS BESTANDEN (6/6)")

        # -- Test 7: _ChannelHopper ruft 'iw ... set channel' korrekt auf,
        #    rotiert durch die Kanalliste, respektiert Dwell-Minimum ------
        calls = []
        orig_run = subprocess.run
        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            class R: returncode = 0
            return R()
        subprocess.run = fake_run
        try:
            hopper = dw._ChannelHopper("wlan1", [1, 6, 11], dwell_ms=10)
            hopper.start()
            time.sleep(0.2)  # sollte für mehrere Hops reichen (Dwell >= 50ms Minimum)
            hopper.stop()
        finally:
            subprocess.run = orig_run

        assert len(calls) >= 2, f"Erwartete mehrere Kanalwechsel, bekam {len(calls)}"
        for c in calls:
            assert c[:4] == ['iw', 'dev', 'wlan1', 'set'], f"Unerwarteter Befehl: {c}"
            assert c[4] == 'channel'
            assert int(c[5]) in (1, 6, 11)
        assert hopper.current_channel in (1, 6, 11)
        print(f"[OK] Test 7: ChannelHopper rotiert korrekt durch Kanalliste "
              f"({len(calls)} Wechsel in 0.2s, z.B. {calls[0]})")

        print("\nALLE TESTS BESTANDEN (7/7)")

        # -- Test 8: OUI-Type-Byte wird korrekt zurückgegeben, nicht mehr
        #    blind übersprungen -----------------------------------------
        ies8 = build_astm_vendor_ie(build_basic_id_payload(), oui_type=0x0D)
        found = dw._LinuxWiFiScanner._find_astm_ie_payload(ies8)
        assert found is not None, "ASTM-IE hätte gefunden werden müssen"
        payload8, oui_type8 = found
        assert oui_type8 == 0x0D, f"OUI-Type falsch: erwartet 0x0D, bekam 0x{oui_type8:02X}"
        print(f"[OK] Test 8: OUI-Type-Byte korrekt extrahiert (0x{oui_type8:02X})")

        # -- Test 9 (Realwelt-Reproduktion): Pi-Log vom 14.08.2026 zeigte
        #    'unbekannte msg_type 0x6-0xD'-Funde mit über alle Vorkommen
        #    IDENTISCHEM restlichem Payload-Inhalt bei derselben MAC --
        #    ein Hinweis, dass es sich um eine ANDERE Vendor-IE-Substruktur
        #    handelt (evtl. DJI-proprietäres DroneID), nicht um echte
        #    fortlaufende ASTM-Nachrichtentypen. Wir bilden das Muster
        #    nach und prüfen: wird korrekt als 'Unknown' gefiltert (nicht
        #    in drone_db aufgenommen), aber das OUI-Type-Byte bleibt für
        #    spätere Analyse sichtbar/unterscheidbar von echtem ODID.
        #    HINWEIS: Nicht-druckbarer Präfix aus echter Capture übernommen
        #    (unbedenklich, keine Kennung); der ursprünglich anschließende
        #    Klartext-String ist hier durch einen FIKTIVEN Platzhalter
        #    gleicher Länge ersetzt (keine echte Seriennummer im Repo).
        fictional_rest = bytes.fromhex('f119050112') + b'FICTDR0NE0000TEST01'
        odid_oui_type = 0x0D
        dji_like_oui_type = 0x99  # bewusst ANDERER Wert als bei echtem ODID
        for header_byte in [0x65, 0x7e, 0x8e]:
            payload9 = bytes([header_byte]) + fictional_rest
            ies9 = build_astm_vendor_ie(payload9, oui_type=dji_like_oui_type)
            frame9 = make_beacon_frame(ta, ies9)
            updates.clear()
            scanner._parse_frame(frame9, "wlan1")
            assert len(updates) == 0, (
                f"Header-Byte 0x{header_byte:02X}: hätte als 'Unknown' "
                "gefiltert werden müssen, nicht in drone_db aufgenommen")
        print("[OK] Test 9 (Realwelt-Reproduktion): Muster aus dem Pi-Log "
              "(msg_type 0x6/0x7/0x8, identischer Payload-Rest) korrekt "
              "als unbekannt gefiltert, kein Fehleintrag in drone_db")

        print("\nALLE TESTS BESTANDEN (9/9)")

        # -- Test 10: _find_all_astm_ies erkennt MEHRERE ASTM-OUI-IEs in
        #    einem Frame (Diagnose für 1.3.5) ----------------------------
        ie_a = build_astm_vendor_ie(build_basic_id_payload(), oui_type=0x0D)
        ie_b = build_astm_vendor_ie(build_message_pack_looking_payload(), oui_type=0x0D)
        combined_ies = build_ssid_ie() + ie_a + ie_b
        all_found = dw._LinuxWiFiScanner._find_all_astm_ies(combined_ies)
        assert len(all_found) == 2, f"Erwartete 2 ASTM-OUI-IEs, bekam {len(all_found)}"
        print(f"[OK] Test 10: _find_all_astm_ies findet beide IEs in einem Frame "
              f"({len(all_found)} gefunden)")

        print("\nALLE TESTS BESTANDEN (10/10)")

        # -- Test 11: DJI-DroneID-Erweiterung -- Struktur wie im Pi-Log
        #    (14.08.2026) beobachtet (133-Byte-Block, ASTM-OUI, mehrere
        #    Klartext-Strings), aber mit FIKTIVEN Kennungen statt der
        #    echten Nutzerdaten (keine Seriennummer/Betreiber-ID im Repo).
        #    Prüft: proprietärer Fund wird korrekt erkannt, beide
        #    Platzhalter-Strings werden extrahiert -------------------
        fictional_elem_data_hex = (
            'fa0bbc0d24f119050112464943544452304e4530303030544553543031580000'
            '001122b5000000000000000000003e08d007d1070040ffff00003100000000'
            '00000000000000000000000000000000000000004104000000000000000001'
            '000000000000020000000000000051005859' '5a30303030544553544f504944'
            '3100000000000000')
        elem_data_full = bytes.fromhex(fictional_elem_data_hex)
        assert len(elem_data_full) == 133, f"Unerwartete Länge: {len(elem_data_full)}"
        fictional_payload = elem_data_full[4:]  # nach OUI(3)+OUI-Type(1)
        assert len(fictional_payload) > 30, "Testdaten-Setup fehlerhaft"

        strings_found = dw._LinuxWiFiScanner._extract_printable_strings(fictional_payload)
        assert any('FICTDR0NE0000TEST01' in s for s in strings_found), (
            f"Fiktive Test-Kennung 1 nicht gefunden in {strings_found}")
        assert any('XYZ0000TESTOPID1' in s for s in strings_found), (
            f"Fiktive Test-Kennung 2 nicht gefunden in {strings_found}")
        print(f"[OK] Test 11a: Beide fiktiven Klartext-Kennungen aus 133-Byte-"
              f"Block extrahiert: {strings_found}")

        # End-to-End über _parse_frame: Frame mit diesem Block bauen
        # und prüfen, dass drone_db.update mit dem neuen Typ aufgerufen wird
        ies11 = bytes([0xDD, len(elem_data_full)]) + elem_data_full
        frame11 = make_beacon_frame(ta, ies11)
        updates.clear()
        scanner._stats["dji_ext_decoded"] = 0
        scanner._parse_frame(frame11, "wlan1")
        dji_updates = [u for u in updates if u[1][0]["type"] == "DJI DroneID (proprietär, unverifiziert)"]
        assert len(dji_updates) == 1, f"Erwartete 1 DJI-Ext-Erkennung, bekam {len(dji_updates)}"
        assert scanner._stats["dji_ext_decoded"] == 1
        cand = dji_updates[0][1][0]["candidate_strings"]
        assert any('FICTDR0NE0000TEST01' in s for s in cand)
        assert any('XYZ0000TESTOPID1' in s for s in cand)
        print("[OK] Test 11b: End-to-End über _parse_frame -> drone_db.update "
              "mit korrekten (fiktiven) Kandidaten-Strings")

        print("\nALLE TESTS BESTANDEN (11/11)")

        # -- Test 12: KnownDronesStore -- Persistenz, exakte Zuordnung,
        #    Vorschlag bei ähnlicher (nur Endstellen abweichender) ID ---
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = os.path.join(tmpdir, "known_drones_test.json")
            store = dw.KnownDronesStore(path=store_path)

            # 12a: Zuweisung + exakte Abfrage
            store.assign("1581F6ZFICTIVE0EXAMPLE", "DJI Mini 4 Pro (Test)")
            assert store.get_type("1581F6ZFICTIVE0EXAMPLE") == "DJI Mini 4 Pro (Test)"
            assert store.get_type("UNBEKANNTE_ID") is None
            print("[OK] Test 12a: KnownDronesStore exakte Zuordnung funktioniert")

            # 12b: Persistenz -- neue Store-Instanz liest dieselbe Datei
            store2 = dw.KnownDronesStore(path=store_path)
            assert store2.get_type("1581F6ZFICTIVE0EXAMPLE") == "DJI Mini 4 Pro (Test)"
            print("[OK] Test 12b: KnownDronesStore-Daten überleben Neuinstanziierung (Klartext-Datei)")

            # 12c: Vorschlag bei ID, die sich nur in den letzten 3 Zeichen
            #      unterscheidet (Nutzer-Vorgabe aus der Anforderung)
            similar_id = "1581F6ZFICTIVE0EXAM999"  # nur letzte 3 Zeichen anders
            suggestion = store2.suggest(similar_id)
            assert suggestion is not None, "Erwartete einen Vorschlag für ähnliche ID"
            assert suggestion["suggested_type"] == "DJI Mini 4 Pro (Test)"
            print(f"[OK] Test 12c: Ähnlichkeits-Vorschlag funktioniert -> {suggestion}")

            # 12d: Komplett andere ID bekommt KEINEN Vorschlag
            unrelated = "ZZZZZZZZZZZZZZZZZZZZZ"
            assert store2.suggest(unrelated) is None
            print("[OK] Test 12d: Keine Fehl-Vorschläge bei unähnlichen IDs")

            # 12e: Löschen funktioniert
            store2.remove("1581F6ZFICTIVE0EXAMPLE")
            assert store2.get_type("1581F6ZFICTIVE0EXAMPLE") is None
            print("[OK] Test 12e: KnownDronesStore.remove entfernt Zuordnung korrekt")

        print("\nALLE TESTS BESTANDEN (12/12)")

        # -- Test 13: PossibleDroneNetworksRegistry -- SSID-Keyword-
        #    Erkennung und Timeout-Verhalten ------------------------------
        assert dw.PossibleDroneNetworksRegistry.matches_keyword("DJI-Neo-A1B2C3") is True
        assert dw.PossibleDroneNetworksRegistry.matches_keyword("Mein-Heimnetzwerk") is False
        assert dw.PossibleDroneNetworksRegistry.matches_keyword("FRITZ!Box 7590") is False
        assert dw.PossibleDroneNetworksRegistry.matches_keyword("mavic-3-pro-5g") is True
        print("[OK] Test 13a: SSID-Keyword-Heuristik erkennt Drohnen-typische "
              "Namen, keine Fehltreffer bei normalen Netzwerken")

        registry = dw.PossibleDroneNetworksRegistry(timeout_sec=120)
        registry.update("AA:BB:CC:DD:EE:FF", "DJI-Neo-Test")
        all_nets = registry.get_all()
        assert len(all_nets) == 1
        assert all_nets[0]["ssid"] == "DJI-Neo-Test"
        assert all_nets[0]["mac"] == "AA:BB:CC:DD:EE:FF"
        print("[OK] Test 13b: PossibleDroneNetworksRegistry speichert und "
              "liefert Funde korrekt zurück")

        # End-to-End über _parse_frame: Beacon mit Drohnen-artiger SSID
        ssid_ie = build_ssid_ie(b'DJI-Neo-EndToEnd')
        frame13 = make_beacon_frame(ta2, ssid_ie)
        dw.possible_drone_networks = dw.PossibleDroneNetworksRegistry()  # frisch
        scanner._parse_frame(frame13, "wlan1")
        found = dw.possible_drone_networks.get_all()
        assert len(found) == 1, f"Erwartete 1 SSID-Fund, bekam {len(found)}"
        assert found[0]["ssid"] == "DJI-Neo-EndToEnd"
        print("[OK] Test 13c: End-to-End über _parse_frame -> "
              "possible_drone_networks korrekt befüllt")

        print("\nALLE TESTS BESTANDEN (13/13)")

        # -- Test 14 (korrigiert, war 1.6.0-1.6.1 fehlerhaft konzipiert):
        #    Rücknahme der 1.6.0-Mehrblock-Dekodierung. Root Cause zweier
        #    aufeinanderfolgender Nutzermeldungen (15.08.2026): Blöcke
        #    >=30 Byte enthalten NICHT durchgängig echte ASTM-Nachrichten
        #    an jeder 25-Byte-Grenze -- schon die ursprüngliche manuelle
        #    Analyse hatte nur Offset 0 und Offset 100 als sinnvoll
        #    identifiziert, 25/50/75 waren reine Binärdaten. 1.6.0 hat
        #    trotzdem ALLE Blöcke als Nachrichten interpretiert, was
        #    plausibel aussehende, aber falsche Location-Daten produzierte
        #    (u.a. alt_geo=6841m -- höher als der Mount Everest;
        #    status=15 -- kein gültiger ASTM-Wert) und massenhaft
        #    'Geister-Erkennungen'. Jetzt: strukturierte ASTM-Dekodierung
        #    NUR NOCH für Payloads exakt einer Nachrichtenlänge
        #    (25-29 Byte) -- größere Blöcke bekommen ausschließlich die
        #    bereits verifizierte Klartext-String-Extraktion, KEINEN
        #    Strukturzugriff mehr auf die Binärabschnitte dazwischen.
        import struct as _struct

        def build_location_chunk(lat_deg, lon_deg, proto=2):
            header = bytes([(0x1 << 4) | proto])
            lat_i32 = int(round(lat_deg * 1e7))
            lon_i32 = int(round(lon_deg * 1e7))
            body = bytes([0x00])
            body += _struct.pack('<i', lat_i32)
            body += _struct.pack('<i', lon_i32)
            body += _struct.pack('<H', 1500)
            body += _struct.pack('<H', 1500)
            body += _struct.pack('<H', 1500)
            body += bytes([0x00, 10, 127, 0])
            body += _struct.pack('<H', 0)
            body = body[:24].ljust(24, b'\x00')
            return header + body  # 25 Byte

        # 14a: Einzelne Nachricht (25 Byte) mit echten Koordinaten wird
        #      weiterhin korrekt strukturiert dekodiert -- das ist der
        #      vertrauenswürdige Kernfall, der NICHT verloren gehen darf.
        single_location = build_location_chunk(52.5200, 13.4050)
        ies14a = build_astm_vendor_ie(single_location, oui_type=0x0D)
        frame14a = make_beacon_frame(ta, ies14a)
        updates.clear()
        scanner._parse_frame(frame14a, "wlan1")
        loc_updates_a = [u for u in updates if u[1][0].get("type") == "Location"]
        assert len(loc_updates_a) == 1, (
            f"Einzelne 25-Byte-Location-Nachricht hätte weiterhin erkannt "
            f"werden müssen, bekam {len(loc_updates_a)} Treffer")
        assert abs(loc_updates_a[0][1][0]["latitude"] - 52.52) < 0.001
        print("[OK] Test 14a: Einzelne 25-Byte-Nachricht wird weiterhin "
              "korrekt strukturiert dekodiert (Kernfall bleibt erhalten)")

        # 14b: Großer Block (>=30 Byte, mehrere aneinandergereihte
        #      'Nachrichten' inkl. einer mit erfundenen Garbage-Koordinaten)
        #      darf JETZT KEINE einzige strukturierte ASTM-Nachricht mehr
        #      erzeugen -- nur noch die Klartext-String-Extraktion.
        garbage_chunk = bytes([(0x1 << 4) | 2]) + bytes([0x00]) + \
            _struct.pack('<i', 950000000) + _struct.pack('<i', 500000000) + \
            bytes(24 - 9)
        garbage_chunk = garbage_chunk[:25].ljust(25, b'\x00')
        real_chunk = build_location_chunk(52.5200, 13.4050)
        basic_chunk = build_basic_id_payload()
        multi_payload = garbage_chunk + real_chunk + basic_chunk
        assert len(multi_payload) == 75

        ies14b = build_astm_vendor_ie(multi_payload, oui_type=0x0D)
        frame14b = make_beacon_frame(ta, ies14b)
        updates.clear()
        scanner._parse_frame(frame14b, "wlan1")

        # Nur Updates aus dem ALTEN, bewusst deaktivierten Multi-Chunk-
        # ASTM-Pfad zählen (Source ohne 'DJI-Ext'-Suffix) -- Updates aus
        # der NEUEN, gezielten DJI-Ext-Lat/Lon-Extraktion (Source MIT
        # 'DJI-Ext'-Suffix, siehe Test 15) sind beabsichtigt und dürfen
        # hier nicht als Regression gewertet werden.
        structured_types = {"Location", "Basic ID", "Auth", "Self ID",
                             "System", "Operator ID", "Message Pack"}
        structured_updates = [u for u in updates
                               if u[1][0].get("type") in structured_types
                               and "DJI-Ext" not in u[2]]
        assert len(structured_updates) == 0, (
            f"Erwartete KEINE strukturierten Erkennungen aus dem alten "
            f"Multi-Chunk-ASTM-Pfad (kein vertrauenswürdiger Byte-"
            f"Alignment-Nachweis), bekam {len(structured_updates)}: "
            f"{[u[1][0].get('type') for u in structured_updates]}")
        print("[OK] Test 14b: Großer Multi-Byte-Block erzeugt korrekt KEINE "
              "strukturierten ASTM-Erkennungen mehr über den alten Pfad "
              "(verhindert Geister-Daten wie 'alt_geo=6841m' aus der "
              "Nutzermeldung)")

        print("\nALLE TESTS BESTANDEN (14/14)")

        # -- Test 15: DJI-Ext-Lat/Lon-Extraktion (empirisch gefundene
        #    Byte-Offsets 34/38 im Payload) -- mit FIKTIVEN Koordinaten,
        #    keine echten Standortdaten im Repo. -----------------------
        def build_dji_ext_block_with_location(lat_deg, lon_deg, total_len=133):
            """Baut einen strukturell realistischen DJI-Ext-Block (Länge
            wie real beobachtet), mit fiktiven Lat/Lon-Werten exakt an
            den empirisch gefundenen Offsets 34/38 platziert."""
            block = bytearray(total_len)
            lat_i32 = int(round(lat_deg * 1e7))
            lon_i32 = int(round(lon_deg * 1e7))
            block[34:38] = _struct.pack('<i', lat_i32)
            block[38:42] = _struct.pack('<i', lon_i32)
            # Etwas Text hineinstreuen, damit auch die String-Extraktion
            # nebenbei mitgetestet wird (unabhängiger Pfad, siehe Test 11)
            fake_text = b'FICTLOCTEST0000001'
            block[10:10+len(fake_text)] = fake_text
            return bytes(block)

        # 15a: Fiktive, aber gültige Koordinaten (z.B. mittig im
        #      Atlantik, garantiert kein Bezug zu echten Testdaten)
        fake_lat, fake_lon = 10.123456, -30.654321
        loc_block = build_dji_ext_block_with_location(fake_lat, fake_lon)
        ies15a = build_astm_vendor_ie(loc_block, oui_type=0x0D)
        frame15a = make_beacon_frame(ta2, ies15a)

        updates.clear()
        scanner._parse_frame(frame15a, "wlan1")
        dji_loc_updates = [u for u in updates
                            if u[1][0].get("type") == "Location"
                            and "DJI-Ext" in u[2]]
        assert len(dji_loc_updates) == 1, (
            f"Erwartete 1 DJI-Ext-Location-Erkennung, bekam {len(dji_loc_updates)}")
        got_lat = dji_loc_updates[0][1][0]["latitude"]
        got_lon = dji_loc_updates[0][1][0]["longitude"]
        assert abs(got_lat - fake_lat) < 1e-6, f"Falsche Latitude: {got_lat}"
        assert abs(got_lon - fake_lon) < 1e-6, f"Falsche Longitude: {got_lon}"
        print(f"[OK] Test 15a: DJI-Ext-Lat/Lon-Extraktion an Offset 34/38 "
              f"korrekt (lat={got_lat}, lon={got_lon}, fiktive Testkoordinate)")

        # 15b: (0,0) an den Offsets -- muss als 'kein Fix' verworfen werden
        no_fix_block = bytearray(133)  # alles Nullen = kein Fix
        no_fix_block[10:10+len(b'NOFIXTEST00000001')] = b'NOFIXTEST00000001'
        ies15b = build_astm_vendor_ie(bytes(no_fix_block), oui_type=0x0D)
        frame15b = make_beacon_frame(ta2, ies15b)
        updates.clear()
        scanner._parse_frame(frame15b, "wlan1")
        dji_loc_updates_b = [u for u in updates
                              if u[1][0].get("type") == "Location"
                              and "DJI-Ext" in u[2]]
        assert len(dji_loc_updates_b) == 0, (
            "(0,0)-Koordinate (kein Fix) hätte NICHT als Location-Erkennung "
            "gewertet werden dürfen")
        print("[OK] Test 15b: (0,0)-Nullwert (kein GPS-Fix) korrekt verworfen, "
              "keine Fehl-Erkennung")

        print("\nALLE TESTS BESTANDEN (15/15)")

        # -- Test 16: Gewichtetes Kanal-Hopping -- volle Abdeckung bleibt
        #    strukturell garantiert, gewichtete Kanäle werden häufiger
        #    besucht, aber kein Kanal wird je ausgeschlossen. Direkter
        #    Anlass: Nutzer-Einwand vom 15.08.2026 (reines Fixieren auf
        #    einen Kanal würde andere Hersteller/Geräte unsichtbar
        #    machen). -----------------------------------------------
        base_channels = [1, 6, 11, 2, 3, 4, 5, 7, 8, 9, 10, 12, 13]
        hopper16 = dw._ChannelHopper("wlan1", base_channels, dwell_ms=100)

        # 16a: Ohne Gewichtung -- jeder Kanal genau einmal pro Zyklus
        assert hopper16.channels == base_channels
        print("[OK] Test 16a: Ohne Gewichtung entspricht die Sequenz "
              "exakt der Basis-Kanalliste (unverändertes Verhalten)")

        # 16b: Mit Gewichtung -- ALLE Basiskanäle weiterhin mindestens
        #      einmal enthalten (strukturelle Abdeckungs-Garantie), der
        #      gewichtete Kanal (6) erscheint mehrfach
        hopper16.set_weights({6: 5})  # Kanal 6 bekommt 5 Besuche/Zyklus
        seq = hopper16.channels
        for ch in base_channels:
            assert ch in seq, f"Kanal {ch} fehlt komplett in der Sequenz -- Abdeckungslücke!"
        assert seq.count(6) == 5, f"Erwartete 5x Kanal 6, bekam {seq.count(6)}x"
        for ch in base_channels:
            if ch != 6:
                assert seq.count(ch) == 1, f"Kanal {ch} hätte nur 1x vorkommen sollen"
        print(f"[OK] Test 16b: Gewichtung korrekt -- Kanal 6 erscheint "
              f"5x, ALLE anderen 12 Kanäle weiterhin je 1x enthalten "
              f"(keine Abdeckungslücke), Sequenzlänge={len(seq)}")

        # 16c: Trefferverfolgung + automatische Neugewichtung
        scanner16 = dw._LinuxWiFiScanner(iface="wlan1", demo_gen=None)
        scanner16._hopper = dw._ChannelHopper("wlan1", base_channels, dwell_ms=100)
        for _ in range(3):
            scanner16._record_channel_hit(11)  # 3 Treffer auf Kanal 11
        scanner16._last_reweight = 0.0  # erzwingt sofortige Neugewichtung
        scanner16._maybe_reweight_channels()
        seq16c = scanner16._hopper.channels
        for ch in base_channels:
            assert ch in seq16c, f"Kanal {ch} fehlt nach automatischer Neugewichtung!"
        assert seq16c.count(11) > 1, "Kanal 11 hätte nach 3 Treffern bevorzugt werden müssen"
        print(f"[OK] Test 16c: Automatische Neugewichtung nach echten Treffern "
              f"funktioniert (Kanal 11: {seq16c.count(11)}x), volle Abdeckung erhalten")

        # 16d: Alte Treffer (>90s) verfallen -- Gewichtung folgt dem
        #      AKTUELLEN Geschehen, nicht der gesamten Session-Historie
        scanner16b = dw._LinuxWiFiScanner(iface="wlan1", demo_gen=None)
        scanner16b._channel_hits[7] = [time.time() - 200]  # sehr alter Treffer
        scanner16b._record_channel_hit(7)  # neuer Treffer -> Bereinigung wird ausgelöst
        assert len(scanner16b._channel_hits[7]) == 1, (
            "Alter Treffer (>90s) hätte verworfen werden müssen")
        print("[OK] Test 16d: Veraltete Kanal-Treffer (>90s) werden korrekt "
              "verworfen, Gewichtung bleibt aktuell")

        print("\nALLE TESTS BESTANDEN (16/16)")

        # -- Test 17: _find_all_vendor_ies findet Vendor-IEs mit
        #    BELIEBIGER OUI, nicht nur ASTM -- Grundlage für die Suche
        #    nach versteckter DJI-Telemetrie in einer separaten IE. ---
        astm_ie = build_astm_vendor_ie(build_basic_id_payload(), oui_type=0x0D)
        foreign_oui = bytes([0x60, 0x60, 0x1F])  # fiktive, andere OUI
        foreign_body = foreign_oui + bytes([0xAA, 0xBB, 0xCC, 0xDD])
        foreign_ie = bytes([0xDD, len(foreign_body)]) + foreign_body
        combined = build_ssid_ie() + astm_ie + foreign_ie

        all_vendor = dw._LinuxWiFiScanner._find_all_vendor_ies(combined)
        assert len(all_vendor) == 2, f"Erwartete 2 Vendor-IEs, bekam {len(all_vendor)}"
        found_ouis = {oui for oui, ed in all_vendor}
        assert dw._LinuxWiFiScanner._ASTM_OUI in found_ouis
        assert foreign_oui in found_ouis
        print("[OK] Test 17: _find_all_vendor_ies findet sowohl die ASTM-OUI-IE "
              "als auch eine IE mit fremder OUI -- Grundlage für die Suche nach "
              "versteckter DJI-Telemetrie in separaten Vendor-IEs")

        print("\nALLE TESTS BESTANDEN (17/17)")
        return 0
    finally:
        dw.drone_db.update = orig_update


def run_buzzer_and_dronedb_tests():
    """Separate Testfunktion, da die WiFi-Parser-Tests oben drone_db.update
    bewusst durch eine Aufzeichnungs-Funktion ersetzen (zur Isolation der
    reinen Parser-Logik) -- hier wird dagegen die ECHTE update()-Methode
    gebraucht, um Schlüsselverwaltung/Umschlüsselung und den Buzzer-
    Trigger zu testen. Nutzt eine Mock-PWM-GPIO-Hardware (gpiozero.pins.
    mock), funktioniert also auch ohne echten Raspberry Pi."""
    from gpiozero import Device
    from gpiozero.pins.mock import MockFactory, MockPWMPin
    Device.pin_factory = MockFactory(pin_class=MockPWMPin)

    import importlib
    if "main" in sys.modules:
        importlib.reload(sys.modules["main"])
    dw2 = sys.modules.get("main") or __import__("main")

    assert dw2.buzzer_alert.enabled is True, (
        "Buzzer hätte mit Mock-PWM-Hardware aktiv sein müssen")
    print("[OK] Test 18: Buzzer mit Mock-PWM-Hardware korrekt initialisiert")

    play_calls = []
    orig_play_sequence = dw2.buzzer_alert._play_sequence
    def counting_play_sequence():
        play_calls.append(time.time())
        orig_play_sequence()
    dw2.buzzer_alert._play_sequence = counting_play_sequence

    # Test 19: Neue Drohne (mit Basic ID, wird auf UAS-ID umgeschlüsselt) -> Buzzer
    dw2.drone_db.update('AA:BB:CC:DD:EE:01', [{'type': 'Basic ID', 'uas_id': 'TESTDRONE1'}], 'Test')
    time.sleep(0.8)
    assert len(play_calls) == 1, f"Erwartete 1 Auslösung, bekam {len(play_calls)}"
    assert len(dw2.drone_db._db) == 1, f"Erwartete 1 DB-Eintrag, bekam {len(dw2.drone_db._db)}"
    print("[OK] Test 19: Neue Drohne (Basic ID) löst Buzzer aus, 1 DB-Eintrag")

    # Test 20 (Regressionstest für gefundenen Geister-Eintrag-Bug, DB-Teil
    # weiterhin gültig -- Buzzer-Erwartung SEIT 16.08.2026 geändert:
    # 'immer ein Ton, auch bei bereits bekannten Drohnen' ist jetzt das
    # gewünschte Verhalten, ein erneuter Ton hier ist also KORREKT,
    # nicht mehr ein Fehler):
    # SELBE Drohne, Update OHNE erneute Basic-ID -- vor dem Geister-
    # Eintrag-Fix erzeugte das einen zweiten, doppelten DB-Eintrag unter
    # der MAC-Adresse (der Datensatz war zuvor bereits auf die UAS-ID
    # umgeschlüsselt worden). Der DB-Eintrags-Teil dieses Tests bleibt
    # deshalb unverändert wichtig.
    dw2.drone_db.update('AA:BB:CC:DD:EE:01', [{'type': 'Location', 'latitude': 52.0, 'longitude': 13.0}], 'Test')
    time.sleep(0.8)
    assert len(play_calls) == 2, (
        f"Erwartete 2 Auslösungen (bekannte Drohne löst seit der neuen "
        f"Anforderung ebenfalls aus), bekam {len(play_calls)}")
    assert len(dw2.drone_db._db) == 1, (
        f"Erwartete weiterhin 1 DB-Eintrag, bekam {len(dw2.drone_db._db)} -- Geister-Eintrag!")
    print("[OK] Test 20 (Regression, angepasst): Update ohne Basic-ID derselben "
          "Drohne löst JETZT ebenfalls einen Ton aus (neue Anforderung), "
          "aber weiterhin KEIN Geister-Eintrag")

    # Test 21: Zweite, ECHTE neue Drohne -> erneut ausgelöst
    dw2.drone_db.update('AA:BB:CC:DD:EE:02', [{'type': 'Basic ID', 'uas_id': 'TESTDRONE2'}], 'Test')
    time.sleep(0.8)
    assert len(play_calls) == 3, f"Erwartete 3 Auslösungen, bekam {len(play_calls)}"
    assert len(dw2.drone_db._db) == 2
    print("[OK] Test 21: Zweite echte neue Drohne löst ebenfalls Buzzer aus, "
          "2 DB-Einträge total")

    # Test 22: Schnelle Folge von Sichtungen WÄHREND eine Wiedergabe noch
    # läuft -- dürfen sich NICHT aufstauen (sonst würde der Buzzer bei
    # aktiver Drohne zunehmend zeitversetzt/verzögert 'nachlaufen').
    # play_new_drone_alert() nutzt dafür ein nicht-blockierendes Lock --
    # überspringt neue Trigger, statt sie in einer wachsenden
    # Warteschlange zu sammeln.
    play_calls.clear()
    for i in range(5):
        dw2.drone_db.update('TESTDRONE1',
                             [{'type': 'Location', 'latitude': 52.0+i*0.001, 'longitude': 13.0}],
                             'Test')
        time.sleep(0.05)  # deutlich schneller als eine Wiedergabe dauert (~0.66s)
    time.sleep(1.5)
    assert len(play_calls) < 5, (
        f"Erwartete deutlich weniger als 5 tatsächliche Wiedergaben "
        f"(Skip-Verhalten statt Warteschlange), bekam {len(play_calls)}")
    print(f"[OK] Test 22: Nur {len(play_calls)} von 5 schnell aufeinander-"
          f"folgenden Triggern tatsächlich abgespielt -- Rest korrekt "
          f"übersprungen statt aufgestaut (kein wachsender Rückstand)")

    print("\nALLE BUZZER-/DRONEDB-TESTS BESTANDEN (22/22 gesamt)")


if __name__ == "__main__":
    exit_code = run()
    if exit_code == 0:
        run_buzzer_and_dronedb_tests()
    sys.exit(exit_code)
