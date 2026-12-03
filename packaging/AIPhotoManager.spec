# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all


project_root = Path(SPECPATH).resolve().parent
hf_model = (Path.home() / ".cache" / "huggingface" / "hub"
            / "models--laion--CLIP-ViT-L-14-DataComp.XL-s13B-b90K")
insightface_cache = Path.home() / ".insightface"

required_paths = (hf_model, insightface_cache)
missing = [str(path) for path in required_paths if not path.exists()]
if missing:
    raise SystemExit("Missing release model cache: " + ", ".join(missing))

datas = [
    (str(project_root / "config" / "settings.json"), "config"),
    (str(project_root / "models"), "models"),
    (str(project_root / "yolo11n.pt"), "."),
    (str(project_root / "yolov8s-world.pt"), "."),
    (str(project_root / "core" / "identity" / "fursee_worker.py"),
     "core/identity"),
    (str(project_root / "packaging" / "RELEASE_README.txt"), "."),
    (str(hf_model),
     "models/huggingface/hub/"
     "models--laion--CLIP-ViT-L-14-DataComp.XL-s13B-b90K"),
    (str(insightface_cache), "models/insightface"),
]
binaries = []
hiddenimports = []

# These packages load plugins, configs, or native libraries dynamically.
for package in (
    "open_clip",
    "timm",
    "ultralytics",
    "insightface",
    "faiss",
    "onnxruntime",
):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "IPython", "jupyter"],
    noarchive=False,
    optimize=0,
)

# Qt 6.11 uses the Windows system ICU. A foreign icuuc.dll on the build
# machine's PATH can otherwise be collected and shadow the compatible system
# library, causing PySide6.QtWidgets to fail at startup (WinError 127).
_conflicting_icu = {"icuuc.dll", "icudt78.dll"}
a.binaries = [entry for entry in a.binaries
              if entry[0].lower() not in _conflicting_icu]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AIPhotoManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    contents_directory=".",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="AIPhotoManager",
)
