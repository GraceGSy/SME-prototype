# Data Contracts

The current pipeline rejects older pairwise run formats, epoch files, aliases,
and malformed model output rather than normalizing them.

## Canonical Source

`pipeline/document.py` owns validation. A document is a nonempty nested array:

```json
[
  {
    "section_name": "Results",
    "section_number": "1",
    "paragraphs": [
      {"paragraph_number": 0, "text": "Lead-in text."}
    ],
    "subsections": [
      {
        "section_name": "Findings",
        "section_number": "1.1",
        "paragraphs": [
          {"paragraph_number": 0, "text": "Finding text."}
        ]
      }
    ]
  }
]
```

The extractor numbers top-level sections from 1 in source order (including the
abstract) and restarts subsection numbers at each parent, e.g. 3.1, 3.2. Original
section references inside prose are not rewritten. Paragraph storage indexes are exact integers,
zero-based, contiguous, and restart inside each paragraph array. Text must be a
nonblank string; its whitespace is preserved. Unknown fields are errors.

`role_statement` is optional metadata on a section, subsection, or
paragraph. Extraction omits it; the graph reuses valid existing role statements and
generates missing ones. It is not an alternate document format or an identity.

Stable IDs derive from array positions: `s0001`, `s0001.ss0001`,
`s0001.p0001`, `s0001.ss0001.p0001`. Changing role statements or labels leaves
identity unchanged; reordering source structure changes it by design.

## Prepared-Source Review

New extractions write `content.provenance.json` with
`requires_source_review: true`, `content.review.json`, and `content.review.html`.
Graph loading requires an approved receipt with matching authored-content hash,
passing coverage/order checks, no unresolved issues, and reviewer/notes/time.
TXT/XHTML paragraph-boundary checks must pass; PDF/layout boundaries need
explicit original-source review. Approval does not certify generated role statements
or semantic matches. Older manually prepared files without this marker remain
accepted, not automatically verified.

The strict version-1 receipt records source/reference/content SHA-256 values,
`boundary_mode`, `coverage_ok`, `order_ok`, `boundary_ok`, `paragraph_count`,
`issues`, and review status/attribution. Authored-content hashing excludes
role statement metadata and JSON formatting. Raw-source hashing is byte-exact.
Frozen inputs include approved receipts in the directory integrity hash.

`_cache/source-extractions/<source-sha256>/` retains the first request and
response, plus an approved source copy when available. A source is never
automatically re-extracted because a model changes or a previous output failed
local checks. Correct the saved content and review it; do not replace the raw
source merely to trigger a second call.

## Ordered Manifest

```yaml
schema_version: 1
max_granularity: section
papers:
  - paper_id: paper_a
    title: Paper A
    file: content/paper_a.json
  - paper_id: paper_b
    title: Paper B
    file: content/paper_b.json
```

Paths resolve relative to the manifest. Paper IDs use letters, digits, dashes,
or underscores and must be unique. Allowed granularity is `section` or `paragraph`;
omitted granularity intentionally defaults to
`section`. Misspelling it is an error, not an invitation to use that default.

Paragraph mode requires one top-level section with no subsections. A flattened
whole-story file is an explicitly stored derivative, never an implicit runtime
conversion.

## Judgment

One request contains one focus and the complete eligible candidate pool.
The focus has no selectable identity. Candidate IDs are output handles.
Paragraph evidence uses `previous_paragraph`, `paragraph_under_consideration`,
and `next_paragraph` in reading order. Only the paragraph under consideration is
matched; neighbors are context, with null at a structural owner's boundary.
Neither focus nor member windows expose paragraph IDs, numbers, or labels.
Each unit carries an anonymous `paper_key`, stable within the run. Group members
remain ordered by paper, then source order. Members with the same key form one
paper's accepted contribution; each paper must support the shared role and each
member must contribute directly. Matching and role statement generation share this
instruction and retain constructed examples. The key is not an output handle.
Source text and generated metadata are not rewritten to remove numbers in prose.
The exact response is:

```json
{"target_id": null, "basis": "No supplied candidate performs the same role.", "evidence": {"focus": [], "target": []}}
```

For a match, `target_id` must exactly equal one supplied candidate ID. A missing
field, blank basis, extra field, wrong type, or invented ID is invalid.
For a non-null selection, `evidence.focus` and `evidence.target` each contain one
short verbatim quotation per center, in the supplied member order. A unit has
one center; a group has one per member. Each quote must be nonempty, at most 240
characters, and an exact substring of that center's `full_text`. Neighbor text,
another member's text, paraphrases, and whitespace repairs are not accepted.
Abstentions require both arrays empty. Quotes establish attribution, not semantic
correctness: the basis must still explain the shared role rather than word overlap.
The shared schema and caller instructions live in `prompts/graph/shared/` and agree
with the repository Skills. Historical two-field responses are not accepted by this
contract and must not receive fabricated evidence during replay.

Role statement requests return exactly `role_statement` with a nonblank
declarative string. Historical `question_this_text_answers` annotations are readable but never used as role statements. A new run regenerates missing statements; it does not change archived questions. New viewer snapshots use version 2 with `role_statement` on groups; version 1 keeps `overarching_question`. There is no batched-result interface.

## Run Storage

```text
runs/<run>/
  run.json
  inputs/revision-0001/
    manifest.yaml
    paper-0001.json
    paper-0001.review.json    # when a source approval exists
    paper-0002.json
  cache/
  revisions/revision-0001/
    config.json
    provenance/attempts.jsonl.xz   # attempts.jsonl while the run is going
    provenance/events.jsonl.xz     # events.jsonl while the run is going
    stages.json.xz                 # stages/*.json while the run is going
    summary.json
    reports/singletons.json
    dataset/
```

When a revision finishes, it is compacted: the two journals are stored as `.xz`
(they repeat whole papers in every prompt, so they shrink about 25x), the stage
results are merged into `stages.json.xz`, and the copies of the event log that
`events.json` and `dataset/graph-replay.json` used to hold are dropped
(`graph-replay.json` keeps its layouts and names `events_file`). The viewer dataset
stays plain JSON. Read journals with
[`journal_files.py`](../pipeline/incremental_graph/journal_files.py)
(`read_events`, `read_attempts`, `read_stage`), which accept either form, so older
and unfinished runs load too. `python -m pipeline.incremental_graph.compact runs/<run>`
compacts runs saved before Dec 3. Frozen inputs stay in the run: retry needs them,
and their prepared originals are often outside Git under `output/`.

`run.json` stores the current successful revision, latest attempted revision,
input hashes, latest resolved configuration, and scientific policy fingerprint. Failed execution
does not replace the successful pointer. Retry uses frozen inputs and a new
revision directory, with content-addressed judgment reuse.

Each revision's `config.json` preserves that attempt's complete settings. Retry
can change execution guards and timeouts without invalidating cached judgments;
model identity, generation settings, prompts, Skills, and matching logic remain
protected by policy checks. Run comparison uses the revision's configuration,
falling back to `run.json` only for older revisions without a configuration snapshot.

A failure record may be written under its revision. An interruption can leave a
partial revision; do not edit its inputs or treat it as a successful dataset.

Each insertion records `section_rerepresentation` and
`paragraph_rerepresentation` stages (the former is omitted in paragraph-only
mode). Realignment records both `singleton_to_group` and `group_to_singleton`
decisions. Both use exactly the same target-or-null response contract above.
When older sections merge, `recursive_paragraph_matching` records their child
comparison batches. These use the same paragraph matching prompts and rules.
For insertion comparisons, `match_recorded.unit_paper_id` identifies the paper being compared as the new
scope contribution; `paper_index` identifies when the comparison occurred.
Older events omit `unit_paper_id` because the two always coincided.

The singleton report uses only recorded events. It gives each paragraph outside
a shared group one operational reason: `never_compared`,
`selected_without_acceptance`, `model_abstained`, or `candidate_only`. Exposure
means appearing as a focus or eligible candidate, not merely as neighbor context.
Non-null outgoing or incoming selection takes precedence over abstentions in
other calls. Attempt IDs link back to the unmodified judgment provenance.
Final-snapshot recovery eligibility is separate from these historical outcomes:
same-scope singleton peers are excluded by recovery, but newly eligible peers
are compared by recursive insertion. A same-paper established target is eligible
only for paragraph fan-in beside an accepted core. The report
does not claim that an eligible target was examined or that a selection was sound.

## Viewer Export

`manifest.json` and one JSON file per paper preserve source order.
`final_snapshot.json` partitions paragraphs into shared groups and singletons,
and includes structural groups. Every paragraph has exactly one membership.
A shared group represents at least two papers; a singleton exactly one.

The graph export also writes `graph-replay.json` for audit. It has an ordered
event stream, paper order, layouts, and final graph hash. Mutation events
create/update/merge nodes and add containment edges. Judgment/projection/fan-in
annotations are not extra mutations.
Realignment `node_merged` events require `attempt_id` and `reverse_attempt_id`.
The `recursive_paragraph_matching` merge reason also records both attempts.
`node_reparented` records a paragraph node's old and new structural parent;
replay updates both node scope and member ownership without changing identity.
The reader site does not load or package this audit file.

The exporter also writes `graph.json`, `correspondences.json`, and
`correspondences.md` for analysis. Packaging copies only viewer-required data.

`pipeline/viewer/src/contracts.ts` defines exact viewer wire shapes and exports
JSON Schema during the build. No empty `bidirectional_matches.json`,
`representative_members` duplicate, or blank predecessor/successor field remains.

Participant IDs are exactly two uppercase letters plus three digits, with a
configured prefix. The browser does not trim or uppercase a malformed ID.
