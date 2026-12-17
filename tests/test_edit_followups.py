"""Global edits: a deterministic preview with no provider call, then exactly those calls."""

import json
import unittest
from unittest.mock import patch

import test_edits
from test_edits import EditFixture

from pipeline.edits import followups
from pipeline.edits.log import new_edit, read


class FakeClaude:
    """Records every group-role request and answers with a fixed role."""

    def __init__(self):
        self.calls = []
        self.messages = self

    def create(self, **request):
        self.calls.append(request)
        body = {"role_statement": "Fresh group role."}

        class Response:
            def model_dump(self, mode=None):
                return {
                    "content": [{"type": "text", "text": json.dumps(body)}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }

        return Response()


class FakeJev:
    """Answers each yes/no with the next score."""

    def __init__(self, *scores):
        self.scores, self.bodies = list(scores), []

    def __call__(self, body):
        self.bodies.append(body)
        return {"answers": {"fits": {"type": "noul", "noul": self.scores.pop(0)}}}


def refuse(*_, **__):
    raise AssertionError("A preview called a provider")


class GlobalEditTest(EditFixture):
    def global_edit(self, kind, **fields):
        return new_edit("Kanishk Tantia", kind, scope="global", **fields)

    def test_a_preview_calls_no_provider_and_is_the_same_every_time(self):
        shared = self.shared_paragraph_group()
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        edit = self.global_edit(
            "move_paragraph",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            new_group_parent=shared["parent_group_id"],
        )
        with (
            patch("anthropic.Anthropic", side_effect=refuse),
            patch("pipeline.providers.jev.urlopen", side_effect=refuse),
        ):
            first = followups.preview(self.run_dir, self.revision.name, edit)
            again = followups.preview(
                self.run_dir,
                self.revision.name,
                self.global_edit(
                    "move_paragraph",
                    paper_id="gamma",
                    unit_id=gamma["unit_id"],
                    new_group_parent=shared["parent_group_id"],
                ),
            )
        self.assertEqual(first, again)  # A new edit ID and time do not change the plan.
        # The group it left still has two members, so its role is refreshed; the new
        # group of one shows gamma's own role and needs no call.
        self.assertEqual(
            [(c["provider"], c["kind"], c["group_id"]) for c in first["calls"]],
            [("claude", "group_role_refresh", shared["group_id"])],
        )
        self.assertEqual(first["estimate"]["calls"], 1)
        self.assertGreater(first["estimate"]["usd"], 0)
        self.assertEqual(read(self.run_dir), [])  # A preview logs nothing.

    def test_accept_makes_exactly_the_previewed_calls_and_only_suggests(self):
        shared = self.shared_paragraph_group()
        edit = self.global_edit("group_role", group_id=shared["group_id"], role_statement="New.")
        plan = followups.preview(self.run_dir, self.revision.name, edit)
        self.assertEqual(
            [c["units"] for c in plan["calls"]],
            [[f"{m['paper']}:{m['unit_id']}"] for m in shared["members"]],
        )
        jev, claude = FakeJev(0.9, 0.2, 0.8), FakeClaude()
        record = followups.accept(
            self.run_dir,
            self.revision.name,
            edit,
            plan["plan_hash"],
            claude=claude,
            jev_choose=jev,
        )
        self.assertEqual(len(jev.bodies), len(plan["calls"]))
        self.assertEqual(claude.calls, [])
        self.assertEqual([s["fits"] for s in record["suggestions"]], [True, False, True])
        # The edit is logged; the suggestion is not applied until the expert accepts it.
        self.assertEqual([e.edit_id for e in read(self.run_dir)], [edit.edit_id])
        misfit = record["suggestions"][1]
        decided = followups.decide(
            self.run_dir, self.revision.name, "Kanishk Tantia", edit.edit_id, misfit["id"], True
        )
        self.assertTrue(decided["decisions"][misfit["id"]]["accepted"])
        moved = read(self.run_dir)[-1]
        self.assertEqual(
            (moved.kind, f"{moved.paper_id}:{moved.unit_id}"), ("move_paragraph", misfit["unit"])
        )
        edited = self.rebuilt()
        alone = self.group_of(edited, *misfit["unit"].split(":", 1))
        self.assertEqual(len(alone["members"]), 1)
        with self.assertRaises(ValueError):
            followups.decide(
                self.run_dir, self.revision.name, "K", edit.edit_id, misfit["id"], True
            )

    def test_a_stale_plan_is_refused(self):
        shared = self.shared_paragraph_group()
        edit = self.global_edit("group_role", group_id=shared["group_id"], role_statement="New.")
        plan = followups.preview(self.run_dir, self.revision.name, edit)
        self.edit("group_role", group_id=shared["group_id"], role_statement="Someone else's.")
        with self.assertRaises(followups.StalePlan):
            followups.accept(
                self.run_dir,
                self.revision.name,
                edit,
                plan["plan_hash"],
                claude=FakeClaude(),
                jev_choose=FakeJev(),
            )

    def test_locked_items_are_listed_and_not_called(self):
        shared = self.shared_paragraph_group()
        gamma = next(m for m in shared["members"] if m["paper"] == "gamma")
        # An expert placed gamma's paragraph: a later role re-check leaves it alone.
        self.edit(
            "move_paragraph",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            new_group_parent=shared["parent_group_id"],
        )
        self.edit(
            "move_paragraph",
            paper_id="gamma",
            unit_id=gamma["unit_id"],
            target_group_id=shared["group_id"],
        )
        self.edit("group_role", group_id=shared["group_id"], role_statement="Expert role.")
        plan = followups.preview(
            self.run_dir,
            self.revision.name,
            self.global_edit(
                "group_role", group_id=shared["group_id"], role_statement="Newer role."
            ),
        )
        self.assertEqual(
            plan["locked"]["units"],
            [{"unit": f"gamma:{gamma['unit_id']}", "why": "placed by an expert"}],
        )
        self.assertNotIn(
            f"gamma:{gamma['unit_id']}", [u for c in plan["calls"] for u in c["units"]]
        )


class GlobalEditServerTest(EditFixture):
    serve = test_edits.EditServerTest.serve
    post = test_edits.EditServerTest.post

    def test_the_inspector_previews_then_accepts_only_the_previewed_plan(self):
        from urllib.error import HTTPError

        base, edits = self.serve()
        shared = self.shared_paragraph_group()
        body = {
            "author": "Kanishk Tantia",
            "kind": "group_role",
            "group_id": shared["group_id"],
            "role_statement": "Served global role.",
            "scope": "global",
        }
        with patch("pipeline.providers.jev.urlopen", side_effect=refuse):
            plan = self.post(base + edits + "/preview", body)
        self.assertEqual(plan["estimate"]["calls"], len(shared["members"]))
        self.assertEqual(read(self.run_dir), [])
        with self.assertRaises(HTTPError) as stale:
            self.post(base + edits, {**body, "plan_hash": "0" * 16})
        self.assertEqual(stale.exception.code, 400)
        self.assertIn("preview again", json.load(stale.exception)["error"])
        self.assertEqual(read(self.run_dir), [])


if __name__ == "__main__":
    unittest.main()
