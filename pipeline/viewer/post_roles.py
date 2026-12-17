"""Post-generated roles for section groups made shared only by subsection rescue.

Subsection rescue can move another paper's subsection into a section group that has one
section of its own. That group then spans two or more papers, but its role is still the
lone section's role, copied when it was a singleton. This post step asks Claude once per
such group for a shared role, with the run's 15-word group prompt, and stores the answer
beside the finished export in ``revisions/<rev>/post/rescue-group-roles.json``. The run's
journal, cache and policy are not touched; the viewer server and the catalog packager
overlay these roles when they serve or copy ``final_snapshot.json``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ..document import ROLE_FIELD, role_word_count
from ..files import read_json, write_json
from ..incremental_graph.configuration import load_pipeline_config
from ..incremental_graph.runs import DEFAULT_CONFIG
from ..prompts import REPO_ROOT
from ..providers.registry import load_api_key
from ..providers.responses import without_constraints

POST_FILE = Path("post") / "rescue-group-roles.json"
PRICES = {"input": 2.0, "cache_write": 2.5, "cache_read": 0.1, "output": 10.0}  # $/M, Sonnet 5.5


def post_roles_path(dataset_dir: Path) -> Path:
    return dataset_dir.parent / POST_FILE


def rescue_shared_groups(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Section groups whose own members are one paper but whose rescued subsections add more."""
    found = []
    for group in snapshot.get("section_groups", []):
        own = {m["paper"] for m in group["members"]}
        rescued = {s["paper"] for s in group.get("subsections", [])}
        if len(own) == 1 and rescued - own:
            found.append(group)
    return found


def apply_post_roles(snapshot: dict[str, Any], dataset_dir: Path) -> dict[str, Any]:
    """Overlay post-generated roles, if any, on a copy of the snapshot."""
    path = post_roles_path(dataset_dir)
    if not path.is_file():
        return snapshot
    roles = read_json(path)["groups"]
    snapshot = json.loads(json.dumps(snapshot))
    for group in snapshot.get("section_groups", []):
        if group["group_id"] in roles:
            group["role_statement"] = roles[group["group_id"]]["role_statement"]
    return snapshot


def _context(group: dict[str, Any], papers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    members = []
    for member in group["members"]:
        paper = papers[member["paper"]]
        section = next(s for s in paper["sections"] if s["id"] == member["unit_id"])
        members.append(
            {
                "paper": paper["title"],
                "unit": section["title"] or section["id"],
                "kind": "section",
                "role_statement": member["tag"],
                "paragraph_roles": [
                    p["tag"] for p in paper["paragraphs"] if p["section_id"] == section["id"]
                ],
            }
        )
    for sub in group.get("subsections", []):
        paper = papers[sub["paper"]]
        section = next(s for s in paper["sections"] if s["id"] == sub["section_id"])
        ids = set(sub["paragraph_ids"])
        paragraphs = sorted(
            (p for p in paper["paragraphs"] if p["id"] in ids), key=lambda p: p["ordinal"]
        )
        members.append(
            {
                "paper": paper["title"],
                "unit": f"{section['title'] or section['id']} > subsection "
                f"{int(sub['subsection_id'].split('.ss')[1])}",
                "kind": "subsection (moved here by subsection rescue)",
                "paragraphs": [{"role_statement": p["tag"], "text": p["text"]} for p in paragraphs],
            }
        )
    return {"scope": {"level": "section", "parent_group_id": None}, "group": {"members": members}}


def generate(dataset_dir: Path, budget: float = 1.0, dry_run: bool = False) -> dict[str, Any]:
    dataset_dir = dataset_dir.resolve()
    snapshot = read_json(dataset_dir / "final_snapshot.json")
    manifest = read_json(dataset_dir / "manifest.json")
    papers = {entry["paper_id"]: read_json(dataset_dir / entry["file"]) for entry in manifest}
    targets = rescue_shared_groups(snapshot)
    cfg = load_pipeline_config(DEFAULT_CONFIG)
    prompt_ref = next(
        s.prompt for s in cfg.stages if s.handler == "generate_section_group_role_statements"
    )
    system = (cfg.prompt_root / prompt_ref / "system.md").read_text(encoding="utf-8").strip()
    # The run's group prompt describes latest_paper; this request sends the members only.
    system += (
        "\n\nHere there is no latest_paper: the group lists each member with its role "
        "statements and, for moved subsections, their text."
    )
    schema = without_constraints(
        read_json(cfg.prompt_root / "shared" / "role-statement-output.schema.json"), {"minLength"}
    )
    out = {
        "generated_by": "pipeline.viewer.post_roles",
        "note": "Post-generated after the run finished; not part of the run's journal or cache.",
        "model": cfg.model.name,
        "prompt": prompt_ref,
        "groups": {},
    }
    if dry_run or not targets:
        out["targets"] = [g["group_id"] for g in targets]
        return out
    from anthropic import Anthropic

    client = Anthropic(api_key=load_api_key(REPO_ROOT, "ANTHROPIC_API_KEY"), max_retries=0)
    spent = 0.0
    for group in targets:
        if spent >= budget:
            raise RuntimeError(f"Stopped at ${spent:.3f}; budget ${budget}")
        context = _context(group, papers)
        response = client.messages.create(
            model=cfg.model.name,
            max_tokens=1024,
            system=system,
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        ).model_dump(mode="json")
        text = "".join(b["text"] for b in response["content"] if b["type"] == "text")
        role = json.loads(text)[ROLE_FIELD].strip()
        usage = response["usage"]
        cost = (
            usage.get("input_tokens", 0) * PRICES["input"]
            + (usage.get("cache_creation_input_tokens") or 0) * PRICES["cache_write"]
            + (usage.get("cache_read_input_tokens") or 0) * PRICES["cache_read"]
            + usage.get("output_tokens", 0) * PRICES["output"]
        ) / 1e6
        spent += cost
        out["groups"][group["group_id"]] = {
            "role_statement": role,
            "words": role_word_count(role),
            "previous_role_statement": group["role_statement"],
            "members": len(group["members"]),
            "rescued_subsections": len(group.get("subsections", [])),
            "stop_reason": response["stop_reason"],
            "usage": usage,
            "cost_usd": round(cost, 5),
        }
    out["cost_usd"] = round(spent, 5)
    write_json(post_roles_path(dataset_dir), out)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="runs/<run>/revisions/<rev>/dataset")
    parser.add_argument("--budget", type=float, default=1.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(generate(args.dataset, args.budget, args.dry_run), indent=2)[:3000])
