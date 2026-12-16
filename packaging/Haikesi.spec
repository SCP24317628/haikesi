# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import runpy
import sys
from PyInstaller.utils.win32 import versioninfo as vi
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
single = "--single" in sys.argv
datas = [(str(ROOT / "resources"), "resources")]
if single:
    datas.append((str(ROOT / "docs" / "THIRD_PARTY.md"), "."))
    for notice in (ROOT / "docs" / "licenses").rglob("*"):
        if notice.is_file() and notice.name != "METADATA.txt":
            datas.append((str(notice), str(notice.parent.relative_to(ROOT / "docs"))))
versions = runpy.run_path(str(ROOT / "haikesi" / "__init__.py"))
release = versions["__version__"]
numbers = versions["windows_version"](release)
metadata = {"FileDescription": "海克斯助手 · 纯净版", "FileVersion": release,
            "InternalName": "Haikesi", "OriginalFilename": "Haikesi.exe",
            "ProductName": "海克斯助手 · 纯净版", "ProductVersion": release}
version_resource = vi.VSVersionInfo(
    ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers, mask=0x3f, flags=2 if "-rc." in release else 0,
                         OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[vi.StringFileInfo([vi.StringTable("080404B0", [vi.StringStruct(k, v) for k, v in metadata.items()])]),
          vi.VarFileInfo([vi.VarStruct("Translation", [2052, 1200])])])
datas += collect_data_files("rapidocr", includes=["*.yaml"], excludes=["models/*"])
for distribution in ("rapidocr", "onnxruntime", "rapidfuzz", "opencv-python-headless", "numpy", "PySide6_Essentials", "shiboken6"):
    datas += copy_metadata(distribution)
binaries = collect_dynamic_libs("onnxruntime")
hiddenimports = collect_submodules("rapidfuzz", filter=lambda name: "__pyinstaller" not in name and ".tests" not in name)
hiddenimports += collect_submodules("rapidocr.inference_engine.onnxruntime")
hiddenimports += ["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "PIL.ImageFont", "PIL.ImageDraw"]
excludes = ["tkinter", "pytest", "unittest", "numpy.testing", "rapidfuzz.__pyinstaller", "PyQt5", "PyQt6", "PySide2", "matplotlib", "IPython",
            "torch", "tensorflow", "paddle", "openvino", "tensorrt", "MNN", "onnx",
            "rapidocr.inference_engine.pytorch", "rapidocr.inference_engine.paddle",
            "rapidocr.inference_engine.openvino", "rapidocr.inference_engine.tensorrt", "rapidocr.inference_engine.mnn"]

a = Analysis([str(ROOT / "launcher.py")], pathex=[str(ROOT)], binaries=binaries, datas=datas,
             hiddenimports=hiddenimports, hookspath=[], hooksconfig={}, runtime_hooks=[],
             excludes=excludes, noarchive=False, optimize=1)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries if single else [], a.datas if single else [],
          exclude_binaries=not single, name="Haikesi", debug=False,
          bootloader_ignore_signals=False, strip=False, upx=False, console=False,
          disable_windowed_traceback=False, argv_emulation=False, target_arch=None,
          codesign_identity=None, entitlements_file=None,
          version=version_resource, icon=str(ROOT / "resources" / "haikesi.ico"),
          contents_directory="_internal")
if not single:
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Haikesi")
