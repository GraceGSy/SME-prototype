"""What the local Run inspector reads and sends for expert edits.

Kept apart from the HTTP server: ``state`` describes the edits and the groups an edit can
target, ``submit`` checks, logs and rebuilds. Both work on one run directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..files import read_json
from . import followups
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
    "scope",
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
        "followups": followups.stored(run_dir),
        "edited_revision": edited_revision(revision) if edited.is_file() else None,
    }


def _edit(author: str, payload: dict[str, Any]) -> Edit:
    unknown = set(payload) - CLIENT_FIELDS
    if unknown:
        raise ValueError(f"Unknown edit fields: {sorted(unknown)}")
    fields = {k: v for k, v in payload.items() if v not in (None, "")}
    kind = fields.pop("kind", None)
    return new_edit(author, kind, **fields)


def preview(run_dir: Path, revision: str, author: str, payload: dict[str, Any]) -> dict[str, Any]:
    """A global edit's plan: its calls, what they could change, and their price. No call."""
    return followups.preview(run_dir, revision, _edit(author, {**payload, "scope": "global"}))


def submit(
    run_dir: Path, revision: str, author: str, payload: dict[str, Any], plan_hash: str = ""
) -> dict[str, Any]:
    """Log one edit and rebuild. A global edit runs only the previewed plan, by its hash."""
    edit = _edit(author, payload)
    if edit.scope == "global":
        if edit.kind == "undo":
            raise ValueError("An undo is local")
        record = followups.accept(run_dir, revision, edit, plan_hash)
        return {"logged": edit.edit_id, "edited_revision": edited_revision(revision), **record}
    check(run_dir, edit, revision)
    append(run_dir, edit)
    rebuild(run_dir, revision)
    return {"logged": edit.edit_id, "edited_revision": edited_revision(revision)}


def decide(
    run_dir: Path, revision: str, author: str, edit_id: str, suggestion_id: str, accept: bool
) -> dict[str, Any]:
    """Accept or reject one suggestion of a global edit."""
    return followups.decide(run_dir, revision, author, edit_id, suggestion_id, accept)
