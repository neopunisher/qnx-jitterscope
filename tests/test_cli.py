"""End-to-end: CLI text, JSON and HTML outputs."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from jitterscope.cli import main

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


class TestCli(unittest.TestCase):
    def test_analyze_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main([os.path.join(SAMPLES, "inversion.kev.gz"), "--color", "never",
                           "--json", f"{d}/r.json", "--html", f"{d}/r.html"])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("Unbounded priority inversion", out)
            self.assertIn("blame chain", out)
            j = json.load(open(f"{d}/r.json"))
            self.assertEqual(j["misses"], len(j["misses_detail"]))
            html = open(f"{d}/r.html").read()
            self.assertIn("JITTER", html)
            self.assertNotIn("/*DATA*/null", html)

    def test_compare(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["compare", "--color", "never", os.path.join(SAMPLES, "inversion.kev.gz"),
                  os.path.join(SAMPLES, "inherit.kev.gz")])
        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("inversion", lines[1])


if __name__ == "__main__":
    unittest.main()
