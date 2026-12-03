"""Write deterministic graph and Question Atlas viewer artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..files import write_json
from .correspondence_table import render_correspondence_report_markdown
from .correspondences import build_correspondences
from .graph import RoleGraph
from .match_rules import counts_as_matched
from .models import Paper


def export_revision(dataset_dir: Path, graph: RoleGraph, papers: list[Paper]) -> None:
    dataset_dir.mkdir(parents=True, exist_ok=True)
    section_lookup = {
        (paper.paper_id, section.id): section for paper in papers for section in paper.sections
    }
    paragraph_lookup = {
        (paper.paper_id, paragraph.id): (section, paragraph)
        for paper in papers
        for section in paper.sections
        for paragraph in section.paragraphs
    }

    manifest = []
    for paper in papers:
        filename = f"{paper.paper_id}.json"
        manifest.append({"paper_id": paper.paper_id, "title": paper.title, "file": filename})
        write_json(dataset_dir / filename, _viewer_paper(paper))
    write_json(dataset_dir / "manifest.json", manifest)

    nodes = list(graph.nodes())
    matched = rescued_matches(nodes)
    spans = section_spans(nodes, matched)

    paragraph_groups: list[dict[str, Any]] = []
    paragraph_singletons: list[dict[str, Any]] = []
    section_groups: list[dict[str, Any]] = []
    for node_id, data in graph.nodes():
        group = _viewer_group(node_id, data, section_lookup, paragraph_lookup, spans, matched)
        if data["level"] == "section":
            section_groups.append(group)
        elif len({member["paper"] for member in group["members"]}) == 1:
            paragraph_singletons.append(group)
        else:
            paragraph_groups.append(group)

    serialized_graph = graph.serialize()
    write_json(dataset_dir / "graph.json", serialized_graph)
    write_json(dataset_dir / "graph-replay.json", graph.replay_payload())
    correspondences = build_correspondences(graph, graph.journal.events, papers)
    write_json(dataset_dir / "correspondences.json", correspondences)
    (dataset_dir / "correspondences.md").write_text(
        render_correspondence_report_markdown(correspondences, graph.paper_order),
        encoding="utf-8",
    )
    write_json(
        dataset_dir / "final_snapshot.json",
        {
            "schema_version": 2,
            "mode": "final_snapshot",
            "groups": paragraph_groups,
            "singletons": paragraph_singletons,
            "section_groups": section_groups,
            "stats": {
                "section_nodes": len(section_groups),
                "paragraph_nodes": len(paragraph_groups) + len(paragraph_singletons),
            },
        },
    )


def rescued_matches(nodes: list[tuple[str, dict[str, Any]]]) -> set[tuple[str, str]]:
    """Paragraphs placed by a mutual match or recovery; fan-in and alone do not count."""
    return {
        (m["paper_id"], m["unit_id"])
        for _, data in nodes
        if data["level"] == "paragraph"
        for m in data["members"]
        if counts_as_matched(data["members"], m["paper_id"], m["unit_id"])
    }


def section_spans(
    nodes: list[tuple[str, dict[str, Any]]], matched: set[tuple[str, str]]
) -> dict[tuple[str, str], list[str]]:
    """The section groups each section's content spans: its own group first.

    A group a rescued subsection moved to counts only when one of the subsection's
    paragraphs matched there; a section spanning just its own group is left out.
    """
    home = {
        (m["paper_id"], m["unit_id"]): node_id
        for node_id, data in nodes
        if data["level"] == "section"
        for m in data["members"]
    }
    # Other groups follow in the reading order of the subsections that went there.
    first: dict[tuple[str, str], dict[str, str]] = {}
    for node_id, data in nodes:
        for sub in data.get("subsections", []):
            key = (sub["paper_id"], sub["section_id"])
            if node_id != home[key] and any(
                (sub["paper_id"], p) in matched for p in sub["paragraph_ids"]
            ):
                seen = first.setdefault(key, {})
                seen[node_id] = min(seen.get(node_id, sub["subsection_id"]), sub["subsection_id"])
    return {
        key: [home[key], *sorted(seen, key=lambda g: (seen[g], g))] for key, seen in first.items()
    }


def _viewer_paper(paper: Paper, *, include_paragraphs: bool = True) -> dict[str, Any]:
    return {
        "paper_id": paper.paper_id,
        "title": paper.title,
        "sections": [
            {
                "id": section.id,
                "title": f"{section.number} {section.label}".strip(),
                "tag": section.role_statement,
                "text": section.text,
                "unit_type": section.kind,
                "parent_id": section.parent_id,
                "ordinal": section.ordinal,
            }
            for section in paper.sections
        ],
        "paragraphs": [
            {
                "id": paragraph.id,
                "title": paragraph.label,
                "tag": paragraph.role_statement,
                "text": paragraph.text,
                "section_id": section.id,
                "family_id": section.family_id,
                "ordinal": paragraph.ordinal,
            }
            for section in (paper.sections if include_paragraphs else [])
            for paragraph in section.paragraphs
        ],
    }


def _viewer_group(
    node_id: str,
    data: dict[str, Any],
    section_lookup: dict[tuple[str, str], Any],
    paragraph_lookup: dict[tuple[str, str], tuple[Any, Any]],
    spans: dict[tuple[str, str], list[str]] | None = None,
    matched: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    spans, matched = spans or {}, matched or set()
    members = []
    for member in data["members"]:
        paper_id = member["paper_id"]
        unit_id = member["unit_id"]
        if data["level"] == "section":
            section = section_lookup[(paper_id, unit_id)]
            members.append(
                {
                    "paper": paper_id,
                    "unit_id": unit_id,
                    "section_id": unit_id,
                    "tag": section.role_statement,
                    "unit_type": section.kind,
                    "ordinal": section.ordinal,
                    **(
                        {"spans_group_ids": spans[(paper_id, unit_id)]}
                        if (paper_id, unit_id) in spans
                        else {}
                    ),
                }
            )
        else:
            section, paragraph = paragraph_lookup[(paper_id, unit_id)]
            members.append(
                {
                    "paper": paper_id,
                    "unit_id": unit_id,
                    "section_id": section.id,
                    "tag": paragraph.role_statement,
                    "unit_type": "paragraph",
                    "ordinal": paragraph.ordinal,
                }
            )
    group = {
        "group_id": node_id,
        "role_statement": data.get("role_statement") or node_id,
        "parent_group_id": data.get("parent_id"),
        "members": members,
    }
    if data.get("subsections"):
        group["subsections"] = [
            {
                "paper": subsection["paper_id"],
                "section_id": subsection["section_id"],
                "subsection_id": subsection["subsection_id"],
                "from_group_id": subsection["from_group_id"],
                "paragraph_ids": subsection["paragraph_ids"],
                "matched_paragraph_ids": [
                    p for p in subsection["paragraph_ids"] if (subsection["paper_id"], p) in matched
                ],
            }
            for subsection in data["subsections"]
        ]
    return group
