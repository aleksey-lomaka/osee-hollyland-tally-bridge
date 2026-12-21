"""Run a verified development slot or the application bundled in the image."""
import hashlib
from pathlib import Path
import runpy

root = Path("/opt/tally")
try:
    slot, digest = (root / "active.txt").read_text().split()
    if slot not in ("a", "b"):
        raise ValueError("unknown slot")
    candidate = root / (slot + ".py")
    if hashlib.sha256(candidate.read_bytes()).hexdigest() != digest:
        raise ValueError("incomplete upload")
except (OSError, ValueError) as error:
    print("Using bundled version:", error)
    candidate = Path("/app/tally_bridge.py")
runpy.run_path(str(candidate), run_name="__main__")
