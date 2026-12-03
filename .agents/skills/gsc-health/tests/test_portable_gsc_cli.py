import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class PortableGSCCommandTests(unittest.TestCase):
    def test_missing_workspace_credentials_block_each_entrypoint_before_network(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "sitecustomize.py").write_text("import socket\ndef blocked(*a, **k):\n    raise AssertionError('Network calls forbidden before setup')\nsocket.socket.connect = blocked\n")
            env = {key: value for key, value in os.environ.items() if not key.startswith("GSC_")}
            env["PYTHONPATH"] = str(workspace)
            for name in ["run_full_health.py", "run_indexing_export.py", "run_redirect_audit.py"]:
                result = subprocess.run([sys.executable, str(SCRIPTS / name)], cwd=workspace,
                                        env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 2, f"{name}: {result.stderr}")
                self.assertIn("GSC_SITE_URL is not configured", result.stderr)
                self.assertIn("GSC_CREDENTIALS_PATH is not configured", result.stderr)
                self.assertFalse((workspace / "research").exists())


if __name__ == "__main__":
    unittest.main()
