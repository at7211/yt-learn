#!/usr/bin/env python3
"""Keep phone/server.py running on this Mac (LaunchAgent) and publish it inside your tailnet.

    python3 phone/install.py              install, or re-install after moving the repo
    python3 phone/install.py --uninstall  undo both

`tailscale serve` is reachable only by devices signed in to your tailnet (never `tailscale funnel`).
"""
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LABEL = "local.yt-learn.phone"
PORT = 8766
HTTPS_PORT = 8443  # not 443: a local program listening on *:443 would shadow it
TARGET = f"http://127.0.0.1:{PORT}"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def agent(root: Path, python: str, host: str) -> dict:
    log = str(root / "data" / "phone.log")
    return {"Label": LABEL, "ProgramArguments": [python, str(root / "phone" / "server.py"), "--port", str(PORT), "--host", host],
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30, "StandardOutPath": log, "StandardErrorPath": log}


def serves_something_else(status: dict) -> bool:
    """True when `tailscale serve` already publishes anything but this player: never overwrite that."""
    proxies = [h.get("Proxy") for web in (status.get("Web") or {}).values() for h in (web.get("Handlers") or {}).values()]
    return any(p != TARGET for p in proxies) or bool(status.get("TCP") and not proxies)


def run(*cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True, text=True, timeout=60)


def main(argv) -> int:
    tailscale = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    domain = f"gui/{os.getuid()}"
    status = json.loads(run(tailscale, "serve", "status", "--json").stdout or "{}")
    other = serves_something_else(status)
    if argv == ["--uninstall"]:
        run("launchctl", "bootout", f"{domain}/{LABEL}", check=False)
        PLIST.unlink(missing_ok=True)
        if status.get("Web") and not other:
            run(tailscale, "serve", f"--https={HTTPS_PORT}", "off")
        print("removed")
        return 0
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    if other:
        print("tailscale serve 已經在發佈別的服務，沒有更動。請先看 `tailscale serve status`。", file=sys.stderr)
        return 1
    host = json.loads(run(tailscale, "status", "--json").stdout)["Self"]["DNSName"].rstrip(".") + f":{HTTPS_PORT}"
    (ROOT / "data").mkdir(exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps(agent(ROOT, shutil.which("python3") or sys.executable, host)))
    run("launchctl", "bootout", f"{domain}/{LABEL}", check=False)
    run("launchctl", "bootstrap", domain, str(PLIST))
    run(tailscale, "serve", "--bg", f"--https={HTTPS_PORT}", TARGET)
    print(f"在 iPhone 開啟 Tailscale，用 Safari 打開：https://{host}/")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except subprocess.CalledProcessError as e:
        print(f"{' '.join(e.cmd)}\n{e.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
