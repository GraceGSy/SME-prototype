# Architecture And Maintenance

## What The System Does

The goal is to expose cross-document correspondences that ordinary topical
similarity may miss: two passages about different subjects can perform a similar
explanatory, evidential, causal, or discourse function. Role statements summarize these
functions for inspection; they are not node identities or proof of equivalence.

The current implementation delegates local semantic judgments to an LLM and
keeps acceptance rules deterministic. This separation makes a mistaken judgment
auditable without hiding graph mutations inside a model response.

## Extraction

`pipeline.extraction.extract_document` uses a repository-local cache keyed by
the raw source's SHA-256. Only a new source makes an extraction request; model
or prompt changes do not re-extract existing material. It retains the first
response before local validation, sends a frozen byte-exact source snapshot,
refuses to overwrite prepared content, and reuses approved copies. A started
source with no captured response stops rather
than silently buying a second extraction. Review can adopt manually curated
content without any model call.

`pipeline.source_review` compares the complete reference token sequence,
including punctuation, with the canonical paragraphs and matched printed
headings. It detects omissions, inventions/duplication, reordering, changed
heading ownership, and paragraph merges/splits when authored boundaries are
available. Comparison ignores whitespace and Unicode compatibility encoding;
it never changes either source. HTML text uses authored blocks and excludes
markup, head metadata, scripts, and styles. PDF/layout transcripts cannot prove
authored paragraph boundaries and require original-source review. A separate,
independently prepared reference transcript can declare the intended text scope;
the reviewer must record exclusions. No OCR or automatic semantic repair is
introduced.

Every new extraction publishes a pending JSON receipt and an HTML comparison.
Approval requires no unresolved automatic discrepancies, a reviewer, and notes
confirming original-source/heading/boundary/footnote review. The receipt binds
source, reference, and authored content by hash; generated role statements are outside
its scope. The loader rejects pending, missing-required, or changed approvals.
Run snapshots copy approved receipts, so add/retry does not re-extract or
re-review earlier sources. Existing manually prepared corpora remain explicit
inputs without being retroactively certified.

## Graph Construction

`runs.py` owns start/add/retry, frozen input snapshots, policy hashes, revisions,
and the successful/latest pointers. `input_data.py` projects already-valid
canonical content into the selected granularity.

The stage order is fixed. Complete this sequence for each document before
inserting the next, whether documents arrive in one manifest or separate adds:

1. Register each paper in manifest order.
2. Reuse or generate its structural role statements.
3. Match each new structural unit against existing nodes in both directions.
4. Accept reciprocal selections; create nodes for unmatched units.
5. Generate display role statements for the structural groups.
6. Revisit all structural singletons, including those from earlier documents.
   Each selects its best eligible established group or null; each established
   group independently selects its best eligible singleton or null. Merge only
   mutual top-1 choices, excluding groups that already contain the source paper.
7. Regenerate changed structural role statements.
8. For each absorbed older section, insert its existing paragraphs into the
   destination's child scope using ordinary bidirectional matching and
   reconciliation. Retain unaccepted singleton IDs; merge accepted ones and
   update their role statements. Then process the incoming document's paragraphs
   through that same procedure within their exact structural nodes.
9. Apply the same singleton realignment algorithm to paragraph nodes, bounded
   to each exact structural node, and regenerate changed group role statements.

Both levels use one shared realignment implementation. Each pass freezes the
candidate pools and obtains all forward/reverse judgments before any merge.
The reverse pool includes all eligible reciprocal-core candidates, not just
proposers. An established group can accept at most one new reciprocal core per
pass. Paragraph fan-in additions do not consume this core selection. A later
insertion starts a fresh pass; there is no repeat-until-convergence loop.

Paragraph-only mode requires one section per document, creates a deterministic
shared root, and skips only structural LLM judgments, not paragraph realignment.
Section mode combines a section's
descendant paragraphs, including its subsections'; subsection rescue can later
move a subsection's paragraphs to another section group.

Paragraph reconciliation uses reciprocal top-1 cores and a bounded fan-in rule:
an immediately adjacent one-way selection can join a reciprocal core. Recovery
uses this same rule, including when the target already contains the source
paper. It checks adjacency to cores already accepted or accepted in this pass,
never to a fan-in member. Same-paper fan-in candidates do not compete in the
reverse core-selection pool. Section matching uses the same fan-in rule, and with Jev
every fan-in join first needs a fresh yes/no for the target group.
Unaccepted projected selections
are provenance only. The ordinary graph edges are containment edges, not
invented causal or analogical relations.

A structural singleton may already own paragraph nodes from an earlier document.
Its merge reparents those nodes and updates their member ownership, preserving
IDs and source text. Replay records these scope changes explicitly. Reciprocal
merges record both judgment attempt IDs; accepted fan-in records its one-way
selection and core anchor separately.

An absorbed singleton section has no previously accepted cross-paper child
groups. Its paragraphs are therefore new to the destination scope even when
their paper is old. Recursive child insertion compares them with the existing
paragraph nodes, including singletons, before the incoming paper is matched.
Only absorbed scopes receive this extra work; unchanged requests reuse the
content-addressed cache. Previously accepted groups are not rebuilt or split.
The ordinary matching loop is shared across levels; paragraph windows and
paragraph-only fan-in are explicit differences.

A third paper can establish a group that an older singleton now joins at either
level. Realignment still does not split previously accepted shared groups or
search all possible global relational alignments. Those are different operations,
not implicit consequences of singleton matching.

## Module Boundaries

- `runner.py`: stage orchestration, judgment requests, application of decisions.
- `evidence.py`: exact unit/node evidence and identity-free paragraph windows.
- `match_rules.py`: pure reciprocity and adjacency predicates.
- `graph.py`: deterministic mutations, stable IDs, serialization, replay.
- `judgments.py`: shared prompt rendering, fingerprints, completed-call caching,
  evidence validation, and correction retries. It has no provider SDK calls.
- `pipeline/providers/contracts.py`: the small transport interface used by
  extraction and graph judgments.
- `pipeline/providers/anthropic.py`: native Claude Skills API calls, registration,
  caching headers, file cleanup, and provider response handling.
- `pipeline/providers/openai.py`: native OpenAI Skills through Responses and hosted
  shell, cached prompt prefixes, attachment cleanup, and response validation.
- `pipeline/providers/settings.py`: strict model selection and request limits.
- `pipeline/providers/registry.py`: credentials and account-scoped skill records.
- `pipeline/providers/responses.py`: shared response storage and JSON validation.
- `pipeline/providers/limits.py`: attachment, prompt, and process-usage limits.
- `pipeline/providers/factory.py`: transport selection, separate from graph rules.
- `journal.py`: append-only attempts, events, and stage records.
- `export.py`, `correspondences.py`, `correspondence_table.py`: inspection outputs.
- `pipeline/files.py`: shared atomic JSON writes and filesystem hashes.

The viewer is plain TypeScript, not a framework rewrite. Its modules separate
wire contracts, loading, model indexing, groups, paper map, graphical explorer,
tutorial, and application wiring. The TypeScript build exports JSON Schema so
Python packaging and browser loading validate the same shapes. The graph still
exports an event replay for audit, but the dormant replay UI and its assets are
not part of the reader site.

The explorer's pattern board ranks directed reading-order transitions by the
number of documents supporting them. It adds them to an acyclic layout graph,
rejecting a transition only when it would create a cycle, then assigns rows by
longest preceding path. All original directed document edges remain available
for display; cycle rejection changes placement, never the saved mappings.
This is a deterministic layout heuristic, not a global sequence alignment.

Blocks in a row are ranked center-out by distinct-document coverage. A lone
optional role is offset from the centerline according to missing documents.
Badges always use the full loaded corpus as their denominator, even after
filtering. Side-by-side blocks are observed options near a reading stage, not
guaranteed mutually exclusive roles. Selecting a paper exposes its exact path;
skip and return arrows use outer gutters instead of crossing intervening blocks.
Clicking a block retains the existing section-unfolding and source-evidence
interaction. Layout and counts add no model judgments.

The tutorial was reduced to eight steps about the retained views, without the
old experiment-specific action-gating machinery. Participant routing remains
available through `package_study`; it is not random assignment, telemetry, or
a completed user-study infrastructure.

## Prompt Caching

Graph judgments use native Skills through the selected provider. Skill files
are not copied into the system prompt. Matching context declares `cache_prefix:
[scope, candidates]`: the transport sends cached task instructions, then cached
scope/candidates, then the changing focus without a cache marker. This applies
to both directions at both levels, including singleton realignment. Complete
eligible pools and neighbor windows are preserved, not shortened or normalized.
Role statement prompts keep unique evidence uncached rather than paying to write a
large prefix that will not repeat.

Existing cache markers also enable Anthropic's automatic caching of code
execution results within a Skill request's server-side iterations, as documented
in [server-tool caching](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-use-with-prompt-caching).
This does not guarantee that a Skill's on-demand instruction-file read will be
reused across separate judgments. Container state is independent of prompt
caching; containers and tool histories are not carried between judgments.

Extraction and graph judgments store native Skill registration records under
`_cache/` at the repository root (the graph configuration's Skill-root parent): `skill-registry.json`
for Anthropic and `skill-registry-openai.json` for OpenAI.
New runs reuse the registered ID/version for identical Skill
files; source changes create a new version, and credentials have isolated
records. This is registration reuse, not cached model output or a guarantee of
prompt-cache hits. Old per-run registries are not migrated. Local judgment
results remain run-scoped, so independent experiments do not silently share
decisions. Archiving `runs/` no longer discards the shared Skill registry.

The existing system breakpoint and the two user-prefix breakpoints use the
five-minute TTL. This leaves one of the four explicit breakpoint slots free.
According to [Anthropic's caching documentation](https://platform.claude.com/docs/en/build-with-claude/prompt-caching),
cache reuse requires an identical preceding prefix and the model's minimum
token length. Changing scope, candidates, instructions, or model settings can
prevent reuse; merely changing the focus no longer invalidates the pool prefix.
Realignment pools can differ because eligibility depends on paper membership.
Five minutes is measured from request start, so long-running Skill calls can
still outlast the cache. No longer TTL or extra warm-up request is enabled.

`rendered_user` in provenance joins the candidate-prefix and dynamic-focus text
blocks with two newlines. `rendered_system` retains the task instructions sent
in the first user block. Full context still participates in local result-cache
identity, and prompt identity includes the configured prefix partition. Cached
evidence still counts toward prompt-size and observed-token guards.

Offline tests verify request layout, evidence preservation, and invalidation,
not Anthropic cache hits or matching quality. For a live run, measure
`cache_read_input_tokens / (input_tokens + cache_creation_input_tokens +
cache_read_input_tokens)` on actual API responses. Exclude local result-cache
hits: their raw usage is historical provenance, not a new bill. Server-tool
iterations can contribute usage too, so this is not purely cross-request reuse.

## Strictness

Reject unsupported versions, wrong types, unknown fields, missing decisions,
unknown IDs, duplicate assignments, and malformed present files. Explicit null
means abstention; a missing field does not.

Each matching request binds `target_id` to an enum of its exact eligible IDs
plus JSON null in the API response schema. The effective schema is hashed into
the judgment fingerprint; changed pools cannot reuse a differently constrained
result. Post-response validation remains strict. This prevents invented IDs
without normalizing them; it does not guarantee a semantically good selection.

Graph-level rejected judgments are saved separately in `cache/rejected/`, with
the full response, request, and validation error. They are never accepted cache
entries or repaired by the runtime. Each rejection gets its own record so a
later failed retry cannot overwrite the paid evidence.

Matching judgments supply center quotations for the focus and chosen target,
one per group member in input order. A quotation can be contiguous or use the
first five and last five words of a passage separated by ` ... `. The validator
requires verbatim whole-word endpoints in source order within the same center
(punctuation, including an em dash, can delimit a word),
with at least one omitted word; the 240-character limit includes the marker.
It never joins evidence across neighbors or members, or changes the returned text.
The provider validates attribution before accepting or caching a result.
An attribution or quotation-length failure retries only that
judgment, at most twice after the initial attempt. The retry appends validation
feedback to the changing focus message; the local validator identifies the
required unit, the offending quote, and an exact occurrence elsewhere in the
supplied evidence, or reports that no exact occurrence exists. This adds no
separate validator model call or source-text normalization. The native Skill and cacheable candidate
pool stay unchanged. All attempts use the existing token and session guards.
Transport schema validation exposes all failures. Only evidence-string length
errors qualify for correction retries; a response with any other schema error
still stops execution. Raw paid responses remain recorded even when rejected
before graph validation. Provider errors and budget failures also stop execution.
This does not prove that a quoted passage supports the claimed role. The changed
prompt/schema and policy require a fresh run rather than silently extending an
older experiment under different rules.

Normal wire decoding (JSON/YAML and a manifest path string into a Path) is not
repair. Source text is retained verbatim. One-time content stripping/flattening
belongs in `helpers/`, with the derivative then stored and reused.

The internal field named `normalized` in judgment provenance is historical
terminology for the schema-validated response object. It does not invoke a
normalizer. Legacy source aliases, batch ID repair, output repair, and registry
migration have been removed.

## Applying The Coding Practices

- **SoC / Law of Demeter:** source interpretation, language judgment, graph
  mutation, persistence, and presentation have separate owners. Evidence readers
  get graph snapshots rather than reaching into NetworkX for mutation.
- **DYC:** this document explains execution and invariants; contracts document
  accepted interfaces; research claims and limitations live in the assessment.
- **DRY:** one canonical source validator, one JSON writer, one judgment layer,
  shared request limits, and shared viewer schemas. Do not introduce an abstraction for coincidental
  similarity between genuinely different scientific operations.
- **KISS:** one graph pipeline, separate one-time extraction, a fixed stage
  order, a static viewer, and inspectable JSON. No plugin framework, service
  layer, database, or background job.
- **TDD:** reproduce a bug with a failing test, implement the smallest fix, then
  run focused and full suites. Keep scripted judgments separate from live-model
  and human evaluation. Existing tests do not imply the original code was TDD.
  Test meaningful failures and user-visible invariants, not incidental wording
  or corpus word-length snapshots. Source-review regressions cover lost middle
  text, invented/duplicated text, order/ownership, merged/split boundaries,
  approval/tampering, and no second paid extraction. Known legal paragraph and
  footnote repairs retain their source-word and boundary regressions.
- **YAGNI:** delete retired paths instead of carrying compatibility. Do not add
  a global alignment solver, learned thresholds, automatic chunking, or additional
  UI modes before a concrete experiment requires them. Provider selection uses a
  small factory and two concrete transports, not a plugin framework.

## Remaining Work, In Order

1. Run the small, annotated, cross-domain experiment in the Sherlock assessment.
   Do not fund another whole-corpus run before establishing what counts as a match.
2. Add regression fixtures for adjudicated failures. Evaluate prompt-only
   grounding changes separately from representation/algorithm changes.
3. If local decisions still conflict, test minimal explicit relations and role
   bindings before building a general alignment engine.
4. Add extraction-fidelity checks only for observed failure types, preserving
   raw sources and refusing automatic semantic repair.
5. Conduct real user sessions after technical acceptance criteria are met.

The runner is still the largest Python module and judgments still use flexible
evidence dictionaries. Split further only at a real scientific or testing
boundary; replacing them with a generic workflow framework would not improve
this codebase.
