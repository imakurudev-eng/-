"""Unit tests for scripts/check_web_size.py gzip budget enforcement."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_web_size as cws
from stage_venues import stage, without_comments


class TestCheckWebSize(unittest.TestCase):
    def test_published_scripts_lose_only_the_comment_lines(self):
        code = "// a\nconst a = 1; // kept\n  // b\n\nconst u = \"https://x\";\n"
        self.assertEqual(without_comments(code), "const a = 1; // kept\n\nconst u = \"https://x\";\n")

    def test_scripts_compared_with_the_repository_are_published_unchanged(self):
        """Otherwise the forecast records and the v7 captures take the site for another version and store nothing."""
        scripts = Path(__file__).resolve().parent
        boat = (scripts / "race_records.py").read_text().split("def capture_boat")[1].split("verified_files(")[0]
        names = set(re.findall(r'"([\w-]+\.mjs)"', boat)) | {"race-model.mjs", "ratings.mjs"}  # the latter: check_pages, v7
        self.assertIn("refine.mjs", names)
        source = scripts.parent / "boatrace"
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "boatrace"
            shutil.copytree(source, site)
            stage(site)
            for name in names:
                self.assertEqual((site / name).read_bytes(), (source / name).read_bytes(), name)
            self.assertLess((site / "app.js").stat().st_size, (source / "app.js").stat().st_size)

    def test_size_limits_and_full_violation_reporting(self):
        self.assertEqual(cws.size_limit_kib(Path("boatrace/data/racer_features.json")), 320)
        self.assertEqual(cws.size_limit_kib(Path("boatrace/data/generation/abc/racer_features.json")), 320)
        self.assertEqual(cws.size_limit_kib(Path("boatrace/data/venues/01-abc.json")), 300)
        self.assertEqual(cws.size_limit_kib(Path("boatrace/data/boatrace_data.json")), 500)
        self.assertEqual(cws.size_limit_kib(Path("jra/data/today_races.json")), 500)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boatrace/data/venues").mkdir(parents=True)
            (root / "jra/data").mkdir(parents=True)
            # Random bytes are incompressible: 325 KiB breaks 320 KiB racer_features, 305 KiB breaks 300 KiB venue.
            (root / "boatrace/data/racer_features.json").write_bytes(os.urandom(325 * 1024))
            (root / "boatrace/data/venues/01-test.json").write_bytes(os.urandom(305 * 1024))
            (root / "jra/data/ok.json").write_bytes(b"{}")
            violations = cws.check_root(root)
            self.assertEqual(len(violations), 2)
            self.assertTrue(any("racer_features.json" in v and "320 KiB" in v for v in violations))
            self.assertTrue(any("01-test.json" in v and "300 KiB" in v for v in violations))


if __name__ == "__main__":
    unittest.main()
