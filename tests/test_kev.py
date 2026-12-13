"""The .kev reader against the QNX SDP 8.0 `traceprinter` (golden data in tests/golden)."""
import collections
import json
import os
import re
import shutil
import subprocess
import tempfile
import gzip
import unittest

from jitterscope.kev import C_PR_TH, C_USER, STATES, read_kev

HERE = os.path.dirname(__file__)
SAMPLES = os.path.join(HERE, "..", "samples")


def decoded(tr):
    """(t, cpu, name) of thread-state and user events, named like traceprinter prints them."""
    out = []
    for e in tr.events:
        if e.cls == C_PR_TH and e.ev < 64:
            out.append((e.t, e.cpu, "TH" + STATES.get(e.ev, str(e.ev))))
        elif e.cls == C_USER:
            out.append((e.t, e.cpu, f"USR{e.ev}"))
    return out


class TestKev(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tr = read_kev(os.path.join(SAMPLES, "inversion.kev.gz"))
        with open(os.path.join(HERE, "golden", "inversion.traceprinter.json")) as f:
            cls.golden = json.load(f)

    def test_header(self):
        h = self.tr.header
        self.assertEqual(h["SYSNAME"], "QNX")
        self.assertEqual(h["SYS_RELEASE"], "8.0.0")
        self.assertEqual(self.tr.ncpu, 2)
        self.assertGreater(self.tr.cycles_per_sec, 1e9)
        self.assertIn("tracelogger", h["TRACELOGGER_ARGS"])

    def test_counts_match_traceprinter(self):
        mine = collections.Counter(n for _, _, n in decoded(self.tr))
        self.assertEqual(dict(mine), self.golden["counts"])

    def test_timestamps_match_traceprinter(self):
        """traceprinter prints the full 64-bit clock; ours must agree (clock unwrapping per CPU)."""
        mine = decoded(self.tr)[:200]
        self.assertEqual([list(x) for x in mine], self.golden["first"])

    def test_sorted_and_no_drops(self):
        ts = [e.t for e in self.tr.events]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(self.tr.dropped, 0)

    def test_user_string_event(self):
        strs = [e.text() for e in self.tr.events if e.cls == C_USER and e.combined]
        self.assertTrue(any(s.startswith("jsc-demo scenario=inversion") for s in strs))

    @unittest.skipUnless(shutil.which("traceprinter"), "QNX SDP host tools not on PATH")
    def test_live_traceprinter(self):
        """With the SDP sourced, compare every sample against traceprinter directly."""
        for f in sorted(os.listdir(SAMPLES)):
            with self.subTest(f), tempfile.NamedTemporaryFile(suffix=".kev") as tmp:
                tmp.write(gzip.open(os.path.join(SAMPLES, f)).read())
                tmp.flush()
                txt = subprocess.run(["traceprinter", "-f", tmp.name], capture_output=True, text=True).stdout
                ref = collections.Counter()
                for line in txt.splitlines():
                    m = re.match(r"t:0x([0-9a-f]+) CPU:(\d+) (THREAD|USREVENT) +:(\S+)", line)
                    if m:
                        name = m.group(4) if m.group(3) == "THREAD" else "USR" + re.search(r"EVENT:(\d+)", line).group(1)
                        ref[(int(m.group(1), 16), int(m.group(2)), name)] += 1
                mine = collections.Counter(decoded(read_kev(tmp.name)))
                self.assertEqual(mine, ref)


if __name__ == "__main__":
    unittest.main()
