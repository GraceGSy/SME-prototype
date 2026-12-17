"""The append-only edit log: one JSON line per edit, one file per author.

Edits live in ``runs/<run>/edits/<author>.jsonl``. Nothing is ever rewritten: an undo is
a new line naming the edit it reverses. Reading merges every author's file in time order.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

EDITS_DIR = "edits"
Kind = Literal["group_role", "unit_role", "move_paragraph", "move_section", "undo"]


class Edit(BaseModel):
    """One expert change. Which fields are required depends on ``kind``:

    - ``group_role``: ``group_id``, ``role_statement``
    - ``unit_role``: ``paper_id``, ``unit_id`` (a section or paragraph), ``role_statement``
    - ``move_paragraph`` / ``move_section``: ``paper_id``, ``unit_id``, and either
      ``target_group_id`` (an existing group) or ``new_group_parent`` (start a new group:
      for a paragraph, the section group to put it under; for a section, ``"root"``)
    - ``undo``: ``undoes`` (an earlier edit's ``edit_id``)
    """

    model_config = ConfigDict(extra="forbid")

    edit_id: str
    author: str
    time: str
    kind: Kind
    note: str = ""
    # Local: change only this thing. Global: also propose follow-ups (followups.py), priced
    # first and run only when the expert confirms; their answers are never applied on their own.
    scope: Literal["local", "global"] = "local"
    group_id: str | None = None
    paper_id: str | None = None
    unit_id: str | None = None
    role_statement: str | None = None
    target_group_id: str | None = None
    new_group_parent: str | None = None
    undoes: str | None = None

    @model_validator(mode="after")
    def required_fields(self) -> "Edit":
        need = {
            "group_role": ["group_id", "role_statement"],
            "unit_role": ["paper_id", "unit_id", "role_statement"],
            "move_paragraph": ["paper_id", "unit_id"],
            "move_section": ["paper_id", "unit_id"],
            "undo": ["undoes"],
        }[self.kind]
        missing = [name for name in need if not getattr(self, name)]
        if missing:
            raise ValueError(f"A {self.kind} edit needs {', '.join(missing)}")
        if self.kind.startswith("move_") and (self.target_group_id is None) == (
            self.new_group_parent is None
        ):
            raise ValueError("A move needs exactly one of target_group_id or new_group_parent")
        if self.role_statement is not None and not self.role_statement.strip():
            raise ValueError("A role statement cannot be empty")
        return self


def new_edit(author: str, kind: str, **fields) -> Edit:
    """A new edit with a fresh ID and the current UTC time."""
    now = datetime.now(timezone.utc)
    return Edit(
        edit_id=f"edit-{now.strftime('%Y%m%dT%H%M%S%f')}-{uuid.uuid4().hex[:6]}",
        author=author,
        time=now.isoformat(timespec="microseconds"),
        kind=kind,
        **fields,
    )


def author_file(run_dir: Path, author: str) -> Path:
    slug = re.sub(r"[^a-z0-9_-]+", "-", author.strip().lower()).strip("-")
    if not slug:
        raise ValueError("An author name is required")
    return run_dir / EDITS_DIR / f"{slug}.jsonl"


def append(run_dir: Path, edit: Edit) -> Path:
    """Add one edit to its author's file; earlier lines are never touched."""
    path = author_file(run_dir, edit.author)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(edit.model_dump_json(exclude_none=True) + "\n")
    return path


def read(run_dir: Path) -> list[Edit]:
    """Every author's edits, in time order; an author's own file order breaks ties."""
    edits = []
    for path in sorted((run_dir / EDITS_DIR).glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                edits.append(Edit.model_validate(json.loads(line)))
    return sorted(edits, key=lambda edit: edit.time)  # A stable sort keeps file order.


def effective(edits: list[Edit]) -> list[Edit]:
    """The edits that still count: undo lines and the edits they undo drop out."""
    undone = {edit.undoes for edit in edits if edit.kind == "undo"}
    return [edit for edit in edits if edit.kind != "undo" and edit.edit_id not in undone]
