"""Post-generated roles for section groups made shared only by subsection rescue."""

import tempfile
import unittest
from pathlib import Path

from pipeline.files import write_json
from pipeline.viewer.post_roles import apply_post_roles, post_roles_path, rescue_shared_groups


def section_group(group_id, papers, subsections=()):
    return {
        "group_id": group_id,
        "role_statement": f"Role of {group_id}.",
        "parent_group_id": None,
        "members": [
            {
                "paper": p,
                "unit_id": "s1",
                "section_id": "s1",
                "tag": "t",
                "unit_type": "section",
                "ordinal": 1,
            }
            for p in papers
        ],
        **({"subsections": [{"paper": p} for p in subsections]} if subsections else {}),
    }


class PostRolesTest(unittest.TestCase):
    def snapshot(self):
        return {
            "section_groups": [
                section_group("lone-rescued", ["a"], ["b"]),
                section_group("lone-own-subsection", ["a"], ["a"]),
                section_group("shared", ["a", "b"], ["c"]),
                section_group("lone", ["c"]),
            ]
        }

    def test_finds_only_groups_made_shared_by_another_papers_subsection(self):
        self.assertEqual(
            [g["group_id"] for g in rescue_shared_groups(self.snapshot())], ["lone-rescued"]
        )

    def test_overlay_replaces_only_post_generated_roles_and_keeps_the_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            dataset = Path(tmp) / "dataset"
            dataset.mkdir()
            snapshot = self.snapshot()
            self.assertIs(apply_post_roles(snapshot, dataset), snapshot)  # Nothing to apply.
            write_json(
                post_roles_path(dataset),
                {"groups": {"lone-rescued": {"role_statement": "Shared post role."}}},
            )
            applied = apply_post_roles(snapshot, dataset)
            roles = {g["group_id"]: g["role_statement"] for g in applied["section_groups"]}
            self.assertEqual(roles["lone-rescued"], "Shared post role.")
            self.assertEqual(roles["shared"], "Role of shared.")
            self.assertEqual(
                snapshot["section_groups"][0]["role_statement"], "Role of lone-rescued."
            )
            self.assertEqual(
                post_roles_path(dataset), Path(tmp) / "post" / "rescue-group-roles.json"
            )
