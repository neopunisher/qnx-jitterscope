"""Blame chains on the traces recorded on QNX 8.0 (samples/, from results/run1)."""
import os
import unittest

from jitterscope.analyze import (INVERSION, IRQ_LATE, MSG_NO_INHERIT, PREEMPT, analyze, summarize)
from jitterscope.kev import read_kev
from jitterscope.model import Model

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")
_cache = {}


def run(name, **kw):
    key = (name, tuple(sorted(kw.items())))
    if key not in _cache:
        m = Model(read_kev(os.path.join(SAMPLES, name + ".kev.gz")))
        an = analyze(m, **kw)
        _cache[key] = (m, an, summarize(an))
    return _cache[key]


def top(su):
    return su["groups"][0] if su["groups"] else None


class TestScenarios(unittest.TestCase):
    def test_clean_has_no_misses(self):
        _, an, su = run("clean")
        self.assertEqual(su["scenario"], "clean")
        self.assertGreater(su["cycles"], 2900)
        self.assertEqual(su["misses"], 0)

    def test_inversion_blames_hog_through_logger(self):
        m, an, su = run("inversion")
        g = top(su)
        self.assertEqual(g["category"], INVERSION)
        self.assertEqual(g["culprit"], "jsc-demo/hog")
        self.assertGreater(g["count"], 0.8 * su["misses"])
        worst = max(an.misses, key=lambda c: c.late_ns)
        b = worst.blame
        self.assertEqual(b["category"], INVERSION)
        blocked = b["node"]["blocked"][0]
        self.assertEqual(blocked["kind"], "mutex")
        self.assertEqual(m.label(blocked["owner"]), "jsc-demo/logger")
        chain = blocked["chain"]
        self.assertEqual(chain["prio_max"], 10)            # the owner was never boosted
        self.assertIn("jsc-demo/hog", b["text"])
        self.assertIn("PTHREAD_PRIO_INHERIT", b["fix"])
        self.assertEqual(su["evidence"]["mutex_inherited"], 0)

    def test_inherit_fixes_it(self):
        _, an, su = run("inherit")
        self.assertFalse(any(g["category"] == INVERSION for g in su["groups"]))
        ev = su["evidence"]
        self.assertGreater(ev["mutex_waits"], 500)
        self.assertEqual(ev["mutex_inherited"], ev["mutex_waits"])   # boosted every time
        self.assertEqual(ev["mutex_boost"], "10->50")
        self.assertLess(ev["mutex_wait_max_ns"], 400e3)               # bounded by the critical section
        # whatever misses remain are not the application's fault
        for g in su["groups"]:
            self.assertNotIn(g["category"], (INVERSION, MSG_NO_INHERIT, PREEMPT))

    def test_msgfixed_blames_missing_inheritance(self):
        _, an, su = run("msgfixed")
        g = top(su)
        self.assertEqual(g["category"], MSG_NO_INHERIT)
        self.assertEqual(g["culprit"], "jsc-demo/hog")
        self.assertIn("_NTO_CHF_FIXED_PRIORITY", g["example"])
        self.assertEqual(su["evidence"]["msg_inherited"], 0)

    def test_msg_server_inherits(self):
        _, an, su = run("msg")
        ev = su["evidence"]
        self.assertGreater(ev["msg_waits"], 2900)
        self.assertGreater(ev["msg_inherited"], 0.99 * ev["msg_waits"])
        self.assertEqual(ev["msg_server_prio"], 50)

    def test_preempt_blames_watchdog(self):
        _, an, su = run("preempt")
        g = top(su)
        self.assertEqual(g["category"], PREEMPT)
        self.assertEqual(g["culprit"], "jsc-demo/watchdog")
        self.assertGreaterEqual(g["count"], 0.95 * su["misses"])

    def test_generic_mode_on_unmodified_rt_servo(self):
        """The first entry's rt_servo has no markers: cycles come from its wake-ups."""
        _, an, su = run("rt_servo", thread="rt_servo", period_us=1000, deadline_us=500)
        self.assertGreater(su["cycles"], 2500)
        g = top(su)
        self.assertEqual(g["category"], PREEMPT)
        self.assertEqual(g["culprit"], "jsc-demo/watchdog")

    def test_misses_match_target_self_report(self):
        """jsc-demo counts its own misses on the target; the trace must agree."""
        expect = {"clean": 0, "inversion": 61, "inherit": 4, "msg": 4, "msgfixed": 287, "preempt": 59}
        for name, n in expect.items():
            with self.subTest(name):
                self.assertEqual(run(name)[2]["misses"], n)

    def test_late_clock_interrupt_is_not_blamed_on_app(self):
        _, an, su = run("inherit")
        self.assertTrue(any(g["category"] == IRQ_LATE for g in su["groups"]))


if __name__ == "__main__":
    unittest.main()
