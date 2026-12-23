"""做出安裝檔：dist/Newses-Setup-<版本>.exe 和更新用的 dist/latest.json。

    .venv\\Scripts\\python packaging\\build.py                      更新來源 = packaging/feed.txt 的網址；沒有這個檔案就用 dist 資料夾
    .venv\\Scripts\\python packaging\\build.py --feed https://...   更新來源 = 網址（底下要有 latest.json 和安裝檔）
    --out 資料夾   放到別的地方      --version 1.2.3   指定版本（平常改 newses/core/config.py）

需要 PyInstaller（pip install pyinstaller）和 Windows 內建的 .NET Framework 4 編譯器。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "packaging"
CSC = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
# 用不到的大塊頭
SKIP = ("tkinter", "PySide6.QtQuick3D", "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization",
        "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtDesigner", "matplotlib", "IPython", "pytest", "PyInstaller")


# PyInstaller 會把整套 Qt Quick 帶進來；瀏覽器引擎只用到其中一小部分
TRIM = ("qml/**/*", "Qt6Quick3D*", "Qt6QuickControls2*", "Qt6QuickDialogs2*", "Qt63D*", "Qt6Graphs*", "Qt6Labs*",
        "Qt6Pdf*", "Qt6Charts*", "Qt6DataVisualization*", "Qt6Multimedia*", "Qt6ShaderTools*",
        "resources/*.debug.*", "resources/qtwebengine_devtools_resources.pak")
LANGS = {"en-US.pak", "zh-TW.pak", "zh-CN.pak"}


KEEP = {f"{a}{m}{b}" for m in ("Core", "Gui", "Widgets", "Network", "Svg", "WebEngineCore", "WebEngineWidgets", "WebChannel")
        for a, b in (("Qt6", ".dll"), ("Qt", ".pyd"))} | {"Qt6Quick.dll", "Qt6QuickWidgets.dll", "Qt6Qml.dll", "qwindows.dll"}


def trim(app: Path) -> None:
    """刪掉用不到的 Qt 檔案，再確認留下來的 DLL 沒有缺東西。"""
    import pefile

    qt = app / "_internal" / "PySide6"
    gone = {f for pat in TRIM for f in qt.glob(pat) if f.is_file()}
    gone |= {f for f in (qt / "translations/qtwebengine_locales").glob("*.pak") if f.name not in LANGS}
    gone |= {f for f in (qt / "translations").glob("*.qm") if not re.search(r"_(zh_TW|zh_CN|en)\.qm$", f.name)}
    # 只連到被刪掉的東西的外掛也一起刪
    while True:
        names = {f.name.lower() for f in gone}
        more = set()
        for f in qt.rglob("*"):
            if f in gone or f.suffix.lower() not in (".dll", ".pyd"):
                continue
            pe = pefile.PE(str(f), fast_load=True)
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
            need = {e.dll.decode().lower() for e in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])}
            pe.close()
            if need & names:
                if f.name in KEEP:
                    sys.exit(f"{f.name} 需要 {need & names}，不能刪")
                more.add(f)
        if not more:
            break
        gone |= more
    for f in gone:
        f.unlink()


def licenses(to: Path) -> None:
    """收集 Newses 和所有內附套件的授權，放進安裝資料夾的 licenses。"""
    import importlib.metadata as md

    todo, seen, rows = re.findall(r"^[\w-]+", (ROOT / "requirements.txt").read_text(encoding="utf-8"), re.M), set(), []
    while todo:
        name = re.sub(r"[-_.]+", "-", todo.pop()).lower()
        if name in seen:
            continue
        seen.add(name)
        try:
            d = md.distribution(name)
        except md.PackageNotFoundError:      # 別的系統才需要的套件
            continue
        todo += [re.match(r"[\w.-]+", q).group() for q in d.requires or [] if "extra ==" not in q]
        m = d.metadata
        kind = m.get("License-Expression") or next((c.split(" :: ")[-1] for c in m.get_all("Classifier") or []
                                                    if c.startswith("License ::")), "") or (m.get("License") or "").split("\n")[0][:80]
        rows.append(f"{m['Name']} {d.version}\t{kind}\thttps://pypi.org/project/{m['Name']}/{d.version}/")
        for f in d.files or []:
            if ".dist-info" in str(f) and re.match(r"(licen[sc]e|copying|notice|authors)", f.name, re.I) and f.locate().is_file():
                (to / name).mkdir(parents=True, exist_ok=True)
                shutil.copy2(f.locate(), to / name / f.name)
    to.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "LICENSE", to / "Newses-LICENSE.txt")
    py = Path(sys.base_prefix) / "LICENSE.txt"
    if py.is_file():
        shutil.copy2(py, to / "Python-LICENSE.txt")
    (to / "README.txt").write_text("Newses 以 GPL-3.0 授權。內附的套件、授權和原始碼：\n\n" + "\n".join(sorted(rows, key=str.lower)) + "\n",
                                   encoding="utf-8")


def run(args: list, **kw) -> None:
    p = subprocess.run([str(a) for a in args], capture_output=True, text=True, errors="replace", **kw)
    if p.returncode:
        sys.exit(f"失敗：{Path(str(args[0])).name}\n{(p.stdout + p.stderr)[-3000:]}")


def csharp(out: Path, icon: Path, info: Path, payload: Path | None = None) -> None:
    refs = ["System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "Microsoft.CSharp.dll",
            "System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll"]
    run([CSC, "/nologo", "/target:winexe", "/platform:x64", "/optimize+", f"/out:{out}", f"/win32icon:{icon}",
         f"/win32manifest:{HERE / 'setup.manifest'}", *(f"/r:{r}" for r in refs),
         *([f"/resource:{payload},payload.zip"] if payload else []), HERE / "Setup.cs", info])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--feed")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    ap.add_argument("--version")
    ap.add_argument("--fast", action="store_true", help="壓縮少一點，做得比較快（測試用）")
    a = ap.parse_args()
    saved = HERE / "feed.txt"
    if not a.feed and saved.is_file():
        a.feed = saved.read_text(encoding="utf-8").strip()
    out = a.out.resolve()
    work = ROOT / "build"
    cfg = (ROOT / "newses/core/config.py").read_text(encoding="utf-8")
    version = re.search(r'^APP_VERSION = "([\d.]+)"', cfg, re.M).group(1)
    if a.version and a.version != version:
        sys.exit("版本要和 newses/core/config.py 的 APP_VERSION 一樣，請先改那裡")
    if a.feed and not a.feed.startswith("https://") and not Path(a.feed).is_absolute():
        sys.exit("--feed 要用 https 網址或完整的資料夾路徑")
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)

    # 1. 圖示、更新來源
    icon, build = work / "newses.ico", work / "build.json"
    run([sys.executable, HERE / "icon.py", icon], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    build.write_text(json.dumps({"feed": a.feed or str(out)}, ensure_ascii=False), encoding="utf-8")

    # 2. 程式和 Python 一起包成資料夾
    print("打包程式…", flush=True)
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "Newses", "--icon", icon,
         "--distpath", work / "app", "--workpath", work / "pyi", "--specpath", work, "--paths", ROOT,
         "--add-data", f"{ROOT / 'newses/core/report/templates'};newses/core/report/templates",
         "--add-data", f"{build};.",
         "--collect-submodules", "newses", "--collect-data", "opencc", "--collect-data", "trafilatura",
         "--collect-data", "justext", "--hidden-import", "PySide6.QtWebEngineWidgets",
         *(x for m in SKIP for x in ("--exclude-module", m)), HERE / "entry.py"], cwd=ROOT)
    app = work / "app" / "Newses"
    trim(app)
    licenses(app / "licenses")
    with tempfile.TemporaryDirectory() as t:
        p = subprocess.run([str(app / "Newses.exe"), "--selftest"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=90, env={**os.environ, "NEWSES_DATA_DIR": t, "QT_QPA_PLATFORM": "offscreen"})
    if "SELFTEST OK" not in p.stdout:
        sys.exit(f"打包後的程式檢查沒過：\n{(p.stdout + p.stderr)[-3000:]}")

    # 3. 解除安裝程式、壓縮、安裝檔
    info = work / "AssemblyInfo.cs"
    info.write_text('using System.Reflection;\n[assembly: AssemblyTitle("Newses")]\n[assembly: AssemblyProduct("Newses")]\n'
                    f'[assembly: AssemblyVersion("{version}.0")]\n[assembly: AssemblyFileVersion("{version}.0")]\n', encoding="utf-8")
    csharp(app / "Uninstall.exe", icon, info)
    print("壓縮…", flush=True)
    payload = work / "payload.zip"
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=1 if a.fast else 9) as z:
        for f in sorted(app.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(app).as_posix())
    name = f"Newses-Setup-{version}.exe"
    csharp(work / name, icon, info, payload)

    # 4. 先放安裝檔，最後才換 latest.json，正在檢查更新的 Newses 不會拿到一半的檔案
    shutil.copy2(work / name, out / name)
    digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
    tmp = out / "latest.json.tmp"
    tmp.write_text(json.dumps({"version": version, "file": name, "sha256": digest}, indent=1), encoding="utf-8")
    os.replace(tmp, out / "latest.json")
    print(f"完成：{out / name}（{(out / name).stat().st_size / 1e6:.0f} MB）")


if __name__ == "__main__":
    main()
