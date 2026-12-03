"""The inspector's unit stories explain real decisions in the committed example run."""

import unittest
from pathlib import Path

from pipeline.viewer import trace

RUNS = Path(__file__).resolve().parents[1] / "runs"
RUN = "hci-five-paper-clean-20261119"


def verdicts(data, key):
    return {r["paper_index"]: r["verdict"] for r in data.unit(key)["rounds"]}


@unittest.skipUnless((RUNS / RUN).is_dir(), "example run not checked out")
class UnitStoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = trace.load(RUNS, RUN, "revision-0001")

    def test_every_unit_is_listed_and_searchable_by_id(self):
        units = {u["id"]: u for u in self.data.index()["units"]}
        self.assertIn("unit:paralib_uist22:s0002.p0001", units)
        self.assertEqual(units["unit:paralib_uist22:s0002.p0001"]["status"], "alone")

    def test_a_held_close_call_explains_a_singleton(self):
        story = self.data.unit("unit:paralib_uist22:s0002.p0001")
        self.assertIn("Close call held", verdicts(self.data, "unit:paralib_uist22:s0002.p0001")[5])
        own = story["rounds"][0]
        # The opening-problem group picked this paragraph back; the hold blocked the match.
        self.assertTrue(any(p.get("picked_me") for p in own["picked_by"]))

    def test_reverse_fan_in_is_named_with_its_missing_yes(self):
        story = verdicts(self.data, "unit:examplore_chi18:s0004")
        self.assertIn("Jev said no to every group", story[3])
        self.assertIn("Reverse fan-in", story[4])
        self.assertIn("not checked", story[4])

    def test_a_one_way_pick_names_what_the_group_chose_instead(self):
        story = self.data.unit("unit:corpusstudio:s0002.p0003")
        self.assertIn("but that group picked P2 s0002.p0008", story["rounds"][0]["verdict"])
        # The abstract-explorer prior-work group ranked this paragraph at 0.18.
        by = {p["chooser"]: p for p in story["rounds"][0]["picked_by"]}
        self.assertEqual(by["#20e0 (1): P1 s0002.p0004"]["my_p"], 0.18)

    def test_unknown_units_are_not_found(self):
        with self.assertRaises(KeyError):
            self.data.unit("unit:paralib_uist22:s9999")


if __name__ == "__main__":
    unittest.main()
