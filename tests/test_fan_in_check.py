"""Fan-in joins only after a fresh Jev yes/no says the unit fits the target group."""

import io
import json
import unittest

import test_pairwise_nodes
from test_jev import answer
from test_pairwise_nodes import STANDARD, ScriptedJev

from pipeline.files import read_json
from pipeline.viewer import trace

PUMP = ("Pump", "adds that a dry pump also cuts the water supply.")
WITH_PUMP = [STANDARD[0], PUMP, STANDARD[1]]


class CheckJev(ScriptedJev):
    """Answer the fan-in checks about the Pump section with scripted scores, in order.

    Before the third paper every normal question about the Pump section offers at least
    two options, so a yes/no-only question with one option and Pump in focus is a check.
    """

    def __init__(self, scores):
        super().__init__()
        self.scores = list(scores)
        self.asked = []

    def __call__(self, request, **kwargs):
        body = json.loads(request.data)
        state = body["state"]
        focus = state.split("Candidates", 1)[0].split("Focus", 1)[-1]
        # A group candidate lists its member sections; count options, not sections.
        candidates = {
            line.split("(member of ", 1)[-1]
            for line in state.split("Candidates", 1)[-1].splitlines()
            if line.startswith("Section: ")
        }
        if (
            set(body["questions"]) == {"has_match"}
            and "Gamma paper" not in state
            and "dry pump" in focus
            and len(candidates) == 1
        ):
            score = self.scores[min(len(self.asked), len(self.scores) - 1)]
            self.asked.append(score)
            self.bodies.append(body)
            return io.BytesIO(json.dumps(answer(body, None, score)).encode())
        return super().__call__(request, **kwargs)


class FanInCheckTest(unittest.TestCase):
    run_three = test_pairwise_nodes.PairwiseNodeMatchingTest.run_three

    def run_case(self, scores, *, alpha=STANDARD, beta=STANDARD, fan_in_check=None):
        jev = CheckJev(scores)
        _, _, revision = self.run_three(
            STANDARD,
            alpha_sections=alpha,
            beta_sections=beta,
            jev=jev,
            fan_in=True,
            fan_in_check=fan_in_check,
        )
        self.revision = revision
        # Paper 2 holds every fan-in these cases set up; paper 3 adds unrelated ones.
        events = [e for e in read_json(revision / "events.json") if e["paper_index"] == 2]
        return jev, events

    def verdict(self, unit):
        """The inspector's verdict for a unit at paper 2, from this run's journal."""
        revision = self.revision
        data = trace.load(revision.parents[2], revision.parents[1].name, revision.name)
        rounds = {r["paper_index"]: r for r in data.unit(f"unit:{unit}")["rounds"]}
        return rounds[2]

    @staticmethod
    def actions(events, name):
        return [e for e in events if e["action"] == name]

    def test_forward_fan_in_joins_on_a_yes(self):
        jev, events = self.run_case([0.7], beta=WITH_PUMP)
        self.assertEqual(jev.asked, [0.7])
        [added] = self.actions(events, "section_fan_in_added")
        self.assertEqual((added["unit_id"], added["direction"]), ("s0002", "new_to_group"))
        self.assertEqual(added["check_score"], 0.7)
        [checked] = self.actions(events, "fan_in_checked")
        self.assertEqual(checked["attempt_id"], added["check_attempt_id"])
        self.assertEqual(self.actions(events, "fan_in_blocked"), [])
        story = self.verdict("beta:s0002")
        self.assertIn("Jev checked that it fits there: yes (0.70)", story["verdict"])
        self.assertEqual(story["evidence"]["bars"][0]["value"], 0.7)

    def test_a_blocked_unit_stays_alone_and_recovery_reuses_the_same_answer(self):
        jev, events = self.run_case([0.35], beta=WITH_PUMP)
        blocked = self.actions(events, "fan_in_blocked")
        self.assertEqual(
            [(e["direction"], e["score"]) for e in blocked],
            [("new_to_group", 0.35), ("singleton_to_group", 0.35)],
        )
        self.assertEqual(blocked[0]["members"], [{"paper_id": "beta", "unit_id": "s0002"}])
        self.assertEqual(self.actions(events, "section_fan_in_added"), [])
        # Recovery asks the identical question in the same insertion: Jev's cache answers.
        attempts = {
            a["attempt_id"]: a
            for a in map(
                json.loads,
                (self.revision / "provenance/attempts.jsonl").read_text("utf-8").splitlines(),
            )
        }
        self.assertEqual([attempts[e["attempt_id"]]["cache_hit"] for e in blocked], [False, True])
        story = self.verdict("beta:s0002")
        self.assertIn(
            "Fan-in blocked: Jev said no (0.35) when asked whether it fits", story["verdict"]
        )
        self.assertEqual(story["decided_by"], "Jev")

    def test_reverse_fan_in_joins_on_a_yes_and_is_blocked_on_a_no(self):
        jev, events = self.run_case([0.7], alpha=WITH_PUMP)
        [added] = self.actions(events, "section_fan_in_added")
        self.assertEqual((added["paper_id"], added["direction"]), ("alpha", "group_to_new"))
        self.assertEqual(added["check_score"], 0.7)
        self.assertNotIn("not checked", self.verdict("alpha:s0002")["verdict"])

        jev, events = self.run_case([0.35], alpha=WITH_PUMP)
        blocked = self.actions(events, "fan_in_blocked")
        self.assertEqual(blocked[0]["direction"], "group_to_new")
        self.assertEqual(blocked[0]["members"], [{"paper_id": "alpha", "unit_id": "s0002"}])
        self.assertEqual(self.actions(events, "section_fan_in_added"), [])
        # The blocked pick is recorded like any other pick that was not followed.
        self.assertTrue(self.actions(events, "projected_edge_ignored"))
        self.assertIn("Fan-in blocked: Jev said no (0.35)", self.verdict("alpha:s0002")["verdict"])

    def test_turning_the_check_off_restores_fan_in_without_questions(self):
        jev, events = self.run_case([0.1], beta=WITH_PUMP, fan_in_check=False)
        self.assertEqual(jev.asked, [])
        self.assertEqual(self.actions(events, "fan_in_checked"), [])
        [added] = self.actions(events, "section_fan_in_added")
        self.assertNotIn("check_score", added)


if __name__ == "__main__":
    unittest.main()
