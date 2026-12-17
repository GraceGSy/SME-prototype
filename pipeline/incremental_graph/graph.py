"""Deterministic graph mutations, serialization, and replay."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Iterable

import networkx as nx

from .journal import RevisionJournal
from .models import Level


def stable_id(prefix: str, *parts: str) -> str:
    payload = "\0".join(parts).encode("utf-8")
    return f"{prefix}-{hashlib.sha256(payload).hexdigest()[:12]}"


class RoleGraph:
    """Own deterministic node state and replay events."""

    def __init__(self, journal: RevisionJournal):
        self.graph = nx.MultiDiGraph()
        self.journal = journal
        self.paper_order: list[str] = []

    def add_paper(self, paper_id: str, title: str, paper_index: int) -> None:
        self.paper_order.append(paper_id)
        self.journal.event("paper_added", paper_index=paper_index, paper_id=paper_id, title=title)

    def group_ids(self, level: Level, parent_id: str | None = None) -> list[str]:
        return sorted(
            node_id
            for node_id, data in self.graph.nodes(data=True)
            if data["level"] == level and data.get("parent_id") == parent_id
        )

    def create_group(
        self,
        *,
        level: Level,
        parent_id: str | None,
        member_id: str,
        paper_id: str,
        paper_index: int,
        ordinal: int,
        unit_kind: str = "section",
        parent_unit_id: str | None = None,
        family_id: str | None = None,
        owner_group_id: str | None = None,
        membership_role: str | None = None,
        id_salt: str | None = None,
    ) -> str:
        prefix = "section-group" if level == "section" else "paragraph-group"
        # An expert edit salts the ID, so a new group never collides with an earlier one.
        node_id = stable_id(
            prefix, parent_id or "root", paper_id, member_id, *filter(None, [id_salt])
        )
        if node_id in self.graph:
            raise ValueError(f"Node ID collision: {node_id}")
        member = _member(
            paper_id,
            member_id,
            ordinal,
            unit_kind,
            parent_unit_id,
            family_id,
            owner_group_id,
            membership_role,
        )
        self.graph.add_node(
            node_id,
            level=level,
            parent_id=parent_id,
            members=[member],
            role_statement="",
            created_paper_index=paper_index,
        )
        self.journal.event(
            "node_created",
            paper_index=paper_index,
            node_id=node_id,
            level=level,
            parent_id=parent_id,
            member=member,
        )
        return node_id

    def add_member(
        self,
        node_id: str,
        member_id: str,
        paper_id: str,
        paper_index: int,
        ordinal: int,
        unit_kind: str = "section",
        parent_unit_id: str | None = None,
        family_id: str | None = None,
        owner_group_id: str | None = None,
        membership_role: str | None = None,
    ) -> None:
        members = self.graph.nodes[node_id]["members"]
        # A section fan-in member is the one permitted second section from a paper; an
        # expert may also place a second section from a paper.
        if (
            self.graph.nodes[node_id]["level"] == "section"
            and membership_role not in ("fan_in", "expert")
            and any(existing["paper_id"] == paper_id for existing in members)
        ):
            raise ValueError(f"Node {node_id} already contains a member from {paper_id}")
        member = _member(
            paper_id,
            member_id,
            ordinal,
            unit_kind,
            parent_unit_id,
            family_id,
            owner_group_id,
            membership_role,
        )
        if member in members:
            return
        members.append(member)
        members.sort(
            key=lambda item: (
                self.paper_order.index(item["paper_id"]),
                item["ordinal"],
                item["unit_id"],
            )
        )
        self.journal.event(
            "member_added",
            paper_index=paper_index,
            node_id=node_id,
            member=member,
        )

    def merge_paragraph_group(
        self,
        source_id: str,
        target_id: str,
        *,
        paper_index: int,
    ) -> list[dict[str, Any]]:
        """Atomically absorb one adjacent node into a reciprocal node at the same level."""

        source = self.graph.nodes[source_id]
        target = self.graph.nodes[target_id]
        if source["level"] != target["level"]:
            raise ValueError("Only groups at one level can be merged")
        if source.get("parent_id") != target.get("parent_id"):
            raise ValueError("Groups must share one structural parent")
        # A section fan-in member keeps its paragraph groups: they move under the target,
        # as for a reciprocal merge. (Paragraph nodes have no children; their edges are
        # left as before.)
        structural = source["level"] == "section"
        if structural:
            children, incident_edges = self._children_and_edges(source_id)
        moved = [{**member, "membership_role": "fan_in"} for member in source["members"]]
        target["members"].extend(moved)
        target["members"].sort(
            key=lambda item: (
                self.paper_order.index(item["paper_id"]),
                item["ordinal"],
                item["unit_id"],
            )
        )
        self.graph.remove_node(source_id)
        self.journal.event(
            "node_merged",
            paper_index=paper_index,
            source_node_id=source_id,
            target_node_id=target_id,
            members=moved,
            reason=f"adjacent_{source['level']}_fan_in",
        )
        if structural:
            self._move_children(source_id, target_id, children, incident_edges, paper_index)
        return moved

    def merge_singleton(
        self,
        source_id: str,
        target_id: str,
        *,
        paper_index: int,
        attempt_id: str,
        reverse_attempt_id: str,
        recursive: bool = False,
    ) -> dict[str, Any]:
        """Absorb a reciprocally accepted singleton and preserve child ownership."""

        if source_id == target_id:
            raise ValueError("A singleton cannot merge into itself")
        source = self.graph.nodes[source_id]
        target = self.graph.nodes[target_id]
        if source["level"] != target["level"]:
            raise ValueError("Realignment requires matching levels")
        if source.get("parent_id") != target.get("parent_id"):
            raise ValueError("Realignment requires the same exact parent scope")
        if len(source["members"]) != 1:
            raise ValueError(f"Rerepresentation source {source_id} is not a singleton")
        if recursive and source["level"] != "paragraph":
            raise ValueError("Recursive child insertion requires paragraph nodes")
        if len(target["members"]) < 2 and not recursive:
            raise ValueError(f"Rerepresentation target {target_id} is not established")

        member = source["members"][0]
        if any(existing["paper_id"] == member["paper_id"] for existing in target["members"]):
            raise ValueError(
                f"Node {target_id} already contains a member from {member['paper_id']}"
            )
        children, incident_edges = self._children_and_edges(source_id)
        target["members"].append(member)
        target["members"].sort(
            key=lambda item: (
                self.paper_order.index(item["paper_id"]),
                item["ordinal"],
                item["unit_id"],
            )
        )
        self.graph.remove_node(source_id)
        self.journal.event(
            "node_merged",
            paper_index=paper_index,
            source_node_id=source_id,
            target_node_id=target_id,
            members=[member],
            reason="structural_rerepresentation"
            if source["level"] == "section"
            else "recursive_paragraph_matching"
            if recursive
            else "paragraph_rerepresentation",
            attempt_id=attempt_id,
            reverse_attempt_id=reverse_attempt_id,
        )
        self._move_children(source_id, target_id, children, incident_edges, paper_index)
        return member

    def remove_member(
        self,
        node_id: str,
        paper_id: str,
        unit_id: str,
        *,
        paper_index: int,
        reason: str,
        allow_section: bool = False,
    ) -> bool:
        """Take one unit out of a group; a group left empty is removed.

        Only paragraphs leave groups during a run; an expert edit may also move a section
        (``allow_section``). Returns whether the group itself was removed.
        """
        data = self.graph.nodes[node_id]
        if data["level"] != "paragraph" and not allow_section:
            raise ValueError("Only paragraph members can be taken out of a group")
        member = next(
            m for m in data["members"] if (m["paper_id"], m["unit_id"]) == (paper_id, unit_id)
        )
        if len(data["members"]) == 1:
            self.graph.remove_node(node_id)
            self.journal.event(
                "node_removed",
                paper_index=paper_index,
                node_id=node_id,
                member=member,
                reason=reason,
            )
            return True
        data["members"].remove(member)
        self.journal.event(
            "member_removed",
            paper_index=paper_index,
            node_id=node_id,
            member=member,
            reason=reason,
        )
        return False

    def assign_subsection(
        self, node_id: str, subsection: dict[str, Any], *, paper_index: int, **payload: Any
    ) -> None:
        """Record that a subsection of another group's section belongs to this group.

        The section stays a member of its own group; this group holds the subsection's
        paragraphs from now on.
        """
        data = self.graph.nodes[node_id]
        if data["level"] != "section":
            raise ValueError("Subsections are assigned to section groups")
        data.setdefault("subsections", []).append(subsection)
        self.journal.event(
            "subsection_reassigned",
            paper_index=paper_index,
            node_id=node_id,
            subsection=subsection,
            **payload,
        )

    def unassign_subsection(
        self, node_id: str, subsection_id: str, *, paper_index: int, **payload: Any
    ) -> None:
        """Undo assign_subsection: the subsection's paragraphs no longer belong here."""
        data = self.graph.nodes[node_id]
        kept = [s for s in data.get("subsections", []) if s["subsection_id"] != subsection_id]
        if len(kept) == len(data.get("subsections", [])):
            raise ValueError(f"{node_id} holds no subsection {subsection_id}")
        if kept:
            data["subsections"] = kept
        else:
            data.pop("subsections")
        self.journal.event(
            "subsection_unassigned",
            paper_index=paper_index,
            node_id=node_id,
            subsection_id=subsection_id,
            **payload,
        )

    def _children_and_edges(self, source_id: str) -> tuple[list, list]:
        """Snapshot a node's paragraph children and hierarchy edges before it is removed."""
        incident_edges = [
            (edge_source, edge_target, data)
            for edge_source, edge_target, _, data in self.graph.edges(keys=True, data=True)
            if edge_source == source_id or edge_target == source_id
        ]
        unsupported = [
            data.get("kind") for _, _, data in incident_edges if data.get("kind") != "contains"
        ]
        if unsupported:
            raise ValueError(f"Cannot rewire unsupported edge kinds {unsupported}")
        children = [
            (node_id, data)
            for node_id, data in self.nodes("paragraph")
            if data.get("parent_id") == source_id
        ]
        return children, incident_edges

    def _move_children(
        self,
        source_id: str,
        target_id: str,
        children: list,
        incident_edges: list,
        paper_index: int,
    ) -> None:
        """Give a removed node's paragraph children and hierarchy edges to its target."""
        for node_id, data in children:
            data["parent_id"] = target_id
            for child_member in data["members"]:
                child_member["owner_group_id"] = target_id
            self.journal.event(
                "node_reparented",
                paper_index=paper_index,
                node_id=node_id,
                previous_parent_id=source_id,
                parent_id=target_id,
            )
        for edge_source, edge_target, data in incident_edges:
            replacement_source = target_id if edge_source == source_id else edge_source
            replacement_target = target_id if edge_target == source_id else edge_target
            if replacement_source != replacement_target:
                self.add_hierarchy_edge(
                    replacement_source,
                    replacement_target,
                    paper_id=data["paper_id"],
                    paper_index=paper_index,
                )

    def add_hierarchy_edge(
        self,
        parent_group_id: str,
        child_group_id: str,
        *,
        paper_id: str,
        paper_index: int,
    ) -> None:
        edge_id = stable_id("contains", paper_id, parent_group_id, child_group_id)
        if self.graph.has_edge(parent_group_id, child_group_id, edge_id):
            return
        self.graph.add_edge(
            parent_group_id,
            child_group_id,
            key=edge_id,
            edge_id=edge_id,
            kind="contains",
            paper_id=paper_id,
            created_paper_index=paper_index,
        )
        self.journal.event(
            "edge_created",
            paper_index=paper_index,
            edge_id=edge_id,
            source=parent_group_id,
            target=child_group_id,
            kind="contains",
            paper_id=paper_id,
        )

    def paragraph_groups_for_section(self, structural_group_id: str, paper_id: str) -> list[str]:
        """Return paragraph groups owned by one exact structural node."""

        return sorted(
            node_id
            for node_id, data in self.nodes("paragraph")
            if data.get("parent_id") == structural_group_id
            if not any(member["paper_id"] == paper_id for member in data["members"])
        )

    def set_role_statement(
        self,
        node_id: str,
        role_statement: str,
        paper_index: int,
        attempt_id: str | None,
        *,
        source: str = "model",
    ) -> None:
        normalized = role_statement.strip()
        previous = self.graph.nodes[node_id].get("role_statement", "")
        self.graph.nodes[node_id]["role_statement"] = normalized
        self.journal.event(
            "role_statement_generated",
            paper_index=paper_index,
            node_id=node_id,
            previous=previous,
            role_statement=normalized,
            attempt_id=attempt_id,
            source=source,
        )

    def members(self, node_id: str) -> list[dict[str, Any]]:
        return deepcopy(self.graph.nodes[node_id]["members"])

    def node(self, node_id: str) -> dict[str, Any]:
        """Return a snapshot; callers cannot mutate graph state outside its methods."""
        return deepcopy(self.graph.nodes[node_id])

    def nodes(self, level: Level | None = None) -> Iterable[tuple[str, dict[str, Any]]]:
        for node_id, data in sorted(self.graph.nodes(data=True)):
            if level is None or data["level"] == level:
                yield node_id, data

    def serialize(self) -> dict[str, Any]:
        nodes = [{"node_id": node_id, **_json_attrs(data)} for node_id, data in self.nodes()]
        edges = [
            {"source": source, "target": target, "key": key, **_json_attrs(data)}
            for source, target, key, data in sorted(self.graph.edges(keys=True, data=True))
        ]
        return {
            "schema_version": 1,
            "paper_order": self.paper_order,
            "nodes": nodes,
            "edges": edges,
        }

    def graph_hash(self) -> str:
        payload = json.dumps(
            self.serialize(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def replay_payload(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "mode": "incremental_graph_replay",
            "paper_order": self.paper_order,
            "final_graph_hash": self.graph_hash(),
            "layouts": self._layouts(),
            "hierarchy_layouts": {
                "section": _hierarchy_layout(self.graph, self.group_ids("section"))
            },
            "events": self.journal.events,
        }

    def _layouts(self) -> dict[str, dict[str, dict[str, float]]]:
        return {
            "section": _layout(self.group_ids("section")),
            "paragraph": _layout([node_id for node_id, _ in self.nodes("paragraph")]),
        }


def graph_from_events(events: list[dict[str, Any]]) -> nx.MultiDiGraph:
    """Rebuild graph topology and visible metadata from replay events."""

    graph = nx.MultiDiGraph()
    for saved_event in events:
        event = deepcopy(saved_event)
        action = event["action"]
        if action == "node_created":
            graph.add_node(
                event["node_id"],
                level=event["level"],
                parent_id=event.get("parent_id"),
                members=[event["member"]],
                role_statement="",
            )
        elif action == "member_added":
            graph.nodes[event["node_id"]]["members"].append(event["member"])
        elif action == "member_removed":
            unit = event["member"]["paper_id"], event["member"]["unit_id"]
            members = graph.nodes[event["node_id"]]["members"]
            members[:] = [m for m in members if (m["paper_id"], m["unit_id"]) != unit]
        elif action == "node_removed":
            graph.remove_node(event["node_id"])
        elif action == "subsection_reassigned":
            graph.nodes[event["node_id"]].setdefault("subsections", []).append(event["subsection"])
        elif action == "subsection_unassigned":
            node = graph.nodes[event["node_id"]]
            node["subsections"] = [
                s for s in node["subsections"] if s["subsection_id"] != event["subsection_id"]
            ]
            if not node["subsections"]:
                node.pop("subsections")
        elif action == "node_merged":
            graph.nodes[event["target_node_id"]]["members"].extend(event["members"])
            graph.remove_node(event["source_node_id"])
        elif action == "node_reparented":
            node = graph.nodes[event["node_id"]]
            node["parent_id"] = event["parent_id"]
            for member in node["members"]:
                member["owner_group_id"] = event["parent_id"]
        elif action == "edge_created":
            graph.add_edge(
                event["source"],
                event["target"],
                key=event["edge_id"],
                edge_id=event["edge_id"],
                kind=event["kind"],
                attempt_id=event.get("attempt_id"),
                paper_id=event.get("paper_id"),
            )
        elif action == "role_statement_generated":
            graph.nodes[event["node_id"]]["role_statement"] = event["role_statement"]
        elif action == "question_generated":
            graph.nodes[event["node_id"]]["generated_question"] = event["question"]
    return graph


def _layout(node_ids: list[str]) -> dict[str, dict[str, float]]:
    if not node_ids:
        return {}
    if len(node_ids) == 1:
        return {node_ids[0]: {"x": 0.5, "y": 0.5}}
    subgraph = nx.Graph()
    subgraph.add_nodes_from(node_ids)
    positions = nx.spring_layout(subgraph, seed=42, iterations=100)
    xs = [float(point[0]) for point in positions.values()]
    ys = [float(point[1]) for point in positions.values()]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    width = max(max_x - min_x, 1e-9)
    height = max(max_y - min_y, 1e-9)
    return {
        node_id: {
            "x": round(0.08 + 0.84 * (float(positions[node_id][0]) - min_x) / width, 6),
            "y": round(0.08 + 0.84 * (float(positions[node_id][1]) - min_y) / height, 6),
        }
        for node_id in sorted(node_ids)
    }


def _hierarchy_layout(graph: nx.MultiDiGraph, node_ids: list[str]) -> dict[str, dict[str, float]]:
    hierarchy = nx.DiGraph()
    hierarchy.add_nodes_from(node_ids)
    hierarchy.add_edges_from(
        (source, target)
        for source, target, data in graph.edges(data=True)
        if data.get("kind") == "contains" and source in hierarchy and target in hierarchy
    )
    if not node_ids:
        return {}
    depths = {node_id: 0 for node_id in node_ids}
    for node_id in (
        nx.topological_sort(hierarchy) if nx.is_directed_acyclic_graph(hierarchy) else node_ids
    ):
        for child in hierarchy.successors(node_id):
            depths[child] = max(depths[child], depths[node_id] + 1)
    max_depth = max(depths.values(), default=0)
    positions: dict[str, dict[str, float]] = {}
    for depth in range(max_depth + 1):
        row = sorted(
            (node_id for node_id in node_ids if depths[node_id] == depth),
            key=lambda node_id: (
                sum(member["ordinal"] for member in graph.nodes[node_id]["members"])
                / len(graph.nodes[node_id]["members"]),
                node_id,
            ),
        )
        for index, node_id in enumerate(row, start=1):
            positions[node_id] = {
                "x": round(index / (len(row) + 1), 6),
                "y": round((depth + 1) / (max_depth + 2), 6),
            }
    return positions


def _member(
    paper_id: str,
    unit_id: str,
    ordinal: int,
    unit_kind: str,
    parent_unit_id: str | None,
    family_id: str | None,
    owner_group_id: str | None,
    membership_role: str | None,
) -> dict[str, Any]:
    member = {
        "paper_id": paper_id,
        "unit_id": unit_id,
        "ordinal": ordinal,
        "unit_kind": unit_kind,
        "parent_unit_id": parent_unit_id,
        "family_id": family_id,
        "owner_group_id": owner_group_id,
    }
    if membership_role is not None:
        member["membership_role"] = membership_role
    return member


def _json_attrs(value: dict[str, Any]) -> dict[str, Any]:
    return {key: value[key] for key in sorted(value)}
