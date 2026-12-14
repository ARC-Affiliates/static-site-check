"""Run with:  python -m unittest discover tests"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURE = HERE / "fixture"
sys.path.insert(0, str(ROOT))

import sitecheck  # noqa: E402


def _findings(pages, check):
    out = []
    for rep in pages.values():
        out += [f for f in rep.findings if f.check == check]
    return out


class SiteCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = sitecheck.SiteChecker(FIXTURE, base_url="https://example.com").run()

    def test_pages_found(self):
        self.assertEqual(sorted(self.pages), ["/about/index.html", "/index.html"])

    def test_broken_links(self):
        targets = sorted(f.target for f in _findings(self.pages, "broken-link"))
        self.assertEqual(targets, ["/nowhere/"])

    def test_absolute_internal_link_resolves(self):
        targets = [f.target for f in _findings(self.pages, "broken-link")]
        self.assertNotIn("https://example.com/about/", targets)

    def test_broken_fragments(self):
        targets = sorted(f.target for f in _findings(self.pages, "broken-fragment"))
        self.assertEqual(targets, ["#nope", "/about/#missing-section"])

    def test_good_fragments_pass(self):
        targets = [f.target for f in _findings(self.pages, "broken-fragment")]
        self.assertNotIn("about/#team", targets)
        self.assertNotIn("../index.html#top-heading", targets)

    def test_missing_assets(self):
        targets = sorted(f.target for f in _findings(self.pages, "missing-asset"))
        self.assertEqual(targets, ["/assets/missing-icon.png", "/assets/photo@2x.webp"])

    def test_jsonld(self):
        details = [f.detail for f in _findings(self.pages, "jsonld")]
        self.assertTrue(any("does not parse" in d for d in details), details)
        self.assertTrue(any("without @type" in d for d in details), details)
        self.assertEqual(len(details), 2)

    def test_duplicate_ids(self):
        targets = [f.target for f in _findings(self.pages, "duplicate-id")]
        self.assertEqual(targets, ["nav"])

    def test_h1(self):
        pages = sorted(f.page for f in _findings(self.pages, "h1"))
        self.assertEqual(pages, ["/about/index.html"])

    def test_img_alt_warning(self):
        warns = _findings(self.pages, "img-alt")
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0].level, "warning")

    def test_cli_exit_code_and_json(self):
        out = HERE / "_report.json"
        try:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "sitecheck.py"), str(FIXTURE),
                 "--base-url", "https://example.com", "--json", str(out)],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["pages"], 2)
            self.assertGreater(data["summary"]["errors"], 0)
        finally:
            if out.exists():
                os.remove(out)

    def test_clean_site_exits_zero(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "index.html").write_text(
                "<!DOCTYPE html><html><head><title>t</title>"
                "<meta name=description content=d><link rel=canonical href=/>"
                "</head><body><h1>ok</h1><a href='/'>home</a></body></html>",
                encoding="utf-8")
            self.assertEqual(sitecheck.main([tmp]), 0)


if __name__ == "__main__":
    unittest.main()
