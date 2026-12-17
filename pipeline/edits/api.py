"""What the local Run inspector reads and sends for expert edits.

Kept apart from the HTTP server: ``state`` describes the edits and the groups an edit can
target, ``submit`` checks, logs and rebuilds. Both work on one run directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..files import read_json
from .log import Edit, append, effective, new_edit, read
from .replay import EDITED_DIR, check, rebuild

# Fields a client may set; author, time and ID are filled in here.
CLIENT_FIELDS = {
    "kind",
    "note",
    "group_id",
    "paper_id",
    "unit_id",
    "role_statement",
    "target_group_id",
    "new_group_parent",
    "undoes",
}


def edited_revision(revision: str) -> str:
    return f"edited-{revision}"


def state(run_dir: Path, revision: str) -> dict[str, Any]:
    """The logged edits and the groups as they stand after them (or in the run)."""
    edits = read(run_dir)
    in_effect = {edit.edit_id for edit in effective(edits)}
    edited = run_dir / EDITED_DIR / revision / "dataset" / "graph.json"
    graph = read_json(
        edited if edited.is_file() else run_dir / "revisions" / revision / "dataset" / "graph.json"
    )
    groups = [
        {
            "id": node["node_id"],
            "level": node["level"],
            "parent_id": node.get("parent_id"),
            "role_statement": node.get("role_statement", ""),
            "members": [f"{m['paper_id']}:{m['unit_id']}" for m in node["members"]],
        }
        for node in graph["nodes"]
    ]
    return {
        "edits": [
            {
                **json.loads(edit.model_dump_json(exclude_none=True)),
                "in_effect": edit.edit_id in in_effect,
            }
            for edit in edits
        ],
        "groups": groups,
        "edited_revision": edited_revision(revision) if edited.is_file() else None,
    }


def submit(run_dir: Path, revision: str, author: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Check one edit against the run, log it, and rebuild the edited result."""
    unknown = set(payload) - CLIENT_FIELDS
    if unknown:
        raise ValueError(f"Unknown edit fields: {sorted(unknown)}")
    fields = {k: v for k, v in payload.items() if v not in (None, "")}
    kind = fields.pop("kind", None)
    edit: Edit = new_edit(author, kind, **fields)
    check(run_dir, edit, revision)
    append(run_dir, edit)
    rebuild(run_dir, revision)
    return {"logged": edit.edit_id, "edited_revision": edited_revision(revision)}
