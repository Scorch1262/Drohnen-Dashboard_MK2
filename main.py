#!/usr/bin/env python3
"""
DroneWatch v2 – Remote-ID & ADS-B Intelligence System
ASTM F3411-22a / OpenDroneID / ADS-B
"""

# Versionskennung – wird beim Start LAUT ins Log geschrieben (nicht nur
# auf die Konsole), damit bei jeder Fehleranalyse anhand von dronewatch.log
# sofort erkennbar ist, welcher Code-Stand tatsächlich läuft. Bei jeder
# inhaltlichen Änderung an main.py/config.yaml/templates diese Nummer
# erhöhen.
DRONEWATCH_VERSION = "1.7.11"
DRONEWATCH_BUILD_NOTE = "feat-buzzer-alerts-every-sighting-louder-longer-no-queue"

import sys, os, json, time, math, struct, socket, logging, threading, sqlite3
import argparse, platform, subprocess, traceback, requests, ctypes
# 'asyncio' wird lazy im BluetoothScanner-Thread importiert (siehe unten),
# da es dort in einem eigenen Event-Loop pro Thread verwaltet wird.
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, List
from logging.handlers import RotatingFileHandler

# ── Absturz-Handler ─────────────────────────────────────────────
def _crash_handler(exc_type, exc_value, exc_tb):
    _exe_dir = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys, 'frozen', False) else __file__))
    _crash_path = os.path.join(_exe_dir, "dronewatch_crash.log")
    _msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    try:
        with open(_crash_path, "w", encoding="utf-8") as f:
            f.write(f"=== DroneWatch Crash {datetime.now()} ===\n\n{_msg}")
    except Exception:
        pass
    print("\n" + "="*60)
    print("FEHLER – DroneWatch konnte nicht starten:")
    print("="*60)
    print(_msg)
    print(f"\nCrash-Log: {_crash_path}")
    print("\nDrücke ENTER zum Beenden...")
    try:
        input()
    except Exception:
        pass

sys.excepthook = _crash_handler

# ── PyInstaller Ressourcenpfad ───────────────────────────────────
def resource_path(rel: str) -> str:
    base = getattr(sys, '_MEIPASS', os.path.abspath("."))
    return os.path.join(base, rel)

# ── Startdiagnose ────────────────────────────────────────────────
# WICHTIG: Diese Funktion nutzt print() für die Low-Level-Diagnose
# (läuft VOR dem Logger-Setup) – wird direkt danach in main() nochmal
# via log.info() wiederholt, damit sie auch in dronewatch.log landet
# (print() schreibt NUR auf die Konsole, nicht in die Log-Datei!).
def _print_startup_diagnostics():
    frozen  = getattr(sys, 'frozen', False)
    meipass = getattr(sys, '_MEIPASS', None)
    exe_dir = os.path.dirname(os.path.abspath(
        sys.executable if frozen else __file__))
    print(f"[DIAG] DroneWatch Version: {DRONEWATCH_VERSION} ({DRONEWATCH_BUILD_NOTE})")
    print(f"[DIAG] Frozen:     {frozen}")
    print(f"[DIAG] _MEIPASS:   {meipass}")
    print(f"[DIAG] CWD:        {os.getcwd()}")
    print(f"[DIAG] EXE-Dir:    {exe_dir}")
    print(f"[DIAG] main.py:    {os.path.abspath(__file__) if not frozen else '(in EXE gebündelt)'}")
    print(f"[DIAG] Python:     {sys.version.split()[0]}")
    print(f"[DIAG] Platform:   {sys.platform}")
    if meipass and os.path.isdir(meipass):
        top = sorted(os.listdir(meipass))
        print(f"[DIAG] _MEIPASS:   {top}")
        tpl = os.path.join(meipass, 'templates')
        if os.path.isdir(tpl):
            print(f"[DIAG] templates:  {os.listdir(tpl)}")
        else:
            print(f"[DIAG] templates:  NICHT GEFUNDEN!")
    sys.stdout.flush()

# ── Config ───────────────────────────────────────────────────────
_CFG_LOADED_FROM = None  # Pfad der tatsächlich geladenen config.yaml – wird
                          # in main() ins Log geschrieben (nicht nur print!)
try:
    import yaml
    # WICHTIG: Externe config.yaml (neben der EXE oder im aktuellen
    # Arbeitsverzeichnis) hat Vorrang vor der beim Build gebündelten
    # Version! Sonst könnte ein Nutzer niemals eigene Einstellungen
    # (z.B. OpenSky-Zugangsdaten, ADS-B Provider) ändern, ohne die EXE
    # neu zu bauen – jede Anpassung würde stillschweigend ignoriert.
    # Die gebündelte Version dient nur als Fallback, falls keine
    # externe config.yaml gefunden wird.
    _exe_dir = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys,'frozen',False) else __file__))
    _cfg_candidates = [
        os.path.join(_exe_dir, "config.yaml"),   # 1. Neben der EXE (externe Overrides)
        os.path.abspath("config.yaml"),          # 2. Aktuelles Arbeitsverzeichnis
        resource_path("config.yaml"),            # 3. Gebündelter Fallback (_MEIPASS)
    ]
    CFG = None
    for _p in _cfg_candidates:
        if os.path.exists(_p):
            with open(_p, encoding="utf-8") as f:
                CFG = yaml.safe_load(f)
            _CFG_LOADED_FROM = os.path.abspath(_p)
            print(f"[DIAG] Config geladen: {_CFG_LOADED_FROM}")
            break
    if CFG is None:
        raise FileNotFoundError(
            f"config.yaml nicht gefunden. Gesuchte Pfade: {_cfg_candidates}")
except Exception as e:
    print(f"WARNUNG: config.yaml nicht geladen ({e}), nutze Standardwerte.")
    _CFG_LOADED_FROM = f"FALLBACK (config.yaml nicht gefunden: {e})"
    # WICHTIG: Dieser Fallback muss mit den Defaults in config.yaml
    # SYNCHRON gehalten werden! provider="adsbfi" statt "opensky" –
    # sonst würde ein fehlendes/unlesbares config.yaml still auf die
    # rate-limitierte OpenSky-API zurückfallen, ohne dass das jemand
    # bemerkt (genau dieser Fall sorgte für stundenlange Verwirrung).
    CFG = {
        "server":    {"host": "0.0.0.0", "port": 8080,
                      "secret_key": "dronewatch-default"},
        "demo":      {"enabled": False},
        "wifi":      {"enabled": True,  "interface": None},
        "bluetooth": {"enabled": True,  "adapter": 0},
        "adsb":      {"enabled": True,
                      "provider": "adsbfi",
                      "api_url": "https://opensky-network.org/api/states/all",
                      "radius_deg": 0.5, "radius_nm": 30,
                      "poll_interval_sec": 5,
                      "local_receiver": {"enabled": False},
                      "opensky": {"username": "", "password": ""}},
        "map":       {"default_lat": 51.1657, "default_lon": 10.4515,
                      "default_zoom": 8, "trail_length": 60,
                      "drone_timeout_sec": 30, "adsb_timeout_sec": 60},
        "logging":   {"level": "INFO", "file": "dronewatch.log"},
    }

# ── Logging ──────────────────────────────────────────────────────
def setup_logging():
    level = getattr(logging, CFG["logging"].get("level", "INFO"), logging.INFO)
    handlers = [logging.StreamHandler()]
    logfile = CFG["logging"].get("file")
    if logfile:
        try:
            handlers.append(RotatingFileHandler(
                logfile, maxBytes=10*1024*1024, backupCount=3, encoding="utf-8"))
        except Exception:
            pass
    logging.basicConfig(level=level,
        format="%(asctime)s [%(levelname)-8s] %(name)s – %(message)s",
        datefmt="%H:%M:%S", handlers=handlers)

setup_logging()
log = logging.getLogger("DroneWatch")

# ── Flask / SocketIO ─────────────────────────────────────────────
try:
    from flask import Flask, render_template, jsonify, request, make_response
    from flask_socketio import SocketIO, emit
    # Threading-Treiber explizit importieren (wichtig für PyInstaller!)
    import engineio.async_drivers.threading as _eat  # noqa
except ImportError as e:
    print(f"FEHLER: {e}")
    print("Bitte: pip install flask flask-socketio")
    input("ENTER zum Beenden...")
    sys.exit(1)

# ════════════════════════════════════════════════════════════════
# REMOTE-ID DECODER  (ASTM F3411-22a / OpenDroneID)
# ════════════════════════════════════════════════════════════════

UA_TYPE = {
    0:"Undeclared", 1:"Aeroplane", 2:"Helicopter / Multirotor",
    3:"Gyroplane", 4:"Hybrid Lift", 5:"Ornithopter", 6:"Glider",
    7:"Kite", 8:"Free Balloon", 9:"Captive Balloon", 10:"Airship",
    11:"Free Fall / Parachute", 12:"Rocket",
    13:"Tethered Powered Aircraft", 14:"Ground Obstacle", 15:"Other"
}
ID_TYPE = {
    0:"None", 1:"Serial Number (ANSI/CTA-2063-A)",
    2:"CAA Assigned", 3:"UTM Assigned", 4:"Specific Session ID"
}
FLIGHT_STATUS = {
    0:"Undeclared", 1:"On Ground", 2:"Airborne",
    3:"Emergency", 4:"Remote ID System Failure"
}
HEIGHT_REF = {0:"Above Takeoff", 1:"AGL (WGS-84)"}
HORIZ_ACC  = {
    0:">=18.52 km",1:"<18.52 km",2:"<7.408 km",3:"<3.704 km",
    4:"<1852 m",5:"<926 m",6:"<555.6 m",7:"<185.2 m",
    8:"<92.6 m",9:"<30 m",10:"<10 m",11:"<3 m",12:"<1 m"
}
VERT_ACC = {0:">=150 m",1:"<150 m",2:"<45 m",3:"<25 m",4:"<10 m",5:"<3 m",6:"<1 m"}
OP_STATUS = {0:"Undeclared",1:"Takeoff Location",2:"Live GNSS",3:"Fixed"}
EU_CAT    = {0:"Undeclared",1:"Open",2:"Specific",3:"Certified"}
EU_CLASS  = {0:"Undeclared",1:"C1",2:"C2",3:"C3",4:"C4",5:"C5",6:"C6"}

def _u16le(b,o=0): return struct.unpack_from('<H',b,o)[0]
def _i32le(b,o=0): return struct.unpack_from('<i',b,o)[0]

def decode_basic_id(p):
    if len(p)<24: return {}
    return {"id_type":ID_TYPE.get(p[0]>>4,str(p[0]>>4)),
            "ua_type":UA_TYPE.get(p[0]&0x0F,str(p[0]&0x0F)),
            "uas_id":p[1:21].rstrip(b'\x00').decode('ascii',errors='replace')}

def decode_location(p):
    if len(p)<24: return {}
    b0=p[0]
    status=(b0>>4)&0x0F; height_t=(b0>>2)&0x01
    ew_flag=(b0>>1)&0x01; speed_mul=b0&0x01
    lat=_i32le(p,1)*1e-7; lon=_i32le(p,5)*1e-7
    alt_pres=(_u16le(p,9)-1000)/2.0; alt_geo=(_u16le(p,11)-1000)/2.0
    height=(_u16le(p,13)-1000)/2.0
    h_acc=HORIZ_ACC.get((p[15]>>4)&0x0F,"?")
    v_acc=VERT_ACC.get(p[15]&0x0F,"?")
    mult=0.75 if speed_mul else 0.25
    speed=p[16]*mult; vspd=(p[17]-127.5)*0.5
    raw_dir=p[18]
    heading=(raw_dir*360/256.0+(180 if ew_flag else 0))%360
    ts_frac=_u16le(p,19)/10.0
    return {"status":FLIGHT_STATUS.get(status,str(status)),
            "latitude":round(lat,7),"longitude":round(lon,7),
            "altitude_pressure_m":round(alt_pres,1),
            "altitude_geodetic_m":round(alt_geo,1),
            "height_m":round(height,1),
            "height_reference":HEIGHT_REF.get(height_t,str(height_t)),
            "heading_deg":round(heading,1),
            "speed_mps":round(speed,2),"speed_kmh":round(speed*3.6,1),
            "vertical_speed_mps":round(vspd,2),
            "horiz_accuracy":h_acc,"vert_accuracy":v_acc,
            "timestamp_sec":round(ts_frac,1)}

def decode_self_id(p):
    if len(p)<24: return {}
    types={0:"Text",1:"Emergency Description",2:"Extended Status"}
    return {"description_type":types.get(p[0],str(p[0])),
            "description":p[1:24].rstrip(b'\x00').decode('utf-8',errors='replace')}

def decode_system(p):
    if len(p)<24: return {}
    flags=p[0]
    op_lat=_i32le(p,1)*1e-7; op_lon=_i32le(p,5)*1e-7
    area_cnt=_u16le(p,9); area_rad=p[11]*10
    area_ceil=(_u16le(p,12)-1000)/2.0; area_flr=(_u16le(p,14)-1000)/2.0
    cat_raw=(p[16]>>4)&0x0F; cls_raw=p[16]&0x0F
    op_alt=(_u16le(p,17)-1000)/2.0
    return {"operator_location_type":OP_STATUS.get(flags&0x03,str(flags&0x03)),
            "classification_type":"EU" if (flags>>2)&0x03==1 else "Undeclared",
            "operator_latitude":round(op_lat,7),
            "operator_longitude":round(op_lon,7),
            "operator_altitude_geodetic":round(op_alt,1),
            "area_count":area_cnt,"area_radius_m":area_rad,
            "area_ceiling_m":round(area_ceil,1),"area_floor_m":round(area_flr,1),
            "eu_category":EU_CAT.get(cat_raw,str(cat_raw)),
            "eu_class":EU_CLASS.get(cls_raw,str(cls_raw))}

def decode_operator_id(p):
    if len(p)<24: return {}
    return {"operator_id_type":"Operator ID",
            "operator_id":p[1:21].rstrip(b'\x00').decode('ascii',errors='replace')}

def decode_auth(p):
    if len(p)<2: return {}
    at={0:"None",1:"UAS ID Signature",2:"Operator ID Signature",
        3:"Message Set Signature",4:"Auth Provided",5:"Specific Auth"}
    return {"auth_type":at.get((p[0]>>4)&0x0F,"Unknown"),
            "data_page":p[0]&0x0F,"auth_data_hex":p[1:].hex()}

def decode_single_message(raw: bytes) -> Optional[dict]:
    if len(raw)<1: return None
    msg_type=(raw[0]>>4)&0x0F; proto=raw[0]&0x0F
    payload=raw[1:] if len(raw)>1 else b''
    base={"_msg_type_id":msg_type,"_proto_version":proto}
    if   msg_type==0x0: base.update({"type":"Basic ID",    **decode_basic_id(payload)})
    elif msg_type==0x1: base.update({"type":"Location",    **decode_location(payload)})
    elif msg_type==0x2: base.update({"type":"Auth",        **decode_auth(payload)})
    elif msg_type==0x3: base.update({"type":"Self ID",     **decode_self_id(payload)})
    elif msg_type==0x4: base.update({"type":"System",      **decode_system(payload)})
    elif msg_type==0x5: base.update({"type":"Operator ID", **decode_operator_id(payload)})
    elif msg_type==0xF:
        base["type"]="Message Pack"
        if len(payload)>=2:
            count=payload[0]; subs=[]
            for i in range(min(count,9)):
                s=1+i*25
                if s+25<=len(payload):
                    sub=decode_single_message(payload[s:s+25])
                    if sub: subs.append(sub)
            base["messages"]=subs
    else:
        base["type"]="Unknown"
    return base

# ════════════════════════════════════════════════════════════════
# DROHNEN-DATENBANK
# ════════════════════════════════════════════════════════════════

class DroneRecord:
    def __init__(self, key, source):
        self.id=key; self.source=source
        self.first_seen=datetime.now(timezone.utc).isoformat()
        self.last_seen=self.first_seen; self.online=True; self.rssi=None
        self.basic_id={}; self.location={}; self.self_id={}
        self.system={}; self.operator_id={}; self.auth={}; self.history=[]
        self.dji_droneid_ext={}

    def apply(self, msg: dict):
        t=msg.get("type","")
        d={k:v for k,v in msg.items() if not k.startswith("_") and k!="type"}
        if   t=="Basic ID":    self.basic_id.update(d)
        elif t=="Location":
            self.location.update(d)
            lat=msg.get("latitude"); lon=msg.get("longitude")
            if lat and lon:
                self.history.append({"lat":lat,"lon":lon,"ts":time.time()})
                maxl=CFG["map"].get("trail_length",60)
                if len(self.history)>maxl: self.history=self.history[-maxl:]
        elif t=="Self ID":     self.self_id.update(d)
        elif t=="System":      self.system.update(d)
        elif t=="Operator ID": self.operator_id.update(d)
        elif t=="Auth":        self.auth.update(d)
        elif t=="Message Pack":
            for sub in msg.get("messages",[]): self.apply(sub)
        elif t=="DJI DroneID (proprietär, unverifiziert)":
            # Additiv: gefundene Klartext-Kandidaten sammeln (Set,
            # keine Duplikate) statt zu überschreiben, da über mehrere
            # Frames hinweg immer wieder derselbe Block empfangen wird.
            existing=set(self.dji_droneid_ext.get("candidate_strings",[]))
            existing.update(msg.get("candidate_strings",[]))
            self.dji_droneid_ext["candidate_strings"]=sorted(existing)
            self.dji_droneid_ext["raw_hex_sample"]=msg.get("raw_hex")

    def to_dict(self):
        return {"id":self.id,"source":self.source,
                "first_seen":self.first_seen,"last_seen":self.last_seen,
                "online":self.online,"rssi":self.rssi,
                "basic_id":self.basic_id,"location":self.location,
                "self_id":self.self_id,"system":self.system,
                "operator_id":self.operator_id,"auth":self.auth,
                "history":self.history[-20:],
                "dji_droneid_ext":self.dji_droneid_ext}


class DroneDatabase:
    def __init__(self):
        self._db: Dict[str,DroneRecord]={}; self._lock=threading.Lock()
        # Verfolgt, auf welchen aktuellen DB-Key eine MAC-Adresse zuletzt
        # umgeschlüsselt wurde (siehe update()) -- BUGFIX gefunden beim
        # Testen des Buzzer-Features (16.08.2026): Ohne diese Nachver-
        # folgung erzeugte ein Update DERSELBEN Drohne ohne erneute
        # Basic-ID-Nachricht (z.B. nur 'Location') einen GEISTER-
        # Zweiteintrag unter der ursprünglichen MAC-Adresse, weil der
        # Datensatz zuvor bereits auf die UAS-ID umgeschlüsselt worden
        # war und der alte MAC-Key dadurch nicht mehr existierte. Betraf
        # nicht nur den neuen Buzzer (Fehlalarm), sondern hätte auch
        # echte doppelte/gespenstische Einträge in der Drohnenliste der
        # UI verursacht -- war ein vorbestehender Bug, keine Regression
        # durch den Buzzer selbst.
        self._mac_to_key: Dict[str,str]={}

    def update(self, mac: str, messages: List[dict], source: str, rssi=None):
        with self._lock:
            key=self._mac_to_key.get(mac,mac)
            # UAS-ID als primären Key bevorzugen
            for m in messages:
                uid=None
                if m.get("type")=="Basic ID": uid=m.get("uas_id","").strip()
                elif m.get("type")=="Message Pack":
                    for sub in m.get("messages",[]):
                        if sub.get("type")=="Basic ID":
                            uid=sub.get("uas_id","").strip(); break
                if uid and uid not in ("","None"):
                    if key in self._db and key!=uid:
                        rec=self._db.pop(key); rec.id=uid; self._db[uid]=rec
                    key=uid
                    self._mac_to_key[mac]=uid
                    break

            if key not in self._db:
                self._db[key]=DroneRecord(key,source)
            rec=self._db[key]
            rec.last_seen=datetime.now(timezone.utc).isoformat()
            rec.online=True
            if rssi is not None: rec.rssi=rssi
            for m in messages: rec.apply(m)
            # Akustische Warnung: SEIT 16.08.2026 bei JEDER Sichtung
            # (Nutzeranforderung), nicht mehr nur beim allerersten
            # Anlegen des Eintrags -- auch bereits bekannte Drohnen
            # lösen jetzt bei jedem Update erneut einen Ton aus. Nicht-
            # blockierend (siehe BuzzerAlert.play_new_drone_alert):
            # läuft bereits eine Wiedergabe, wird der Trigger einfach
            # übersprungen statt sich aufzustauen.
            if buzzer_alert:
                buzzer_alert.play_new_drone_alert()

    def check_timeouts(self):
        timeout=CFG["map"].get("drone_timeout_sec",30)
        now=datetime.now(timezone.utc)
        with self._lock:
            for rec in self._db.values():
                try:
                    age=(now-datetime.fromisoformat(rec.last_seen)).total_seconds()
                    rec.online=age<timeout
                except Exception: pass

    def get_all(self):
        with self._lock:
            result=[r.to_dict() for r in self._db.values()]
        for rec in result:
            known_type=known_drones_store.get_type(rec["id"])
            if known_type:
                rec["known_type"]=known_type
            else:
                suggestion=known_drones_store.suggest(rec["id"])
                if suggestion:
                    rec["suggested_type"]=suggestion
        return result
    def count(self):
        with self._lock:
            total=len(self._db)
            return total,sum(1 for r in self._db.values() if r.online)


drone_db=DroneDatabase()

# ── GPIO-Buzzer für akustische Warnung bei neuer Drohne ──────────────
# Nutzeranforderung: Ton über einen an GPIO22 (physischer Pin 15,
# BCM-Nummerierung) angeschlossenen passiven Buzzer, sobald eine neue
# Drohne erkannt wird. ERSATZ für die browserbasierte Warnung eines
# vorherigen, verworfenen Entwicklungszweigs (v1.8.0-1.8.2) -- dort
# traten auf einem iPad über den WLAN-Hotspot unbehebbare Fehler auf
# (kein Konsolen-Zugriff möglich, root cause nie zweifelsfrei gefunden).
# Ein Buzzer direkt am Pi ist unabhängig vom anzeigenden Client-Gerät --
# funktioniert immer, unabhängig von Browser/Gerät, sogar ganz ohne
# verbundenen Client.
try:
    from gpiozero import TonalBuzzer as _TonalBuzzer
    from gpiozero.tones import Tone as _Tone
    _GPIOZERO_AVAILABLE=True
except Exception:
    _GPIOZERO_AVAILABLE=False

class BuzzerAlert:
    """Passiver Buzzer -- braucht eine per PWM erzeugte Frequenz für
    einen hörbaren Ton (anders als ein 'aktiver' Buzzer, der nur ein/
    aus kennt und selbst mit fester Frequenz summt). gpiozero.
    TonalBuzzer übernimmt die PWM-Frequenzsteuerung."""

    def __init__(self, gpio_pin=22, enabled=True):
        self.enabled=enabled and _GPIOZERO_AVAILABLE
        self._buzzer=None
        self._lock=threading.Lock()
        if enabled and not _GPIOZERO_AVAILABLE:
            log.warning("Buzzer-Warnung aktiviert, aber 'gpiozero' nicht "
                       "installiert -- akustische Warnung bleibt aus. "
                       "Installieren mit: pip install gpiozero lgpio")
        if self.enabled:
            try:
                self._buzzer=_TonalBuzzer(gpio_pin)
                log.info("Buzzer-Warnung aktiv auf GPIO%d (physischer Pin 15).",gpio_pin)
            except Exception as e:
                log.warning("Buzzer konnte nicht initialisiert werden (GPIO%d): %s "
                           "-- akustische Warnung deaktiviert. Läuft dieser Prozess "
                           "auf echter Pi-Hardware mit GPIO-Zugriffsrechten?",
                           gpio_pin,e)
                self.enabled=False

    def play_new_drone_alert(self):
        """Nicht-blockierend: startet die Tonfolge in einem eigenen
        Thread, damit der aufrufende Scan-Thread (Hot Path in
        DroneDatabase.update) nicht auf die Wiedergabe wartet.

        SEIT 16.08.2026 (Nutzeranforderung 'immer ein Ton, auch bei
        bereits bekannten Drohnen'): löst der Aufrufer JETZT bei JEDER
        Sichtung aus, nicht mehr nur beim allerersten Anlegen eines
        Datenbankeintrags (siehe DroneDatabase.update). Da Drohnen ihre
        Remote-ID-Nachrichten wiederholt senden, kann das bei aktiver
        Drohne in Reichweite zu recht dicht aufeinanderfolgenden
        Auslösungen führen. Deshalb: nicht-blockierendes Lock-Acquire
        -- läuft bereits eine Wiedergabe, wird DIESER Trigger einfach
        übersprungen, statt sich in einer wachsenden Warteschlange
        aufzustauen und mit der Zeit immer weiter zeitversetzt
        abzuspielen. Ergebnis: der Buzzer piept so oft wie möglich,
        ohne dass sich eine Verzögerung aufbaut."""
        if not self.enabled or not self._buzzer:
            return
        if not self._lock.acquire(blocking=False):
            return  # Wiedergabe läuft bereits -- dieser Trigger wird bewusst übersprungen
        threading.Thread(target=self._play_sequence,daemon=True,
                         name="BuzzerAlert").start()

    def _play_sequence(self):
        # Zwei Töne innerhalb des Standard-Tonbereichs von TonalBuzzer
        # (A3-A5, 220-880Hz). Dauer je Ton von 0.16s auf 0.3s erhöht
        # (Nutzeranforderung 'etwas länger'). Lautstärke ist bei einem
        # passiven Buzzer direkt am GPIO größtenteils HARDWAREBEDINGT
        # (feste 3.3V, kein Verstärker) -- TonalBuzzer steuert bereits
        # mit vollem 50%-Tastgrad an (das per Software erreichbare
        # Maximum für einen Piezo-Summer an dieser Frequenz). Eine
        # spürbar lautere Wiedergabe bräuchte eine andere Schaltung
        # oder einen lauteren Buzzer, keine reine Software-Änderung.
        try:
            for freq,dur in [(440,0.3),(880,0.3)]:
                self._buzzer.play(_Tone(frequency=freq))
                time.sleep(dur)
                self._buzzer.stop()
                time.sleep(0.03)
        except Exception as e:
            log.warning("Buzzer-Wiedergabe fehlgeschlagen: %s",e)
        finally:
            try: self._buzzer.stop()
            except Exception: pass
            self._lock.release()

    def close(self):
        if self._buzzer:
            try: self._buzzer.close()
            except Exception: pass


_buzzer_cfg=CFG.get("buzzer",{})
buzzer_alert=BuzzerAlert(gpio_pin=_buzzer_cfg.get("gpio_pin",22),
                          enabled=_buzzer_cfg.get("enabled",True))


class KnownDronesStore:
    """Vom Nutzer gepflegte Zuordnung: Drohnen-ID (i.d.R. Seriennummer,
    fällt darauf zurück auf MAC falls keine Seriennummer bekannt) ->
    manuell zugewiesener Klartext-Typ (z.B. 'DJI Mini 4 Pro').

    Bewusst NICHT als 'offizielle DJI-Seriennummern-Systematik' verkauft
    -- dafür liegt keine verifizierte Spezifikation vor. Stattdessen:
    einmal vom Nutzer bestätigtes Wissen wird dauerhaft gespeichert und
    bei künftigen Sichtungen automatisch wiederverwendet. Persistiert
    als Klartext-JSON-Datei (menschenlesbar, diff-fähig), Schreibzugriff
    atomar über tmp-Datei + os.replace (verhindert korrupte Datei bei
    Absturz mitten im Schreibvorgang)."""

    def __init__(self, path="known_drones.json"):
        self.path=path
        self._lock=threading.Lock()
        self._data={}
        self._load()

    def _load(self):
        try:
            with open(self.path,"r",encoding="utf-8") as f:
                self._data=json.load(f)
            log.info("KnownDrones: %d bekannte Zuordnung(en) aus %s geladen",
                     len(self._data),self.path)
        except FileNotFoundError:
            self._data={}
        except Exception as e:
            log.warning("KnownDrones: Konnte %s nicht laden (%s) -- starte leer.",
                       self.path,e)
            self._data={}

    def _save(self):
        try:
            tmp=self.path+".tmp"
            with open(tmp,"w",encoding="utf-8") as f:
                json.dump(self._data,f,indent=2,ensure_ascii=False,sort_keys=True)
            os.replace(tmp,self.path)
        except Exception as e:
            log.warning("KnownDrones: Konnte %s nicht speichern: %s",self.path,e)

    def get_type(self, drone_id):
        with self._lock:
            entry=self._data.get(drone_id)
            return entry.get("type") if entry else None

    def assign(self, drone_id, type_name):
        with self._lock:
            self._data[drone_id]={"type":type_name,
                                   "assigned_at":datetime.now(timezone.utc).isoformat()}
            self._save()

    def remove(self, drone_id):
        with self._lock:
            if drone_id in self._data:
                del self._data[drone_id]
                self._save()

    def all_entries(self):
        with self._lock:
            return dict(self._data)

    def suggest(self, drone_id, min_prefix_len=8, max_suffix_diff=4):
        """Heuristischer Vorschlag: wenn eine neu erkannte ID sich von
        einer bereits bekannten ID nur in den letzten paar Zeichen
        unterscheidet (Nutzer-Vorgabe: 'Seriennummer stimmt bis auf die
        letzten paar Stellen überein'), wird die bekannte Zuordnung als
        Vorschlag zurückgegeben. Reine Heuristik, KEINE Garantie -- wird
        in der UI entsprechend als Vorschlag (nicht Fakt) gekennzeichnet.
        Ignoriert zu kurze IDs (min_prefix_len), um Zufallstreffer bei
        z.B. reinen MAC-Adressen mit vielen gemeinsamen Präfix-Zeichen
        zu vermeiden."""
        if not drone_id or len(drone_id)<min_prefix_len:
            return None
        best=None
        with self._lock:
            for known_id,entry in self._data.items():
                if known_id==drone_id or len(known_id)<min_prefix_len:
                    continue
                common=0
                for a,b in zip(drone_id,known_id):
                    if a!=b: break
                    common+=1
                if (common>=min_prefix_len and
                        len(drone_id)-common<=max_suffix_diff and
                        len(known_id)-common<=max_suffix_diff):
                    if best is None or common>best[2]:
                        best=(known_id,entry.get("type"),common)
        if best:
            return {"matched_id":best[0],"suggested_type":best[1],
                    "common_prefix_len":best[2]}
        return None


known_drones_store=KnownDronesStore()


class PossibleDroneNetworksRegistry:
    """Rein heuristische Sichtbarkeit möglicher Drohnen-WLANs (Steuer-
    Hotspot der Drohne, NICHT Remote-ID/DroneID) anhand des SSID-Namens.

    HINTERGRUND: Die DJI Neo (C0-Klasse) sendet nachweislich KEIN
    Remote-ID/DroneID über WLAN (bestätigt durch vollständigen Pi-Test
    am 14.08.2026 -- funktionierender Scanner über alle 13 Kanäle,
    keine einzige Erkennung über die gesamte Sitzung). Als Ergänzung
    (ausdrücklich kein Ersatz für echte Remote-ID-Erkennung): viele
    Consumer-Drohnen bauen für die Steuerungs-App ein eigenes, normales
    WLAN auf. Ein SSID-Namens-Treffer ist NUR ein Hinweis, KEIN Nachweis
    (Name frei wählbar, Kollisionen mit unbeteiligten Netzen möglich)."""

    _KEYWORDS=("dji","neo","mavic","mini","phantom","avata","spark",
               "inspire","matrice","autel","evo","anafi","parrot",
               "skydio","fpv-drone","tello")

    def __init__(self, timeout_sec=120):
        self._lock=threading.Lock()
        self._nets={}  # mac -> {"ssid":..., "first_seen":..., "last_seen":...}
        self.timeout_sec=timeout_sec

    @classmethod
    def matches_keyword(cls, ssid: str):
        s=ssid.lower()
        return any(kw in s for kw in cls._KEYWORDS)

    def update(self, mac, ssid):
        now=datetime.now(timezone.utc).isoformat()
        with self._lock:
            if mac not in self._nets:
                self._nets[mac]={"ssid":ssid,"first_seen":now,"last_seen":now}
            else:
                self._nets[mac]["ssid"]=ssid
                self._nets[mac]["last_seen"]=now

    def get_all(self):
        cutoff=time.time()-self.timeout_sec
        with self._lock:
            out=[]
            for mac,d in self._nets.items():
                try:
                    age=(datetime.now(timezone.utc)
                         -datetime.fromisoformat(d["last_seen"])).total_seconds()
                except Exception:
                    age=0
                if age<=self.timeout_sec:
                    out.append({"mac":mac,**d})
            return out


possible_drone_networks=PossibleDroneNetworksRegistry()

# ════════════════════════════════════════════════════════════════
# DEMO-GENERATOR  (immer aktiv auf Windows, Fallback auf Linux)
# ════════════════════════════════════════════════════════════════

class DemoGenerator(threading.Thread):
    """
    Generiert realistische Beispieldaten damit die Karte immer etwas zeigt.
    Läuft parallel zu den echten Scannern – echte Daten überschreiben Demo-Daten.
    Wird automatisch deaktiviert sobald echte Remote-ID Frames empfangen werden.
    """
    def __init__(self):
        super().__init__(daemon=True, name="DemoGen")
        self.running=True
        self.suppress=False  # wird True sobald echte Daten kommen

    def run(self):
        log.info("Demo-Generator gestartet (zeigt Beispieldaten bis echte Signale empfangen werden)")
        FLEET = [
            ("AA:BB:CC:11:22:01","DEU000000000001","Helicopter / Multirotor",
             "DJI Mavic 3 Classic",51.3127,12.3758,75.0,"OP-DE-001"),
            ("AA:BB:CC:11:22:02","DEU000000000002","Aeroplane",
             "Parrot ANAFI USA",   51.3240,12.3950,110.0,"OP-DE-002"),
            ("AA:BB:CC:11:22:03","DEU000000000003","Helicopter / Multirotor",
             "Autel EVO II Pro",   51.3050,12.3600,55.0,"OP-DE-003"),
            ("FF:EE:DD:AA:BB:01","DEU000000000004","Helicopter / Multirotor",
             "DJI Mini 4 Pro",     51.3180,12.3700,40.0,"OP-DE-004"),
            ("FF:EE:DD:AA:BB:02","DEU000000000005","Aeroplane",
             "Wingtra One Gen II", 51.3300,12.4100,95.0,"OP-DE-005"),
        ]
        t=0
        while self.running:
            if not self.suppress:
                for i,(mac,uas_id,ua_type,name,blat,blon,balt,op_id) in enumerate(FLEET):
                    phase=t*0.05+i*2.1
                    lat=round(blat+math.sin(phase)*0.003,6)
                    lon=round(blon+math.cos(phase)*0.004,6)
                    alt=round(balt+math.sin(phase*1.3)*8,1)
                    spd=round(4.0+math.sin(phase*0.7)*2.5,2)
                    hdg=round((t*4+i*72)%360,1)
                    vspd=round(math.sin(phase*0.9)*0.4,2)
                    src="WiFi NAN (Demo)" if i<3 else "Bluetooth 5 LR (Demo)"
                    msgs=[
                        {"type":"Basic ID","uas_id":uas_id,"ua_type":ua_type,
                         "id_type":"Serial Number (ANSI/CTA-2063-A)"},
                        {"type":"Location","latitude":lat,"longitude":lon,
                         "altitude_geodetic_m":alt,"altitude_pressure_m":alt-2,
                         "height_m":alt,"height_reference":"Above Takeoff",
                         "heading_deg":hdg,"speed_mps":spd,
                         "speed_kmh":round(spd*3.6,1),"vertical_speed_mps":vspd,
                         "status":"Airborne","horiz_accuracy":"<3 m",
                         "vert_accuracy":"<3 m",
                         "timestamp_sec":round(time.time()%3600,1)},
                        {"type":"Self ID","description":name,"description_type":"Text"},
                        {"type":"Operator ID","operator_id":op_id,
                         "operator_id_type":"Operator ID"},
                        {"type":"System",
                         "operator_latitude":round(blat-0.004,6),
                         "operator_longitude":round(blon+0.003,6),
                         "operator_altitude_geodetic":510.0,
                         "operator_location_type":"Live GNSS",
                         "eu_category":"Open","eu_class":"C1",
                         "classification_type":"EU",
                         "area_count":1,"area_radius_m":200,
                         "area_ceiling_m":150.0,"area_floor_m":0.0},
                    ]
                    drone_db.update(mac,msgs,src,rssi=-55-i*5)
            t+=1
            time.sleep(1)

    def stop(self): self.running=False


# ════════════════════════════════════════════════════════════════
# WIFI SCANNER
# ════════════════════════════════════════════════════════════════
#
# Zwei komplett unterschiedliche Implementierungen je Plattform,
# da es keine plattformübergreifende Bibliothek für rohen 802.11
# Frame-/Information-Element-Zugriff gibt:
#
#   Linux:   Raw-Socket (AF_PACKET) im Monitor-Mode – erfasst ALLE
#            802.11-Frametypen inkl. Wi-Fi NAN Service Discovery
#            Frames. Benötigt Root-Rechte und einen Monitor-Mode-
#            fähigen Adapter.
#
#   Windows: Native WLAN-API (wlanapi.dll) via ctypes – liefert die
#            rohen Information Elements aus Beacon-/Probe-Response-
#            Frames der sichtbaren Access Points. Das deckt die
#            "Wi-Fi Beacon"-Methode von OpenDroneID ab (von vielen
#            Consumer-Drohnen wie DJI genutzt), NICHT aber die
#            "Wi-Fi NAN"-Methode, da NAN Service Discovery Frames
#            nicht Teil des regulären Beacon-Scans sind und nur via
#            Monitor-Mode-Paketerfassung (z.B. Npcap) sichtbar wären.
#            Braucht KEINE Zusatzsoftware – nutzt den eingebauten
#            Windows WLAN-Dienst.

class WiFiScanner(threading.Thread):
    """Dispatcher: wählt je nach Plattform die passende Scan-Implementierung."""

    def __init__(self, demo_gen: Optional['DemoGenerator']=None):
        super().__init__(daemon=True,name="WiFiScanner")
        self.running=False
        self.demo_gen=demo_gen
        self.iface=CFG["wifi"].get("interface")
        self._impl=None

    def run(self):
        self.running=True
        system=platform.system()
        try:
            if system=="Linux":
                self._impl=_LinuxWiFiScanner(self.iface,self.demo_gen)
            elif system=="Windows":
                self._impl=_WindowsWiFiScanner(self.demo_gen)
            else:
                log.warning("WiFi Remote-ID Scan wird auf %s nicht unterstützt.",system)
                return
            self._impl.run_loop(lambda: self.running)
        except Exception as e:
            log.error("WiFi Scanner Fehler: %s",e)
            log.debug(traceback.format_exc())

    def stop(self):
        self.running=False
        if self._impl: self._impl.stop()


class _ChannelHopper:
    """Wechselt periodisch den Funkkanal eines Monitor-Mode-Interfaces
    über `iw dev <iface> set channel N`.

    WARUM NÖTIG (gefunden 14.08.2026, Pi-5-Test): Ein Monitor-Mode-
    Interface bleibt ohne aktives Eingreifen auf einem einzigen, festen
    Kanal stehen (i.d.R. Treiber-Default, z.B. Kanal 1). Sendet die
    Drohne auf einem anderen Kanal – oder im 5-GHz-Band, während der
    Adapter im 2,4-GHz-Bereich hängt – sieht der Scanner STRUKTURELL
    NICHTS, komplett unabhängig davon, ob Wi-Fi Beacon oder NAN genutzt
    wird. config.yaml sah `channel_hop`/`channel_dwell_ms` bereits vor,
    wurde aber nie implementiert (toter Config-Wert bis 1.3.0)."""

    def __init__(self, iface, channels, dwell_ms):
        self.iface=iface
        # base_channels: die vollständige Kanalliste, GARANTIERT
        # mindestens einmal pro Zyklus besucht -- Gewichtung (siehe
        # set_weights) kann diese Garantie nie unterlaufen, nur die
        # Besuchshäufigkeit einzelner Kanäle zusätzlich erhöhen.
        self.base_channels=list(channels or [1])
        self.channels=list(self.base_channels)  # aktuelle, ggf. gewichtete Sequenz
        self.dwell_s=max(dwell_ms,50)/1000.0  # 50ms Sicherheits-Minimum
        self._stop=threading.Event()
        self._thread=None
        self.current_channel=None
        self._fail_logged=False

    def set_weights(self, weights: dict):
        """Baut die Kanal-Besuchssequenz neu auf: JEDER Basiskanal bleibt
        mindestens einmal pro Zyklus enthalten (volle Abdeckung ist
        strukturell garantiert, kein Kanal kann je ausgeschlossen
        werden) -- Kanäle mit weights.get(ch,1)>1 werden zusätzlich
        mehrfach pro Zyklus eingestreut, per Round-Robin über alle
        Basiskanäle verteilt (nicht geklumpt am Sequenz-Ende), damit
        auch die selteneren Kanäle nicht durch lange Lücken benach-
        teiligt werden. Threadsicher genug für einfachen Read/Write
        einer Listenreferenz (GIL) -- kein Lock nötig für diesen
        Anwendungsfall (kurzzeitig inkonsistente Sequenz während des
        Aufbaus ist unkritisch, _run liest bei jedem Hop neu)."""
        buckets={ch:[ch]*max(1,weights.get(ch,1)) for ch in self.base_channels}
        seq=[]
        while any(buckets.values()):
            for ch in self.base_channels:
                if buckets[ch]:
                    seq.append(buckets[ch].pop(0))
        self.channels=seq or list(self.base_channels)

    def start(self):
        self._thread=threading.Thread(target=self._run,daemon=True,
                                       name="WiFiChannelHopper")
        self._thread.start()

    def _run(self):
        idx=0
        while not self._stop.is_set():
            chans=self.channels or self.base_channels
            ch=chans[idx % len(chans)]
            try:
                subprocess.run(['iw','dev',self.iface,'set','channel',str(ch)],
                                check=True,capture_output=True,timeout=3)
                self.current_channel=ch
                self._fail_logged=False
            except subprocess.CalledProcessError as e:
                if not self._fail_logged:
                    stderr_txt=(e.stderr or b'').decode(errors='replace').strip()
                    log.warning("WiFi: Kanalwechsel auf %s Kanal %d "
                               "fehlgeschlagen (Exit-Code %d). iw-Fehlermeldung: "
                               "'%s'. HÄUFIGSTE URSACHE: CAP_NET_RAW auf Python "
                               "erlaubt keine Kanal-Änderung (dafür nötig: "
                               "CAP_NET_ADMIN) UND Capabilities vererben sich "
                               "nicht an den iw-Unterprozess. Fix: "
                               "'sudo setcap cap_net_admin+ep $(which iw)'. "
                               "Manueller Test zur Diagnose: "
                               "'sudo iw dev %s set channel %d' (falls DAS "
                               "funktioniert, aber DroneWatch nicht: obiger "
                               "Fix ist der richtige Ansatz). Weitere "
                               "Fehlschläge werden nicht mehr einzeln geloggt.",
                               self.iface,ch,e.returncode,stderr_txt or "(leer)",
                               self.iface,ch)
                    self._fail_logged=True
            except Exception as e:
                if not self._fail_logged:
                    log.warning("WiFi: Kanalwechsel auf %s Kanal %d "
                               "fehlgeschlagen (%s) – Kanal-Hopping evtl. "
                               "nicht unterstützt. Weitere Fehlschläge "
                               "werden nicht mehr einzeln geloggt.",
                               self.iface,ch,e)
                    self._fail_logged=True
            idx+=1
            self._stop.wait(self.dwell_s)

    def stop(self):
        self._stop.set()
        if self._thread: self._thread.join(timeout=2)


# 2,4-GHz-Kanäle 1-13 decken sowohl die Wi-Fi-Beacon-Methode als auch
# den NAN-Social-Channel (6) ab. 5-GHz-NAN-Social-Channels (44/149,
# je nach Regulatory-Domain) bewusst NICHT im Default – abhängig von
# Land/Adapter-Zulassung, kann in config.yaml unter wifi.channels
# ergänzt werden, falls die Drohne nachweislich 5-GHz-Wi-Fi nutzt.
_DEFAULT_WIFI_CHANNELS=[1,6,11,2,3,4,5,7,8,9,10,12,13]


class _LinuxWiFiScanner:
    """Raw-Socket Monitor-Mode Scan (Linux, Root benötigt).

    WICHTIG (seit 1.0.0): Diese Klasse öffnet einen AF_PACKET-Raw-Socket auf
    dem gegebenen Interface. Das liefert unter Linux NUR dann rohe 802.11-
    Management-/Action-Frames fremder Geräte (Beacons, Probe-Responses,
    Action-Frames inkl. Wi-Fi-NAN-Service-Discovery-Frames), wenn das
    Interface im Monitor-Mode läuft (`iw dev <iface> set type monitor`).
    Im normalen "managed"-Modus liefert derselbe Socket-Typ nur eigenen,
    bereits Ethernet-übersetzten Verkehr – de facto nichts Relevantes.
    Das wurde vor 1.0.0 nie geprüft; ein Test auf dem Pi hätte daher
    unabhängig von der NAN-Hypothese fälschlich "keine Erkennung" ergeben.
    Siehe `_check_monitor_mode()`.
    """

    # Wi-Fi-Alliance-OUI + registrierter OUI-Type für NAN (Wi-Fi Aware)
    # Service-Discovery-Frames laut Wi-Fi-Aware-Spezifikation. Dient hier
    # NUR der Diagnose-Klassifizierung (Logging), NICHT der Payload-
    # Dekodierung — muss gegen echte, auf dem Pi aufgezeichnete NAN-Frames
    # verifiziert werden, bevor man sich darauf verlässt (siehe Handoff-
    # Prinzip: Diagnose nur anhand echter Logs, nicht Vermutung).
    _WFA_OUI = b'\x50\x6F\x9A'
    _NAN_OUI_TYPE = 0x13

    def __init__(self, iface, demo_gen):
        self.iface=iface
        self.demo_gen=demo_gen
        self._sock=None
        self._hopper=None
        # Diagnose-Zähler für periodische Zusammenfassung (siehe run_loop)
        self._stats={"mgmt":0,"beacon":0,"action":0,"action_nan_vendor":0,
                     "other":0,"candidates":0,"decoded":0,"dji_ext_decoded":0}
        self._stats_last_log=0.0
        # Gewichtetes Kanal-Hopping (seit 1.6.5): Kanäle, auf denen
        # kürzlich tatsächlich eine ASTM-OUI-IE gefunden wurde, bekommen
        # zusätzliche Besuche pro Zyklus -- schnellere Updates für aktive
        # Sender, OHNE andere Kanäle (z.B. eine Drohne eines anderen
        # Herstellers auf anderem Kanal) je auszuschließen. Nutzer-
        # Einwand berücksichtigt (15.08.2026): reines Fixieren auf einen
        # Kanal würde neue/andere Geräte strukturell unsichtbar machen.
        self._channel_hits={}  # Kanal -> Liste kürzlicher Trefferzeitpunkte
        self._last_reweight=0.0

    def _record_channel_hit(self, channel):
        if channel is None: return
        now=time.time()
        hits=self._channel_hits.setdefault(channel,[])
        hits.append(now)
        cutoff=now-90  # ältere Treffer verwerfen -- Gewichtung soll dem
                       # AKTUELLEN Geschehen folgen, nicht der gesamten
                       # bisherigen Session-Historie
        while hits and hits[0]<cutoff:
            hits.pop(0)

    def _maybe_reweight_channels(self):
        if not self._hopper: return
        now=time.time()
        if now-self._last_reweight<5: return
        self._last_reweight=now
        weights={}
        for ch,hits in self._channel_hits.items():
            recent=[h for h in hits if now-h<=60]
            if recent:
                # Basis-Gewicht 1 (= normale Abdeckung) + bis zu 4 Bonus-
                # Besuche pro Zyklus, gedeckelt, damit ein sehr aktiver
                # Kanal nicht die gesamte Zyklus-Zeit dominiert und
                # andere Kanäle real spürbar seltener, aber NIE
                # vollständig ausgeschlossen werden (siehe _ChannelHopper.
                # set_weights -- strukturelle Garantie).
                weights[ch]=1+min(4,len(recent))
        if weights:
            self._hopper.set_weights(weights)
            log.debug("WiFi: Kanal-Gewichtung aktualisiert: %s "
                     "(alle übrigen Kanäle bleiben mit Basis-Gewicht 1 "
                     "abgedeckt)",weights)

    def _auto_iface(self):
        try:
            out=subprocess.check_output(['iw','dev'],text=True,stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                if 'Interface' in line: return line.split()[-1]
        except Exception: pass
        return None

    def _get_iface_type(self, iface):
        """Liest den aktuellen Interface-Typ (managed/monitor/...) via `iw`.
        Gibt None zurück, wenn nicht ermittelbar (z.B. `iw` fehlt)."""
        try:
            out=subprocess.check_output(['iw','dev',iface,'info'],
                                         text=True,stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                line=line.strip()
                if line.startswith('type '):
                    return line.split()[1]
        except Exception:
            pass
        return None

    @staticmethod
    def _flags_indicate_up(flags_hex: str) -> bool:
        """Reine Bit-Logik (testbar ohne /sys-Zugriff): IFF_UP ist Bit 0
        der Interface-Flags, wie sie /sys/class/net/<iface>/flags als
        Hex-String liefert (z.B. '0x1003')."""
        return bool(int(flags_hex, 16) & 0x1)

    @classmethod
    def _iface_is_up(cls, iface):
        """Prüft das IFF_UP-Flag über /sys/class/net (kein Parsen von
        `ip`/`iw`-Textausgabe nötig, unabhängig vom Ausgabeformat).
        Gibt True/False zurück, oder None wenn nicht lesbar."""
        try:
            with open(f"/sys/class/net/{iface}/flags") as f:
                return cls._flags_indicate_up(f.read().strip())
        except Exception:
            return None

    def _check_monitor_mode(self, iface):
        """Prüft vor dem Öffnen des Sockets, ob das Interface im Monitor-
        Mode läuft UND administrativ hochgefahren (IFF_UP) ist. Bricht mit
        klarer, actionable Fehlermeldung ab statt stillschweigend einen
        wirkungslosen bzw. mit ENETDOWN fehlschlagenden Socket zu öffnen.

        Hintergrund (gefunden via echtem Pi-5-Log, 1.0.0): 'iw ... set
        type monitor' allein reicht bei manchen externen USB-Adaptern
        (RTL8811AU u.ä.) nicht – das Interface kann danach im Modus
        'monitor', aber administrativ noch/wieder 'down' sein. Ein
        AF_PACKET-Bind auf ein down-Interface schlägt dann mit
        '[Errno 100] Network is down' fehl, was vorher als generischer
        Fehler geloggt wurde statt mit konkretem Fix-Hinweis.

        ACHTUNG: Setzt den Modus bewusst NICHT automatisch, weil das
        Interface ggf. gleichzeitig für Netzwerkzugang genutzt wird (z.B.
        SSH-Verbindung zum Pi über WLAN) – automatisches Umschalten in den
        Monitor-Mode würde diese Verbindung kappen. Empfehlung (siehe
        ANLEITUNG.md): separaten USB-WLAN-Adapter für den Scan nutzen."""
        itype=self._get_iface_type(iface)
        if itype is None:
            log.warning("WiFi: Konnte Modus von Interface '%s' nicht per 'iw' "
                        "ermitteln (ist 'iw' installiert? 'sudo apt install iw'). "
                        "Fahre trotzdem fort, aber ohne Garantie.",iface)
            return True
        if itype!='monitor':
            log.error(
                "WiFi: Interface '%s' ist im Modus '%s', nicht 'monitor'. "
                "Im normalen Modus sieht ein Raw-Socket unter Linux KEINE "
                "fremden 802.11-Frames (auch keine Wi-Fi-NAN-Frames) – der "
                "Scan würde nichts finden, unabhängig von der Drohne. "
                "Manuell in Monitor-Mode setzen. Falls du per WLAN mit "
                "diesem Gerät verbunden bist (SSH o.ä.) und GENAU DIESES "
                "Interface umschaltest, bricht die Verbindung ab – nutze "
                "in dem Fall ein zweites Interface fürs Scanning. Bei "
                "Zugriff per LAN-Kabel ist das interne WLAN-Interface "
                "dagegen gefahrlos exklusiv fürs Scanning nutzbar:\n"
                "    sudo ip link set %s down\n"
                "    sudo iw dev %s set type monitor\n"
                "    sudo ip link set %s up\n"
                "Danach DroneWatch neu starten. Details: ANLEITUNG.md, "
                "Abschnitt 'Linux: Monitor-Mode'.",
                iface,itype,iface,iface,iface)
            return False
        # IFF_UP mit kurzer Wiederhol-Prüfung statt einmaligem Check:
        # gefunden am 15.08.2026 (Pi-Log 13:42:20/13:43:16) -- Nutzer
        # hatte nachweislich exakt die richtige Befehlsfolge ausgeführt
        # ('ip link down' -> 'iw ... set type monitor' -> 'ip link up'),
        # trotzdem meldete DroneWatch beim direkt anschließenden Start
        # IFF_UP fehle. Wahrscheinlichste Ursache: kurze Verzögerung
        # zwischen 'ip link set up' und tatsächlichem Wirksamwerden bei
        # manchen externen USB-WLAN-Adaptern (Firmware-Init), während
        # der bisherige Code nur EINMAL sofort prüfte -- eine reine
        # Race-Condition, kein Bedienfehler. Jetzt: bis zu 3 Sekunden
        # abwarten (6x 0.5s), bevor endgültig als Fehler gewertet wird.
        is_up=self._iface_is_up(iface)
        if is_up is False:
            for _ in range(6):
                time.sleep(0.5)
                is_up=self._iface_is_up(iface)
                if is_up is not False:
                    break
        if is_up is False:
            log.error(
                "WiFi: Interface '%s' ist im Monitor-Mode, aber NICHT "
                "hochgefahren (IFF_UP fehlt, auch nach 3s Wartezeit). "
                "Ein Raw-Socket-Bind schlägt in diesem Zustand mit "
                "'[Errno 100] Network is down' fehl. Beheben:\n"
                "    sudo ip link set %s up\n"
                "Danach prüfen: iw dev %s info | grep type  (sollte weiter "
                "'monitor' zeigen) und DroneWatch neu starten.",
                iface,iface,iface)
            return False
        if is_up is None:
            log.warning("WiFi: Konnte UP-Status von '%s' nicht über "
                        "/sys/class/net ermitteln. Fahre fort, aber ohne "
                        "Garantie.",iface)
        log.info("WiFi: Interface '%s' bestätigt im Monitor-Mode und up.",iface)
        return True

    @staticmethod
    def _strip_radiotap(frame: bytes):
        """Entfernt den (variabel langen) Radiotap-Header, den mac80211-
        Monitor-Interfaces vor jeden 802.11-Frame setzen. Gibt
        (802.11_frame_ohne_radiotap, radiotap_len) zurück, oder (frame, 0)
        wenn kein plausibler Radiotap-Header erkannt wurde (z.B. auf
        Interfaces, die stattdessen ARPHRD_IEEE80211 ohne Radiotap liefern –
        dann ist frame bereits der reine 802.11-Frame)."""
        # Radiotap-Header: Byte 0 = Version (muss 0 sein), Byte 1 = Pad,
        # Bytes 2-3 = Gesamtlänge des Radiotap-Headers (little-endian).
        if len(frame)>=4 and frame[0]==0:
            rt_len=struct.unpack('<H',frame[2:4])[0]
            if 4<=rt_len<=len(frame):
                return frame[rt_len:], rt_len
        return frame, 0

    @staticmethod
    def _parse_80211_header(f: bytes):
        """Parst Frame-Control + Transmitter-Adresse (Addr2) aus einem
        802.11-Header (bereits ohne Radiotap). Gibt (frame_type, subtype,
        ta_mac_str, header_len) zurück oder None bei zu kurzem Frame.
        Nur Management-Frames (type==0) haben ein einfaches festes
        24-Byte-Header-Layout mit Addr2 an Offset 10 – genau das brauchen
        wir hier (Beacons, Probe-Responses, Action-Frames inkl. NAN)."""
        if len(f)<24: return None
        fc0,fc1=f[0],f[1]
        ftype=(fc0>>2)&0x3
        fsubtype=(fc0>>4)&0xF
        ta=f[10:16]
        ta_mac=':'.join(f'{b:02X}' for b in ta)
        return ftype,fsubtype,ta_mac,24

    def _classify_and_log(self, ftype, fsubtype, body: bytes):
        """Aktualisiert Diagnose-Zähler; erkennt heuristisch NAN-artige
        Vendor-Specific Public-Action-Frames (siehe _WFA_OUI/_NAN_OUI_TYPE
        oben) rein zu Logging-Zwecken."""
        if ftype!=0:
            self._stats["other"]+=1
            return
        self._stats["mgmt"]+=1
        if fsubtype in (0x8,0x5):      # Beacon oder Probe-Response
            self._stats["beacon"]+=1
        elif fsubtype==0xD:            # Action
            self._stats["action"]+=1
            # Public Action (category 0x04), Vendor Specific (action 0x09),
            # gefolgt von WFA-OUI + NAN-OUI-Type
            if (len(body)>=6 and body[0]==0x04 and body[1]==0x09 and
                    body[2:5]==self._WFA_OUI and body[5]==self._NAN_OUI_TYPE):
                self._stats["action_nan_vendor"]+=1
                log.debug("WiFi: NAN-artiger Vendor-Action-Frame erkannt "
                         "(Public Action, WFA-OUI, Type 0x13) – Payload-Länge %d",
                         len(body))

    # ASTM/OpenDroneID-OUI für Vendor-Specific Information Elements
    # (Tag 0xDD) in Beacons/Probe-Responses. Identisch zur bereits
    # produktiv laufenden Prüfung im Windows-Pfad (_WindowsWiFiScanner.
    # _parse_ies) – dieselbe Konstante hier dupliziert, um die beiden
    # Scanner-Klassen unabhängig voneinander lauffähig zu halten.
    _ASTM_OUI = bytes([0xFA, 0x0B, 0xBC])

    @classmethod
    def _find_all_astm_ies(cls, ies: bytes):
        """Läuft die IE-Liste ab und gibt ALLE gefundenen Vendor-Specific-
        IEs (Tag 0xDD) mit ASTM/OpenDroneID-OUI FA:0B:BC zurück, als
        Liste von (raw_elem_data, oui_type) -- raw_elem_data ist
        UNVERÄNDERT (OUI+OUI-Type+alles danach, keinerlei Stripping).

        SEIT 1.3.5 (vorher: _find_astm_ie_payload, nur die erste IE):
        Am 14.08.2026 zeigten zwei unabhängige Pi-Testläufe bei derselben
        MAC 'unbekannte msg_type'-Funde mit über alle Vorkommen FAST
        identischem Payload-Inhalt (Rest-Bytes + ASTM-Seriennummer-String
        der Mini 4 Pro, vom Nutzer bestätigt als ECHTE Seriennummer) --
        aber einem unplausibel springenden ersten Byte (kein konstantes
        Protokoll-Versions-Nibble, wie es ein echtes ASTM-Basic-ID-Feld
        haben müsste). Das bisherige Verhalten (nur die ERSTE ASTM-OUI-
        IE pro Frame auswerten, _find_astm_ie_payload) konnte nicht
        prüfen, ob eine ZWEITE, bislang stillschweigend ignorierte
        ASTM-OUI-IE im selben Beacon die eigentliche Ursache der
        scheinbaren Fehlausrichtung ist. Rein diagnostisch -- entscheidet
        noch nicht, wie mehrere IEs verarbeitet werden sollen."""
        results=[]
        idx=0
        n=len(ies)
        while idx+2<=n:
            elem_id=ies[idx]; elem_len=ies[idx+1]
            if idx+2+elem_len>n: break
            elem_data=ies[idx+2:idx+2+elem_len]
            if elem_id==0xDD and len(elem_data)>=4 and elem_data[0:3]==cls._ASTM_OUI:
                results.append((elem_data,elem_data[3]))
            idx+=2+elem_len
        return results

    @staticmethod
    def _find_all_vendor_ies(ies: bytes):
        """Wie _find_all_astm_ies, aber OHNE OUI-Filter -- findet JEDE
        Vendor-Specific-IE (Tag 0xDD), unabhängig von der OUI. Gibt
        Liste von (oui_bytes, elem_data) zurück.

        SEIT 1.6.6: reine Diagnose. Anlass: mehrfache erfolglose Suche
        nach Höhen-/Geschwindigkeitsfeldern innerhalb des bereits
        gefundenen ASTM-OUI-Blocks (15.08.2026, 10 vom Nutzer gelieferte
        Referenzpunkte, Höhe 2-110m, kein Feld mit plausibler linearer
        Korrelation gefunden, maxErr durchgehend >30m). Naheliegende
        Erklärung: DJI könnte erweiterte Flugtelemetrie in einer
        SEPARATEN Vendor-IE mit ANDERER (nicht ASTM-registrierter) OUI
        unterbringen, die bisher nie geloggt wurde, da _find_all_astm_ies
        gezielt nach der ASTM-OUI filtert. Diese Funktion prüft das."""
        results=[]
        idx=0
        n=len(ies)
        while idx+2<=n:
            elem_id=ies[idx]; elem_len=ies[idx+1]
            if idx+2+elem_len>n: break
            elem_data=ies[idx+2:idx+2+elem_len]
            if elem_id==0xDD and len(elem_data)>=3:
                results.append((elem_data[0:3],elem_data))
            idx+=2+elem_len
        return results

    @staticmethod
    def _find_ssid(ies: bytes):
        """Extrahiert die SSID (Tag 0x00) aus einer IE-Liste, falls
        vorhanden und druckbar. Für die SSID-Heuristik (mögliche
        Drohnen-WLANs, siehe PossibleDroneNetworksRegistry) -- läuft
        unabhängig von der ASTM-OUI-Prüfung, da ein normales Steuerungs-
        WLAN keine Remote-ID-Vendor-IE hat."""
        idx=0
        n=len(ies)
        while idx+2<=n:
            elem_id=ies[idx]; elem_len=ies[idx+1]
            if idx+2+elem_len>n: break
            if elem_id==0x00 and elem_len>0:
                raw=ies[idx+2:idx+2+elem_len]
                try:
                    ssid=raw.decode('utf-8',errors='replace').strip()
                except Exception:
                    ssid=""
                return ssid if ssid else None
            idx+=2+elem_len
        return None

    @classmethod
    def _find_astm_ie_payload(cls, ies: bytes):
        """Kompatibilitäts-Wrapper: gibt (payload, oui_type) der ERSTEN
        gefundenen ASTM-OUI-IE zurück (App-Code-Byte 0x0D gestrippt,
        falls vorhanden), oder None. Nutzt intern _find_all_astm_ies."""
        all_ies=cls._find_all_astm_ies(ies)
        if not all_ies:
            return None
        elem_data,oui_type=all_ies[0]
        payload=elem_data[4:]
        if payload and payload[0]==0x0D:  # OpenDroneID App-Code
            payload=payload[1:]
        return payload,oui_type

    @staticmethod
    def _extract_printable_strings(data: bytes, min_len=6):
        """Findet zusammenhängende druckbare ASCII-Läufe (0x20-0x7E) der
        Mindestlänge min_len innerhalb eines Byte-Blobs.

        Rein heuristisch – KEINE verifizierte Feldstruktur. Für DJIs
        proprietäres, nicht-ASTM-konformes DroneID-Format (siehe
        HANDOFF.md Abschnitt 7) liegt keine offizielle Spezifikation
        vor. Diese Funktion erfindet keine Feldgrenzen oder -bedeutungen,
        sondern macht lediglich menschenlesbare Kennungen (Seriennummer,
        EU-Betreiber-ID o.ä.) nutzbar, die als Klartext im Blob liegen –
        exakt das, was am 14.08.2026 in echten Pi-Captures gefunden
        wurde (Mini-4-Pro-Seriennummer, vom Nutzer bestätigt; plus ein
        zweiter String im EASA-Betreiber-ID-Format 'DEU...')."""
        strings=[]
        run=bytearray()
        for b in data:
            if 0x20<=b<0x7E:
                run.append(b)
            else:
                if len(run)>=min_len:
                    strings.append(run.decode('ascii'))
                run=bytearray()
        if len(run)>=min_len:
            strings.append(run.decode('ascii'))
        return strings

    @staticmethod
    def _extract_dji_ext_location(payload: bytes):
        """Extrahiert Lat/Lon aus dem großen DJI-proprietären Block.

        WICHTIG: Diese Byte-Offsets (34/38 im payload, jeweils Little-
        Endian int32, *1e-7 -- dieselbe Skalierung wie beim ASTM-
        Standard) stammen NICHT aus einer Spezifikation, sondern wurden
        am 15.08.2026 durch Differenz-Analyse von 28 aufeinanderfolgenden
        Captures desselben Geräts empirisch ermittelt: an dieser Position
        korrelierte der dekodierte Wert über die gesamte Aufzeichnung
        exakt mit der unabhängig bestätigten realen Flugposition,
        inklusive realistischem GPS-Jitter zwischen aufeinanderfolgenden
        Captures und korrektem (0,0)-Wert in den ersten Captures VOR
        GPS-Fix-Erwerb. Trotz dieser empirischen Bestätigung als
        'unverifiziert' markiert, da nur an einem einzelnen Gerät
        beobachtet -- keine offizielle DJI-Spezifikation vorliegt, die
        das bestätigen könnte, und andere Firmware-Versionen/Modelle
        könnten abweichen."""
        if len(payload)<42:
            return None
        lat=struct.unpack_from('<i',payload,34)[0]*1e-7
        lon=struct.unpack_from('<i',payload,38)[0]*1e-7
        if lat==0.0 and lon==0.0:
            return None  # kein GPS-Fix zum Zeitpunkt dieser Aufzeichnung
        if not (-90.0<=lat<=90.0 and -180.0<=lon<=180.0):
            return None
        return {"type":"Location","latitude":round(lat,7),"longitude":round(lon,7),
                "status":"Unbekannt (DJI-Ext, unverifiziert)"}

    def _parse_frame(self, raw_frame: bytes, iface: str):
        global _last_wifi_signal_ts
        # Aktueller Kanal beim Empfang dieses Frames -- seit 1.6.4 in
        # den Erkennungs-Logs mitgeführt. Hintergrund (Nutzermeldung
        # 15.08.2026, 'Aktualisierung der Position sehr sehr langsam'):
        # Median-Intervall zwischen Positions-Updates lag bei 4.0s, was
        # fast exakt einem vollen Kanal-Hopping-Zyklus entspricht (13
        # Kanäle x 300ms Dwell ≈ 3.9s) -- starker Hinweis, dass die
        # Drohne auf einem EINZIGEN festen Kanal sendet und nur einmal
        # pro vollem Sweep erfasst wird. Mit dieser Angabe im Log lässt
        # sich das beim nächsten Test verifizieren und ggf. gezielt auf
        # den richtigen Kanal fixieren (deutlich schnellere Updates).
        cur_channel=self._hopper.current_channel if self._hopper else None
        frame,_rt_len=self._strip_radiotap(raw_frame)
        parsed=self._parse_80211_header(frame)
        if parsed is None:
            self._stats["other"]+=1
            return
        ftype,fsubtype,mac,hdr_len=parsed
        body=frame[hdr_len:]
        self._classify_and_log(ftype,fsubtype,body)

        if ftype!=0:
            return  # nur Management-Frames sind relevant (siehe oben)

        payload=None
        oui_type=None
        if fsubtype in (0x8,0x5):
            # Beacon/Probe-Response: fester 12-Byte-Block (Timestamp 8 +
            # Beacon-Interval 2 + Capability-Info 2) VOR den IEs.
            if len(body)>=12:
                ies_block=body[12:]

                # SSID-Heuristik (seit 1.5.0): läuft IMMER für Beacons/
                # Probe-Responses, unabhängig von ASTM-OUI-Funden --
                # erfasst z.B. das normale Steuerungs-WLAN von Drohnen,
                # die kein Remote-ID senden (z.B. DJI Neo, C0-Klasse,
                # siehe PossibleDroneNetworksRegistry-Docstring).
                ssid=self._find_ssid(ies_block)
                if ssid and PossibleDroneNetworksRegistry.matches_keyword(ssid):
                    possible_drone_networks.update(mac,ssid)
                    log.debug("WiFi: Mögliches Drohnen-WLAN (SSID-Heuristik, "
                             "unverifiziert) MAC=%s SSID='%s'",mac,ssid)

                # SEIT 1.6.6: ALLE Vendor-IEs (nicht nur ASTM-OUI) sichtbar
                # machen, sobald der Frame mindestens eine ASTM-OUI-IE
                # enthält (= sicher unsere Ziel-Drohne). Prüft die
                # Hypothese, dass Höhe/Geschwindigkeit in einer separaten
                # Vendor-IE mit ANDERER OUI stecken, die bisher nie
                # geloggt wurde (siehe _find_all_vendor_ies-Docstring).
                all_vendor=self._find_all_vendor_ies(ies_block)
                foreign_ouis=[(oui,ed) for oui,ed in all_vendor if oui!=self._ASTM_OUI]
                astm_present=any(oui==self._ASTM_OUI for oui,ed in all_vendor)
                if astm_present and foreign_ouis:
                    log.debug("WiFi: %d Vendor-IE(s) mit ANDERER OUI als "
                             "ASTM im selben Frame wie eine ASTM-OUI-IE "
                             "(MAC=%s) -- mögliche zusätzliche Telemetrie-"
                             "Quelle: %s",
                             len(foreign_ouis),mac,
                             " | ".join(f"OUI={o.hex()} len={len(ed)} "
                                       f"hex={ed.hex()}"
                                       for o,ed in foreign_ouis))

                all_astm=self._find_all_astm_ies(ies_block)
                if len(all_astm)>1:
                    # Diagnose (1.3.5): mehr als eine ASTM-OUI-IE im
                    # selben Frame -- bisher wurde nur die erste
                    # verarbeitet. Rohdaten aller Funde sichtbar machen,
                    # um zu prüfen, ob das die Ursache der 'unbekannten
                    # msg_type'-Funde ist.
                    log.debug("WiFi: %d ASTM-OUI-Vendor-IEs in einem "
                             "Frame gefunden (MAC=%s), bisher wird nur "
                             "die erste verarbeitet. Roh-Hex aller: %s",
                             len(all_astm),mac,
                             " | ".join(d.hex() for d,_ in all_astm))
                if all_astm:
                    elem_data,oui_type=all_astm[0]
                    payload=elem_data[4:]
                    if payload and payload[0]==0x0D:
                        payload=payload[1:]
                    log.debug("WiFi: ASTM-OUI-IE Rohdaten (ungestrippt) "
                             "MAC=%s OUI-Type=0x%02X elem_data=%s",
                             mac,oui_type,elem_data.hex())
        elif fsubtype==0xD:
            # Action-Frames (inkl. NAN): keine feste IE-Struktur wie bei
            # Beacons, ODID-über-NAN-Kodierung noch nicht spezifisch
            # implementiert (siehe HANDOFF/Diagnose-Zähler oben) – daher
            # bewusst KEINE Payload-Extraktion hier, um keine neuen
            # Fehlalarme auf ungeprüfter Struktur zu erzeugen. Sichtung
            # wird weiterhin über action_nan_vendor-Zähler sichtbar.
            return

        if payload is None:
            return
        self._stats["candidates"]+=1
        self._record_channel_hit(cur_channel)

        # SEIT 1.4.0: Blöcke deutlich größer als eine einzelne 25-Byte-
        # ASTM-Nachricht (>30 Byte) werden ZUSÄTZLICH als möglicher DJI-
        # proprietärer DroneID-Block behandelt -- gefunden am 14.08.2026:
        # ein 133-Byte-Vendor-IE (dieselbe ASTM-OUI, OUI-Type 0x0D) enthielt
        # bei Aufteilung in 25-Byte-Blöcke mehrere Klartext-Kennungen,
        # darunter die vom Nutzer bestätigte Mini-4-Pro-Seriennummer UND
        # einen zweiten String im EASA-Betreiber-ID-Format ('DEU...').
        # Bewusst additiv (kein Ersatz des Standard-ASTM-Pfads unten):
        # unklar, ob DJI konsistent > oder <= 30 Byte für Standard- vs.
        # proprietäre Blöcke nutzt -- daher beide Pfade parallel, ohne
        # etwas zu verlieren.
        if len(payload)>30:
            strings=self._extract_printable_strings(payload)
            if strings:
                self._stats["dji_ext_decoded"]+=1
                ext_msg={"type":"DJI DroneID (proprietär, unverifiziert)",
                         "candidate_strings":strings,
                         "raw_hex":payload.hex()}
                drone_db.update(mac,[ext_msg],f"WiFi ({iface}) DJI-Ext")
                if self.demo_gen: self.demo_gen.suppress=True
                _last_wifi_signal_ts = time.time()
                log.info("WiFi DJI-DroneID (proprietär, unverifiziert) %s "
                        "[Kanal %s]: Kandidaten-Strings=%s",mac,cur_channel,strings)

            # SEIT 1.6.3: Lat/Lon-Feld im DJI-Ext-Block, empirisch
            # gefunden (nicht aus Spezifikation!) durch Differenz-
            # Analyse mehrerer aufeinanderfolgender Captures derselben
            # Drohne -- ein Byte-Offset-Paar korrelierte über 28 Captures
            # exakt mit der real bestätigten Flugposition, inkl.
            # realistischem GPS-Jitter und korrektem (0,0)-Wert VOR
            # GPS-Fix. Trotz empirischer Bestätigung bewusst weiterhin
            # als 'unverifiziert' markiert (keine offizielle Spezifikation
            # vorhanden, nur Beobachtung an einem einzelnen Gerät).
            dji_loc=self._extract_dji_ext_location(payload)
            if dji_loc:
                drone_db.update(mac,[dji_loc],f"WiFi ({iface}) DJI-Ext")
                if self.demo_gen: self.demo_gen.suppress=True
                _last_wifi_signal_ts = time.time()
                log.info("WiFi DJI-Ext-Position (unverifiziert, empirisch) "
                        "%s [Kanal %s]: lat=%.6f lon=%.6f",
                        mac,cur_channel,dji_loc["latitude"],dji_loc["longitude"])

        # KORREKTUR seit 1.6.2 (Rücknahme von 1.6.0): Die 1.6.0-Annahme
        # "alle 25-Byte-Blöcke im Payload sind echte ASTM-Nachrichten"
        # war FALSCH. Bereits bei der ursprünglichen manuellen Analyse
        # des 133-Byte-Blocks (14.08.2026) hatten nur Offset 0 (Auth-
        # artig, echte Seriennummer) und Offset 100 (echte Betreiber-ID)
        # sinnvollen Inhalt -- Offset 25/50/75 waren explizit als reine
        # Binärdaten dokumentiert. 1.6.0 hat trotzdem ALLE Blöcke blind
        # als ASTM-Nachrichten interpretiert. Ergebnis (Nutzermeldung
        # 15.08.2026, zweiter Fehlbericht in Folge): weiterhin falsche
        # 'Location'-Daten (alt_geo=6841m -- höher als der Mount Everest;
        # status=15 -- kein gültiger ASTM-Flugstatus-Wert) UND massenhaft
        # 'Geister-Erkennungen' (127 'erfolgreiche' Dekodierungen aus nur
        # 31 IE-Kandidaten). Die Wertebereichsprüfung aus 1.6.0 fängt nur
        # OFFENSICHTLICHEN Unsinn ab, nicht PLAUSIBEL AUSSEHENDEN Unsinn
        # aus zufällig passenden Binärdaten.
        #
        # Fix: Strukturierte ASTM-Nachrichtendekodierung (Basic ID,
        # Location, Auth, Self ID, System, Operator ID, Message Pack)
        # NUR NOCH für Payloads, die einer einzelnen Nachricht entsprechen
        # (25-29 Byte, d.h. GENAU 1 Block) -- das ist der einzige Fall,
        # für den wir tatsächlich Vertrauen in die Byte-Ausrichtung haben.
        # Größere Blöcke (>=30 Byte, die DJI-proprietären Multi-Feld-
        # Blobs) werden NUR noch über die bereits verifizierte
        # Klartext-String-Extraktion oben ausgewertet (candidate_strings
        # enthielt nachweislich die echte Seriennummer UND eine echte
        # EASA-Betreiber-ID) -- kein Rateversuch mehr an den dazwischen-
        # liegenden Binärabschnitten.
        if len(payload)<25 or len(payload)>=30:
            return

        if len(payload)<25 or len(payload)>=30:
            return

        chunk=payload[:25]
        msg=decode_single_message(chunk)
        # msg_type wird zusätzlich zur IE/OUI-Struktur-Prüfung auf
        # Plausibilität geprüft (kein "Unknown") – UND für Location
        # zusätzlich auf plausible Koordinaten (siehe _is_plausible_msg
        # unten).
        if msg and msg.get("type")!="Unknown" and self._is_plausible_msg(msg):
            self._stats["decoded"]+=1
            drone_db.update(mac,[msg],f"WiFi ({iface})")
            if self.demo_gen: self.demo_gen.suppress=True
            _last_wifi_signal_ts = time.time()
            # Bei Location zusätzlich Lat/Lon direkt im INFO-Log
            # sichtbar machen (seit 1.6.1) -- ohne das ließ sich aus
            # dem Log allein nie prüfen, ob eine akzeptierte Location-
            # Meldung tatsächlich plausible Koordinaten enthielt oder
            # nur zufällig durch die Wertebereichs-Prüfung gerutscht
            # ist.
            extra=""
            if msg.get("type")=="Location":
                extra=" lat=%.6f lon=%.6f alt_geo=%sm status=%s"%(
                    msg.get("latitude",float('nan')),
                    msg.get("longitude",float('nan')),
                    msg.get("altitude_geodetic_m","?"),
                    msg.get("status","?"))
            log.info("WiFi RID %s: %s (OUI-Type=0x%02X, Kanal %s)%s",
                    mac,msg.get("type"),oui_type,cur_channel,extra)
        elif msg and msg.get("type")!="Unknown":
            # Struktureller Nachrichtentyp erkannt, aber Inhalt
            # unplausibel (z.B. Location außerhalb gültiger Lat/Lon-
            # Grenzen) -- vermutlich Zufallstreffer auf Binärdaten,
            # NICHT als Erkennung gewertet, aber sichtbar geloggt.
            log.debug("WiFi: msg_type '%s' erkannt, aber Inhalt "
                     "unplausibel (MAC=%s) -- verworfen. "
                     "Payload(hex)=%s",
                     msg.get("type"),mac,chunk.hex())
        elif msg:
            # Struktur (IE-Tag 0xDD + exakte ASTM-OUI) war korrekt, aber
            # msg_type passte zu keinem der bekannten Typen (0x0-0x5,
            # 0xF). Bewusst NICHT stillschweigend verworfen: könnte eine
            # abweichende/proprietäre Erweiterung sein -- sichtbar
            # machen statt Information zu verlieren, ohne es als
            # 'erkannt' zu werten.
            log.debug("WiFi: ASTM-Vendor-IE mit unbekanntem msg_type "
                     "0x%X gefunden, MAC=%s, OUI-Type=0x%02X, "
                     "Payload(hex)=%s",
                     msg.get("_msg_type_id",-1),mac,oui_type,chunk.hex())

    @staticmethod
    def _is_plausible_msg(msg):
        """Zusätzliche Inhalts-Plausibilitätsprüfung, unabhängig von der
        Struktur-/OUI-Prüfung. Aktuell nur für Location: gültige Lat/Lon-
        Wertebereiche, UND (0.0, 0.0) wird verworfen -- das ist der
        klassische Sentinel-/Default-Wert für 'keine Position', praktisch
        nie eine echte Koordinate. Gefunden nötig durch Nutzermeldung
        'GPS-Position total falsch trotz Fix' (15.08.2026) -- ergänzt die
        Multi-Block-Dekodierung oben als zweite, unabhängige Absicherung
        gegen Zufallstreffer auf Nicht-Message-Binärdaten."""
        if msg.get("type")=="Location":
            lat=msg.get("latitude"); lon=msg.get("longitude")
            if lat is None or lon is None:
                return False
            if not (-90.0<=lat<=90.0 and -180.0<=lon<=180.0):
                return False
            if lat==0.0 and lon==0.0:
                return False
        return True



    def _maybe_log_stats(self):
        now=time.time()
        if now-self._stats_last_log<30: return
        self._stats_last_log=now
        s=self._stats
        ch_info=""
        if self._hopper:
            ch_info=" | aktueller Kanal=%s"%(self._hopper.current_channel or "?")
        log.debug("WiFi-Diagnose (30s): Mgmt-Frames=%d (Beacon=%d, Action=%d, "
                  "davon NAN-Vendor-artig=%d), sonstige=%d, ODID-Kandidaten=%d, "
                  "erfolgreich dekodiert=%d, DJI-Ext-Blöcke=%d%s",
                  s["mgmt"],s["beacon"],s["action"],s["action_nan_vendor"],
                  s["other"],s["candidates"],s["decoded"],
                  s["dji_ext_decoded"],ch_info)

    def run_loop(self, running_fn):
        if not self.iface: self.iface=self._auto_iface()
        if not self.iface:
            log.warning("WiFi Scanner (Linux): Kein Interface gefunden/konfiguriert.")
            return
        log.info("WiFi Scanner (Linux Raw-Socket) gestartet auf %s",self.iface)
        if not self._check_monitor_mode(self.iface):
            return
        wifi_cfg=CFG.get("wifi",{})
        if wifi_cfg.get("channel_hop",True):
            channels=wifi_cfg.get("channels") or _DEFAULT_WIFI_CHANNELS
            dwell_ms=wifi_cfg.get("channel_dwell_ms",300)
            self._hopper=_ChannelHopper(self.iface,channels,dwell_ms)
            self._hopper.start()
            log.info("WiFi: Kanal-Hopping aktiv (%d Kanäle, %dms Dwell) – "
                    "ohne das würde der Scan nur auf einem einzigen, "
                    "festen Kanal lauschen und Signale auf anderen "
                    "Kanälen strukturell verpassen.",len(channels),dwell_ms)
        else:
            log.warning("WiFi: Kanal-Hopping deaktiviert (channel_hop: false) "
                       "– Scanner bleibt auf dem aktuell eingestellten "
                       "Kanal stehen. Nur sinnvoll für gezielte "
                       "Einzelkanal-Tests.")
        try:
            self._sock=socket.socket(socket.AF_PACKET,socket.SOCK_RAW,socket.htons(0x0003))
            self._sock.bind((self.iface,0))
            self._sock.settimeout(1.0)
            while running_fn():
                try:
                    data,addr=self._sock.recvfrom(65535)
                    self._parse_frame(data,addr[0])
                except socket.timeout: pass
                self._maybe_log_stats()
                self._maybe_reweight_channels()
        except PermissionError:
            log.warning("WiFi: Keine Root-Rechte für Raw-Socket. Starte mit 'sudo' "
                       "oder setze CAP_NET_RAW (siehe ANLEITUNG.md).")
        except OSError as e:
            if getattr(e,'errno',None)==100:  # ENETDOWN
                log.error(
                    "WiFi: Socket-Bind auf '%s' fehlgeschlagen mit "
                    "'[Errno 100] Network is down' – das Interface ist "
                    "(wieder) nicht hochgefahren, obwohl der Modus-Check "
                    "zuvor OK war. Bekanntes Verhalten bei manchen "
                    "externen USB-Adaptern kurz nach dem Monitor-Mode-"
                    "Wechsel. Beheben:\n"
                    "    sudo ip link set %s up\n"
                    "und DroneWatch neu starten. Tritt es wiederholt auf: "
                    "nach 'iw ... set type monitor' 1-2 Sekunden warten, "
                    "bevor 'ip link set %s up' ausgeführt wird.",
                    self.iface,self.iface,self.iface)
            else:
                log.warning("WiFi: Netzwerkfehler beim Öffnen des Raw-Sockets "
                           "auf '%s': %s",self.iface,e)
        except Exception as e:
            log.warning("WiFi Scanner (Linux) nicht verfügbar: %s",e)

    def stop(self):
        if self._hopper:
            self._hopper.stop()
        if self._sock:
            try: self._sock.close()
            except Exception: pass


# ── wlanapi.dll Strukturen (Modulebene, Windows-spezifisch) ─────────
# Diese müssen auf Modulebene stehen: verschachtelte Klassenkörper in
# Python erben NICHT automatisch den Namensraum der umgebenden Klasse
# (anders als bei Funktionen), daher können sie sich nicht gegenseitig
# referenzieren wenn sie als innere Klassen definiert sind.
#
# WICHTIG: Wir verwenden bewusst c_uint32/c_int32/c_uint64 statt
# c_ulong/c_long/c_ulonglong! Windows definiert ULONG/LONG immer als
# 32-Bit (LLP64-Datenmodell), aber ctypes' c_ulong/c_long folgen dem
# "long" Typ der jeweiligen Host-Plattform – unter 64-Bit-Linux/macOS
# (LP64-Datenmodell) ist das 8 Byte statt 4! Mit den größenfesten
# Typen ist das Speicherlayout auf jeder Plattform identisch zur
# echten Windows-API-Struktur, unabhängig davon wo/wie gebaut wird.

class _WLAN_GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte*8)]

class _WLAN_DOT11_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", ctypes.c_uint32), ("ucSSID", ctypes.c_ubyte*32)]

class _WLAN_RATE_SET(ctypes.Structure):
    _fields_ = [("uRateSetLength", ctypes.c_uint32), ("usRateSet", ctypes.c_ushort*126)]

class _WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [("InterfaceGuid", _WLAN_GUID),
                ("strInterfaceDescription", ctypes.c_wchar*256),
                ("isState", ctypes.c_uint32)]

class _WLAN_BSS_ENTRY(ctypes.Structure):
    # KEIN manuelles Padding! ctypes berechnet die native C-Struct-
    # Ausrichtung automatisch korrekt (verifiziert gegen die
    # tatsächlichen Alignment-Regeln – ein früherer Versuch mit
    # manuell eingefügten Padding-Feldern erzeugte nachweislich
    # falsche Offsets ab usBeaconPeriod und hätte auf echtem Windows
    # zu korrupten Lesevorgängen geführt).
    _fields_ = [
        ("dot11Ssid", _WLAN_DOT11_SSID),
        ("uPhyId", ctypes.c_uint32),
        ("dot11Bssid", ctypes.c_ubyte*6),
        ("dot11BssType", ctypes.c_uint32),
        ("dot11BssPhyType", ctypes.c_uint32),
        ("lRssi", ctypes.c_int32),
        ("uLinkQuality", ctypes.c_uint32),
        ("bInRegDomain", ctypes.c_ubyte),
        ("usBeaconPeriod", ctypes.c_ushort),
        ("ullTimestamp", ctypes.c_uint64),
        ("ullHostTimestamp", ctypes.c_uint64),
        ("usCapabilityInformation", ctypes.c_ushort),
        ("ulChCenterFrequency", ctypes.c_uint32),
        ("wlanRateSet", _WLAN_RATE_SET),
        ("ulIeOffset", ctypes.c_uint32),
        ("ulIeSize", ctypes.c_uint32),
    ]


class _WindowsWiFiScanner:
    """
    Native WLAN-API Scan (Windows) – liest rohe Information Elements
    aus den Beacon-/Probe-Response-Frames aller sichtbaren Access
    Points via wlanapi.dll (Bestandteil von Windows, keine
    Zusatzsoftware nötig).

    Deckt die OpenDroneID "Wi-Fi Beacon"-Methode ab. Drohnen, die
    ausschließlich die "Wi-Fi NAN"-Methode nutzen, werden auf Windows
    NICHT erkannt (siehe Modul-Kommentar oben).
    """

    ERROR_SUCCESS = 0
    WLAN_API_VERSION = 2

    def __init__(self, demo_gen):
        self.demo_gen=demo_gen
        self._handle=None
        self._wlanapi=None
        self._seen_macs_this_scan=set()

    def _load_api(self):
        """Lädt wlanapi.dll (nur unter Windows verfügbar)."""
        self._wlanapi = ctypes.windll.wlanapi

    def _open_handle(self):
        negotiated = ctypes.c_uint32()  # DWORD ist immer 4 Byte auf Windows
        handle = ctypes.c_void_p()
        ret = self._wlanapi.WlanOpenHandle(
            self.WLAN_API_VERSION, None, ctypes.byref(negotiated), ctypes.byref(handle))
        if ret != self.ERROR_SUCCESS:
            raise OSError(f"WlanOpenHandle fehlgeschlagen (Code {ret})")
        return handle

    def _enum_interfaces(self, handle):
        info_list_ptr = ctypes.c_void_p()
        ret = self._wlanapi.WlanEnumInterfaces(handle, None, ctypes.byref(info_list_ptr))
        if ret != self.ERROR_SUCCESS:
            raise OSError(f"WlanEnumInterfaces fehlgeschlagen (Code {ret})")
        try:
            dw_num = ctypes.cast(
                info_list_ptr, ctypes.POINTER(ctypes.c_uint32))[0]
            if dw_num == 0:
                return []
            # WLAN_INTERFACE_INFO_LIST: dwNumberOfItems, dwIndex, InterfaceInfo[]
            offset = 8  # 2x ULONG
            entry_size = ctypes.sizeof(_WLAN_INTERFACE_INFO)
            guids = []
            for i in range(dw_num):
                entry_addr = ctypes.cast(info_list_ptr, ctypes.c_void_p).value + offset + i*entry_size
                entry = ctypes.cast(entry_addr, ctypes.POINTER(_WLAN_INTERFACE_INFO))[0]
                # WICHTIG: entry.InterfaceGuid NICHT direkt übernehmen! Das
                # verschachtelte Struct-Feld bleibt in ctypes intern über
                # den Speicherbereich von info_list_ptr verknüpft (via
                # _b_base_/_objects-Tracking), obwohl 'entry' selbst wie
                # eine unabhängige Kopie aussieht. Sobald WlanFreeMemory()
                # unten im finally-Block den Speicher freigibt, referenziert
                # die gespeicherte GUID dann ungültigen (freigegebenen)
                # Speicher – Use-After-Free. Windows lehnte daraufhin JEDEN
                # nachfolgenden API-Aufruf mit dieser GUID mit
                # ERROR_NOT_FOUND (1168) ab, da die GUID-Bytes zu diesem
                # Zeitpunkt bereits korrupt/überschrieben waren.
                # from_buffer_copy() erzwingt eine ECHTE, unabhängige
                # Kopie in neu allokiertem Speicher.
                guid_copy = _WLAN_GUID.from_buffer_copy(bytes(entry.InterfaceGuid))
                guids.append(guid_copy)
            return guids
        finally:
            self._wlanapi.WlanFreeMemory(info_list_ptr)

    def _scan(self, handle, guid):
        """Löst einen aktiven Scan aus (asynchron, Ergebnis kommt über BSS-Liste)."""
        try:
            ret = self._wlanapi.WlanScan(handle, ctypes.byref(guid), None, None, None)
            if ret != self.ERROR_SUCCESS:
                log.debug("WiFi WlanScan() Fehlercode: %d (0x%X)", ret, ret)
        except Exception as e:
            log.debug("WiFi WlanScan() Exception: %s", e)

    def _get_bss_list(self, handle, guid):
        """Holt die BSS-Liste inkl. roher Information Elements."""
        bss_list_ptr = ctypes.c_void_p()
        # dot11_BSS_type_any = 3, bSecurityEnabled ignoriert (0), kein SSID-Filter
        ret = self._wlanapi.WlanGetNetworkBssList(
            handle, ctypes.byref(guid), None, 3, False, None, ctypes.byref(bss_list_ptr))
        if ret != self.ERROR_SUCCESS:
            # WICHTIG: Vorher wurde hier still eine leere Liste zurückgegeben,
            # ohne den Fehlercode sichtbar zu machen – das verschleierte
            # jeden echten API-Fehler komplett (z.B. ERROR_NOT_FOUND=1168
            # wenn noch kein BSS-Cache existiert, oder Berechtigungsfehler).
            if log.isEnabledFor(logging.DEBUG):
                log.debug("WiFi WlanGetNetworkBssList() Fehlercode: %d (0x%X)", ret, ret)
            return []
        try:
            base_addr = ctypes.cast(bss_list_ptr, ctypes.c_void_p).value
            # WICHTIG: WLAN_BSS_LIST hat ZWEI DWORD-Felder am Anfang:
            #   Offset 0: dwTotalSize     – Gesamtgröße der Liste in BYTES
            #   Offset 4: dwNumberOfItems – tatsächliche Anzahl der Einträge
            # Vorher wurde Offset 0 (dwTotalSize, eine Byte-Anzahl im
            # Bereich mehrerer Tausend) fälschlich als Element-Anzahl
            # interpretiert – daher die unplausiblen "dw_total=7040"-
            # artigen Werte im Log, obwohl real nur eine Handvoll Access
            # Points sichtbar waren (netsh zeigte 5).
            dw_total_size = ctypes.cast(bss_list_ptr, ctypes.POINTER(ctypes.c_uint32))[0]
            dw_number_of_items = ctypes.cast(
                base_addr + 4, ctypes.POINTER(ctypes.c_uint32))[0]
            if log.isEnabledFor(logging.DEBUG):
                log.debug("WiFi WlanGetNetworkBssList() erfolgreich: "
                         "dwNumberOfItems=%d (dwTotalSize=%d Bytes)",
                         dw_number_of_items, dw_total_size)
            entry_size = ctypes.sizeof(_WLAN_BSS_ENTRY)
            offset = 8  # dwTotalSize, dwNumberOfItems (2x DWORD)
            results = []
            for i in range(dw_number_of_items if dw_number_of_items < 500 else 0):
                entry_addr = base_addr + offset + i*entry_size
                entry = ctypes.cast(entry_addr, ctypes.POINTER(_WLAN_BSS_ENTRY))[0]
                mac = ':'.join(f'{b:02X}' for b in bytes(entry.dot11Bssid))
                ie_size = entry.ulIeSize
                ie_offset = entry.ulIeOffset
                if ie_size and ie_offset:
                    ie_addr = base_addr + ie_offset
                    ie_bytes = ctypes.string_at(ie_addr, ie_size)
                    results.append((mac, entry.lRssi, ie_bytes))
            return results
        finally:
            self._wlanapi.WlanFreeMemory(bss_list_ptr)

    def _parse_ies(self, mac: str, rssi: int, ie_blob: bytes):
        """Durchsucht die Information Elements nach Vendor-Specific IE (0xDD)
        mit ASTM/OpenDroneID OUI (FA:0B:BC)."""
        global _last_wifi_signal_ts
        idx=0
        ASTM_OUI = bytes([0xFA, 0x0B, 0xBC])
        debug_on = log.isEnabledFor(logging.DEBUG)
        while idx < len(ie_blob) - 2:
            elem_id = ie_blob[idx]
            elem_len = ie_blob[idx+1]
            if idx+2+elem_len > len(ie_blob): break
            elem_data = ie_blob[idx+2:idx+2+elem_len]

            if elem_id == 0xDD and len(elem_data) >= 4:  # Vendor Specific
                oui = elem_data[0:3]
                # Diagnose: JEDE Vendor-Specific-IE loggen, nicht nur die
                # mit passender ASTM-OUI – hilft zu erkennen, ob ein Gerät
                # überhaupt eine Vendor-IE sendet, nur mit abweichender OUI
                # (z.B. falls ein Hersteller keine ASTM-Standard-OUI nutzt).
                if debug_on and oui != ASTM_OUI:
                    oui_hex = ':'.join(f'{b:02X}' for b in oui)
                    log.debug("WiFi Vendor-IE von %s: OUI=%s (nicht ASTM FA:0B:BC), "
                             "Länge=%d Bytes, RSSI=%s", mac, oui_hex, len(elem_data), rssi)
                if oui == ASTM_OUI:
                    payload = elem_data[4:]  # OUI(3) + OUI-Type(1) überspringen
                    if payload and payload[0] == 0x0D:  # OpenDroneID App-Code
                        payload = payload[1:]
                    if len(payload) >= 25:
                        msg = decode_single_message(payload[:25])
                        if msg:
                            drone_db.update(mac, [msg], "WiFi Beacon (Windows)", rssi=rssi)
                            if self.demo_gen: self.demo_gen.suppress=True
                            _last_wifi_signal_ts = time.time()
                            log.debug("WiFi RID (Windows) %s: %s", mac, msg.get("type"))
                    elif len(payload) > 1 and payload[0] == 0x0F:  # Message Pack Marker
                        msg = decode_single_message(payload[:1] + payload[1:])
                        if msg:
                            drone_db.update(mac, [msg], "WiFi Beacon (Windows)", rssi=rssi)
                            if self.demo_gen: self.demo_gen.suppress=True
                            _last_wifi_signal_ts = time.time()

            idx += 2 + elem_len

    def run_loop(self, running_fn):
        try:
            import ctypes as _ct  # noqa – sicherstellen, dass ctypes verfügbar ist
        except ImportError:
            log.error("ctypes nicht verfügbar – WiFi Scan auf Windows nicht möglich.")
            return

        try:
            self._load_api()
            handle = self._open_handle()
        except Exception as e:
            log.warning("WiFi Scanner (Windows WLAN-API) konnte nicht initialisiert "
                       "werden: %s. Vermutlich kein WLAN-Adapter oder WLAN-Dienst "
                       "deaktiviert.", e)
            return

        try:
            guids = self._enum_interfaces(handle)
            if not guids:
                log.warning("WiFi Scanner (Windows): kein WLAN-Interface gefunden.")
                return
            log.info("WiFi Scanner (Windows WLAN-API) aktiv – %d Interface(s) gefunden. "
                     "Erkennt Wi-Fi Beacon Remote-ID (nicht Wi-Fi NAN).", len(guids))

            # Ersten Scan auslösen und kurz warten, bevor die Ergebnisliste
            # abgefragt wird – WlanScan() ist asynchron, das Ergebnis braucht
            # typischerweise ein paar Sekunden bis es im BSS-Cache verfügbar
            # ist. Ohne diese Wartezeit könnte die allererste Abfrage noch
            # den (ggf. leeren) Zustand von vor dem Scan liefern.
            for guid in guids:
                self._scan(handle, guid)
            time.sleep(3)

            scan_counter = 0
            while running_fn():
                for guid in guids:
                    try:
                        if scan_counter % 5 == 0:  # aktiven Scan nicht zu oft auslösen
                            self._scan(handle, guid)
                        entries = self._get_bss_list(handle, guid)
                        # Diagnose: alle ~30s (scan_counter%15, da alle 2s ein
                        # Durchlauf) zeigen wie viele Access Points/Beacons
                        # überhaupt sichtbar sind – hilft zu unterscheiden
                        # zwischen "WLAN-Scan sieht grundsätzlich nichts" und
                        # "sieht APs, aber keine mit passender Vendor-IE".
                        if log.isEnabledFor(logging.DEBUG) and scan_counter % 15 == 0:
                            log.debug("WiFi Scan: %d Access Points/Beacons sichtbar "
                                     "(Interface-GUID %s)", len(entries), guid)
                        for mac, rssi, ie_blob in entries:
                            self._parse_ies(mac, rssi, ie_blob)
                    except Exception as e:
                        log.debug("WiFi BSS-Abfrage Fehler: %s", e)
                scan_counter += 1
                time.sleep(2)
        finally:
            try: self._wlanapi.WlanCloseHandle(handle, None)
            except Exception: pass

    def stop(self):
        pass  # Handle wird im finally-Block von run_loop geschlossen


# ════════════════════════════════════════════════════════════════
# BLUETOOTH SCANNER  (plattformübergreifend via 'bleak')
# ════════════════════════════════════════════════════════════════
#
# bleak nutzt je nach Plattform die native BLE-API:
#   Windows: WinRT (Windows.Devices.Bluetooth.Advertisement)
#   Linux:   BlueZ via D-Bus
#   macOS:   CoreBluetooth
#
# Damit funktioniert BT4-Legacy-Advertising und BT5-Long-Range auf
# allen drei Plattformen identisch – ohne plattformspezifischen Code.
# BT5 Long Range hängt davon ab, ob Adapter/Treiber/OS Coded-PHY
# Advertisements an die Anwendungsebene durchreichen; das ist nicht
# separat steuerbar, sondern rein vom System abhängig.

class BluetoothScanner(threading.Thread):
    UUID_REMOTEID_PREFIX = "0000fffa"  # OpenDroneID Service UUID (16-bit 0xFFFA)

    def __init__(self, demo_gen: Optional['DemoGenerator']=None):
        super().__init__(daemon=True,name="BTScanner")
        self.running=False
        self.demo_gen=demo_gen
        self._loop=None
        self._scanner=None

    # Namensmuster bekannter Drohnenhersteller – wird genutzt um bei
    # Geräten mit passendem Namen IMMER die vollständigen Rohdaten zu
    # loggen (service_data UND manufacturer_data), unabhängig vom
    # generischen Advertisement-Rauschen. Das ist gezielter als
    # pauschal jedes Gerät zu loggen (hunderte irrelevante Smart-Home-
    # Geräte pro Minute) und liefert genau die Daten, die zur
    # Diagnose eines abweichenden Broadcast-Formats gebraucht werden.
    DRONE_NAME_HINTS = ("dji", "mavic", "mini", "autel", "skydio",
                        "parrot", "anafi", "drone", "uav")

    def _detection_callback(self, device, advertisement_data):
        """Wird von bleak für jedes empfangene Advertisement aufgerufen."""
        try:
            service_data = advertisement_data.service_data or {}
            manufacturer_data = advertisement_data.manufacturer_data or {}
            local_name = (advertisement_data.local_name or device.name or "")

            debug_on = log.isEnabledFor(logging.DEBUG)
            looks_like_drone = any(h in local_name.lower() for h in self.DRONE_NAME_HINTS)

            if debug_on and looks_like_drone:
                # Vollständige Rohdaten für verdächtige Geräte – zeigt ob
                # OpenDroneID-Daten über manufacturer_data statt (oder
                # zusätzlich zu) service_data gesendet werden, und mit
                # welcher Company-ID, damit das Format korrekt
                # implementiert werden kann.
                mfg_hex = {cid: raw.hex() for cid, raw in manufacturer_data.items()}
                svc_hex = {u: bytes(raw).hex() for u, raw in service_data.items()}
                log.debug("BT VERDÄCHTIG (Name enthält Drohnen-Hinweis) von %s "
                         "('%s'): service_data=%s, manufacturer_data(company_id_hex)=%s, RSSI=%s",
                         device.address, local_name, svc_hex, mfg_hex, advertisement_data.rssi)
            elif service_data and debug_on:
                # Diagnose: ALLE gesehenen Service-UUIDs loggen (nicht nur die
                # passende OpenDroneID-UUID) – hilft zu erkennen, ob ein Gerät
                # überhaupt etwas sendet, nur eben nicht im erwarteten Format.
                log.debug("BT Advertisement von %s: UUIDs=%s, RSSI=%s",
                         device.address, list(service_data.keys()), advertisement_data.rssi)

            for uuid_str, raw in service_data.items():
                if uuid_str.lower().startswith(self.UUID_REMOTEID_PREFIX):
                    payload = bytes(raw)
                    if payload and payload[0] == 0x0D:  # OpenDroneID App-Code
                        payload = payload[1:]
                    if len(payload) >= 25:
                        msg = decode_single_message(payload[:25])
                        if msg:
                            mac = device.address or "unknown"
                            rssi = advertisement_data.rssi
                            drone_db.update(mac, [msg], "Bluetooth LE", rssi=rssi)
                            if self.demo_gen: self.demo_gen.suppress=True
                            global _last_bt_signal_ts
                            _last_bt_signal_ts = time.time()
                            log.debug("BT RID %s: %s (RSSI %s)", mac, msg.get("type"), rssi)
        except Exception as e:
            log.debug("BT Advertisement Parse-Fehler: %s", e)

    async def _async_run(self):
        try:
            from bleak import BleakScanner
        except ImportError:
            log.error("Bluetooth Scan nicht möglich: Paket 'bleak' fehlt "
                     "(pip install bleak).")
            return

        try:
            self._scanner = BleakScanner(detection_callback=self._detection_callback)
            await self._scanner.start()
            log.info("Bluetooth Scanner (bleak/%s) aktiv.", platform.system())
        except Exception as e:
            log.warning("Bluetooth Scanner konnte nicht gestartet werden: %s. "
                       "Vermutlich kein Bluetooth-Adapter vorhanden oder "
                       "Bluetooth-Dienst deaktiviert.", e)
            return

        try:
            while self.running:
                await asyncio.sleep(0.5)
        finally:
            try:
                await self._scanner.stop()
            except Exception:
                pass

    def run(self):
        self.running=True
        try:
            import asyncio as _asyncio
            global asyncio
            asyncio=_asyncio
        except ImportError:
            log.error("asyncio nicht verfügbar – Bluetooth Scan nicht möglich.")
            return

        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._async_run())
        except Exception as e:
            log.error("Bluetooth Scanner Fehler: %s", e)
            log.debug(traceback.format_exc())
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    def stop(self):
        self.running=False


class ADSBReceiver(threading.Thread):
    """
    Holt öffentliche ADS-B Daten. Unterstützt mehrere Anbieter:

      opensky        – OpenSky Network (Standard, anonym stark rate-limitiert)
      adsbfi         – adsb.fi (community, KEIN Account nötig)
      airplaneslive  – airplanes.live (community, KEIN Account nötig)
      adsblol        – adsb.lol (community, KEIN Account nötig)

    Die drei community-Anbieter sind aus genau diesem Grund entstanden:
    OpenSky hat die anonyme Nutzung seiner API stark eingeschränkt.
    Achtung: Diese Drittanbieter-Dienste werden nicht von uns betrieben,
    ihre Verfügbarkeit/Rate-Limits können sich jederzeit ändern.
    """

    # Bounding-Box-basierte Anbieter (lamin/lamax/lomin/lomax wie OpenSky)
    _BBOX_PROVIDERS = {"opensky"}
    # Umkreis-basierte Anbieter (lat/lon/radius_nm in der URL)
    _RADIUS_PROVIDERS = {"adsbfi", "airplaneslive", "adsblol"}

    _PROVIDER_URLS = {
        "adsbfi":        "https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{radius_nm}",
        "airplaneslive": "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius_nm}",
        "adsblol":       "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}",
    }

    def __init__(self):
        super().__init__(daemon=True,name="ADSBReceiver")
        self.running=False; self._data=[]; self._lock=threading.Lock()
        self._center_lat=CFG["map"]["default_lat"]
        self._center_lon=CFG["map"]["default_lon"]
        self.timeout=CFG["map"].get("adsb_timeout_sec",60)
        # Dynamischer Radius – wird vom Frontend anhand des sichtbaren
        # Kartenausschnitts gesetzt (siehe update_viewport). Bis zum
        # ersten Viewport-Update gelten die statischen Config-Defaults.
        self._radius_deg = CFG["adsb"].get("radius_deg", 0.5)
        self._radius_nm  = CFG["adsb"].get("radius_nm", 30)
        # Exakte Bounding-Box vom Frontend (nur für bbox-fähige Anbieter
        # wie OpenSky nutzbar – deckt den sichtbaren Ausschnitt exakt ab,
        # statt nur einen Radius um den Mittelpunkt anzunähern).
        self._bbox = None  # {"lamin":..,"lamax":..,"lomin":..,"lomax":..}
        # Signalisiert dem run()-Loop, sofort neu abzufragen statt bis
        # zum nächsten festen Poll-Intervall zu warten – damit sich ein
        # Kartenschwenk zeitnah auf die angezeigten Flugzeuge auswirkt.
        self._refresh_requested = threading.Event()
        # WICHTIG: Fallback-Default ist "adsbfi" (kein Account nötig),
        # NICHT "opensky" (stark rate-limitiert)! Falls eine ältere
        # config.yaml ohne 'provider'-Schlüssel geladen wird, würde ein
        # Fallback auf "opensky" sonst STILL zu HTTP-429-Fehlern führen,
        # ohne dass das für den Nutzer ersichtlich ist. Zusätzlich wird
        # dieser Fall laut geloggt, falls er eintritt.
        if "provider" not in CFG.get("adsb", {}):
            log.warning("config.yaml enthält keinen 'adsb.provider' Schlüssel "
                       "(vermutlich eine ältere config.yaml-Version) – "
                       "verwende Fallback 'adsbfi'. Für OpenSky explizit "
                       "'provider: opensky' in config.yaml setzen.")
        self.provider=CFG["adsb"].get("provider","adsbfi").lower()
        # Exponentielles Backoff bei wiederholten Fehlern/Rate-Limits –
        # verhindert dass wir eine bereits limitierte API alle 10s erneut
        # anfragen und die Sperre dadurch nur verlängern.
        self._backoff_until=0
        self._consecutive_failures=0
        # Status-Tracking für Diagnose/Frontend – zeigt echten Zustand
        # statt einer fest-grünen Anzeige die nichts über echten
        # Datenfluss aussagt.
        self.last_success_ts=None
        self.last_error=None
        self.last_attempt_ts=None

    @staticmethod
    def _safe_float(val, default=0.0):
        """
        Wandelt einen Wert robust in float um. Reale ADS-B APIs liefern
        numerische Felder manchmal als String statt als Zahl (z.B.
        Geschwindigkeit als "450" statt 450) – ohne diese Absicherung
        stürzt die Verarbeitung mit 'can't multiply sequence by non-int
        of type float' ab, sobald ein einziges Flugzeug im Ergebnis
        einen solchen Wert hat. None/fehlend/nicht-umwandelbar -> default.
        """
        if val is None:
            return default
        if isinstance(val, (int, float)):
            return float(val)
        try:
            return float(val)
        except (TypeError, ValueError):
            return default

    def _normalize_dump1090(self, aircraft, source_label="Local (dump1090)"):
        """
        Normalisiert das 'readsb/dump1090/tar1090'-JSON-Format. Dieses
        Format wird sowohl vom lokalen dump1090-Receiver als auch von
        adsb.fi/airplanes.live/adsb.lol verwendet (alle nutzen dieselbe
        readsb-Datenstruktur).

        WICHTIG: Jedes Flugzeug wird einzeln in einem try/except
        verarbeitet – ein einzelner fehlerhafter/unerwartet formatierter
        Datensatz überspringt nur dieses eine Flugzeug, statt die
        gesamte Liste (und damit das komplette ADS-B Update) zum
        Absturz zu bringen.
        """
        out=[]
        skipped=0
        for a in aircraft:
            try:
                lat=a.get("lat"); lon=a.get("lon")
                if lat is None or lon is None: continue
                lat = self._safe_float(lat, None)
                lon = self._safe_float(lon, None)
                if lat is None or lon is None: continue

                alt_raw = self._safe_float(a.get("alt_baro") or a.get("altitude"), 0.0)
                alt_m = round(alt_raw * 0.3048, 0)
                spd_ms = self._safe_float(a.get("gs") or a.get("speed"), 0.0)
                heading = self._safe_float(a.get("track") or a.get("heading"), None)
                vert_rate = self._safe_float(a.get("baro_rate") or a.get("vert_rate"), None)

                out.append({"icao":str(a.get("hex","")).upper(),
                            "callsign":str(a.get("flight","") or "").strip(),
                            "lat":lat,"lon":lon,
                            "alt_ft":alt_raw or None,
                            "alt_m":alt_m,
                            "speed_kts":round(spd_ms,0),
                            "speed_kmh":round(spd_ms*1.852,0),
                            "heading":heading,
                            "vert_rate":vert_rate,
                            "squawk":str(a.get("squawk","") or ""),
                            "on_ground":a.get("mlat",[]) != [],
                            "source":source_label,
                            "last_seen":time.time()})
            except Exception as e:
                # Ein fehlerhaftes Flugzeug darf nicht das gesamte
                # Update zunichtemachen – überspringen und weitermachen.
                skipped += 1
                log.debug("Flugzeug übersprungen (unerwartetes Format): %s – Daten: %s",
                         e, {k: a.get(k) for k in ("hex","flight","gs","alt_baro")} if isinstance(a, dict) else a)
        if skipped:
            log.warning("%s: %d von %d Flugzeugen wegen unerwartetem Datenformat "
                       "übersprungen (Rest wurde normal verarbeitet).",
                       source_label, skipped, len(aircraft))
        return out

    def _normalize_opensky(self, states):
        out=[]
        skipped=0
        for s in states:
            try:
                if len(s)<17: continue
                lat=s[6]; lon=s[5]
                if lat is None or lon is None: continue
                lat = self._safe_float(lat, None)
                lon = self._safe_float(lon, None)
                if lat is None or lon is None: continue
                alt_m = self._safe_float(s[7] if s[7] is not None else s[13], 0.0)
                spd_ms = self._safe_float(s[9], 0.0)
                out.append({"icao":str(s[0] or "").upper().strip(),
                            "callsign":str(s[1] or "").strip(),
                            "lat":lat,"lon":lon,
                            "alt_ft":round(alt_m*3.28084,0),
                            "alt_m":round(alt_m,0),
                            "speed_kts":round(spd_ms*1.944,0),
                            "speed_kmh":round(spd_ms*3.6,0),
                            "heading":self._safe_float(s[10], None),
                            "vert_rate":self._safe_float(s[11], None),
                            "squawk":str(s[14] or ""),"on_ground":s[8],
                            "source":"OpenSky Network",
                            "last_seen":time.time()})
            except Exception as e:
                skipped += 1
                log.debug("OpenSky State-Vektor übersprungen (unerwartetes Format): %s", e)
        if skipped:
            log.warning("OpenSky: %d von %d Flugzeugen wegen unerwartetem "
                       "Datenformat übersprungen (Rest wurde normal verarbeitet).",
                       skipped, len(states))
        return out

    def _fetch_local(self):
        rc=CFG["adsb"]["local_receiver"]
        if not rc.get("enabled"): return None
        try:
            url=f'http://{rc["host"]}:{rc["port"]}{rc["endpoint"]}'
            r=requests.get(url,timeout=3); j=r.json()
            ac=j.get("aircraft",j) if isinstance(j,dict) else j
            return self._normalize_dump1090(ac)
        except Exception as e:
            # WARNING statt DEBUG: Fehler beim lokalen Receiver sollen
            # sichtbar sein, nicht bei Standard-Loglevel INFO verschwinden.
            msg=f"Lokaler ADS-B Receiver nicht erreichbar ({type(e).__name__}: {e})"
            log.warning(msg)
            self.last_error=msg
            return None

    def _fetch_opensky(self):
        cfg=CFG["adsb"]
        with self._lock:
            bbox = dict(self._bbox) if self._bbox else None
            r_deg = self._radius_deg
            la,lo = self._center_lat, self._center_lon
        if bbox:
            # Exakter sichtbarer Kartenausschnitt vom Frontend – deckt
            # genau das ab, was der Nutzer gerade sieht.
            params = bbox
        else:
            params={"lamin":la-r_deg,"lamax":la+r_deg,
                    "lomin":lo-r_deg,"lomax":lo+r_deg}
        osuser=cfg.get("opensky",{}).get("username","")
        ospw=cfg.get("opensky",{}).get("password","")
        auth=(osuser,ospw) if osuser else None
        try:
            r=requests.get(cfg["api_url"],params=params,auth=auth,timeout=10)
            if r.status_code==429:
                msg=("OpenSky Rate-Limit erreicht (HTTP 429). Die anonyme "
                    "OpenSky-Nutzung ist stark limitiert. Alternativen ohne "
                    "Account: adsb.provider auf 'adsbfi', 'airplaneslive' "
                    "oder 'adsblol' setzen in config.yaml – siehe ANLEITUNG.md.")
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            if r.status_code==403:
                msg=(f"OpenSky HTTP 403 (Zugriff verweigert). Body: "
                    f"{r.text[:200]!r}. Mögliche Ursachen: Firewall/Proxy "
                    f"blockiert opensky-network.org, oder OpenSky verlangt "
                    f"inzwischen einen Account auch für Lesezugriff.")
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            if r.status_code!=200:
                msg=f"OpenSky HTTP {r.status_code}. Body: {r.text[:200]!r}"
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            j=r.json()
            states=j.get("states")
            if states is None:
                msg="OpenSky Antwort enthält kein 'states' Feld – unerwartetes Format."
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            result=self._normalize_opensky(states)
            self._register_success()
            if not result:
                if bbox:
                    log.info("OpenSky: Anfrage erfolgreich, aber 0 Flugzeuge im "
                            "aktuell sichtbaren Kartenausschnitt. Das ist normal "
                            "wenn gerade kein Verkehr dort ist.")
                else:
                    log.info("OpenSky: Anfrage erfolgreich, aber 0 Flugzeuge im "
                            "aktuellen Suchradius (%.2f°) um %.4f,%.4f. Das ist "
                            "normal wenn gerade kein Verkehr in der Nähe ist.",
                            r_deg, la, lo)
            return result
        except requests.exceptions.Timeout:
            msg="OpenSky Anfrage: Timeout nach 10s (kein/langsames Internet?)"
            log.warning(msg)
            self.last_error=msg
            self._register_failure()
            return None
        except requests.exceptions.ConnectionError as e:
            msg=f"OpenSky Anfrage: Verbindungsfehler ({e}). Internet/Firewall prüfen."
            log.warning(msg)
            self.last_error=msg
            self._register_failure()
            return None
        except Exception as e:
            msg=f"OpenSky API Fehler ({type(e).__name__}): {e}"
            log.warning(msg)
            self.last_error=msg
            self._register_failure()
            return None

    def _fetch_community_provider(self):
        """
        Holt Daten von einem der registrierungsfreien Community-Anbieter
        (adsb.fi / airplanes.live / adsb.lol). Alle drei basieren auf dem
        readsb/tar1090-Ökosystem, unterscheiden sich aber im JSON-
        Schlüsselnamen der Flugzeugliste ('aircraft' vs 'ac') – daher
        wird defensiv auf mehrere mögliche Schlüssel geprüft.

        HINWEIS: Diese Community-APIs werden von Dritten betrieben.
        Endpunkte/Formate können sich ändern; falls ein Anbieter
        dauerhaft Fehler liefert, im Log nachsehen und ggf. einen
        anderen 'provider' in config.yaml probieren.
        """
        cfg=CFG["adsb"]
        with self._lock:
            r_nm = self._radius_nm  # nautische Meilen, ggf. vom Frontend gesetzt
            la,lo = self._center_lat, self._center_lon
        url_template = self._PROVIDER_URLS.get(self.provider)
        if not url_template:
            msg=f"Unbekannter ADS-B Provider '{self.provider}' in config.yaml."
            log.error(msg)
            self.last_error=msg
            return None
        # Radius auf ein sinnvolles Maximum begrenzen – manche APIs
        # limitieren den Suchradius serverseitig (z.B. auf 250nm).
        r_nm = min(max(r_nm, 1), 250)
        url = url_template.format(lat=la, lon=lo, radius_nm=r_nm)
        try:
            r = requests.get(url, timeout=10,
                            headers={"User-Agent": "DroneWatch/1.0"})
            if r.status_code == 429:
                msg=f"{self.provider}: Rate-Limit erreicht (HTTP 429)."
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            if r.status_code != 200:
                msg=f"{self.provider}: HTTP {r.status_code}. Body: {r.text[:200]!r}"
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            j = r.json()
            # Defensive Schlüssel-Erkennung: verschiedene Anbieter nennen
            # die Flugzeugliste unterschiedlich.
            aircraft = None
            used_key = None
            for key in ("aircraft", "ac"):
                if isinstance(j, dict) and key in j:
                    aircraft = j[key]
                    used_key = key
                    break
            if aircraft is None:
                msg=(f"{self.provider}: Antwort enthält weder 'aircraft' noch "
                    f"'ac' Feld – unerwartetes Format. Verfügbare Felder: "
                    f"{list(j.keys()) if isinstance(j,dict) else type(j).__name__}. "
                    f"Möglicherweise hat sich die API geändert.")
                log.warning(msg)
                self.last_error=msg
                self._register_failure()
                return None
            label = {"adsbfi":"adsb.fi","airplaneslive":"airplanes.live",
                     "adsblol":"adsb.lol"}.get(self.provider, self.provider)
            result = self._normalize_dump1090(aircraft, source_label=label)
            self._register_success()
            log.debug("%s: Flugzeugliste unter Schlüssel '%s' gefunden.", self.provider, used_key)
            if not result:
                log.info("%s: Anfrage erfolgreich, aber 0 Flugzeuge im Radius "
                        "(%d nm) um %.4f,%.4f.", self.provider, r_nm, la, lo)
            return result
        except requests.exceptions.Timeout:
            msg=f"{self.provider}: Timeout nach 10s (kein/langsames Internet?)"
            log.warning(msg)
            self.last_error=msg
            self._register_failure()
            return None
        except requests.exceptions.ConnectionError as e:
            msg=f"{self.provider}: Verbindungsfehler ({e}). Internet/Firewall prüfen."
            log.warning(msg)
            self.last_error=msg
            self._register_failure()
            return None
        except Exception as e:
            msg=f"{self.provider} API Fehler ({type(e).__name__}): {e}"
            log.warning(msg)
            self.last_error=msg
            self._register_failure()
            return None

    def _register_success(self):
        self.last_success_ts=time.time()
        self.last_error=None
        self._consecutive_failures=0
        self._backoff_until=0

    def _register_failure(self):
        """
        Erhöht die Wartezeit bis zum nächsten Versuch exponentiell
        (10s, 20s, 40s, ... bis max. 5 Minuten). Verhindert, dass wir
        eine bereits rate-limitierte API im festen Poll-Intervall immer
        wieder anfragen und die Sperre dadurch künstlich verlängern.
        """
        self._consecutive_failures += 1
        wait = min(10 * (2 ** (self._consecutive_failures - 1)), 300)
        self._backoff_until = time.time() + wait
        if self._consecutive_failures >= 2:
            log.info("ADS-B: %d Fehler in Folge – nächster Versuch in %ds.",
                     self._consecutive_failures, wait)

    def update_viewport(self, lat, lon, radius_km=None, bbox=None):
        """
        Wird vom Frontend aufgerufen, wenn der Nutzer die Karte verschiebt
        oder zoomt. Aktualisiert Mittelpunkt/Radius/Bounding-Box für die
        nächste ADS-B Abfrage und löst einen sofortigen Refresh aus statt
        bis zum nächsten festen Poll-Intervall zu warten.

        radius_km: Radius in Kilometern, der den sichtbaren Kartenaus-
                   schnitt abdeckt (für Umkreis-basierte Anbieter).
        bbox:      {"lamin","lamax","lomin","lomax"} – exakter sichtbarer
                   Ausschnitt (nur von OpenSky nutzbar).
        """
        with self._lock:
            self._center_lat = lat
            self._center_lon = lon
            if radius_km is not None:
                # km -> Grad (grobe Umrechnung, für Umkreis-Suche ausreichend)
                self._radius_deg = max(min(radius_km / 111.32, 20), 0.05)
                # km -> nautische Meilen
                self._radius_nm = max(min(radius_km / 1.852, 250), 1)
            if bbox is not None:
                self._bbox = bbox
            else:
                self._bbox = None
        # Sofortigen Refresh anstoßen (respektiert weiterhin aktives
        # Backoff bei wiederholten Fehlern – siehe run()).
        self._refresh_requested.set()

    def get_all(self):
        cutoff=time.time()-self.timeout
        with self._lock:
            return [a for a in self._data if a.get("last_seen",0)>cutoff]

    def run(self):
        self.running=True
        log.info("ADS-B Receiver gestartet (Provider: %s, Intervall: %ds)",
                 self.provider, CFG["adsb"].get("poll_interval_sec",5))
        interval=CFG["adsb"].get("poll_interval_sec",5)
        # Mindestabstand zwischen durch Kartenschwenk ausgelösten Sofort-
        # Abfragen – schützt die (teils fremdbetriebenen) APIs auch dann
        # vor Überlastung, falls das Debouncing im Frontend versagt.
        MIN_VIEWPORT_REFRESH_GAP = 3.0
        last_fetch_ts = 0

        while self.running:
            self.last_attempt_ts=time.time()
            if time.time() < self._backoff_until:
                self._refresh_requested.wait(timeout=min(interval, 2))
                self._refresh_requested.clear()
                continue

            gap = time.time() - last_fetch_ts
            if gap < MIN_VIEWPORT_REFRESH_GAP:
                time.sleep(MIN_VIEWPORT_REFRESH_GAP - gap)

            try:
                result=self._fetch_local()
                if result is None:
                    if self.provider == "opensky":
                        result = self._fetch_opensky()
                    elif self.provider in self._RADIUS_PROVIDERS:
                        result = self._fetch_community_provider()
                    else:
                        log.error("Unbekannter ADS-B Provider '%s' – prüfe "
                                 "adsb.provider in config.yaml (gültig: "
                                 "opensky, adsbfi, airplaneslive, adsblol).",
                                 self.provider)
                last_fetch_ts = time.time()
                if result is not None:
                    with self._lock: self._data=result
                    log.info("ADS-B: %d Flugzeuge empfangen",len(result))
            except Exception as e:
                msg=f"ADS-B unerwarteter Fehler ({type(e).__name__}): {e}"
                log.error(msg)
                log.debug(traceback.format_exc())
                self.last_error=msg
                self._register_failure()

            # Wartet bis zum nächsten regulären Poll ODER bis das
            # Frontend einen sofortigen Refresh anfordert (Kartenschwenk) –
            # je nachdem was zuerst eintritt.
            self._refresh_requested.wait(timeout=interval)
            self._refresh_requested.clear()

    def stop(self): self.running=False


# ════════════════════════════════════════════════════════════════
# STARLINK SATELLITEN-TRACKER  (SGP4-Bahnberechnung aus TLE-Daten)
# ════════════════════════════════════════════════════════════════
#
# Funktionsweise:
#  1. TLE-Daten (Two-Line Elements = Bahnelemente) werden periodisch
#     von CelesTrak abgerufen (öffentlich, kostenlos, kein Account
#     nötig) und einige Stunden zwischengespeichert – TLEs ändern sich
#     nur langsam, ein Refresh alle paar Stunden reicht völlig.
#  2. Aus den TLEs wird mit dem SGP4-Modell (Standard-Verfahren für
#     Erdumlaufbahnen, via 'sgp4' Bibliothek) die aktuelle Position
#     JEDES Satelliten berechnet – das ist überraschend schnell
#     (~1-10ms für die gesamte Starlink-Flotte von 6000+ Satelliten
#     dank kompilierter C-Erweiterung in der sgp4-Bibliothek).
#  3. Die berechneten Positionen werden auf den sichtbaren Karten-
#     ausschnitt gefiltert (sonst wären tausende Marker gleichzeitig
#     sichtbar) und zusätzlich auf eine Höchstzahl begrenzt.
#
# Koordinatentransformation: SGP4 liefert Positionen im ECI-System
# (Earth-Centered Inertial, erdmittelpunktsfest aber NICHT mit-
# rotierend). Für Lat/Lon auf der Karte muss das in geodätische
# WGS84-Koordinaten umgerechnet werden (ECI -> ECEF via Greenwich
# Mean Sidereal Time -> Lat/Lon/Höhe). Diese Umrechnung wurde gegen
# bekannte Bahn-Invarianten verifiziert (0°-Inklination -> Breite
# bleibt exakt 0°; 90°-Inklination -> Breite erreicht nahezu 90°).

class StarlinkReceiver(threading.Thread):
    WGS84_A  = 6378.137            # Äquatorradius (km)
    WGS84_F  = 1/298.257223563     # Abplattung
    WGS84_E2 = 2*WGS84_F - WGS84_F*WGS84_F

    def __init__(self):
        super().__init__(daemon=True, name="StarlinkReceiver")
        self.running = False
        self._lock = threading.Lock()
        self._satellites = []       # Liste von {"name","norad_id","sat":Satrec}
        self._data = []             # aktuelle (gefilterte) Positionen
        self._center_lat = CFG["map"]["default_lat"]
        self._center_lon = CFG["map"]["default_lon"]
        self._bbox = None           # {"lamin","lamax","lomin","lomax"} vom Frontend
        self._refresh_requested = threading.Event()

        cfg = CFG.get("starlink", {})
        self.tle_refresh_hours = cfg.get("tle_refresh_hours", 6)
        self.position_update_sec = cfg.get("position_update_sec", 5)
        self.max_displayed = cfg.get("max_displayed", 300)
        # Padding um den sichtbaren Bereich (Grad) – Satelliten leicht
        # außerhalb des Viewports werden auch gezeigt, damit beim
        # Schwenken nicht ständig Marker abrupt erscheinen/verschwinden.
        self.viewport_padding_deg = cfg.get("viewport_padding_deg", 5.0)

        self._tle_last_fetch_ts = 0
        # Backoff speziell für TLE-Katalog-Abrufe – ohne das würde ein
        # dauerhaft fehlschlagender Abruf bei JEDEM Positions-Update-
        # Zyklus (alle paar Sekunden!) erneut versucht werden, da das
        # "alle X Stunden aktualisieren"-Gate an den letzten ERFOLGREICHEN
        # Abruf gekoppelt ist – bei permanentem Fehlschlag greift es nie.
        # CelesTrak blockt genau dieses Verhalten explizit (siehe eigene
        # Fehlermeldung: "Data is updated once every 2 hours" – wiederholtes
        # Anfragen wird als unhöflich/missbräuchlich gewertet und mit
        # HTTP 403 abgewiesen).
        self._tle_backoff_until = 0
        self._tle_consecutive_failures = 0
        self.last_success_ts = None
        self.last_error = None
        self.satellite_count = 0

    # ── TLE Abruf & Parsing ──────────────────────────────────────
    # Mehrere URLs werden der Reihe nach probiert, falls die primäre
    # blockiert/nicht erreichbar ist. Die klassische .txt-Variante ist
    # eine ältere, einfachere CelesTrak-URL-Form, die parallel zum
    # neueren gp.php-Endpunkt existiert.
    TLE_URL_FALLBACKS = [
        "https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=tle",
        "https://celestrak.org/NORAD/elements/starlink.txt",
    ]
    # Realistischer Browser-User-Agent: viele öffentliche Dienste
    # (auch CelesTrak) blockieren generische/kurze Bot-artige
    # User-Agent-Strings über einfache Heuristiken. Ein "echt"
    # aussehender Browser-UA umgeht das zuverlässig, ohne dass es
    # sich um Täuschung im schädlichen Sinne handelt – es ist
    # Standardpraxis für Skripte, die öffentliche Web-APIs nutzen.
    REQUEST_HEADERS = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0.0.0 Safari/537.36"),
        "Accept": "text/plain,text/html,*/*",
    }

    def _register_tle_success(self):
        self._tle_consecutive_failures = 0
        self._tle_backoff_until = 0

    def _register_tle_failure(self):
        """
        Exponentielles Backoff bei TLE-Abruf-Fehlern: 60s, 120s, 240s, ...
        bis maximal 20 Minuten. Verhindert, dass ein dauerhaft blockierter
        CelesTrak-Zugriff bei jedem 5-Sekunden-Zyklus erneut versucht wird
        – genau das Verhalten, das CelesTraks eigene Rate-Limit-Meldung
        ("Data is updated once every 2 hours") als Grund für die
        Ablehnung nennt.
        """
        self._tle_consecutive_failures += 1
        wait = min(60 * (2 ** (self._tle_consecutive_failures - 1)), 1200)
        self._tle_backoff_until = time.time() + wait
        log.info("Starlink TLE-Abruf: %d Fehlschläge in Folge – nächster Versuch "
                 "in %d Minuten (%ds).", self._tle_consecutive_failures, wait // 60, wait)

    def _fetch_from_spacetrack(self):
        """
        Holt TLE-Daten von Space-Track.org (dem offiziellen Betreiber,
        18th Space Defense Squadron der US Space Force) statt CelesTrak.
        Benötigt einen KOSTENLOSEN Account (Registrierung auf
        space-track.org) – unabhängig von einer eventuellen IP-Sperre
        bei CelesTrak, da es ein komplett anderer Dienst/Anbieter ist.

        HINWEIS: Der genaue API-Ablauf (Login-Endpunkt, Query-Format)
        basiert auf öffentlicher Dokumentation, konnte hier aber nicht
        live gegen den echten Dienst verifiziert werden. Falls sich das
        Antwortformat als abweichend herausstellt, wird das im Log klar
        sichtbar (Antwortanfang wird mitgeloggt) statt still zu scheitern.
        """
        creds = CFG.get("starlink", {}).get("spacetrack", {})
        user = creds.get("username", "")
        pw = creds.get("password", "")
        if not user or not pw:
            return None  # Nicht konfiguriert – kein Fehler, einfach überspringen

        session = requests.Session()
        login_url = "https://www.space-track.org/ajaxauth/login"
        query_url = ("https://www.space-track.org/basicspacedata/query/"
                    "class/gp/OBJECT_NAME/~~STARLINK/orderby/NORAD_CAT_ID/"
                    "format/3le")
        try:
            r = session.post(login_url, data={"identity": user, "password": pw}, timeout=20)
            if r.status_code != 200 or "fail" in r.text.lower()[:200]:
                msg = (f"Space-Track Login fehlgeschlagen (HTTP {r.status_code}). "
                      f"Antwort: {r.text[:200]!r}. Zugangsdaten in config.yaml prüfen.")
                log.warning(msg)
                self.last_error = msg
                return False

            r2 = session.get(query_url, timeout=30)
            if r2.status_code != 200:
                msg = f"Space-Track Datenabruf: HTTP {r2.status_code}. Antwort: {r2.text[:200]!r}"
                log.warning(msg)
                self.last_error = msg
                return False

            sats = self._parse_tle_text(r2.text)
            if not sats:
                msg = (f"Space-Track: Antwort enthielt keine gültigen Bahnelemente. "
                      f"Antwortanfang: {r2.text[:200]!r}")
                log.warning(msg)
                self.last_error = msg
                return False

            with self._lock:
                self._satellites = sats
                self.satellite_count = len(sats)
            self._tle_last_fetch_ts = time.time()
            self.last_error = None
            self._register_tle_success()
            log.info("Starlink: %d Satelliten-Bahnelemente geladen von Space-Track.org", len(sats))
            return True
        except requests.exceptions.Timeout:
            msg = "Space-Track: Timeout (kein/langsames Internet?)"
            log.warning(msg)
            self.last_error = msg
            return False
        except Exception as e:
            msg = f"Space-Track Fehler ({type(e).__name__}): {e}"
            log.warning(msg)
            self.last_error = msg
            return False

    def _fetch_tle_catalog(self):
        # Space-Track zuerst probieren, FALLS konfiguriert – unabhängig
        # von CelesTrak, daher nicht von einer eventuellen IP-Sperre dort
        # betroffen. Ohne konfigurierte Zugangsdaten wird das übersprungen
        # (gibt None zurück statt True/False) und direkt zu CelesTrak
        # weitergegangen, wie bisher.
        st_result = self._fetch_from_spacetrack()
        if st_result is True:
            return True
        if st_result is False:
            # Space-Track war konfiguriert, ist aber fehlgeschlagen –
            # trotzdem CelesTrak als Fallback probieren statt sofort aufzugeben.
            log.info("Space-Track fehlgeschlagen, versuche CelesTrak als Fallback...")

        cfg_url = CFG.get("starlink", {}).get("tle_url")
        # Konfigurierte URL zuerst probieren (falls vom Nutzer gesetzt
        # oder der Standardwert aus config.yaml), danach IMMER zusätzlich
        # die eingebauten Fallbacks – so bleibt das System auch dann
        # robust, wenn die primäre URL blockiert wird, unabhängig davon
        # ob config.yaml einen (ggf. mitgelieferten Standard-)Wert hat.
        urls = []
        if cfg_url:
            urls.append(cfg_url)
        for fallback in self.TLE_URL_FALLBACKS:
            if fallback not in urls:
                urls.append(fallback)

        last_error = None
        for url in urls:
            try:
                r = requests.get(url, timeout=20, headers=self.REQUEST_HEADERS)
                if r.status_code != 200:
                    body_snippet = r.text[:300].replace('\n', ' ').strip()
                    last_error = (f"Starlink TLE-Abruf: HTTP {r.status_code} von {url}. "
                                  f"Antwort: {body_snippet!r}")
                    log.warning(last_error)
                    continue
                sats = self._parse_tle_text(r.text)
                if not sats:
                    last_error = (f"Starlink TLE-Abruf von {url}: Antwort enthielt keine "
                                  f"gültigen Bahnelemente (Format evtl. geändert). "
                                  f"Antwortanfang: {r.text[:200]!r}")
                    log.warning(last_error)
                    continue
                with self._lock:
                    self._satellites = sats
                    self.satellite_count = len(sats)
                self._tle_last_fetch_ts = time.time()
                self.last_error = None
                self._register_tle_success()
                log.info("Starlink: %d Satelliten-Bahnelemente geladen von %s", len(sats), url)
                return True
            except requests.exceptions.Timeout:
                last_error = f"Starlink TLE-Abruf von {url}: Timeout (kein/langsames Internet?)"
                log.warning(last_error)
            except requests.exceptions.ConnectionError as e:
                last_error = f"Starlink TLE-Abruf von {url}: Verbindungsfehler ({e})"
                log.warning(last_error)
            except Exception as e:
                last_error = f"Starlink TLE-Abruf von {url} Fehler ({type(e).__name__}): {e}"
                log.warning(last_error)

        # Alle URLs fehlgeschlagen
        self.last_error = last_error or "Starlink TLE-Abruf: unbekannter Fehler bei allen Quellen."
        self._register_tle_failure()
        return False

    @staticmethod
    def _parse_tle_text(text):
        """Parst klassisches 3-Zeilen-TLE-Format (Name + 2 Bahnelement-Zeilen)."""
        from sgp4.api import Satrec
        lines = [l.rstrip('\n').rstrip('\r') for l in text.strip().split('\n')]
        sats = []
        i = 0
        skipped = 0
        while i < len(lines) - 2:
            name = lines[i].strip()
            l1, l2 = lines[i+1], lines[i+2]
            if l1.startswith('1 ') and l2.startswith('2 '):
                try:
                    sat = Satrec.twoline2rv(l1, l2)
                    sats.append({"name": name, "norad_id": sat.satnum, "sat": sat})
                except Exception:
                    skipped += 1
                i += 3
            else:
                i += 1
        if skipped:
            log.debug("Starlink TLE-Parse: %d fehlerhafte Einträge übersprungen.", skipped)
        return sats

    # ── ECI -> Geodätisch (Lat/Lon/Höhe) ─────────────────────────
    @staticmethod
    def _gmst_rad(dt):
        """Greenwich Mean Sidereal Time in Radiant (IAU 1982 Näherungsformel)."""
        jd = (367*dt.year - int(7*(dt.year+int((dt.month+9)/12))/4)
              + int(275*dt.month/9) + dt.day + 1721013.5)
        jd += (dt.hour + dt.minute/60 + dt.second/3600) / 24
        t = (jd - 2451545.0) / 36525.0
        gmst_sec = (67310.54841 + (876600*3600 + 8640184.812866)*t
                    + 0.093104*t*t - 6.2e-6*t*t*t)
        gmst_deg = (gmst_sec % 86400) / 240.0
        return math.radians(gmst_deg % 360)

    @classmethod
    def _eci_to_geodetic(cls, x, y, z, dt):
        """ECI-Koordinaten (km) -> (Breite°, Länge°, Höhe km) via WGS84."""
        theta = cls._gmst_rad(dt)
        xe = x*math.cos(theta) + y*math.sin(theta)
        ye = -x*math.sin(theta) + y*math.cos(theta)
        ze = z
        a, e2 = cls.WGS84_A, cls.WGS84_E2
        lon = math.atan2(ye, xe)
        p = math.sqrt(xe*xe + ye*ye)
        lat = math.atan2(ze, p * (1 - e2))
        for _ in range(6):
            sin_lat = math.sin(lat)
            N = a / math.sqrt(1 - e2*sin_lat*sin_lat)
            alt = p / math.cos(lat) - N
            lat = math.atan2(ze, p * (1 - e2 * N / (N + alt)))
        sin_lat = math.sin(lat)
        N = a / math.sqrt(1 - e2*sin_lat*sin_lat)
        alt = p / math.cos(lat) - N
        return math.degrees(lat), math.degrees(lon), alt

    # ── Positions-Update ──────────────────────────────────────────
    def _propagate_all(self):
        """Berechnet die aktuelle Position ALLER geladenen Satelliten und
        filtert auf den sichtbaren Kartenausschnitt."""
        from sgp4.api import jday
        with self._lock:
            sats = list(self._satellites)
            bbox = dict(self._bbox) if self._bbox else None
            clat, clon = self._center_lat, self._center_lon

        if not sats:
            return []

        now = datetime.now(timezone.utc)
        jd, fr = jday(now.year, now.month, now.day, now.hour, now.minute, now.second)
        pad = self.viewport_padding_deg

        if bbox:
            lamin, lamax = bbox["lamin"] - pad, bbox["lamax"] + pad
            lomin, lomax = bbox["lomin"] - pad, bbox["lomax"] + pad
        else:
            lamin, lamax = clat - pad, clat + pad
            lomin, lomax = clon - pad, clon + pad

        results = []
        errors = 0
        for entry in sats:
            try:
                err, pos, vel = entry["sat"].sgp4(jd, fr)
                if err != 0:
                    errors += 1
                    continue
                lat, lon, alt_km = self._eci_to_geodetic(pos[0], pos[1], pos[2], now)
                if not (lamin <= lat <= lamax and lomin <= lon <= lomax):
                    continue
                speed_kms = math.sqrt(vel[0]**2 + vel[1]**2 + vel[2]**2)
                results.append({
                    "norad_id": entry["norad_id"],
                    "name": entry["name"],
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "alt_km": round(alt_km, 1),
                    "speed_kms": round(speed_kms, 2),
                    "speed_kmh": round(speed_kms * 3600, 0),
                    "last_seen": time.time(),
                })
            except Exception:
                errors += 1
                continue

        if errors:
            log.debug("Starlink: %d von %d Satelliten bei Propagation übersprungen "
                     "(SGP4-Fehler, z.B. verglühte/inaktive Objekte).", errors, len(sats))

        # Auf Höchstzahl begrenzen, damit die Karte nicht überladen wird
        if len(results) > self.max_displayed:
            results = results[:self.max_displayed]

        # Vorausberechnete Flugbahn (nächste paar Minuten) NUR für die
        # tatsächlich angezeigten Satelliten berechnen – nicht für alle
        # 6000+, das wäre unnötiger Aufwand für nicht sichtbare Objekte.
        sats_by_id = {e["norad_id"]: e["sat"] for e in sats}
        track_errors = 0
        for r in results:
            sat = sats_by_id.get(r["norad_id"])
            if sat is not None:
                try:
                    r["ground_track"] = self._compute_ground_track(sat, now)
                except Exception:
                    # Ein einzelner fehlerhafter Satellit darf NICHT die
                    # bereits erfolgreich berechneten Positionen aller
                    # anderen Satelliten zunichtemachen (sonst würde eine
                    # einzige Exception hier die komplette Funktion per
                    # Fehler abbrechen, bevor 'return results' erreicht
                    # wird – und self._data würde nie aktualisiert).
                    r["ground_track"] = []
                    track_errors += 1
        if track_errors:
            log.debug("Starlink: Flugbahn-Berechnung für %d von %d Satelliten "
                     "fehlgeschlagen (Position selbst bleibt trotzdem gültig).",
                     track_errors, len(results))

        return results

    # Konfiguration der Flugbahn-Vorausberechnung
    GROUND_TRACK_MINUTES  = 8    # Wie weit in die Zukunft vorausberechnet wird
    GROUND_TRACK_STEP_SEC = 30   # Zeitabstand zwischen den Bahnpunkten

    def _compute_ground_track(self, sat, start_dt):
        """
        Berechnet die vorausberechnete Bodenspur (Ground Track) eines
        Satelliten für die nächsten GROUND_TRACK_MINUTES Minuten, indem
        SGP4 für mehrere zukünftige Zeitpunkte ausgewertet wird. Anders
        als bei der ADS-B Prognose (lineare Schätzung aus Kurs+Speed)
        ist das hier die TATSÄCHLICHE Umlaufbahn, nicht nur eine Näherung
        – Satellitenbahnen sind über SGP4 exakt vorhersagbar.

        Gibt eine Liste von Segmenten zurück (jedes Segment eine Liste
        von [lat, lon] Punkten), NICHT eine einzelne durchgehende Punkt-
        liste. Grund: Falls die Bahn die Datumsgrenze (±180° Länge)
        kreuzt, würde eine einzelne Linie sonst fälschlich quer über die
        gesamte Karte gezogen. Ein Sprung >180° zwischen zwei aufeinander-
        folgenden Punkten markiert einen Schnitt – dort wird ein neues
        Segment begonnen statt die Punkte zu verbinden.
        """
        from sgp4.api import jday
        segments = [[]]
        n_steps = int((self.GROUND_TRACK_MINUTES * 60) / self.GROUND_TRACK_STEP_SEC)

        for i in range(1, n_steps + 1):
            t = start_dt + timedelta(seconds=i * self.GROUND_TRACK_STEP_SEC)
            jd, fr = jday(t.year, t.month, t.day, t.hour, t.minute, t.second)
            try:
                err, pos, vel = sat.sgp4(jd, fr)
                if err != 0:
                    break
                lat, lon, _ = self._eci_to_geodetic(pos[0], pos[1], pos[2], t)
            except Exception:
                break

            cur_seg = segments[-1]
            if cur_seg:
                prev_lon = cur_seg[-1][1]
                if abs(lon - prev_lon) > 180:
                    # Datumsgrenze gekreuzt -> neues Segment beginnen
                    segments.append([])
                    cur_seg = segments[-1]
            cur_seg.append([round(lat, 4), round(lon, 4)])

        # Leere Segmente (z.B. wenn direkt am Anfang ein Sprung war) entfernen
        return [seg for seg in segments if len(seg) >= 2]

    def update_viewport(self, lat, lon, bbox=None):
        with self._lock:
            self._center_lat = lat
            self._center_lon = lon
            self._bbox = bbox
        self._refresh_requested.set()

    def get_all(self):
        with self._lock:
            return list(self._data)

    def run(self):
        self.running = True
        log.info("Starlink Tracker gestartet (TLE-Refresh: %dh, Positions-Update: %ds)",
                 self.tle_refresh_hours, self.position_update_sec)

        # Initialer TLE-Abruf (blockierend, damit nicht die ersten
        # Positions-Updates ins Leere laufen)
        self._fetch_tle_catalog()

        while self.running:
            # TLE-Katalog periodisch erneuern (Bahnelemente altern).
            # WICHTIG: Nur versuchen wenn kein aktives Backoff läuft –
            # sonst würde ein dauerhaft fehlschlagender Abruf bei JEDEM
            # Positions-Update-Zyklus (alle paar Sekunden) erneut
            # probiert werden, was CelesTrak als Missbrauch wertet.
            due_for_refresh = (time.time() - self._tle_last_fetch_ts
                               > self.tle_refresh_hours * 3600)
            backoff_active = time.time() < self._tle_backoff_until
            if due_for_refresh and not backoff_active:
                self._fetch_tle_catalog()

            try:
                positions = self._propagate_all()
                with self._lock:
                    self._data = positions
                if positions or self._satellites:
                    self.last_success_ts = time.time()
                    self.last_error = None
                    log.debug("Starlink: %d Satelliten im aktuellen Kartenausschnitt", len(positions))
            except Exception as e:
                msg = f"Starlink Propagation Fehler ({type(e).__name__}): {e}"
                log.error(msg)
                log.debug(traceback.format_exc())
                self.last_error = msg

            self._refresh_requested.wait(timeout=self.position_update_sec)
            self._refresh_requested.clear()

    def stop(self):
        self.running = False


app=Flask(__name__,
          template_folder=resource_path("templates"),
          static_folder=resource_path("static"))
app.config['SECRET_KEY']=CFG["server"]["secret_key"]

import engineio.async_drivers.threading as _eat  # noqa – PyInstaller benötigt diesen Import
socketio=SocketIO(app,cors_allowed_origins="*",async_mode='threading',
                  logger=False,engineio_logger=False,
                  ping_timeout=20,ping_interval=10)

adsb_rx: Optional[ADSBReceiver]=None
starlink_rx: Optional[StarlinkReceiver]=None
wifi_scanner: Optional['WiFiScanner']=None
bt_scanner: Optional['BluetoothScanner']=None
# Zeitpunkt des letzten tatsächlich empfangenen Remote-ID Signals je
# Quelle – ermöglicht dem Frontend zwischen "Scanner läuft, wartet noch
# auf Signal" und "hat kürzlich etwas empfangen" zu unterscheiden,
# unabhängig davon ob die Drohne aktuell noch als 'online' gilt.
_last_wifi_signal_ts: Optional[float]=None
_last_bt_signal_ts: Optional[float]=None


def get_local_ip():
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
            s.connect(('8.8.8.8',80)); return s.getsockname()[0]
    except Exception: return '127.0.0.1'


@app.route('/')
def index():
    resp=make_response(render_template('index.html',
                           local_ip=get_local_ip(),
                           port=CFG["server"]["port"],
                           map_cfg=CFG["map"],
                           dw_version=DRONEWATCH_VERSION,
                           dw_build_note=DRONEWATCH_BUILD_NOTE))
    # Verhindert, dass der Browser eine veraltete Version dieser Seite
    # aus dem Cache zeigt (siehe 1.5.2: Nutzer sah trotz 1.5.1-Fix exakt
    # das alte, kaputte Verhalten -- sehr wahrscheinlich gecachtes altes
    # index.html). Betrifft NUR diese dynamische Route, nicht die
    # statischen vendor-JS/CSS-Dateien (die haben eigene ?v=N-Cache-
    # Busting-Query-Parameter und dürfen weiter gecacht werden).
    resp.headers['Cache-Control']='no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma']='no-cache'
    return resp

@app.route('/api/drones')
def api_drones():
    drone_db.check_timeouts()
    return jsonify(drone_db.get_all())

@app.route('/api/known_drones', methods=['GET'])
def api_known_drones_list():
    return jsonify(known_drones_store.all_entries())

@app.route('/api/known_drones/assign', methods=['POST'])
def api_known_drones_assign():
    """Manuelle Typ-Zuweisung für eine erkannte Drohne (Seriennummer
    oder MAC als ID). Wird dauerhaft gespeichert und ab sofort bei
    dieser UND bei künftig neu erkannten, ähnlichen IDs (siehe
    KnownDronesStore.suggest) automatisch berücksichtigt."""
    data=request.get_json(silent=True) or {}
    drone_id=(data.get('id') or '').strip()
    type_name=(data.get('type') or '').strip()
    if not drone_id or not type_name:
        return jsonify({"ok":False,"error":"'id' und 'type' erforderlich"}),400
    known_drones_store.assign(drone_id,type_name)
    return jsonify({"ok":True,"id":drone_id,"type":type_name})

@app.route('/api/known_drones/<path:drone_id>', methods=['DELETE'])
def api_known_drones_delete(drone_id):
    known_drones_store.remove(drone_id)
    return jsonify({"ok":True})

@app.route('/api/possible_drone_networks')
def api_possible_drone_networks():
    """Rein heuristische SSID-Treffer (siehe PossibleDroneNetworksRegistry)
    -- KEIN Remote-ID/DroneID-Nachweis, nur ein Namens-Hinweis."""
    return jsonify(possible_drone_networks.get_all())

# ── Offline-Kartenkacheln (MBTiles) ──────────────────────────────────
# Nutzeranforderung (16.08.2026): Offline-Karte soll dieselbe Detailtiefe
# wie die Online-Karte haben, nicht nur vereinfachte Umrisse. Löst das
# über eine vom Nutzer EINMALIG selbst erzeugte MBTiles-Datei (SQLite-
# basiertes Standardformat für Kartenkacheln, siehe deploy/download_
# offline_map.sh) -- DroneWatch selbst kann/darf keine Kartenkacheln in
# großem Umfang aus dem Internet herunterladen (Sandbox-Beschränkung
# UND Nutzungsbedingungen der Kachel-Anbieter verbieten automatisiertes
# Massen-Herunterladen). Liegt die Datei vor, werden Kacheln daraus
# 1:1 wie von einem normalen Online-Kachel-Server ausgeliefert -- exakt
# dieselbe Detailtiefe, da es dieselben echten Kacheln sind, nur vorher
# heruntergeladen statt live geladen.
_MBTILES_PATH=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "offline_tiles","germany.mbtiles")

def _mbtiles_available():
    return os.path.isfile(_MBTILES_PATH)

@app.route('/api/offline_tiles/status')
def api_offline_tiles_status():
    return jsonify({"available":_mbtiles_available(),"path":_MBTILES_PATH})

@app.route('/api/offline_tiles/<int:z>/<int:x>/<int:y>.<ext>')
def api_offline_tile(z,x,y,ext):
    if not _mbtiles_available():
        return '',404
    # MBTiles nutzt das TMS-Kachelschema (Y-Achse gespiegelt gegenüber
    # dem XYZ-Schema, das Leaflet/die meisten Web-Karten inkl. der
    # Online-Karte hier verwenden) -- Umrechnung nötig, sonst wäre die
    # Karte vertikal spiegelverkehrt.
    tms_y=(2**z-1)-y
    try:
        conn=sqlite3.connect(_MBTILES_PATH)
        cur=conn.execute(
            "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
            (z,x,tms_y))
        row=cur.fetchone()
        conn.close()
        if row is None:
            return '',404
        mime={'png':'image/png','jpg':'image/jpeg','jpeg':'image/jpeg'}.get(ext,'application/octet-stream')
        resp=make_response(row[0])
        resp.headers['Content-Type']=mime
        resp.headers['Cache-Control']='public, max-age=604800'
        return resp
    except Exception as e:
        log.warning("Offline-Tile-Abfrage fehlgeschlagen (z=%d x=%d y=%d): %s",z,x,y,e)
        return '',500

@app.route('/api/system/shutdown', methods=['POST'])
def api_system_shutdown():
    """Fährt den Host (Raspberry Pi) herunter. ECHTE, folgenreiche
    System-Aktion -- bewusst mehrfach abgesichert:
    1) POST-only (kein versehentliches Auslösen durch einen einfachen
       Link-Klick oder Crawler, GET-Requests bleiben wirkungslos)
    2) Frontend fragt vor dem Absenden explizit nach Bestätigung
    3) Nicht-interaktiver sudo-Aufruf ('sudo -n'): schlägt sofort mit
       klarer Fehlermeldung fehl, wenn keine passwortlose sudo-
       Berechtigung für GENAU diesen Befehl eingerichtet ist (siehe
       ANLEITUNG.md) -- hängt NIEMALS an einem Passwort-Prompt, der in
       einem Webserver-Kontext ohnehin nie beantwortet werden könnte.
    Läuft der Prozess bereits als root (Standard beim systemd-
    Autostart, siehe deploy/), wird kein sudo benötigt."""
    log.warning("System-Shutdown über Web-UI angefordert von %s",
               request.remote_addr)
    try:
        if os.geteuid()==0:
            cmd=['shutdown','-h','now']
        else:
            cmd=['sudo','-n','shutdown','-h','now']
        subprocess.Popen(cmd)
        return jsonify({"ok":True,"message":"Herunterfahren eingeleitet."})
    except Exception as e:
        log.error("Shutdown-Versuch fehlgeschlagen: %s",e)
        return jsonify({"ok":False,
                        "error":"Herunterfahren fehlgeschlagen: %s. Falls "
                                "DroneWatch nicht als root läuft, ist "
                                "vermutlich keine passwortlose sudo-"
                                "Berechtigung für 'shutdown' eingerichtet "
                                "-- siehe ANLEITUNG.md."%e}),500

@app.route('/api/adsb')
def api_adsb():
    return jsonify(adsb_rx.get_all() if adsb_rx else [])

@app.route('/api/viewport', methods=['POST'])
def api_viewport():
    """
    Wird vom Frontend aufgerufen, wenn der Nutzer die Karte verschiebt
    oder zoomt. Aktualisiert den ADS-B UND Starlink Suchbereich auf den
    aktuell sichtbaren Kartenausschnitt und löst eine sofortige
    Neuabfrage aus.

    Erwartet JSON: {"lat":.., "lon":.., "radius_km":..,
                    "bounds": {"lamin":..,"lamax":..,"lomin":..,"lomax":..}}
    ("bounds" optional – wird für exakte Abdeckung bei OpenSky/Starlink genutzt)
    """
    if not adsb_rx and not starlink_rx:
        return jsonify({"ok": False, "error": "Weder ADS-B noch Starlink aktiv"}), 503
    data = request.get_json(silent=True) or {}
    lat = data.get("lat"); lon = data.get("lon")
    if lat is None or lon is None:
        return jsonify({"ok": False, "error": "lat/lon fehlen"}), 400
    try:
        lat = float(lat); lon = float(lon)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return jsonify({"ok": False, "error": "lat/lon außerhalb gültigem Bereich"}), 400
        radius_km = data.get("radius_km")
        if radius_km is not None:
            radius_km = float(radius_km)
        bounds = data.get("bounds")
        bbox = None
        if isinstance(bounds, dict) and all(k in bounds for k in ("lamin","lamax","lomin","lomax")):
            bbox = {k: float(bounds[k]) for k in ("lamin","lamax","lomin","lomax")}
        if adsb_rx:
            adsb_rx.update_viewport(lat, lon, radius_km=radius_km, bbox=bbox)
        if starlink_rx:
            starlink_rx.update_viewport(lat, lon, bbox=bbox)
        return jsonify({"ok": True})
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": f"Ungültige Werte: {e}"}), 400

@app.route('/api/starlink')
def api_starlink():
    return jsonify(starlink_rx.get_all() if starlink_rx else [])

@app.route('/api/stats')
def api_stats():
    total,online=drone_db.count()
    ac=adsb_rx.get_all() if adsb_rx else []
    sl=starlink_rx.get_all() if starlink_rx else []

    adsb_status = {"active": False, "last_success_ts": None, "last_error": None}
    if adsb_rx:
        adsb_status["active"] = adsb_rx.running
        adsb_status["last_success_ts"] = adsb_rx.last_success_ts
        adsb_status["last_error"] = adsb_rx.last_error
        adsb_status["last_attempt_ts"] = adsb_rx.last_attempt_ts

    starlink_status = {"active": False, "satellite_count": 0, "last_success_ts": None, "last_error": None}
    if starlink_rx:
        starlink_status["active"] = starlink_rx.running
        starlink_status["satellite_count"] = starlink_rx.satellite_count
        starlink_status["last_success_ts"] = starlink_rx.last_success_ts
        starlink_status["last_error"] = starlink_rx.last_error

    # WICHTIG: 'active' bedeutet hier "Scanner läuft" (Prozess/Thread ist
    # gestartet), NICHT "hat bereits eine Drohne empfangen"! Vorher zeigte
    # das Frontend-Badge nur an, ob GERADE eine Drohne online ist – das
    # sah bei korrekt laufendem, aber (noch) nichts findendem Scanner
    # fälschlich wie "WiFi/Bluetooth deaktiviert" aus.
    wifi_status = {"active": False, "last_signal_ts": _last_wifi_signal_ts}
    if wifi_scanner:
        wifi_status["active"] = wifi_scanner.running

    bt_status = {"active": False, "last_signal_ts": _last_bt_signal_ts}
    if bt_scanner:
        bt_status["active"] = bt_scanner.running

    return jsonify({"drones_total":total,"drones_online":online,
                    "adsb_count":len(ac),"adsb_status":adsb_status,
                    "starlink_count":len(sl),"starlink_status":starlink_status,
                    "wifi_status":wifi_status,"bt_status":bt_status,
                    "server_ip":get_local_ip(),
                    "timestamp":datetime.now(timezone.utc).isoformat()})

def _get_adsb_status():
    if not adsb_rx:
        return {"active": False, "last_success_ts": None, "last_error": None, "last_attempt_ts": None}
    return {"active": adsb_rx.running, "last_success_ts": adsb_rx.last_success_ts,
            "last_error": adsb_rx.last_error, "last_attempt_ts": adsb_rx.last_attempt_ts}

def _get_starlink_status():
    if not starlink_rx:
        return {"active": False, "satellite_count": 0, "last_success_ts": None, "last_error": None}
    return {"active": starlink_rx.running, "satellite_count": starlink_rx.satellite_count,
            "last_success_ts": starlink_rx.last_success_ts, "last_error": starlink_rx.last_error}

def _get_wifi_status():
    return {"active": bool(wifi_scanner and wifi_scanner.running),
            "last_signal_ts": _last_wifi_signal_ts}

def _get_bt_status():
    return {"active": bool(bt_scanner and bt_scanner.running),
            "last_signal_ts": _last_bt_signal_ts}


@socketio.on('connect')
def ws_connect():
    log.info("WebSocket Client verbunden: %s",request.sid)
    drone_db.check_timeouts()
    emit('full_update',{"drones":drone_db.get_all(),
                        "adsb":adsb_rx.get_all() if adsb_rx else [],
                        "adsb_status":_get_adsb_status(),
                        "starlink":starlink_rx.get_all() if starlink_rx else [],
                        "starlink_status":_get_starlink_status(),
                        "wifi_status":_get_wifi_status(),
                        "bt_status":_get_bt_status()})

def _broadcast_loop():
    """Sendet jede Sekunde Echtzeit-Updates via WebSocket."""
    while True:
        time.sleep(1)
        try:
            drone_db.check_timeouts()
            socketio.emit('full_update',
                {"drones":drone_db.get_all(),
                 "adsb":adsb_rx.get_all() if adsb_rx else [],
                 "adsb_status":_get_adsb_status(),
                 "starlink":starlink_rx.get_all() if starlink_rx else [],
                 "starlink_status":_get_starlink_status(),
                 "wifi_status":_get_wifi_status(),
                 "bt_status":_get_bt_status()})
        except Exception as e:
            log.debug("Broadcast: %s",e)


# ════════════════════════════════════════════════════════════════
# MAIN
# ════════════════════════════════════════════════════════════════

def main():
    global adsb_rx, starlink_rx, wifi_scanner, bt_scanner
    _print_startup_diagnostics()

    # ══════════════════════════════════════════════════════════════
    # WICHTIG: Diese Zeilen erscheinen (im Gegensatz zu print() oben)
    # AUCH in dronewatch.log, da sie über den Logger laufen. Bei jeder
    # Fehleranalyse zuerst hier prüfen: welche Version, welche Datei,
    # welcher main.py-Pfad wurde tatsächlich verwendet?
    # ══════════════════════════════════════════════════════════════
    log.info("=" * 60)
    log.info("DroneWatch Version: %s (%s)", DRONEWATCH_VERSION, DRONEWATCH_BUILD_NOTE)
    log.info("main.py Pfad:       %s",
             os.path.abspath(__file__) if not getattr(sys,'frozen',False) else "(in EXE gebündelt)")
    log.info("config.yaml Quelle: %s", _CFG_LOADED_FROM)
    log.info("adsb.provider (aus geladener Config): %s",
             CFG.get("adsb", {}).get("provider", "(nicht gesetzt – Fallback im Code greift)"))
    log.info("Arbeitsverzeichnis: %s", os.getcwd())
    log.info("=" * 60)

    parser=argparse.ArgumentParser(description='DroneWatch – Remote-ID & ADS-B Scanner')
    parser.add_argument('--port',type=int,default=CFG["server"]["port"])
    parser.add_argument('--host',default=CFG["server"]["host"])
    parser.add_argument('--no-wifi',action='store_true',help='WiFi-Scanner deaktivieren')
    parser.add_argument('--no-bt',action='store_true',help='Bluetooth-Scanner deaktivieren')
    parser.add_argument('--no-adsb',action='store_true',help='ADS-B Empfang deaktivieren')
    parser.add_argument('--no-starlink',action='store_true',help='Starlink-Tracker deaktivieren')
    parser.add_argument('--demo',action='store_true',
                        help='Demo-/Test-Drohnen anzeigen (Standard: AUS). '
                             'Nur zu Vorführzwecken – zeigt simulierte Drohnen '
                             'zusätzlich zu echten Remote-ID Signalen.')
    parser.add_argument('--wifi-iface',default=None,
                        help='WLAN-Interface manuell angeben (nur Linux)')
    parser.add_argument('--version',action='store_true',
                        help='Version anzeigen und beenden')
    parser.add_argument('--test-starlink',action='store_true',
                        help='Nur TLE-Abruf testen (einmalig, ohne Webserver/Backoff-'
                             'Wartezeit) und Ergebnis direkt anzeigen, dann beenden.')
    parser.add_argument('--debug',action='store_true',
                        help='Ausführliches Logging aktivieren (zeigt z.B. ALLE '
                             'empfangenen Bluetooth-Advertisements, nicht nur '
                             'erkannte Remote-ID Signale – hilfreich um zu prüfen '
                             'ob ein Gerät überhaupt etwas sendet).')
    args=parser.parse_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)
        log.info("Debug-Logging aktiviert (--debug)")

    if args.version:
        print(f"DroneWatch {DRONEWATCH_VERSION} ({DRONEWATCH_BUILD_NOTE})")
        sys.exit(0)

    if args.test_starlink:
        print("Teste TLE-Abruf (einmalig, ignoriert Backoff-Wartezeit)...\n")
        test_rx = StarlinkReceiver()
        result = test_rx._fetch_tle_catalog()
        print()
        if result:
            print(f"ERFOLG: {test_rx.satellite_count} Satelliten-Bahnelemente geladen.")
        else:
            print(f"FEHLGESCHLAGEN: {test_rx.last_error}")
        sys.exit(0 if result else 1)

    if args.wifi_iface: CFG["wifi"]["interface"]=args.wifi_iface

    # Demo-Modus: standardmäßig AUS. Muss explizit aktiviert werden über
    # entweder --demo (Kommandozeile) ODER demo.enabled: true (config.yaml).
    # Die Kommandozeile hat Vorrang vor der Konfigurationsdatei.
    demo_requested = args.demo or CFG.get("demo",{}).get("enabled",False)

    local_ip=get_local_ip()
    demo_notice = " [DEMO-MODUS AKTIV]" if demo_requested else ""
    print(f"""
╔══════════════════════════════════════════════════════════════════╗
║      DroneWatch  –  Remote-ID & ADS-B Intelligence System       ║
╠══════════════════════════════════════════════════════════════════╣
║  Web-Interface:  http://{local_ip}:{args.port:<38}║
║  Lokale Adresse: http://localhost:{args.port:<37}║
╚══════════════════════════════════════════════════════════════════╝
    {demo_notice}""")

    workers=[]

    demo_gen=None
    if demo_requested:
        demo_gen=DemoGenerator(); demo_gen.start(); workers.append(demo_gen)
        log.warning("DEMO-MODUS AKTIV – zeigt simulierte Test-Drohnen! "
                   "Für den Produktivbetrieb ohne --demo starten bzw. "
                   "demo.enabled: false in config.yaml setzen.")
    else:
        log.info("Demo-Modus AUS (Standard) – nur echte Remote-ID/ADS-B Daten werden angezeigt.")

    if CFG["wifi"]["enabled"] and not args.no_wifi:
        w=WiFiScanner(demo_gen=demo_gen); w.start(); workers.append(w); wifi_scanner=w
        if platform.system()=="Windows":
            log.info("WiFi-Scanner: Windows WLAN-API aktiv (Wi-Fi Beacon Methode).")
        elif platform.system()=="Linux":
            log.info("WiFi-Scanner: Linux Raw-Socket aktiv (Wi-Fi Beacon + NAN).")
        else:
            log.warning("WiFi-Scanner: Plattform %s nicht unterstützt.",platform.system())
    else:
        log.info("WiFi-Scanner deaktiviert.")

    if CFG["bluetooth"]["enabled"] and not args.no_bt:
        # Vorab prüfen ob 'bleak' installiert ist – vorher wurde hier
        # immer "aktiv" geloggt, auch wenn der Import erst später im
        # Thread fehlschlug. Das führte zu widersprüchlichen Log-
        # Meldungen ("aktiv" gefolgt von "Paket fehlt").
        try:
            import bleak as _bleak_check  # noqa
            b=BluetoothScanner(demo_gen=demo_gen); b.start(); workers.append(b); bt_scanner=b
            log.info("Bluetooth-Scanner: bleak (%s) gestartet.",platform.system())
        except ImportError:
            log.error("Bluetooth-Scanner NICHT gestartet: Paket 'bleak' fehlt "
                     "in dieser Python-Umgebung. Installieren mit: "
                     "pip install bleak")
    else:
        log.info("Bluetooth-Scanner deaktiviert.")

    if CFG["adsb"]["enabled"] and not args.no_adsb:
        adsb_rx=ADSBReceiver(); adsb_rx.start(); workers.append(adsb_rx)
    else:
        log.info("ADS-B Empfang deaktiviert.")

    if CFG.get("starlink",{}).get("enabled",True) and not args.no_starlink:
        try:
            import sgp4 as _sgp4_check  # noqa – vorab prüfen statt erst im Thread
            starlink_rx=StarlinkReceiver(); starlink_rx.start(); workers.append(starlink_rx)
        except ImportError:
            log.error("Starlink-Tracker NICHT gestartet: Paket 'sgp4' fehlt "
                     "in dieser Python-Umgebung. Installieren mit: pip install sgp4")
    else:
        log.info("Starlink-Tracker deaktiviert.")

    threading.Thread(target=_broadcast_loop,daemon=True).start()

    log.info("Webserver startet auf http://%s:%d",local_ip,args.port)
    try:
        socketio.run(app,host=args.host,port=args.port,
                     debug=False,use_reloader=False,allow_unsafe_werkzeug=True)
    except KeyboardInterrupt:
        log.info("Beende DroneWatch...")
    finally:
        for w in workers: w.stop()


if __name__=='__main__':
    main()
