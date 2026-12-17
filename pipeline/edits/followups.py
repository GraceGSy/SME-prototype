"""Global edits: a deterministic preview, then an explicit accept, then suggestions.

A local edit changes only what the expert touched. A global edit also re-checks what
depends on it, in two separate phases:

1. ``preview`` (no model call, no network; the same answer every time for the same run,
   edits and proposed edit). Fixed rules in code decide the calls:

   - **Move a paragraph or section**: the group it leaves and the group it joins each get
     a group-role refresh (Claude) if they have two or more members afterwards.
   - **Rewrite a group's role**: one Jev yes/no per member, "does this member do the new
     role?".
   - **Rewrite a unit's role**: its group gets a group-role refresh (Claude), and the unit
     gets a Jev yes/no against its group's role, if the group has two or more members.

   Nothing locked by an earlier expert edit is re-checked: a group whose role an expert
   wrote gets no refresh, and a unit an expert placed gets no yes/no. The preview lists
   every call (provider, kind, the group and units it names), the groups and units that
   could change, those skipped as locked, an estimated price per call and in total
   (characters / 4 tokens; Jev $0.042 per million input tokens, output free; Claude
   Sonnet 5.5 $2 / $10 per million), and a plan hash.

2. ``accept`` recomputes the preview and refuses if its hash differs from the one shown
   (the run or the edits changed since). Otherwise it logs the edit, rebuilds, and makes
   exactly the previewed calls. Their answers are stored as suggestions in
   ``runs/<run>/edits/followups/<edit_id>.json``; none is applied. ``decide`` records the
   expert's accept or reject; an accepted suggestion is logged as an ordinary edit
   (a group-role rewrite, or moving a unit that no longer fits into a group of its own).

Moving a section does not re-match its paragraphs here; that would need the pipeline's
matching steps and is not built.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any, Callable

from ..document import ROLE_FIELD
from ..files import read_json, write_json
from ..incremental_graph.configuration import load_pipeline_config
from ..incremental_graph.runs import DEFAULT_CONFIG
from ..prompts import REPO_ROOT
from ..providers.jev import JevClient, JevSettings
from ..providers.registry import load_api_key
from ..providers.responses import without_constraints
from .log import Edit, append, effective, new_edit, read
from .replay import EditedRun, rebuild

FOLLOWUPS_DIR = "followups"
CHARS_PER_TOKEN = 4  # A deterministic local estimate, not a tokenizer.
PRICES = {  # USD per million tokens (list prices).
    "claude_input": 2.0,
    "claude_output": 10.0,
    "jev_input": 0.042,
}
CLAUDE_OUTPUT_TOKENS = 200  # An allowance for a 15-word role plus structure and thinking.
FIT_QUESTION = "Does the passage do the role described in the state?"


class StalePlan(ValueError):
    """The plan shown is no longer the plan that would run."""


# ---- Phase 1: preview -------------------------------------------------------------


def _edited(run_dir: Path, revision: str, tmp: Path) -> EditedRun:
    """The run with every edit in effect applied, in a scratch folder."""
    edited = EditedRun(run_dir, tmp, revision)
    for earlier in effective(read(run_dir)):
        edited.apply(earlier)
    return edited


def _units(edited: EditedRun) -> dict[tuple[str, str], dict[str, Any]]:
    units = {}
    for paper in edited.papers:
        for section in paper.sections:
            units[(paper.paper_id, section.id)] = {
                "paper": paper.title,
                "role": section.role_statement,
                "text": section.text,
            }
            for paragraph in section.paragraphs:
                units[(paper.paper_id, paragraph.id)] = {
                    "paper": paper.title,
                    "role": paragraph.role_statement,
                    "text": paragraph.text,
                }
    return units


def _members(edited: EditedRun, group_id: str) -> list[tuple[str, str]]:
    return [(m["paper_id"], m["unit_id"]) for m in edited.graph.graph.nodes[group_id]["members"]]


def _role_context(edited: EditedRun, group_id: str) -> dict[str, Any]:
    """What Claude reads to write a group's role: each member's role and text."""
    units = _units(edited)
    data = edited.graph.graph.nodes[group_id]
    return {
        "scope": {"level": data["level"]},
        "group": {
            "members": [
                {
                    "paper": units[key]["paper"],
                    "unit": key[1],
                    "role_statement": units[key]["role"],
                    "text": units[key]["text"],
                }
                for key in _members(edited, group_id)
            ]
        },
    }


def _fit_body(role: str, text: str) -> dict[str, Any]:
    """One Jev yes/no: does this passage do this role?"""
    return {
        "model": JevSettings().model,
        "state": f"Role: {role}\n\nPassage:\n{text}",
        "questions": {
            "fits": {
                "type": "noul",
                "instructions": {
                    "question": FIT_QUESTION,
                    "policy": "Judge what the passage does for its reader, not its topic.",
                },
                "criteria": {"true": "It does.", "false": "It does not."},
            }
        },
    }


def _tokens(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


def preview(run_dir: Path, revision: str, edit: Edit) -> dict[str, Any]:
    """The calls a global edit would make, what they could change, and the price."""
    run_dir = run_dir.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        edited = _edited(run_dir, revision, Path(tmp))
        before = edited.graph.graph_hash()
        locks = json.loads(json.dumps(edited.locks))
        moved = edited.apply(edit)
        locks_after = edited.locks
        calls, affected, locked = [], {"groups": [], "units": []}, {"groups": [], "units": []}

        def refresh(group_id: str | None, why: str) -> None:
            if not group_id or group_id not in edited.graph.graph:
                return
            if len(_members(edited, group_id)) < 2:
                return  # A group of one shows its member's role; nothing to write.
            if group_id in locks["group_roles"]:
                locked["groups"].append({"group_id": group_id, "why": "role written by an expert"})
                return
            context = json.dumps(_role_context(edited, group_id), ensure_ascii=False)
            tokens = _tokens(context)
            price = (
                tokens * PRICES["claude_input"] + CLAUDE_OUTPUT_TOKENS * PRICES["claude_output"]
            ) / 1e6
            calls.append(
                {
                    "provider": "claude",
                    "kind": "group_role_refresh",
                    "group_id": group_id,
                    "units": [f"{p}:{u}" for p, u in _members(edited, group_id)],
                    "why": why,
                    "input_tokens": tokens,
                    "est_usd": round(price, 6),
                }
            )
            affected["groups"].append({"group_id": group_id, "could_change": "role"})

        def fit(group_id: str, role: str, keys: list[tuple[str, str]], why: str) -> None:
            units = _units(edited)
            for paper_id, unit_id in keys:
                key = f"{paper_id}:{unit_id}"
                if key in locks_after["placements"]:
                    locked["units"].append({"unit": key, "why": "placed by an expert"})
                    continue
                tokens = _tokens(json.dumps(_fit_body(role, units[(paper_id, unit_id)]["text"])))
                calls.append(
                    {
                        "provider": "jev",
                        "kind": "fit_yes_no",
                        "group_id": group_id,
                        "units": [key],
                        "role": role,
                        "why": why,
                        "input_tokens": tokens,
                        "est_usd": round(tokens * PRICES["jev_input"] / 1e6, 8),
                    }
                )
                affected["units"].append({"unit": key, "could_change": "placement"})

        if edit.kind in ("move_paragraph", "move_section"):
            refresh(moved.get("from_group_id"), "it lost a member")
            refresh(moved.get("to_group_id"), "it gained a member")
        elif edit.kind == "group_role":
            fit(
                edit.group_id,
                edit.role_statement,
                _members(edited, edit.group_id),
                "its group's role was rewritten",
            )
        elif edit.kind == "unit_role":
            level = (
                "section"
                if (edit.paper_id, edit.unit_id)
                in {(p.paper_id, s.id) for p in edited.papers for s in p.sections}
                else "paragraph"
            )
            group_id = edited.home(edit.paper_id, edit.unit_id, level)
            refresh(group_id, "a member's role was rewritten")
            if len(_members(edited, group_id)) > 1:
                role = edited.graph.graph.nodes[group_id].get("role_statement", "")
                fit(group_id, role, [(edit.paper_id, edit.unit_id)], "its role was rewritten")
    plan = {
        "edit": _edit_key(edit),
        "base_graph_hash": before,
        "calls": calls,
        "affected": affected,
        "locked": locked,
        "estimate": {
            "calls": len(calls),
            "input_tokens": sum(c["input_tokens"] for c in calls),
            "usd": round(sum(c["est_usd"] for c in calls), 6),
            "method": f"characters / {CHARS_PER_TOKEN}; list prices {PRICES}; an estimate",
        },
    }
    plan["plan_hash"] = hashlib.sha256(
        json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]
    return plan


def _edit_key(edit: Edit) -> dict[str, Any]:
    """The parts of an edit that decide its plan (not its ID, time, author or note)."""
    return edit.model_dump(
        exclude={"edit_id", "time", "author", "note", "scope"}, exclude_none=True
    )


# ---- Phase 2: accept and make exactly the previewed calls ------------------------


def _claude_role(client: Any, context: dict[str, Any]) -> tuple[str, dict]:
    cfg = load_pipeline_config(DEFAULT_CONFIG)
    prompt_ref = next(
        s.prompt for s in cfg.stages if s.handler == "generate_section_group_role_statements"
    )
    system = (cfg.prompt_root / prompt_ref / "system.md").read_text(encoding="utf-8").strip()
    system += (
        "\n\nHere there is no latest_paper: the group lists each member with its role "
        "statement and text."
    )
    schema = without_constraints(
        read_json(cfg.prompt_root / "shared" / "role-statement-output.schema.json"), {"minLength"}
    )
    response = client.messages.create(
        model=cfg.model.name,
        max_tokens=1024,
        system=system,
        output_config={"format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
    ).model_dump(mode="json")
    text = "".join(b["text"] for b in response["content"] if b["type"] == "text")
    return json.loads(text)[ROLE_FIELD].strip(), response.get("usage", {})


def accept(
    run_dir: Path,
    revision: str,
    edit: Edit,
    plan_hash: str,
    *,
    claude: Any = None,
    jev_choose: Callable[[dict], dict] | None = None,
) -> dict[str, Any]:
    """Log a global edit whose preview the expert accepted, and make its calls."""
    run_dir = run_dir.resolve()
    plan = preview(run_dir, revision, edit)
    if plan["plan_hash"] != plan_hash:
        raise StalePlan("The run or its edits changed since this preview; preview again")
    append(run_dir, edit)
    rebuild(run_dir, revision)
    out = run_dir / "edits" / FOLLOWUPS_DIR / f"{edit.edit_id}.json"
    if any(c["provider"] == "claude" for c in plan["calls"]) and claude is None:
        from anthropic import Anthropic

        claude = Anthropic(api_key=load_api_key(REPO_ROOT, "ANTHROPIC_API_KEY"), max_retries=0)
    if any(c["provider"] == "jev" for c in plan["calls"]) and jev_choose is None:
        jev_choose = JevClient(JevSettings(), REPO_ROOT, out.parent / "jev-responses").choose
    suggestions = []
    with tempfile.TemporaryDirectory() as tmp:
        edited = _edited(run_dir, revision, Path(tmp))
        units = _units(edited)
        for index, call in enumerate(plan["calls"], 1):
            sid = f"s{index}"
            if call["kind"] == "group_role_refresh":
                role, usage = _claude_role(claude, _role_context(edited, call["group_id"]))
                suggestions.append(
                    {
                        "id": sid,
                        "kind": "group_role",
                        "group_id": call["group_id"],
                        "role_statement": role,
                        "why": call["why"],
                        "usage": usage,
                    }
                )
            else:
                key = call["units"][0]
                paper_id, unit_id = key.split(":", 1)
                answer = jev_choose(_fit_body(call["role"], units[(paper_id, unit_id)]["text"]))
                score = answer["answers"]["fits"]["noul"]
                suggestions.append(
                    {
                        "id": sid,
                        "kind": "fit",
                        "group_id": call["group_id"],
                        "unit": key,
                        "score": score,
                        "fits": score > 0.5,
                        "role": call["role"],
                    }
                )
    record = {"edit_id": edit.edit_id, "plan": plan, "suggestions": suggestions, "decisions": {}}
    write_json(out, record)
    return record


def decide(
    run_dir: Path, revision: str, author: str, edit_id: str, suggestion_id: str, accept_it: bool
) -> dict[str, Any]:
    """Accept or reject one suggestion; an accepted one is logged as an ordinary edit."""
    path = run_dir / "edits" / FOLLOWUPS_DIR / f"{edit_id}.json"
    record = read_json(path)
    suggestion = next((s for s in record["suggestions"] if s["id"] == suggestion_id), None)
    if suggestion is None:
        raise ValueError(f"No suggestion {suggestion_id} for {edit_id}")
    if suggestion_id in record["decisions"]:
        raise ValueError(f"Suggestion {suggestion_id} was already decided")
    note = f"Accepted suggestion {suggestion_id} of {edit_id}"
    logged = None
    if accept_it:
        from .replay import check

        if suggestion["kind"] == "group_role":
            edit = new_edit(
                author,
                "group_role",
                group_id=suggestion["group_id"],
                role_statement=suggestion["role_statement"],
                note=note,
            )
        elif suggestion["fits"]:
            raise ValueError("This unit fits its group; there is nothing to change")
        else:
            paper_id, unit_id = suggestion["unit"].split(":", 1)
            with tempfile.TemporaryDirectory() as tmp:
                edited = _edited(run_dir, revision, Path(tmp))
                is_section = any(
                    s.id == unit_id
                    for p in edited.papers
                    if p.paper_id == paper_id
                    for s in p.sections
                )
                parent = (
                    "root"
                    if is_section
                    else edited.graph.graph.nodes[edited.home(paper_id, unit_id, "paragraph")][
                        "parent_id"
                    ]
                )
            edit = new_edit(
                author,
                "move_section" if is_section else "move_paragraph",
                paper_id=paper_id,
                unit_id=unit_id,
                new_group_parent=parent,
                note=note,
            )
        check(run_dir, edit, revision)
        append(run_dir, edit)
        rebuild(run_dir, revision)
        logged = edit.edit_id
    record["decisions"][suggestion_id] = {"accepted": accept_it, "by": author, "logged": logged}
    write_json(path, record)
    return record


def stored(run_dir: Path) -> dict[str, Any]:
    """Every stored follow-up record, by the edit it follows."""
    folder = run_dir / "edits" / FOLLOWUPS_DIR
    if not folder.is_dir():
        return {}
    return {p.stem: read_json(p) for p in sorted(folder.glob("edit-*.json"))}
