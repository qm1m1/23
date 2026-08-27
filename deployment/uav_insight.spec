# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the Windows field-delivery application.

Build with ``deployment\\build_release.ps1``.  This is deliberately an
``onedir`` build: the model and MediaMTX are large native assets, and keeping
them on disk avoids slow self-extraction and common antivirus false positives.
"""

from pathlib import Path
from importlib.util import find_spec

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# ``SPECPATH`` is the directory containing this spec's parent project in the
# PyInstaller invocation used by build_release.ps1.
ROOT = Path(SPECPATH).parent


def include_tree(relative_path):
    path = ROOT / relative_path
    if not path.exists():
        return []
    return [(str(path), relative_path)]


datas = []
for item in ("templates", "static", "models", "streaming", "deployment"):
    datas += include_tree(item)
for item in ("config.yaml", "dji_cloud_config.example.json"):
    source = ROOT / item
    if source.exists():
        datas.append((str(source), "."))

# Django reads translation catalogs and a few template/static assets from disk.
# The delivery app uses LANGUAGE_CODE=zh-hans, so the compiled .mo catalog for
# that language is required as early as django.setup().
datas += collect_data_files("django", include_py_files=False)

# Daphne/autobahn loads the validator source as package data, not as a Python
# import.  Without it the packaged ASGI server cannot start on Windows.
datas += collect_data_files("autobahn", include_py_files=False)

# Include the torch package directory as data to retain its DLLs without the
# slow CUDA/test discovery performed by the stock PyInstaller torch hook.
torch_spec = find_spec("torch")
if torch_spec and torch_spec.origin:
    datas.append((str(Path(torch_spec.origin).parent), "torch"))

# pywebview uses Python.NET and selects its Windows GUI backend dynamically.
# Ship those small package trees so the EXE opens its own application window
# rather than requiring a separate browser.
for package_name in ("webview", "pythonnet", "clr_loader"):
    package_spec = find_spec(package_name)
    if package_spec and package_spec.origin:
        datas.append((str(Path(package_spec.origin).parent), package_name))

# The delivery model is intentionally outside source control.  When it is
# present at the repository root, include it so the packaged configuration can
# fall back to it without asking the customer to download anything.
for model_name in ("yolo11s.pt", "yolov8s.pt", "yolov8x.pt"):
    source = ROOT / model_name
    if source.exists():
        datas.append((str(source), "."))

# Django imports application classes and ASGI routing by name.  Listing those
# dynamic entry points keeps the package deterministic without importing every
# optional ultralytics/ONNX plugin while this spec is evaluated.
hiddenimports = [
    "UAV_Semantic_Detection.asgi",
    "UAV_Semantic_Detection.urls",
    "UAV_Semantic_Detection.settings",
    "recognition.apps",
    "recognition.admin",
    "recognition.routing",
    "recognition.consumers",
    "recognition.urls",
    "recognition.views",
    "recognition.models",
    "recognition.video_processor",
    "recognition.realtime_engine",
    "recognition.yolo_detector",
    "recognition.local_ocr",
    "recognition.dji_cloud",
    "recognition.discovery",
    "recognition.hotspot_watchdog",
    "recognition.device_presence",
    "recognition.telemetry",
    "recognition.license_plate_recognizer",
    "users.apps",
    "users.admin",
    "users.urls",
    "users.views",
    "users.models",
    "common.api_config",
    "common.dji_cloud_config",
    "common.server_identity",
    "common.image_preprocess",
    "common.visualization",
    "paho.mqtt.client",
    "connect_hotspot",
    "django.templatetags.i18n",
    "django.templatetags.l10n",
    "django.templatetags.static",
    "django.templatetags.tz",
    "webview",
    "webview.guilib",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "clr_loader",
    "pythonnet",
]
# Django loads its template engines, filters, tags and contrib apps by name at
# runtime, so its own package must be collected in full.  It is pure Python and
# does not drag in the machine-learning stack; the heavy optional SDKs come
# from the local recognition/common packages, which are listed explicitly above
# instead of being collected wholesale.
for package in (
    "django",
    "recognition.migrations",
    "users.migrations",
    "webview",
):
    hiddenimports += collect_submodules(package, on_error="ignore")

# django.contrib.gis lazily imports optional native GDAL bindings that are not
# part of the field runtime; leaving them out avoids noisy missing-DLL warnings.
hiddenimports = [
    item for item in hiddenimports if not item.startswith("django.contrib.gis")
]

analysis = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(ROOT / "deployment" / "pyinstaller_hooks")],
    hooksconfig={},
    runtime_hooks=[],
    # TensorFlow is only an optional dependency of unrelated local packages;
    # the delivery path uses PyTorch/ONNX and must not pull it into the EXE.
    excludes=[
        "pytest", "IPython", "matplotlib", "tkinter", "tensorflow", "keras",
        "boto3", "botocore", "s3transfer", "pandas", "pyarrow", "openpyxl",
        "lxml", "scipy", "sklearn", "seaborn", "tensorboard", "tensorboardX",
        "torch.utils.tensorboard", "transformers", "nltk", "pygame",
    ],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="UAV Insight",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="UAV Insight",
)
