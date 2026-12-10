"""
Build the standalone Windows game in one command (close the Unity editor first):

    backend/.venv/Scripts/python tools/build_app.py

Steps
    1. bundle the Python game server with PyInstaller   -> backend/dist/hexquest-server/hexquest-server.exe
       (Python, every package and the trained Oracle model inside; no Python needed to play)
    2. build the Unity Windows player in batch mode    -> Build/HexQuest/HexQuest.exe
       and copy the server next to it                   -> Build/HexQuest/Server/
    3. zip the game folder                              -> Build/HexQuest-Windows.zip

Options: --server-only, --game-only (reuse the last server bundle), --no-zip, --unity PATH (Unity.exe).
The game starts Server/hexquest-server.exe itself and saves matches in the project's backend/data folder
(or, when the game folder is copied elsewhere, in its own data/ folder).
"""
import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
GAME = ROOT / "Build" / "HexQuest"


def run(cmd, **kw) -> None:
    print(">", " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def python_exe() -> Path:
    venv = BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return venv if venv.exists() else Path(sys.executable)


def build_server() -> None:
    py = python_exe()
    sep = ";" if os.name == "nt" else ":"
    run([py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
         "--name", "hexquest-server",
         "--distpath", BACKEND / "dist", "--workpath", BACKEND / "build", "--specpath", BACKEND / "build",
         "--add-data", f"{BACKEND / 'models'}{sep}models",
         "--collect-submodules", "hexquest", "--collect-submodules", "uvicorn",
         "--collect-submodules", "websockets", "--collect-submodules", "fakeredis", "--collect-data", "fakeredis",
         "--exclude-module", "matplotlib",          # charts are a development tool; the game server never draws
         BACKEND / "hexquest_server.py"], cwd=BACKEND)
    exe = BACKEND / "dist" / "hexquest-server" / ("hexquest-server.exe" if os.name == "nt" else "hexquest-server")
    out = subprocess.run([str(exe), "help"], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise SystemExit(f"the bundled server does not start:\n{out.stdout}\n{out.stderr}")
    print(f"server bundled: {exe}", flush=True)


def find_unity(explicit: str) -> Path:
    if explicit:
        return Path(explicit)
    version = (ROOT / "ProjectSettings" / "ProjectVersion.txt").read_text().split("m_EditorVersion:")[1].split()[0]
    for base in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Unity" / "Hub" / "Editor",
                 Path(r"C:\Program Files\Unity\Hub\Editor")):
        exe = base / version / "Editor" / "Unity.exe"
        if exe.exists():
            return exe
    raise SystemExit(f"Unity {version} not found; pass --unity \"C:/path/to/Unity.exe\"")


def build_game(unity: Path) -> None:
    log = ROOT / "Build" / "unity-build.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        run([unity, "-batchmode", "-quit", "-projectPath", ROOT, "-executeMethod", "HexQuest.BuildStandalone.Build",
             "-logFile", log])
    except subprocess.CalledProcessError:
        tail = log.read_text(errors="replace").splitlines()[-40:] if log.exists() else []
        raise SystemExit("Unity build failed (is the editor still open on this project?). Last log lines:\n" +
                         "\n".join(tail))
    if not (GAME / "HexQuest.exe").exists():
        raise SystemExit(f"Unity finished but {GAME / 'HexQuest.exe'} is missing; see {log}")
    if not (GAME / "Server" / "hexquest-server.exe").exists():
        print("warning: the game was built without the bundled server", flush=True)
    print(f"game built: {GAME / 'HexQuest.exe'}", flush=True)


def make_zip() -> Path:
    dest = ROOT / "Build" / "HexQuest-Windows.zip"
    skip_dirs = {"data", "HexQuest_BurstDebugInformation_DoNotShip", "HexQuest_BackUpThisFolder_ButDontShipItWithYourGame"}
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for path in GAME.rglob("*"):
            rel = path.relative_to(GAME)
            if rel.parts and rel.parts[0] in skip_dirs or path.name == "server.log" or path.is_dir():
                continue
            z.write(path, Path("HexQuest") / rel)
    print(f"zip: {dest} ({dest.stat().st_size / 1e6:.0f} MB)", flush=True)
    return dest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server-only", action="store_true")
    ap.add_argument("--game-only", action="store_true")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--unity", default="")
    args = ap.parse_args()
    if not args.game_only:
        build_server()
    if args.server_only:
        return
    build_game(find_unity(args.unity))
    if not args.no_zip:
        make_zip()
    print("\nDone. Start Build/HexQuest/HexQuest.exe (or unzip Build/HexQuest-Windows.zip anywhere).")


if __name__ == "__main__":
    main()
