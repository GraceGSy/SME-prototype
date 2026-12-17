"""Command line for expert edits: add, undo, list and rebuild.

    python -m pipeline.edits runs/<run> list
    python -m pipeline.edits runs/<run> group-role --author A --group G --role "..."
    python -m pipeline.edits runs/<run> unit-role --author A --paper P --unit U --role "..."
    python -m pipeline.edits runs/<run> move --author A --paper P --unit U (--to G | --new [PARENT])
    python -m pipeline.edits runs/<run> undo --author A EDIT_ID
    python -m pipeline.edits runs/<run> rebuild

A global edit (``--scope global``) is previewed first, with no model call:
``--preview`` prints its calls, what they could change, what is locked, the estimated
price and a plan hash; ``--accept HASH`` logs the edit and makes exactly those calls.
Their answers are suggestions:

    python -m pipeline.edits runs/<run> suggestions
    python -m pipeline.edits runs/<run> decide --author A EDIT_ID SUGGESTION_ID accept|reject

``move`` moves a section when the unit is a section, otherwise a paragraph. ``--new`` starts
a new group: for a paragraph under PARENT (a section group; default its current one), for a
section at the top level. Every command but ``list`` and ``rebuild`` checks the edit against
the run and the edits already logged before appending it.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import followups
from .log import append as append_edit
from .log import new_edit, read
from .replay import EditedRun, EditError, check, rebuild


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("run_dir", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    commands.add_parser("rebuild")
    commands.add_parser("suggestions")
    decide = commands.add_parser("decide")
    decide.add_argument("--author", required=True)
    decide.add_argument("edit_id")
    decide.add_argument("suggestion_id")
    decide.add_argument("decision", choices=["accept", "reject"])
    for name in ("group-role", "unit-role", "move", "undo"):
        command = commands.add_parser(name)
        command.add_argument("--author", required=True)
        command.add_argument("--note", default="")
        if name != "undo":
            command.add_argument("--scope", choices=["local", "global"], default="local")
            command.add_argument("--preview", action="store_true", help="global: show the plan")
            command.add_argument("--accept", metavar="PLAN_HASH", help="global: run this plan")
    commands.choices["group-role"].add_argument("--group", required=True)
    commands.choices["group-role"].add_argument("--role", required=True)
    for name in ("unit-role", "move"):
        commands.choices[name].add_argument("--paper", required=True)
        commands.choices[name].add_argument("--unit", required=True)
    commands.choices["unit-role"].add_argument("--role", required=True)
    where = commands.choices["move"].add_mutually_exclusive_group(required=True)
    where.add_argument("--to", help="an existing group to join")
    where.add_argument("--new", nargs="?", const="", help="start a new group (optional parent)")
    commands.choices["undo"].add_argument("edit_id")
    args = parser.parse_args()

    if args.command == "list":
        for edit in read(args.run_dir):
            print(edit.model_dump_json(exclude_none=True))
        return
    if args.command == "rebuild":
        print(rebuild(args.run_dir))
        return
    if args.command == "suggestions":
        print(json.dumps(followups.stored(args.run_dir), indent=2))
        return
    revision = read_revision(args.run_dir)
    if args.command == "decide":
        record = followups.decide(
            args.run_dir,
            revision,
            args.author,
            args.edit_id,
            args.suggestion_id,
            args.decision == "accept",
        )
        print(json.dumps(record["decisions"][args.suggestion_id]))
        return
    common = {"author": args.author, "note": args.note}
    if getattr(args, "scope", "local") == "global":
        common["scope"] = "global"
    if args.command == "group-role":
        edit = new_edit(kind="group_role", group_id=args.group, role_statement=args.role, **common)
    elif args.command == "unit-role":
        edit = new_edit(
            kind="unit_role",
            paper_id=args.paper,
            unit_id=args.unit,
            role_statement=args.role,
            **common,
        )
    elif args.command == "undo":
        edit = new_edit(kind="undo", undoes=args.edit_id, **common)
    else:
        edit = _move(args, common)
    try:
        if edit.scope == "global":
            if args.preview or not args.accept:
                print(json.dumps(followups.preview(args.run_dir, revision, edit), indent=2))
                return
            record = followups.accept(args.run_dir, revision, edit, args.accept)
            print(json.dumps({"logged": edit.edit_id, "suggestions": record["suggestions"]}))
            return
        check(args.run_dir, edit)
    except (EditError, ValueError) as error:
        raise SystemExit(f"Not applied: {error}") from None
    append_edit(args.run_dir, edit)
    print(json.dumps({"logged": edit.edit_id, "kind": edit.kind}))


def read_revision(run_dir: Path) -> str:
    return json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["current_revision"]


def _move(args, common):
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        base = EditedRun(args.run_dir, Path(tmp))
        is_section = any(
            s.id == args.unit for p in base.papers if p.paper_id == args.paper for s in p.sections
        )
        parent = args.new
        if args.to is None and not parent:
            if is_section:
                parent = "root"
            else:
                section, _ = base.paragraph(args.paper, args.unit)
                parent = base.graph.graph.nodes[base.home(args.paper, args.unit, "paragraph")][
                    "parent_id"
                ]
    return new_edit(
        kind="move_section" if is_section else "move_paragraph",
        paper_id=args.paper,
        unit_id=args.unit,
        target_group_id=args.to,
        new_group_parent=parent if args.to is None else None,
        **common,
    )


if __name__ == "__main__":
    main()
