"""Replay expert edits onto a finished run and export the edited result.

The base is the run's final graph (``dataset/graph.json``) and its frozen inputs. Edits
are applied in log order with the pipeline's own graph operations, so every change shows
up as ordinary journal events (plus one ``expert_edit_applied`` per edit) after the run's
own events. The result is written to ``runs/<run>/edited/<revision>/`` and the run is left
as it was. No model is called: roles of groups an edit changes are kept as they were,
except a group left with one member, which takes that member's own role.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ..files import read_json, write_json
from ..incremental_graph.export import export_revision
from ..incremental_graph.graph import RoleGraph
from ..incremental_graph.input_data import load_manifest
from ..incremental_graph.journal import RevisionJournal
from ..incremental_graph.journal_files import read_events
from ..incremental_graph.models import Paper
from .log import Edit, effective, read

EDITED_DIR = "edited"


class EditError(ValueError):
    """An edit that cannot apply to the graph as it stands."""


class EditedRun:
    """A run's final graph and papers, ready to take edits."""

    def __init__(self, run_dir: Path, out_dir: Path, revision: str | None = None):
        run_dir = run_dir.resolve()
        state = read_json(run_dir / "run.json")
        self.revision = revision or state["current_revision"]
        source = run_dir / "revisions" / self.revision
        _, self.papers = load_manifest(run_dir / "inputs" / self.revision / "manifest.yaml")
        self.journal = RevisionJournal(out_dir)
        # The edited journal starts with the run's own events, so its history is complete.
        events = read_events(source)
        if self.journal.event_path.exists():
            self.journal.event_path.unlink()
        for event in events:
            self.journal.events.append(event)
            RevisionJournal._append(self.journal.event_path, event)
        self.graph = RoleGraph(self.journal)
        saved = read_json(source / "dataset" / "graph.json")
        self.graph.paper_order = list(saved["paper_order"])
        for node in saved["nodes"]:
            attrs = {k: v for k, v in node.items() if k != "node_id"}
            self.graph.graph.add_node(node["node_id"], **attrs)
        for edge in saved["edges"]:
            attrs = {k: v for k, v in edge.items() if k not in ("source", "target", "key")}
            self.graph.graph.add_edge(edge["source"], edge["target"], key=edge["key"], **attrs)
        # Roles post-generated for groups made shared by rescue are part of the base.
        post = source / "post" / "rescue-group-roles.json"
        if post.is_file():
            for node_id, entry in read_json(post)["groups"].items():
                if node_id in self.graph.graph:
                    self._set_role(node_id, entry["role_statement"], "post_generated")
        self.locks: dict[str, Any] = {"placements": {}, "group_roles": {}, "unit_roles": {}}

    # Lookups -------------------------------------------------------------------------

    def paper(self, paper_id: str) -> Paper:
        try:
            return next(p for p in self.papers if p.paper_id == paper_id)
        except StopIteration:
            raise EditError(f"Unknown paper {paper_id}") from None

    def paper_index(self, paper_id: str) -> int:
        return self.graph.paper_order.index(paper_id) + 1

    def section(self, paper_id: str, section_id: str):
        try:
            return next(s for s in self.paper(paper_id).sections if s.id == section_id)
        except StopIteration:
            raise EditError(f"Unknown section {paper_id}:{section_id}") from None

    def paragraph(self, paper_id: str, unit_id: str):
        for section in self.paper(paper_id).sections:
            for paragraph in section.paragraphs:
                if paragraph.id == unit_id:
                    return section, paragraph
        raise EditError(f"Unknown paragraph {paper_id}:{unit_id}")

    def home(self, paper_id: str, unit_id: str, level: str) -> str:
        """The group a unit sits in now."""
        for node_id, data in self.graph.nodes(level):
            if any((m["paper_id"], m["unit_id"]) == (paper_id, unit_id) for m in data["members"]):
                return node_id
        raise EditError(f"{paper_id}:{unit_id} is in no {level} group")

    def group(self, group_id: str, level: str) -> dict[str, Any]:
        if group_id not in self.graph.graph:
            raise EditError(f"Unknown group {group_id}")
        data = self.graph.graph.nodes[group_id]
        if data["level"] != level:
            raise EditError(f"{group_id} is a {data['level']} group, not a {level} group")
        return data

    # Edits ---------------------------------------------------------------------------

    def apply(self, edit: Edit) -> dict[str, Any]:
        """Apply one edit; return what it did (for a move: the groups it left and joined)."""
        handler = {
            "group_role": self._group_role,
            "unit_role": self._unit_role,
            "move_paragraph": self._move_paragraph,
            "move_section": self._move_section,
        }[edit.kind]
        details = handler(edit) or {}
        index = self.paper_index(edit.paper_id) if edit.paper_id else len(self.graph.paper_order)
        self.journal.event(
            "expert_edit_applied",
            paper_index=index,
            edit=edit.model_dump(exclude_none=True),
            **details,
        )
        return details

    def _group_role(self, edit: Edit) -> None:
        if edit.group_id not in self.graph.graph:
            raise EditError(f"Unknown group {edit.group_id}")
        self._set_role(edit.group_id, edit.role_statement, "expert")
        self.locks["group_roles"][edit.group_id] = edit.edit_id

    def _unit_role(self, edit: Edit) -> None:
        sections = {s.id: s for s in self.paper(edit.paper_id).sections}
        if edit.unit_id in sections:
            unit, level = sections[edit.unit_id], "section"
        else:
            unit, level = self.paragraph(edit.paper_id, edit.unit_id)[1], "paragraph"
        unit.role_statement = edit.role_statement.strip()
        # A group of one shows its member's role.
        node_id = self.home(edit.paper_id, edit.unit_id, level)
        if len(self.graph.graph.nodes[node_id]["members"]) == 1:
            self._set_role(node_id, unit.role_statement, "edit_singleton")
        self.locks["unit_roles"][f"{edit.paper_id}:{edit.unit_id}"] = edit.edit_id

    def _move_paragraph(self, edit: Edit) -> dict[str, Any]:
        section, paragraph = self.paragraph(edit.paper_id, edit.unit_id)
        source = self.home(edit.paper_id, edit.unit_id, "paragraph")
        if edit.target_group_id == source:
            raise EditError(f"{edit.unit_id} is already in {source}")
        parent = (
            self.group(edit.target_group_id, "paragraph")["parent_id"]
            if edit.target_group_id
            else edit.new_group_parent
        )
        self.group(parent, "section")
        member = self._take_out(source, edit.paper_id, edit.unit_id, "paragraph")
        node_id = self._put_in(edit, member, parent, "paragraph")
        own_section_group = self.home(edit.paper_id, section.id, "section")
        self.locks["placements"][f"{edit.paper_id}:{edit.unit_id}"] = edit.edit_id
        return {
            "from_group_id": source,
            "to_group_id": node_id,
            # The pipeline matches paragraphs only inside their section's group.
            "cross_section": parent != own_section_group,
        }

    def _move_section(self, edit: Edit) -> dict[str, Any]:
        section = self.section(edit.paper_id, edit.unit_id)
        if section.kind != "section":
            raise EditError("Only top-level sections move; a subsection moves its paragraphs")
        source = self.home(edit.paper_id, section.id, "section")
        if edit.target_group_id == source:
            raise EditError(f"{section.id} is already in {source}")
        if edit.target_group_id:
            self.group(edit.target_group_id, "section")
        elif edit.new_group_parent != "root":
            raise EditError('A new section group has no parent: use new_group_parent "root"')
        # Its paragraphs that sit under its current group leave their paragraph groups.
        moving = [
            p.id
            for p in section.paragraphs
            if self.graph.graph.nodes[self.home(edit.paper_id, p.id, "paragraph")]["parent_id"]
            == source
        ]
        others = [
            node_id
            for node_id, data in self.graph.nodes("paragraph")
            if data["parent_id"] == source
            and any(m["paper_id"] != edit.paper_id for m in data["members"])
        ]
        if len(self.graph.graph.nodes[source]["members"]) == 1 and others:
            raise EditError(
                f"Moving {section.id} would empty {source}, which still holds other papers' "
                "paragraphs; move those first"
            )
        member = self._take_out(source, edit.paper_id, section.id, "section")
        target = self._put_in(edit, member, None, "section")
        for unit_id in moving:
            old = self.home(edit.paper_id, unit_id, "paragraph")
            paragraph_member = self._take_out(old, edit.paper_id, unit_id, "paragraph")
            node_id = self.graph.create_group(
                level="paragraph",
                parent_id=target,
                member_id=unit_id,
                paper_id=edit.paper_id,
                paper_index=self.paper_index(edit.paper_id),
                ordinal=paragraph_member["ordinal"],
                unit_kind="paragraph",
                parent_unit_id=paragraph_member.get("parent_unit_id"),
                family_id=paragraph_member.get("family_id"),
                owner_group_id=target,
                membership_role="expert",
                id_salt=edit.edit_id,
            )
            self._set_role(
                node_id, self.paragraph(edit.paper_id, unit_id)[1].role_statement, "edit_singleton"
            )
        self.locks["placements"][f"{edit.paper_id}:{section.id}"] = edit.edit_id
        return {"from_group_id": source, "to_group_id": target, "paragraphs_moved": moving}

    # Helpers -------------------------------------------------------------------------

    def _take_out(self, node_id: str, paper_id: str, unit_id: str, level: str) -> dict[str, Any]:
        """Remove a unit from its group; a group left with one member shows that member's role."""
        member = next(
            m
            for m in self.graph.graph.nodes[node_id]["members"]
            if (m["paper_id"], m["unit_id"]) == (paper_id, unit_id)
        )
        member = dict(member)
        removed = self.graph.remove_member(
            node_id,
            paper_id,
            unit_id,
            paper_index=self.paper_index(paper_id),
            reason="expert_edit",
            allow_section=level == "section",
        )
        if not removed:
            rest = self.graph.graph.nodes[node_id]["members"]
            if len(rest) == 1:
                self._set_role(node_id, self._unit_role_of(rest[0], level), "edit_singleton")
        return member

    def _put_in(self, edit: Edit, member: dict[str, Any], parent: str | None, level: str) -> str:
        fields = dict(
            paper_index=self.paper_index(edit.paper_id),
            ordinal=member["ordinal"],
            unit_kind=member.get("unit_kind", level),
            parent_unit_id=member.get("parent_unit_id"),
            family_id=member.get("family_id"),
            owner_group_id=parent,
            membership_role="expert",
        )
        if edit.target_group_id:
            self.graph.add_member(edit.target_group_id, edit.unit_id, edit.paper_id, **fields)
            return edit.target_group_id
        node_id = self.graph.create_group(
            level=level,
            parent_id=parent,
            member_id=edit.unit_id,
            paper_id=edit.paper_id,
            id_salt=edit.edit_id,
            **fields,
        )
        self._set_role(node_id, self._unit_role_of(member, level), "edit_singleton")
        return node_id

    def _unit_role_of(self, member: dict[str, Any], level: str) -> str:
        if level == "section":
            return self.section(member["paper_id"], member["unit_id"]).role_statement
        return self.paragraph(member["paper_id"], member["unit_id"])[1].role_statement

    def _set_role(self, node_id: str, role: str, source: str) -> None:
        self.graph.set_role_statement(
            node_id, role, len(self.graph.paper_order), None, source=source
        )


def rebuild(run_dir: Path, revision: str | None = None) -> Path:
    """Replay every effective edit and export the edited result; return its directory."""
    run_dir = run_dir.resolve()
    edits = read(run_dir)
    state = read_json(run_dir / "run.json")
    revision = revision or state["current_revision"]
    out_dir = run_dir / EDITED_DIR / revision
    if out_dir.exists():
        shutil.rmtree(out_dir)
    edited = EditedRun(run_dir, out_dir, revision)
    applied = []
    for edit in effective(edits):
        edited.apply(edit)
        applied.append(edit.edit_id)
    export_revision(out_dir / "dataset", edited.graph, edited.papers)
    write_json(out_dir / "locks.json", edited.locks)
    write_json(
        out_dir / "edits.json",
        {
            "base_revision": revision,
            "applied": applied,
            "logged": [json.loads(edit.model_dump_json(exclude_none=True)) for edit in edits],
        },
    )
    return out_dir


def check(run_dir: Path, edit: Edit, revision: str | None = None) -> None:
    """Raise EditError if ``edit`` would not apply after the edits already logged."""
    logged = read(run_dir)
    if edit.kind == "undo":
        if edit.undoes not in {e.edit_id for e in effective(logged)}:
            raise EditError(f"No edit {edit.undoes} in effect to undo")
        return
    with tempfile.TemporaryDirectory() as tmp:
        edited = EditedRun(run_dir, Path(tmp), revision)
        for earlier in effective(logged):
            edited.apply(earlier)
        edited.apply(edit)
