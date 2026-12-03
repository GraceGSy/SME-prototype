# Provider Transports

This directory owns API requests, native skill registration, prompt-cache controls,
attachments, response parsing, and provider usage. It does not import graph or
extraction logic.

- `contracts.py`: request limits, registered skill references, results, and the
  `SkillClient` interface.
- `factory.py`: selects the provider client.
- `settings.py`: strict provider/model selection and saved call limits.
- `registry.py`: credentials, account-scoped registration state, source hashing,
  cache reuse, and saving successful uploads. The adapter supplies its upload call.
- `anthropic.py`: Claude Messages and native Skills transport.
- `limits.py`: shared prompt limits and process-local usage guards.
- `responses.py`: saved paid responses, usage records, JSON validation, and API
  schema projections.

Anthropic reports uncached input, cache reads, and cache writes separately. The
adapter preserves raw usage before rejecting an incomplete or invalid result.

To understand SMELTER, start with `../incremental_graph/runner.py` for stage order,
`match_rules.py` for acceptance, and `judgments.py` for prompts, completed-call
caching, evidence checks, and bounded correction retries. Those rules are shared
by transports. Extraction lives separately in `../extraction.py`.
