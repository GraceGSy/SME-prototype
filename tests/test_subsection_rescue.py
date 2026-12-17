"""A mostly unmatched subsection can ask whether it belongs to another section group."""

import io
import json
import re
import unittest
from collections import defaultdict

import test_pairwise_nodes
from test_jev import answer
from test_pairwise_nodes import STANDARD, ScriptedJev, roles

from pipeline.files import read_json
from pipeline.incremental_graph.export import rescued_matches, section_spans
from pipeline.incremental_graph.graph import graph_from_events
from pipeline.incremental_graph.journal_files import read_events
from pipeline.incremental_graph.match_rules import counts_as_matched, rescue_triggered
from pipeline.incremental_graph.runs import RunState
from pipeline.viewer import trace
from pipeline.viewer.package import validate_dataset

COST = ("Cost", "warns that a high price slows adoption.")
EARLIER = [*STANDARD, COST]  # Method (water supply), Limits (small sample), Cost.
CAVEATS = [
    "notes that a small sample limits generalization.",
    "adds that a small sample was all they had.",
]


def method_with(subsection_texts, *, own=("explains how closing a valve cuts the water supply.",)):
    return ("Method", list(own), [("Caveats", subsection_texts)])


class KeywordJev(ScriptedJev):
    """Sections as ScriptedJev; paragraphs by shared keyword role too.

    A paragraph question marks its focus and each candidate in a tag such as
    `[focus]` or `[candidate Group P1]`; the text follows on indented lines.
    """

    def __call__(self, request, **kwargs):
        body = json.loads(request.data)
        self.bodies.append(body)
        texts, owner, block = defaultdict(str), None, None
        for line in body["state"].splitlines():
            tag = re.search(r"\[(focus|candidate)([^\];]*)", line)
            if line in {"Focus", "Context", "Candidates"}:
                block, owner = line, None
            elif line.startswith("Section: "):
                # A section row; a group member names its group (`member of Group S1`).
                member = re.search(r"\(member of (.*)\)$", line)
                name = member[1] if member else line.split()[1]
                owner = {"Focus": "focus", "Candidates": name}.get(block)
            elif line.startswith("    ") or line.startswith("Content: "):
                if owner:
                    texts[owner] += line
            elif tag:
                owner = "focus" if tag[1] == "focus" else tag[2].strip()
            elif not line.startswith("Role: "):
                owner = None
        focus = roles(texts.pop("focus", ""))
        matching = [k for k, text in texts.items() if roles(text) & focus]
        choice = matching[0] if matching else None
        return io.BytesIO(json.dumps(answer(body, choice, 0.9 if matching else 0.1)).encode())


class TriggerTest(unittest.TestCase):
    def test_strictly_fewer_than_half_matched_triggers(self):
        self.assertTrue(rescue_triggered(0, 2))
        self.assertTrue(rescue_triggered(1, 3))
        self.assertFalse(rescue_triggered(1, 2))  # Exactly half stays.
        self.assertFalse(rescue_triggered(2, 4))
        self.assertFalse(rescue_triggered(2, 3))

    def test_fan_in_does_not_count_and_recovery_does(self):
        def member(paper, unit, role="core"):
            return {"paper_id": paper, "unit_id": unit, "membership_role": role}

        other = member("alpha", "s0001.p0001")
        fan_in = [other, member("gamma", "p1", "fan_in")]
        # A recovery merge keeps the unit's core role in an established group.
        recovered = [other, member("beta", "s0002.p0001"), member("gamma", "p1")]
        alone = [member("gamma", "p1")]
        self.assertFalse(counts_as_matched(fan_in, "gamma", "p1"))
        self.assertTrue(counts_as_matched(recovered, "gamma", "p1"))
        self.assertFalse(counts_as_matched(alone, "gamma", "p1"))


class SectionSpansTest(unittest.TestCase):
    """Only a move with a matched paragraph colours a section; fan-in and alone do not."""

    def test_only_matched_moves_count(self):
        def para(node, *members):
            return node, {"level": "paragraph", "members": [dict(m) for m in members]}

        def m(paper, unit, role="core"):
            return {"paper_id": paper, "unit_id": unit, "membership_role": role}

        def moved(sub, paragraphs):
            return {
                "paper_id": "g",
                "section_id": "s1",
                "subsection_id": sub,
                "paragraph_ids": paragraphs,
            }

        nodes = [
            ("own", {"level": "section", "members": [m("g", "s1")]}),
            (
                "A",
                {
                    "level": "section",
                    "members": [m("a", "s1")],
                    "subsections": [moved("s1.ss0002", ["s1.ss0002.p1"])],
                },
            ),
            (
                "B",
                {
                    "level": "section",
                    "members": [m("a", "s2")],
                    "subsections": [moved("s1.ss0001", ["s1.ss0001.p1"])],
                },
            ),
            (
                "C",
                {
                    "level": "section",
                    "members": [m("a", "s3")],
                    "subsections": [moved("s1.ss0003", ["s1.ss0003.p1"])],
                },
            ),
            para("p1", m("a", "x"), m("g", "s1.ss0002.p1")),  # mutual match in A
            para("p2", m("a", "y"), m("g", "s1.ss0001.p1", "fan_in")),  # fan-in only in B
            para("p3", m("g", "s1.ss0003.p1")),  # alone in C
        ]
        matched = rescued_matches(nodes)
        self.assertEqual(matched, {("a", "x"), ("g", "s1.ss0002.p1"), ("a", "y")})
        self.assertEqual(section_spans(nodes, matched), {("g", "s1"): ["own", "A"]})
        # A section whose only moves did not match keeps one colour.
        self.assertEqual(
            section_spans(nodes[:4] + nodes[5:], matched - {("g", "s1.ss0002.p1")}), {}
        )


class SubsectionRescueTest(unittest.TestCase):
    run_three = test_pairwise_nodes.PairwiseNodeMatchingTest.run_three

    def run_case(self, gamma, *, rescue=True, fan_in=False):
        jev, _, revision = self.run_three(
            gamma,
            beta_sections=EARLIER,
            alpha_sections=EARLIER,
            jev=KeywordJev(),
            sections_only=False,
            fan_in=fan_in,
            subsection_rescue=rescue,
        )
        self.revision = revision
        self.events = read_events(revision)
        self.snapshot = read_json(revision / "dataset/final_snapshot.json")
        return jev

    def actions(self, name):
        return [e for e in self.events if e["action"] == name]

    def group_of(self, paper, unit):
        return next(
            g
            for g in self.snapshot["groups"] + self.snapshot["singletons"]
            if any((m["paper"], m["unit_id"]) == (paper, unit) for m in g["members"])
        )

    def section_group(self, paper, unit):
        return next(
            g
            for g in self.snapshot["section_groups"]
            if any((m["paper"], m["unit_id"]) == (paper, unit) for m in g["members"])
        )

    def test_a_pick_moves_every_paragraph_and_matches_them_there(self):
        jev = self.run_case([method_with(CAVEATS), COST])
        [checked] = [e for e in self.actions("subsection_rescue_checked") if e["triggered"]]
        method = self.section_group("gamma", "s0001")
        limits = self.section_group("alpha", "s0002")
        self.assertEqual(checked["subsection_id"], "s0001.ss0001")
        self.assertEqual((checked["matched_fraction"], checked["matched_ids"]), (0.0, []))
        self.assertEqual(checked["section_group_id"], method["group_id"])
        # Its own section's group is offered ("stay"), but Limits fits better.
        self.assertIn(method["group_id"], checked["candidate_ids"])
        self.assertEqual(
            (checked["outcome"], checked["target_group_id"]), ("reassigned", limits["group_id"])
        )
        # The subsection was asked as one section-level unit, with a Claude role statement.
        focus = [
            b
            for b in jev.bodies
            if "C1.ss0001" in b["state"].split("Context", 1)[0] and "Section:" in b["state"]
        ]
        self.assertTrue(focus)
        self.assertIn("Gamma adds that a small sample", focus[0]["state"])
        self.assertTrue(checked["role_statement"] and checked["role_attempt_id"])

        # Both paragraphs left their groups (groups of one, so the groups went too).
        removed = self.actions("node_removed")
        self.assertEqual(
            [e["member"]["unit_id"] for e in removed],
            ["s0001.ss0001.p0001", "s0001.ss0001.p0002"],
        )
        [reassigned] = self.actions("subsection_reassigned")
        self.assertEqual(reassigned["node_id"], limits["group_id"])
        self.assertEqual(reassigned["subsection"]["from_group_id"], method["group_id"])

        # Matched again inside Limits: one mutual match with the small-sample group.
        moved = [self.group_of("gamma", u) for u in checked["paragraph_ids"]]
        self.assertEqual({g["parent_group_id"] for g in moved}, {limits["group_id"]})
        self.assertTrue(any({m["paper"] for m in g["members"]} >= {"alpha", "beta"} for g in moved))
        # The section stays in its own group, and its content spans both groups.
        member = next(m for m in method["members"] if m["paper"] == "gamma")
        self.assertEqual(member["spans_group_ids"], [method["group_id"], limits["group_id"]])
        self.assertEqual([s["subsection_id"] for s in limits["subsections"]], ["s0001.ss0001"])
        self.assertEqual(
            self.group_of("gamma", "s0001.p0001")["parent_group_id"], method["group_id"]
        )
        # The viewer contract accepts the export: every paragraph is placed once.
        self.assertEqual(validate_dataset(self.revision / "dataset")["paper_count"], 3)

        # The inspector tells the story from the journal.
        revision = self.revision
        data = trace.load(revision.parents[2], revision.parents[1].name, revision.name)
        rows = {
            r["unit_id"]: r
            for p in data.outline()["papers"]
            if p["paper_id"] == "gamma"
            for s in p["sections"]
            for r in [s, *s["paragraphs"]]
        }
        self.assertEqual(rows["s0001"]["split"], [rows["s0001.ss0001.p0001"]["moved_to"]])
        self.assertIsNone(rows["s0001.p0001"]["moved_to"])
        section = {r["paper_index"]: r for r in data.unit("unit:gamma:s0001")["rounds"]}[3]
        self.assertIn("Subsection ss0001 moved to", section["verdict"])
        moved = data.unit("unit:gamma:s0001.ss0001.p0001")
        texts = [t["text"] for r in moved["rounds"] for t in r["timeline"]]
        self.assertTrue(any("had only 0 of 2 paragraphs matched" in t for t in texts))
        self.assertTrue(any("left" in t and "its subsection moved" in t for t in texts))
        self.assertTrue(moved["rounds"][0]["verdict"].startswith("Its subsection moved"))

    def test_two_subsections_to_one_group_list_it_once(self):
        more = ["says a small sample needs caution.", "repeats that a small sample is thin."]
        own = "explains how closing a valve cuts the water supply."
        self.run_case([("Method", [own], [("Caveats", CAVEATS), ("More", more)]), COST])
        self.assertEqual(len(self.actions("subsection_reassigned")), 2)
        method = self.section_group("gamma", "s0001")
        limits = self.section_group("alpha", "s0002")
        member = next(m for m in method["members"] if m["paper"] == "gamma")
        self.assertEqual(member["spans_group_ids"], [method["group_id"], limits["group_id"]])
        revision = self.revision
        data = trace.load(revision.parents[2], revision.parents[1].name, revision.name)
        rows = {
            r["unit_id"]: r
            for p in data.outline()["papers"]
            if p["paper_id"] == "gamma"
            for r in p["sections"]
        }
        self.assertEqual(len(rows["s0001"]["split"]), 1)
        verdict = {r["paper_index"]: r for r in data.unit("unit:gamma:s0001")["rounds"]}[3]
        self.assertIn("Subsection ss0001 moved", verdict["verdict"])
        self.assertIn("Subsection ss0002 moved", verdict["verdict"])
        # A member of the receiving group reads it as something that joined its group.
        alpha = {r["paper_index"]: r for r in data.unit("unit:alpha:s0002")["rounds"]}[3]
        texts = [t["text"] for t in alpha["timeline"]]
        self.assertTrue(any("'s subsection ss0001 moved into" in t for t in texts))
        self.assertNotIn("Subsection ss0001 moved to", alpha["verdict"])

    def test_replaying_the_events_reproduces_the_graph(self):
        self.run_case([method_with(CAVEATS), COST], fan_in=True)
        graph = read_json(self.revision / "dataset/graph.json")
        replayed = graph_from_events(self.events)
        self.assertEqual(set(replayed.nodes), {n["node_id"] for n in graph["nodes"]})
        for node in graph["nodes"]:
            data = replayed.nodes[node["node_id"]]
            key = [(m["paper_id"], m["unit_id"]) for m in node["members"]]
            self.assertEqual(
                sorted((m["paper_id"], m["unit_id"]) for m in data["members"]), sorted(key)
            )
            self.assertEqual(data.get("subsections"), node.get("subsections"))
            self.assertEqual(data.get("parent_id"), node.get("parent_id"))

    def test_no_pick_leaves_the_graph_unchanged(self):
        quiet = ["describes a quiet room.", "describes a bright window."]
        self.run_case([method_with(quiet), COST])
        [checked] = [e for e in self.actions("subsection_rescue_checked") if e["triggered"]]
        self.assertEqual((checked["outcome"], checked["target_group_id"]), ("no_pick", None))
        for action in ("node_removed", "member_removed", "subsection_reassigned"):
            self.assertEqual(self.actions(action), [])
        without = read_json(self.revision / "dataset/graph.json")
        self.run_case([method_with(quiet), COST], rescue=False)
        self.assertEqual(self.actions("subsection_rescue_checked"), [])
        self.assertEqual(read_json(self.revision / "dataset/graph.json"), without)

    def test_a_mostly_matched_subsection_is_not_asked(self):
        # One of two paragraphs matches the water-supply group: exactly half stays.
        half = ["adds that the water supply stops.", "describes a quiet room."]
        self.run_case([method_with(half, own=()), COST])
        [checked] = [e for e in self.actions("subsection_rescue_checked") if e["paper_index"] == 3]
        self.assertEqual(checked["matched_fraction"], 0.5)
        self.assertFalse(checked["triggered"])
        self.assertNotIn("outcome", checked)

    def test_on_by_default_and_the_flag_restores_the_old_result(self):
        self.run_case([method_with(CAVEATS), COST], rescue=None)
        self.assertEqual(len(self.actions("subsection_reassigned")), 1)
        self.run_case([method_with(CAVEATS), COST], rescue=False)
        self.assertEqual(self.actions("subsection_rescue_checked"), [])
        caveats = self.group_of("gamma", "s0001.ss0001.p0001")
        self.assertEqual(
            caveats["parent_group_id"], self.section_group("gamma", "s0001")["group_id"]
        )

    def test_the_first_paper_is_never_rescued_and_the_second_is(self):
        alpha = EARLIER
        beta = [method_with(CAVEATS), COST]
        jev, _, revision = self.run_three(
            EARLIER,
            alpha_sections=alpha,
            beta_sections=beta,
            jev=KeywordJev(),
            sections_only=False,
        )
        events = read_events(revision)
        checked = [e for e in events if e["action"] == "subsection_rescue_checked"]
        self.assertEqual({e["paper_index"] for e in checked}, {2})
        [beta_check] = checked
        self.assertEqual((beta_check["paper_id"], beta_check["triggered"]), ("beta", True))
        self.assertEqual(beta_check["outcome"], "reassigned")

    def test_a_subsection_stays_when_its_own_section_group_fits_best(self):
        # Alpha's Method holds the same caveats, so beta's caveats fit Method best.
        alpha = [method_with(CAVEATS), *EARLIER[1:]]
        beta = [method_with(CAVEATS), COST]
        jev, _, revision = self.run_three(
            EARLIER, alpha_sections=alpha, beta_sections=beta, jev=KeywordJev(), sections_only=False
        )
        events = read_events(revision)
        [check] = [e for e in events if e["action"] == "subsection_rescue_checked"]
        self.assertEqual((check["outcome"], check["target_group_id"]), ("stayed", None))
        self.assertIn(check["section_group_id"], check["candidate_ids"])
        for action in ("subsection_reassigned", "node_removed", "member_removed"):
            self.assertEqual([e for e in events if e["action"] == action], [])
        # Jev saw the own group without beta's own Method section, which holds the focus.
        asked = [
            b["state"]
            for b in jev.bodies
            if "Caveats" in b["state"].split("Context", 1)[0] and "Candidates" in b["state"]
        ]
        self.assertTrue(asked)
        self.assertTrue(any("Beta explains how closing a valve" in s for s in asked))
        for state in asked:
            candidates = state.split("\nCandidates\n", 1)[1]
            self.assertNotIn("Beta explains how closing a valve", candidates)

    def test_a_move_that_leaves_fewer_paragraphs_grouped_is_reverted(self):
        from unittest.mock import patch

        from pipeline.incremental_graph.runner import IncrementalGraphRunner

        self.run_case([method_with(CAVEATS), COST], rescue=False)
        without = read_json(self.revision / "dataset/graph.json")
        counts = iter([2, 0])  # Two grouped before the move, none after it.
        with patch.object(IncrementalGraphRunner, "_grouped", lambda *_: next(counts)):
            self.run_case([method_with(CAVEATS), COST])
        [checked] = [e for e in self.actions("subsection_rescue_checked") if e["triggered"]]
        self.assertEqual(checked["outcome"], "reassigned")
        [reverted] = self.actions("subsection_rescue_reverted")
        self.assertEqual((reverted["grouped_before"], reverted["grouped_after"]), (2, 0))
        self.assertEqual(reverted["target_group_id"], checked["target_group_id"])
        [unassigned] = self.actions("subsection_unassigned")
        self.assertEqual(unassigned["subsection_id"], "s0001.ss0001")
        # Every paragraph is back where it was without rescue, in the same groups.
        graph = read_json(self.revision / "dataset/graph.json")

        def placement(saved):
            return {
                (m["paper_id"], m["unit_id"]): node["node_id"]
                for node in saved["nodes"]
                for m in node["members"]
            }

        self.assertEqual(placement(graph), placement(without))
        self.assertFalse(any(node.get("subsections") for node in graph["nodes"]))
        # The journal still replays to the same graph, and the export is valid.
        replayed = graph_from_events(self.events)
        self.assertEqual(set(replayed.nodes), {n["node_id"] for n in graph["nodes"]})
        self.assertEqual(validate_dataset(self.revision / "dataset")["paper_count"], 3)
        moved = self.group_of("gamma", "s0001.ss0001.p0001")
        self.assertEqual(moved["parent_group_id"], self.section_group("gamma", "s0001")["group_id"])

    def test_saved_runs_without_the_setting_load_with_it_off(self):
        older = RunState.runs_before_fan_in_check({"config": {"fan_in": True}})["config"]
        self.assertEqual(older["subsection_rescue"], False)
        self.assertEqual(
            (older["rescue_stay_option"], older["rescue_keep_if_helps"]), (False, False)
        )
        newer = {"config": {"subsection_rescue": True}}
        self.assertTrue(RunState.runs_before_fan_in_check(newer)["config"]["subsection_rescue"])


if __name__ == "__main__":
    unittest.main()
