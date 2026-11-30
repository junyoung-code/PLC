# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['plc_data_app.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'serial', 'gpio_input', 'plc_app', 'plc_monitor'],
    noarchive=False,
    optimize=0,
)
# Qt 6.12 on Windows uses the OS ICU API (unversioned symbols).
# Tools such as Poppler may put incompatible ICU 78 DLLs on PATH.
# Windows 10/11 supplies icuuc.dll; never bundle the PATH copy.
a.binaries = [entry for entry in a.binaries
              if not (entry[0].lower() == "icuuc.dll"
                      or entry[0].lower().startswith("icudt"))]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PLC_TXT_Only',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
