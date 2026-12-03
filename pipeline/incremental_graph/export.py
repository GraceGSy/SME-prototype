"""Write deterministic graph and Question Atlas viewer artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..files import write_json
from .correspondence_table import render_correspondence_report_markdown
from .correspondences import build_correspondences
from .graph import RoleGraph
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

    # A rescued subsection's paragraphs sit under another section group; its section
    # then spans its own (current) group and each other group a subsection went to.
    home = {
        (m["paper_id"], m["unit_id"]): node_id
        for node_id, data in graph.nodes("section")
        for m in data["members"]
    }
    spans: dict[tuple[str, str], list[str]] = {}
    for node_id, data in graph.nodes("section"):
        for subsection in data.get("subsections", []):
            key = (subsection["paper_id"], subsection["section_id"])
            groups = spans.setdefault(key, [home[key]])
            if node_id not in groups:
                groups.append(node_id)
    # A section that later joined the group its subsection went to no longer spans two.
    spans = {key: groups for key, groups in spans.items() if len(groups) > 1}

    paragraph_groups: list[dict[str, Any]] = []
    paragraph_singletons: list[dict[str, Any]] = []
    section_groups: list[dict[str, Any]] = []
    for node_id, data in graph.nodes():
        group = _viewer_group(node_id, data, section_lookup, paragraph_lookup, spans)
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
) -> dict[str, Any]:
    spans = spans or {}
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
            }
            for subsection in data["subsections"]
        ]
    return group
