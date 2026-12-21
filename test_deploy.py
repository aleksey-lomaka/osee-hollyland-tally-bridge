import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import deploy


class Deploy(unittest.TestCase):
    def simulate(self, fail):
        uploads = {}
        status = "running"
        old = "a"*64
        digest = hashlib.sha256(Path("tally_bridge.py").read_bytes()).hexdigest()
        active = old
        def command(cmd, **kwargs):
            nonlocal status, active
            if cmd[0] == "scp":
                uploads[cmd[-1].split("/")[-1]] = Path(cmd[-2]).read_bytes()
                return ""
            script = cmd[-1]
            if ":len" in script:
                return "1"
            if "/stop" in script:
                status = "stopped"
            if "/start" in script:
                status = "running"
                slot, wanted = uploads["active.txt"].decode().split()
                active = "bad" if fail and slot == "b" else wanted
            return status
        def api(*args, **kwargs):
            return io.BytesIO(json.dumps({"build": active, "slot": "a.py"}).encode())
        with patch("sys.argv", ["deploy.py", "test"]), patch("subprocess.check_output", command), patch("urllib.request.urlopen", api), patch("time.sleep"):
            if fail:
                with self.assertRaisesRegex(RuntimeError, "Build not confirmed"):
                    deploy.main()
            else:
                deploy.main()
        self.assertEqual(active, old if fail else digest)
        self.assertEqual(set(uploads), {"b.py", "active.txt"})

    def test_update(self):
        self.simulate(False)

    def test_rollback(self):
        self.simulate(True)
