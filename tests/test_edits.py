"""Expert edits: an append-only log replayed onto a finished run, exported separately."""

import hashlib
import unittest
from pathlib import Path

import test_pairwise_nodes
from test_subsection_rescue import EARLIER, KeywordJev

from pipeline.edits.log import append, effective, new_edit, read
from pipeline.edits.replay import EditError, check, rebuild
from pipeline.files import read_json
from pipeline.incremental_graph.graph import graph_from_events
from pipeline.incremental_graph.journal_files import read_events
from pipeline.viewer.package import validate_dataset


def tree_hash(path: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(path.rglob("*")):
        if file.is_file():
            digest.update(str(file.relative_to(path)).encode() + file.read_bytes())
    return digest.hexdigest()


class EditFixture(unittest.TestCase):
    """A finished three-paper run with paragraphs, and helpers to edit it."""

    run_three = test_pairwise_nodes.PairwiseNodeMatchingTest.run_three

    def setUp(self):
        _, _, revision = self.run_three(
            EARLIER,
            beta_sections=EARLIER,
            alpha_sections=EARLIER,
            jev=KeywordJev(),
            sections_only=False,
            subsection_rescue=False,
        )
        self.run_dir = revision.parents[1]
        self.original = tree_hash(revision)
        self.revision = revision
        self.base = read_json(revision / "dataset/final_snapshot.json")

    # Helpers -------------------------------------------------------------------------

    def edit(self, kind, **fields):
        edit = new_edit("Kanishk Tantia", kind, **fields)
        check(self.run_dir, edit)
        append(self.run_dir, edit)
        return edit

    def rebuilt(self):
        out = rebuild(self.run_dir)
        self.assertEqual(tree_hash(self.revision), self.original)  # The run never changes.
        validate_dataset(out / "dataset")
        self.out = out
        return read_json(out / "dataset/final_snapshot.json")

    @staticmethod
    def group_of(snapshot, paper, unit):
        return next(
            g
            for g in snapshot["groups"] + snapshot["singletons"] + snapshot["section_groups"]
            if any((m["paper"], m["unit_id"]) == (paper, unit) for m in g["members"])
        )

    def shared_paragraph_group(self, snapshot=None):
        snapshot = snapshot or self.base
        return next(g for g in snapshot["groups"] if len({m["paper"] for m in g["members"]}) == 3)


class EditsTest(EditFixture):
    def test_the_log_is_append_only_and_one_file_per_author(self):
        group = self.shared_paragraph_group()
        first = self.edit("group_role", group_id=group["group_id"], role_statement="First.")
        undo = self.edit("undo", undoes=first.edit_id)
        logged = read(self.run_dir)
        self.assertEqual([e.edit_id for e in logged], [first.edit_id, undo.edit_id])
        self.assertEqual(effective(logged), [])
        self.assertEqual(
            [p.name for p in (self.run_dir / "edits").iterdir()], ["kanishk-tantia.jsonl"]
        )

    def test_rewriting_a_group_role_is_local_and_locked(self):
        group = self.shared_paragraph_group()
        edit = self.edit("group_role", group_id=group["group_id"], role_statement="Expert role.")
        edited = self.rebuilt()
        after = next(g for g in edited["groups"] if g["group_id"] == group["group_id"])
        self.assertEqual(after["role_statement"], "Expert role.")
        self.assertEqual(after["members"], group["members"])
        self.assertEqual(
            read_json(self.out / "locks.json")["group_roles"], {group["group_id"]: edit.edit_id}
        )

    def test_rewriting_a_unit_role_is_local_to_the_unit(self):
        shared = self.shared_paragraph_group()
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        self.edit(
            "unit_role",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            role_statement="Expert unit role.",
        )
        edited = self.rebuilt()
        group = self.group_of(edited, "gamma", gamma["unit_id"])
        tags = {m["paper"]: m["tag"] for m in group["members"]}
        self.assertEqual(tags["gamma"], "Expert unit role.")
        self.assertEqual(group["role_statement"], shared["role_statement"])  # Local: unchanged.
        units = read_json(self.out / "locks.json")["unit_roles"]
        self.assertEqual(list(units), [f"gamma:{gamma['unit_id']}"])

    def test_moving_a_paragraph_into_a_group_leaves_a_group_of_one_behind(self):
        shared = self.shared_paragraph_group()
        alpha = next(m for m in shared["members"] if m["paper"] == "alpha")
        # Move gamma's paragraph out of the three-paper group into a new group of its own,
        # then move beta's paragraph to join it.
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        first = self.edit(
            "move_paragraph",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            new_group_parent=shared["parent_group_id"],
        )
        edited = self.rebuilt()
        alone = self.group_of(edited, "gamma", gamma["unit_id"])
        self.assertEqual([m["paper"] for m in alone["members"]], ["gamma"])
        self.assertEqual(alone["role_statement"], gamma["tag"])
        rest = next(g for g in edited["groups"] if g["group_id"] == shared["group_id"])
        self.assertEqual({m["paper"] for m in rest["members"]}, {"alpha", "beta"})
        beta = next(m for m in shared["members"] if m["paper"] == "beta")
        self.edit(
            "move_paragraph",
            paper_id="beta",
            unit_id=beta["unit_id"],
            target_group_id=alone["group_id"],
        )
        edited = self.rebuilt()
        joined = self.group_of(edited, "beta", beta["unit_id"])
        self.assertEqual(joined["group_id"], alone["group_id"])
        self.assertEqual({m["paper"] for m in joined["members"]}, {"beta", "gamma"})
        # The group left with alpha alone shows alpha's own role.
        left = self.group_of(edited, "alpha", alpha["unit_id"])
        self.assertEqual(left["role_statement"], left["members"][0]["tag"])
        events = read_events(self.out)
        applied = [e for e in events if e["action"] == "expert_edit_applied"]
        self.assertEqual([e["edit"]["edit_id"] for e in applied][:1], [first.edit_id])
        self.assertFalse(applied[0]["cross_section"])
        # The edited journal replays to the edited graph.
        graph = read_json(self.out / "dataset/graph.json")
        replayed = graph_from_events(events)
        self.assertEqual(set(replayed.nodes), {n["node_id"] for n in graph["nodes"]})
        locks = read_json(self.out / "locks.json")["placements"]
        self.assertEqual(set(locks), {f"gamma:{gamma['unit_id']}", f"beta:{beta['unit_id']}"})

    def test_a_paragraph_may_move_under_another_section_group(self):
        shared = self.shared_paragraph_group()
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        other_section = next(
            g for g in self.base["section_groups"] if g["group_id"] != shared["parent_group_id"]
        )
        self.edit(
            "move_paragraph",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            new_group_parent=other_section["group_id"],
        )
        edited = self.rebuilt()
        moved = self.group_of(edited, "gamma", gamma["unit_id"])
        self.assertEqual(moved["parent_group_id"], other_section["group_id"])
        [applied] = [e for e in read_events(self.out) if e["action"] == "expert_edit_applied"]
        self.assertTrue(applied["cross_section"])

    def test_moving_a_section_takes_its_paragraphs_out_of_their_groups(self):
        method = self.group_of(self.base, "gamma", "s0001")
        limits = next(
            g
            for g in self.base["section_groups"]
            if g["group_id"] != method["group_id"] and len(g["members"]) == 3
        )
        paragraph = next(
            m
            for g in self.base["groups"]
            for m in g["members"]
            if m["paper"] == "gamma" and m["section_id"] == "s0001"
        )
        self.edit(
            "move_section", paper_id="gamma", unit_id="s0001", target_group_id=limits["group_id"]
        )
        edited = self.rebuilt()
        self.assertEqual(self.group_of(edited, "gamma", "s0001")["group_id"], limits["group_id"])
        moved = self.group_of(edited, "gamma", paragraph["unit_id"])
        self.assertEqual(moved["parent_group_id"], limits["group_id"])
        self.assertEqual([m["paper"] for m in moved["members"]], ["gamma"])

    def test_undo_restores_the_earlier_result(self):
        shared = self.shared_paragraph_group()
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        move = self.edit(
            "move_paragraph",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            new_group_parent=shared["parent_group_id"],
        )
        self.edit("undo", undoes=move.edit_id)
        edited = self.rebuilt()
        self.assertEqual(
            self.group_of(edited, "gamma", gamma["unit_id"])["group_id"], shared["group_id"]
        )
        self.assertEqual(read_json(self.out / "edits.json")["applied"], [])

    def test_impossible_edits_are_refused_before_they_are_logged(self):
        shared = self.shared_paragraph_group()
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        with self.assertRaises(EditError):
            self.edit(
                "move_paragraph",
                paper_id="gamma",
                unit_id=gamma["unit_id"],
                target_group_id=shared["group_id"],
            )
        with self.assertRaises(EditError):
            self.edit("group_role", group_id="paragraph-group-missing", role_statement="x")
        with self.assertRaises(EditError):
            self.edit("undo", undoes="edit-missing")
        self.assertEqual(read(self.run_dir), [])


if __name__ == "__main__":
    unittest.main()


class EditServerTest(EditFixture):
    """The local inspector's edit endpoints, over HTTP."""

    def serve(self):
        import threading
        from http.server import ThreadingHTTPServer

        from pipeline.viewer.server import RunCatalog, handler_for

        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(RunCatalog(self.run_dir.parent)))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        run = self.run_dir.name
        return f"http://127.0.0.1:{server.server_port}", f"/trace/{run}/{self.revision.name}/edits"

    def post(self, url, body, origin=None):
        import json
        from urllib.request import Request, urlopen

        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        request = Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
        with urlopen(request) as response:
            return json.load(response)

    def test_an_edit_posted_from_the_inspector_is_logged_rebuilt_and_served(self):
        import json
        from urllib.error import HTTPError
        from urllib.request import urlopen

        base, edits = self.serve()
        with urlopen(base + edits) as response:
            state = json.load(response)
        self.assertEqual((state["edits"], state["edited_revision"]), ([], None))
        shared = self.shared_paragraph_group()
        body = {
            "author": "Kanishk Tantia",
            "kind": "group_role",
            "group_id": shared["group_id"],
            "role_statement": "Served role.",
        }
        with self.assertRaises(HTTPError) as refused:
            self.post(base + edits, body, origin="http://elsewhere.example")
        self.assertEqual(refused.exception.code, 403)
        with self.assertRaises(HTTPError) as anonymous:
            self.post(base + edits, {**body, "author": ""})
        self.assertEqual(anonymous.exception.code, 400)
        reply = self.post(base + edits, body)
        edited = reply["edited_revision"]
        self.assertEqual(edited, "edited-" + self.revision.name)
        # The viewer lists the edited result before the run, so "latest" is still the run.
        with urlopen(base + "/local.json") as response:
            [entry] = [e for e in json.load(response) if e["id"] == self.run_dir.name]
        self.assertEqual(entry["revisions"], [edited, self.revision.name])
        run = self.run_dir.name
        with urlopen(f"{base}/runs/{run}/{edited}/final_snapshot.json") as response:
            snapshot = json.load(response)
        after = next(g for g in snapshot["groups"] if g["group_id"] == shared["group_id"])
        self.assertEqual(after["role_statement"], "Served role.")
        with urlopen(f"{base}/runs/{run}/{self.revision.name}/final_snapshot.json") as response:
            original = json.load(response)
        before = next(g for g in original["groups"] if g["group_id"] == shared["group_id"])
        self.assertEqual(before["role_statement"], shared["role_statement"])
        # A bad edit is refused with a reason and not logged.
        with self.assertRaises(HTTPError) as bad:
            self.post(base + edits, {**body, "group_id": "paragraph-group-missing"})
        self.assertEqual(bad.exception.code, 400)
        self.assertIn("Unknown group", json.load(bad.exception)["error"])
        self.assertEqual(len(read(self.run_dir)), 1)
