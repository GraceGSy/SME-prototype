# Pipeline flow

The supported pipeline builds an ordered, role graph from canonical
documents. Extraction prepares a new source once; graph construction never
extracts it. Language models make bounded role statement and match judgments. Python
validates those judgments, applies graph rules, and writes inspectable outputs.
This is an SME-inspired comparison system, not the canonical symbolic SME.

## The matching process, at any level (Nov 19, 2026)

**Start with [docs/matching/README.md](docs/matching/README.md):** one diagram and a
short walkthrough of how each new document joins the graph. Sections and paragraphs
follow the same steps. Since November 19, both levels use a Jev shortlist of 10
(`--shortlist`, default 10), fan-in (`--no-fan-in` turns it off) and a 0.10 close-call
margin (`--close-call-margin 0` turns it off), so the older
`--section-fan-in` and `--paragraph-shortlist` flags are no longer needed.

![How a new document joins the graph](docs/diagrams/matching-process.png)

## Section flow as of Nov 18, 2026 (before the shortlist)

The runs on the public catalog since November 17 use section matching only, with
Jev for every match decision and Claude for role statements. The November 18
runs also enable section fan-in (`start --section-fan-in`).

![Section matching with Jev and section fan-in](docs/diagrams/section-fan-in-flow.png)

- **Paper 2** asks Jev one Choice question per new section (over all nodes) and
  one per node (over all new sections), each with `NO_MATCH`.
- **Paper 3 and later** ask one yes/no question per (section, node) pair. A
  section with one yes picks that node; two or more yeses go to one ranking
  question over just those nodes. Nodes pick among the sections that said yes
  to them the same way. A yes/no question shows the focus paper and the node's
  latest paper in full. Jev's default limit is 32k tokens per question (about two
  papers); a request over that is resent unchanged with TypeSafe's long-context
  header (262k), always on since Nov 18. Paper text is never dropped to make a
  yes/no fit: if long context also rejects it, the run stops. (Before Nov 18 a
  too-large yes/no was asked again with the node's member sections only, logged
  as `pair_context_reduced`; the five-paper fan-in v2 run did this for 33 pairs.)
  A ranking shows the focus paper in full and each option's member sections and
  role; if that is too large even for long context, it is split in half and the
  two winners are ranked again.
- **Reconcile** is Python only: reciprocal picks become core members; a one-way
  pick immediately next to a same-paper core in the chosen node becomes a fan-in
  member; fan-in never chains through another fan-in member. With Jev, every
  fan-in join (forward, reverse and in singleton recovery) first asks one fresh
  yes/no whether the moving unit fits the target group, and joins only above 0.5
  (`--no-fan-in-check` skips it). Each check is journaled as `fan_in_checked`; a
  no adds `fan_in_blocked`; an accepted `*_fan_in_added` event carries
  `check_score` and `check_attempt_id`.
- **Singleton recovery** runs once per paper on a frozen snapshot, with the same
  question method and the same core/fan-in rules.
- **Group roles** are rewritten by Claude for nodes whose membership changed.
- **Subsection rescue** (on by default; `--no-subsection-rescue` skips it) runs from
  paper 2 on (`RESCUE_FROM_PAPER`), after a paper's
  paragraph matching and recovery. A subsection with fewer than half of its paragraphs
  in a mutual match or recovery merge (fan-in not counted) is asked, as one section unit
  with a Claude role statement, against every other section group with the same
  shortlist, yes/no, ranking and close-call steps; a one-way pick is enough. Events:
  `subsection_rescue_checked` (match fraction, outcome, attempts), then on a pick
  `member_removed`/`node_removed` for each paragraph, `subsection_reassigned` on the
  target section group, and normal paragraph matching under that group. The section
  keeps its own group; exports list the group's `subsections` and the section's
  `spans_group_ids`.

Source: [`section-fan-in-flow.dot`](docs/diagrams/section-fan-in-flow.dot)
(also [SVG](docs/diagrams/section-fan-in-flow.svg)). Regenerate with:

```powershell
dot -Tpng -Gdpi=150 docs/diagrams/section-fan-in-flow.dot -o docs/diagrams/section-fan-in-flow.png
```

## Implemented Jev flow

Jev selection is available with `start --jev`. The
[detailed diagram](docs/diagrams/jev-pipeline.svg) shows the full run lifecycle,
both matching directions, singleton recovery, oversized-pool selection,
fixed-target evidence, caching, failure recovery, viewer export, and run comparison.
The [Jev guide](docs/jev.md) gives exact startup and minimal-run commands.

![Implemented Jev pipeline](docs/diagrams/jev-pipeline.png)

Jev chooses candidates through TypeSafe's Choice endpoint: a has-match yes/no gate,
then a ranking when several options pass. The generative provider (Claude) writes role
statements only; Jev's matches get no generated explanation. Python retains all graph
rules.

## From source to viewer

![Source-to-viewer pipeline](docs/diagrams/pipeline-overview.png)

```mermaid
flowchart TD
    Raw["New PDF, TXT, or XHTML"]:::input
    Extract["Optional one-time extraction<br/>native Skill plus selected provider"]:::model
    Content["Canonical content JSON<br/>and extraction provenance"]:::artifact
    Prepared["Existing prepared JSON"]:::input
    Manifest["Ordered manifest<br/>start: 2+ documents; add: new documents"]:::input
    Validate["Validate source contract<br/>and derive positional IDs"]:::det
    Start["start / add<br/>freeze inputs and policy"]:::det
    Saved["Existing run with<br/>frozen inputs and policy"]:::input
    Retry["retry<br/>reuse saved inputs and policy"]:::det
    Judge["For each document in order:<br/>role statement and match judgments"]:::model
    Graph["Apply reciprocal, fan-in, and<br/>singleton rules in Python"]:::det
    Outputs["Immutable revision:<br/>events, reports, graph, viewer dataset"]:::artifact
    Viewer["Local viewer or static package<br/>Passage Groups, Paper Map, Explorer"]:::det

    Raw --> Extract --> Content --> Manifest
    Prepared --> Manifest
    Manifest --> Validate --> Start --> Judge --> Graph
    Saved --> Retry --> Judge
    Graph -->|next document| Judge
    Graph -->|after last document| Outputs --> Viewer

    classDef input fill:#edf4f8,stroke:#30637d,color:#173747;
    classDef model fill:#fff0d8,stroke:#bc6c13,color:#603704;
    classDef det fill:#e7f4e8,stroke:#327144,color:#173e23;
    classDef artifact fill:#f1eafb,stroke:#7054a0,color:#382459;
```

`python -m pipeline.extraction` calls the extraction Skill only for new source
bytes, retains the first response, and publishes content with a pending source
review. `python -m pipeline.source_review` checks coverage/order/boundaries and
records approval after original-source review. Newly extracted inputs cannot
pass the validation stage without that approval. Identical sources reuse an
approved copy without another extraction; frozen run inputs retain its receipt.
`python -m pipeline.incremental_graph.cli validate` makes no model calls.
`start` creates a run from at least two documents; `add` appends only new
documents; `retry` takes no manifest and reuses saved inputs. Every execution
writes a new revision and replays the ordered sequence,
reusing completed judgments whose inputs and policy are unchanged. A failed
revision does not replace the last successful one. Viewer build, serving, and
packaging make no model calls.

## One document insertion

![Per-document graph stages](docs/diagrams/document-insertion.png)

```mermaid
flowchart TD
    Paper["Next prepared document<br/>in manifest order"]:::input
    Mode{"Granularity"}:::det
    Structural["Structural phase<br/>1. Reuse/generate section role statements<br/>2. Match units and groups both ways<br/>3. Reconcile reciprocal choices<br/>4. Set group role statements<br/>5. Revisit singletons and refresh role statements"]:::model
    Older["Recompare paragraphs from older<br/>sections absorbed into shared groups"]:::model
    Root["Paragraph-only: one section per<br/>document joins a deterministic shared root"]:::det
    Paragraph["Paragraph phase, within each exact structural group<br/>1. Reuse/generate role statements with adjacent context<br/>2. Match paragraphs and groups both ways<br/>3. Reconcile reciprocal cores and adjacent fan-in<br/>4. Set group role statements<br/>5. Revisit singletons and refresh role statements"]:::model
    Next{"More documents?"}:::det
    Export["Finalize journal; export graph,<br/>correspondences, replay, singleton report,<br/>and viewer dataset"]:::artifact

    Paper --> Mode
    Mode -->|section| Structural --> Older --> Paragraph
    Mode -->|paragraph-only| Root --> Paragraph
    Paragraph --> Next
    Next -->|yes| Paper
    Next -->|no| Export

    classDef input fill:#edf4f8,stroke:#30637d,color:#173747;
    classDef model fill:#fff0d8,stroke:#bc6c13,color:#603704;
    classDef det fill:#e7f4e8,stroke:#327144,color:#173e23;
    classDef artifact fill:#f1eafb,stroke:#7054a0,color:#382459;
```

Orange stages mix model judgments and deterministic Python reconciliation;
the model is called only when a role statement is missing or a judgment is not
already in the run cache. Each match request selects one eligible
candidate or null; it does not return a batch of matches. Python accepts
reciprocal selections, applies the limited paragraph adjacency rule, and keeps
unaccepted selections as provenance. Structural singleton recovery can absorb
an older section. The runner then compares that section's existing paragraphs
inside their new shared scope before processing the incoming document's
paragraphs. Paragraph-only mode skips structural model judgments but still
runs paragraph recovery.

See [architecture](docs/architecture.md) for the exact rules and
[data contracts](docs/data-contracts.md) for input and output schemas. The
[README](README.md) gives commands for a first run and a new corpus.

## Current matching decisions

These diagrams describe the maintained working-tree implementation, not the
frozen policies of historical runs. Orange boxes identify model judgments;
green boxes identify deterministic rules. No matching behavior was changed to
make these diagrams.

![Current matching decisions](docs/diagrams/matching-current.png)

The initial pass compares one incoming unit against its entire allowed node
pool, then independently compares each node against the incoming unit pool.
For nonempty pools, this is `N + G` logical judgments, not `N * G` pairwise
requests. Caching, native provider steps, and evidence retries affect the actual
API-call count. Paragraph candidates must share the exact structural node and cannot already contain the incoming paper.
Empty pools make no match judgments.

Python checks reciprocal top-1 selections and source quotation attribution.
Paragraph-only fan-in additionally permits immediate core neighbors, including
qualifying existing nodes whose members are each adjacent to same-paper target
cores. This is a local membership rule, not a formal global structural
alignment. The shared-role and participant-consistency requirements are model
instructions; no independent semantic verifier checks them. Group-role statement
generation labels accepted evidence and does not reconsider membership.
Quote-attribution and quote-length failures receive up to two additional
attempts using the same source pool. Other contract failures or exhausted
evidence retries stop the revision; valid cached judgments are revalidated.

## Singleton recovery

![Current singleton recovery](docs/diagrams/singleton-recovery.png)

Recovery takes one frozen snapshot per level per document insertion. A node
with one member can target an established node with more than one member.
Same-level and exact-parent restrictions apply. Cross-paper core candidates
are not restricted to geographic neighbors. Only same-paper paragraph fan-in
requires immediate adjacency to an accepted core. The reverse pool contains
all eligible core singletons, not just forward proposers. Recovery does not
compare singletons with each other or repeat until convergence.

The implementation is in
[`runner.py`](pipeline/incremental_graph/runner.py),
[`match_rules.py`](pipeline/incremental_graph/match_rules.py),
[`evidence.py`](pipeline/incremental_graph/evidence.py), and
[`judgments.py`](pipeline/incremental_graph/judgments.py).
[`match_evidence.py`](pipeline/incremental_graph/match_evidence.py) owns quote
attribution; [`match-role`](prompts/skills/match-role/SKILL.md) owns the bounded semantic
matching instructions.

The editable Graphviz sources live beside the PNGs. Regenerate these two images
with Graphviz installed:

```powershell
dot -Tpng -Gdpi=144 docs/diagrams/matching-current.dot -o docs/diagrams/matching-current.png
dot -Tpng -Gdpi=144 docs/diagrams/singleton-recovery.dot -o docs/diagrams/singleton-recovery.png
```
