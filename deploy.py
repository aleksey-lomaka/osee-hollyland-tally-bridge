"""Run from a trusted PC on the router LAN, with an SSH key and known host."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("router", help="SSH alias or user@router")
    parser.add_argument("--bridge", default="192.168.88.9")
    parser.add_argument("--prepare", action="store_true", help="Stage first installation on v26")
    args = parser.parse_args()
    if args.router.startswith("-"):
        parser.error("invalid SSH host")
    opts = ["-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=6"]

    def command(*cmd):
        return subprocess.check_output(cmd, timeout=30, text=True).strip()

    def ssh(script):
        return command("ssh", *opts, args.router, script)

    def upload(path, name):
        command("scp", *opts, str(path), args.router + ":tally27/" + name)

    def status():
        with urllib.request.urlopen(f"http://{args.bridge}:9090/api/status", timeout=2) as r:
            return json.load(r)

    def restart(expected):
        selector = '[find where interface="veth-tally"]'
        for action, target in (("stop", "stopped"), ("start", "running")):
            ssh(f"/container/{action} {selector}")
            for _ in range(30):
                if ssh(f":put [/container/get {selector} status]") == target:
                    break
                time.sleep(1)
            else:
                raise RuntimeError("Container did not reach " + target)
        for _ in range(20):
            try:
                if status().get("build") == expected:
                    return
            except (OSError, ValueError):
                pass
            time.sleep(1)
        raise RuntimeError("Build not confirmed")

    src = Path(__file__).with_name("tally_bridge.py")
    compile(src.read_bytes(), str(src), "exec")
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    if ssh(':put [:len [/container/find where interface="veth-tally"]]') != "1":
        raise SystemExit("Expected exactly one veth-tally container")
    before = status()
    if args.prepare:
        if not before.get("version", "").startswith("v26"):
            raise SystemExit("Preparation is only for a running v26")
        upload(src.with_name("start.py"), "start.py")
        upload(src, "a.py")
        with tempfile.TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "active.txt"
            pointer.write_text(f"a {digest}\n")
            upload(pointer, "active.txt")
        print("Staged. Complete the one-time mount configuration in V27.md")
        return
    old = {"a.py": "a", "b.py": "b", "tally_bridge.py": "base"}[before["slot"]]
    if before["build"] == digest:
        print("Already running", digest[:12])
        return
    slot = "b" if old == "a" else "a"
    upload(src, slot + ".py")
    with tempfile.TemporaryDirectory() as tmp:
        pointer = Path(tmp) / "active.txt"

        def activate(name, build):
            pointer.write_text(f"{name} {build}\n")
            upload(pointer, "active.txt")
            restart(build)

        try:
            activate(slot, digest)
        except Exception:
            print("Update failed, restoring previous build")
            activate(old, before["build"])
            raise
    print("Verified", digest[:12])


if __name__ == "__main__":
    main()
