#!/usr/bin/env python3
"""Register the native messaging host, so the extension can start the local server by itself.

    python3 native/install.py              # install / refresh (after moving the repo, Python or the CLIs)
    python3 native/install.py --uninstall

Writes data/native/yt-learn-host (a launcher: browsers start hosts with a bare PATH, so the interpreter
and the folders of claude / codex / node are fixed here) and a registration file in Chrome's
NativeMessagingHosts folder, which Kalos reads too. Only this extension's id may call the host.
"""
import base64
import hashlib
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "local.ytlearn.server"  # extension/background.js NATIVE_HOST


def extension_id(manifest: Path) -> str:
    """Chrome's id for the manifest's public "key": the first 32 hex digits of its SHA-256, as a-p."""
    key = base64.b64decode(json.loads(manifest.read_text("utf-8"))["key"])
    return "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(key).hexdigest()[:32])


def hosts_dir(home: Path, platform: str = sys.platform) -> Path:
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Google" / "Chrome" / "NativeMessagingHosts"
    return home / ".config" / "google-chrome" / "NativeMessagingHosts"


def tool_path(which=shutil.which) -> str:
    dirs = [str(Path(p).parent) for p in map(which, ("claude", "codex", "node")) if p]
    return os.pathsep.join(dict.fromkeys(dirs + ["/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))


def install(root=ROOT, home=None, which=shutil.which) -> tuple[Path, Path]:
    root, home = Path(root), Path(home or Path.home())
    launcher = root / "data" / "native" / "yt-learn-host"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("#!/bin/sh\n# written by native/install.py\n"
                        f"export PATH={shlex.quote(tool_path(which))}\n"
                        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(root / 'native' / 'host.py'))}\n", "utf-8")
    launcher.chmod(0o755)
    registration = hosts_dir(home) / f"{NAME}.json"
    registration.parent.mkdir(parents=True, exist_ok=True)
    registration.write_text(json.dumps({
        "name": NAME,
        "description": "yt-learn: starts the local server",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id(root / 'extension' / 'manifest.json')}/"],
    }, indent=2) + "\n", "utf-8")
    return launcher, registration


def uninstall(root=ROOT, home=None) -> list[Path]:
    paths = [hosts_dir(Path(home or Path.home())) / f"{NAME}.json", Path(root) / "data" / "native" / "yt-learn-host"]
    gone = [p for p in paths if p.exists()]
    for p in gone:
        p.unlink()
    return gone


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        sys.exit("yt-learn needs Python 3.11 or newer")
    if "--uninstall" in sys.argv[1:]:
        for p in uninstall():
            print("removed", p)
    else:
        for p in install():
            print("wrote", p)
        if not (shutil.which("claude") or shutil.which("codex")):
            print("note: neither claude nor codex is on PATH; run this again after installing one (not needed with an API key)")
