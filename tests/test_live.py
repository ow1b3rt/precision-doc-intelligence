import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv("NDI_RUN_LIVE") == "1", "Explicit live OpenAI test is disabled")
class LiveTranslationTest(unittest.TestCase):
    def test_approved_source(self):
        from main import validate_docx

        approved = os.getenv("NDI_LIVE_DOCUMENT")
        self.assertTrue(approved, "Supply an approved document in NDI_LIVE_DOCUMENT.")
        source = Path(approved).resolve()
        self.assertTrue(source.is_file(), "Approved document is unavailable.")
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "live.docx"
            result = subprocess.run(
                [sys.executable, str(ROOT / "main.py"), str(source), "--no-verify", "-o", str(output)],
                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=int(os.getenv("API_TIMEOUT", "900")) + 180,
            )
            self.assertEqual(result.returncode, 0, "Live engine call failed.")
            validate_docx(output.read_bytes())
