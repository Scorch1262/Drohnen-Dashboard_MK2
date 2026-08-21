# -*- mode: python ; coding: utf-8 -*-
# DroneWatch – PyInstaller Build Spec

import os, sys
from pathlib import Path

block_cipher = None

HERE = Path(SPECPATH).resolve()

# ── Pflichtdateien prüfen ────────────────────────────────────────
_required = {
    'templates': HERE / 'templates',
    'templates/index.html': HERE / 'templates' / 'index.html',
    'config.yaml': HERE / 'config.yaml',
}
for name, path in _required.items():
    if not path.exists():
        raise FileNotFoundError(
            f"\n\n  FEHLER: '{name}' nicht gefunden: {path}\n"
            f"  Stelle sicher dass alle Dateien im Repository eingecheckt sind.\n"
        )

# ── Daten-Dateien ────────────────────────────────────────────────
datas = [
    (str(HERE / 'templates'), 'templates'),
    (str(HERE / 'config.yaml'), '.'),
]
_static = HERE / 'static'
if _static.exists() and any(_static.iterdir()):
    datas.append((str(_static), 'static'))

# ── Hidden Imports ───────────────────────────────────────────────
hiddenimports = [
    # Flask & SocketIO
    'flask', 'flask.templating', 'flask.json', 'flask.helpers',
    'flask_socketio', 'socketio', 'socketio.async_drivers',
    'engineio', 'engineio.async_drivers',
    # Werkzeug
    'werkzeug', 'werkzeug.serving', 'werkzeug.routing',
    'werkzeug.middleware', 'werkzeug.middleware.proxy_fix',
    # Jinja2
    'jinja2', 'jinja2.ext', 'markupsafe',
    # Requests + urllib3
    'requests', 'requests.adapters', 'requests.packages',
    'urllib3', 'urllib3.util', 'urllib3.util.retry',
    'urllib3.contrib', 'urllib3.packages',
    'certifi', 'charset_normalizer', 'idna',
    # email – wird von urllib3 intern benutzt (war fälschlicherweise excluded!)
    'email', 'email.mime', 'email.mime.text', 'email.mime.multipart',
    'email.mime.base', 'email.encoders', 'email.utils',
    'email.header', 'email.message', 'email.generator',
    # YAML
    'yaml',
    # Stdlib
    'logging', 'logging.handlers', 'socket', 'struct', 'select',
    'threading', 'queue', 'platform', 'subprocess', 'argparse',
    'datetime', 'collections', 'json', 'traceback',
    # Click (Flask dep)
    'click',
    # WebSocket
    'simple_websocket', 'wsproto', 'h11',
    # bidict (socketio dep)
    'bidict',
    # Threading-Backend fuer SocketIO – MUSS explizit eingebunden sein!
    # Ohne diesen Import schlaegt engineio mit 'Invalid async_mode' fehl.
    'engineio.async_drivers.threading',
    'engineio.async_drivers',
    'socketio.async_drivers',

    # ── Bluetooth LE Scanning (bleak, plattformübergreifend) ──────
    # bleak wählt sein Backend zur Laufzeit je nach Plattform aus
    # (dynamischer Import) – PyInstallers statische Analyse findet
    # das nicht automatisch, daher müssen ALLE Backend-Module
    # explizit als Hidden-Import aufgeführt werden. Ungenutzte
    # Backends (z.B. corebluetooth auf einem Windows-Build) werden
    # von PyInstaller einfach mit "hidden import not found" übersprungen
    # – das ist eine harmlose Warnung, kein Build-Fehler.
    'bleak',
    'bleak.backends',
    'bleak.backends.winrt',
    'bleak.backends.winrt.scanner',
    'bleak.backends.winrt.client',
    'bleak.backends.bluezdbus',
    'bleak.backends.bluezdbus.scanner',
    'bleak.backends.bluezdbus.client',
    'bleak.backends.corebluetooth',
    'asyncio',

    # ── Windows WinRT-Bindings (nur relevant für Windows-Build) ───
    # Von bleak.backends.winrt zur Laufzeit importiert – ohne diese
    # Hidden-Imports würde der Bluetooth-Scanner unter Windows mit
    # 'ModuleNotFoundError' abstürzen, da PyInstaller sie sonst nicht
    # in die EXE packt.
    'winrt',
    'winrt.windows.devices.bluetooth',
    'winrt.windows.devices.bluetooth.advertisement',
    'winrt.windows.devices.bluetooth.genericattributeprofile',
    'winrt.windows.devices.enumeration',
    'winrt.windows.devices.radios',
    'winrt.windows.foundation',
    'winrt.windows.foundation.collections',
    'winrt.windows.storage.streams',

    # ── Linux D-Bus Backend (nur relevant für Linux-Build) ────────
    'dbus_fast',
    'dbus_fast.aio',

    # ── Satelliten-Bahnberechnung (sgp4, Starlink-Tracker) ────────
    # Enthält eine kompilierte C-Erweiterung (vallado_cpp.abi3.so) –
    # wird von PyInstaller normalerweise automatisch als Binärdatei
    # des Pakets erkannt, sobald 'sgp4' als Hidden-Import bekannt ist.
    'sgp4',
    'sgp4.api',
    'sgp4.model',
    'sgp4.propagation',
    'sgp4.conveniences',
    'sgp4.functions',
    'sgp4.exporter',
    'sgp4.io',
]

a = Analysis(
    [str(HERE / 'main.py')],
    pathex=[str(HERE)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # ACHTUNG: 'email' NICHT hier eintragen – wird von urllib3 gebraucht!
        'tkinter', 'matplotlib', 'numpy', 'scipy', 'pandas',
        'PIL', 'cv2', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6',
        'wx', 'gtk', 'test', 'unittest', 'xmlrpc',
        'ftplib', 'imaplib', 'poplib', 'smtplib', 'telnetlib',
        'distutils', 'setuptools',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='DroneWatch',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
