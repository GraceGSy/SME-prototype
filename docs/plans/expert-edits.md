# Plan: expert edits on a finished run

Status: steps 1 (edit log and replay) and 2 (edit controls in the local inspector) are built,
Dec 17, 2026; steps 3 and 4 are not.

## Using step 2

Start the local server (`python -m pipeline.viewer.server runs --port 8073`) and open a unit in
the Run inspector (`/trace`). The "Expert edits (this machine only)" panel moves the unit (to a
group under its own section group, a group under another section group, or a new group of its
own), rewrites its role and its group's role, and lists the edits that touch it with undo. Every
change is checked, logged and rebuilt at once. The results viewer then offers "Revision N with
expert edits" next to the run's own revision, in Passage Groups, Paper Map and Explorer; picking
the run's revision shows the original. Edits are accepted only from this machine, and the public
site stays read-only. The page still tells the run's own story; the panel shows where the unit
stands after the edits.

## Using step 1

```bash
python -m pipeline.edits runs/<run> move --author "Name" --paper mesotext --unit s0003.ss0002.p0001 --to paragraph-group-...
python -m pipeline.edits runs/<run> move --author "Name" --paper mesotext --unit s0008 --new
python -m pipeline.edits runs/<run> group-role --author "Name" --group section-group-... --role "..."
python -m pipeline.edits runs/<run> unit-role --author "Name" --paper ... --unit ... --role "..."
python -m pipeline.edits runs/<run> undo --author "Name" edit-...
python -m pipeline.edits runs/<run> rebuild
```

Edits are appended to `runs/<run>/edits/<author>.jsonl` after a check that they apply.
`rebuild` replays them onto the run's final graph and writes `runs/<run>/edited/<revision>/`
(`dataset/` in the viewer format, `provenance/events.jsonl` with the run's events followed by
the edits', `locks.json`, `edits.json`). The run's own revision is not touched. Code:
[pipeline/edits/](../../pipeline/edits/) (`log.py` the log, `replay.py` the replay,
`__main__.py` the command line).

## What an expert can change

1. Where a unit sits: move a section, or a paragraph, into another group, or out on its own.
2. A role statement: of a section, a paragraph, or a group.

Each edit is either **local** (change only that thing) or **global** (also update what depends
on it). The expert picks the scope per edit; local is the default.

## Core idea: edits are an overlay, not a rerun

- A finished revision stays untouched. Edits go in an append-only log beside it,
  `runs/<run>/edits.jsonl`, one JSON line per edit:
  `{edit_id, author, time, kind, target, before, after, scope, reason}`.
- Applying edits = load the run's final graph (`graph.json`), replay the edits with the
  graph operations the pipeline already uses (`remove_member`, `add_member`, `create_group`,
  `set_role_statement`, `assign_subsection`, singleton handling), then export a new revision
  (`revision-000N`, label "expert edits"). Nothing is recomputed unless the edit is global.
- Every applied edit is journaled like a model step, with `source: "expert"`, so the
  inspector and viewer show it in a unit's history next to the model's decisions.
- Edited units and groups are **pinned**: later automated steps (`add` paper 6, `retry`,
  rescue, fan-in) may not move them or rewrite their role.

## Propagation by edit type

| Edit | Local (default) | Global (optional, shown with its cost first) |
|---|---|---|
| Rename a group's role | Set the role; pin it. Nothing else changes. | One Jev yes/no per member, "does this member do this role?" Misfits are flagged, not moved. About 1 call per member, a fraction of a cent each. |
| Change a unit's role | Set the role; pin it. | Regenerate its group's role (1 Claude call with the cached paper, ~$0.02), and one Jev yes/no that the unit still fits its group. |
| Move a paragraph to another group in the same section group | Remove from old group, add to new as `core`, pin. Old group of one becomes a singleton (copies its member's role); an empty group is removed. | Regenerate both groups' roles (2 Claude calls, ~$0.04). Offer to move its adjacent fan-in members with it. |
| Move a paragraph under a different section group | Same as above; recorded as an expert cross-section placement, since the pipeline itself never does this for single paragraphs. | Same as above. |
| Move a section to another section group (or out on its own) | Move the section only. Its paragraph groups keep their members but are marked "scope changed" for review. | Re-match its paragraphs inside the new section group with the existing path that already does this for rescued subsections and absorbed sections (`_recurse_reparented_sections`): shortlist, yes/no, ranking, about 12 Jev calls per paragraph at most, a few cents per section, plus group-role refreshes. |

Global work runs as a small job with the run's own cache, so only new questions are paid for,
and the expert sees the call count and price before confirming. Global steps propose; they do
not silently override other pinned edits.

## Easiest way to update the graph

Do not rerun the pipeline. Replay edits onto the final graph with the existing `RoleGraph`
operations, run the same deterministic clean-up the runner already does (singletons, empty
groups, hierarchy edges, rescued-subsection bookkeeping), and export with `export_revision`.
That keeps one code path for model and expert changes, and the viewer needs no new data format.

## Build order

1. **Edit log and replay (no UI):** `pipeline/incremental_graph/edits.py` with the schema,
   `apply_edits(graph, edits)`, pins, and a CLI
   `python -m pipeline.incremental_graph.edits apply runs/<run>` that writes a new revision.
   Tests: each edit kind, local versus global, replay is deterministic, pins survive `add`.
2. **Local editing UI in the run inspector (:8073):** the local server gains a `POST /edits`
   endpoint; the Paper Map and Passage Groups views get "Move to…" and inline role editing,
   with a Local/Global toggle and a cost preview for global. The public Vercel site stays
   read-only; publish edited revisions by re-packaging, as now.
3. **Global propagation jobs:** group-role refresh, member-fit checks, and section re-matching,
   reusing `CachedJudgments` and the Jev selector with the run cache.
4. **Pins in later runs:** `add` and `retry` respect pinned placements and roles.

## Open questions

- Who edits, and where: only locally in the inspector, or on a shared site (needs sign-in and a
  write backend)?
- Should global changes apply immediately, or be proposed for the expert to accept one by one?
- Should expert edits count as ground truth for evaluation, kept separate from model output?
