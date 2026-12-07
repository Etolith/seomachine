import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/generate_infographic_image.sh"


class ImageCLICompatibilityTests(unittest.TestCase):
    def test_workspace_style_and_explicit_output_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            (workspace / "style.md").write_text("Use blue ink and clear geometric diagrams.")
            args = ["bash", str(SCRIPT), "--title", "Planning", "--headline", "Plan",
                    "--subtitle", "Steps", "--subject", "planning board", "--style-guide", "style.md",
                    "--output", "public/blog/cover.jpg", "--dry-run"]
            result = subprocess.run(args, cwd=workspace, capture_output=True, text=True, env={**os.environ, "FAL_API_KEY": ""})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(str(workspace / "public/blog/cover.jpg"), result.stdout)
            self.assertIn("blue ink", result.stdout)
            self.assertFalse((workspace / "public").exists())

    def test_incomplete_request_fails_before_network(self):
        result = subprocess.run(["bash", str(SCRIPT), "--title", "Planning", "--dry-run"], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
