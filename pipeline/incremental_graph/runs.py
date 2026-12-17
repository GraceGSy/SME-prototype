"""Start, extend, or retry an ordered graph using immutable prepared inputs.

Appending recomputes finalized structure and paragraph scope in insertion order.
Content-addressed judgment caching reuses unchanged decisions; it is not an
in-place append to already-finalized paragraph nodes.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import Field, model_validator

from ..files import directory_hash, read_json, write_json
from ..prompts import REPO_ROOT, request_prompts
from ..providers.jev import JevSettings
from ..providers.registry import load_api_key
from ..providers.settings import ModelSettings
from ..source_review import require_approved, review_path
from .configuration import PromptRepository, load_pipeline_config
from .input_data import load_manifest
from .judgments import CachedJudgments
from .models import Granularity, PaperManifest, PipelineConfig, SchemaVersion, StrictModel
from .runner import IncrementalGraphRunner

DEFAULT_CONFIG = Path(__file__).parent / "configs/incremental-v1.yaml"
RevisionId = Annotated[str, Field(pattern=r"^revision-[0-9]{4,}$")]


class RunState(StrictModel):
    schema_version: SchemaVersion = 1
    mode: Literal["ordered_graph"] = "ordered_graph"
    config: PipelineConfig
    max_granularity: Granularity
    policy_sha256: str
    revision_count: int = Field(default=0, ge=0)
    current_revision: RevisionId | None = None
    latest_revision: RevisionId | None = None
    input_sha256: dict[RevisionId, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def runs_before_fan_in_check(cls, data: Any) -> Any:
        """Runs saved before the fan-in check or subsection rescue existed never used them."""
        if isinstance(data, dict) and isinstance(data.get("config"), dict):
            older = {
                "fan_in_check": False,
                "subsection_rescue": False,
                "rescue_stay_option": False,
                "rescue_keep_if_helps": False,
            }
            data = {**data, "config": {**older, **data["config"]}}
        return data


def _policy_hash(config: PipelineConfig) -> str:
    pipeline = Path(__file__).resolve().parents[1]
    source_files = [
        *(
            path
            for path in Path(__file__).parent.glob("*.py")
            if path.name not in {"cli.py", "compare.py", "smoke_check.py"}
        ),
        pipeline / "document.py",
        pipeline / "files.py",
        pipeline / "prompts.py",
        pipeline / "source_review.py",
        *(pipeline / "providers").glob("*.py"),
    ]
    assets = {
        "config": config.result_settings(),
        "code": {
            path.relative_to(pipeline).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(source_files)
        },
        "dependencies": {
            name: version(name)
            for name in (config.model.provider, "networkx", "pydantic", "PyYAML", "jsonschema")
        },
        "prompts": directory_hash(config.prompt_root),
        "request_prompts": {
            name: request_prompts(name)
            for name in ("jev", "providers", "evidence", "evidence-repair")
        },
        "contexts": directory_hash(config.context_root),
        "skills": {
            name: directory_hash(config.skill_root / name)
            for name in sorted({stage.skill for stage in config.stages if stage.skill})
        },
    }
    return hashlib.sha256(json.dumps(assets, sort_keys=True).encode()).hexdigest()


def _inputs(path: Path) -> tuple[PaperManifest, list[Any], list[dict | None]]:
    manifest, _ = load_manifest(path)
    files = [path.resolve().parent / entry.file for entry in manifest.papers]
    documents = [read_json(file) for file in files]
    reviews = [
        require_approved(file, document) for file, document in zip(files, documents, strict=True)
    ]
    return manifest, documents, reviews


def _state(run_dir: Path) -> RunState:
    state = RunState.model_validate(read_json(run_dir / "run.json"))
    state.config.resolve_roots()
    if state.policy_sha256 != _policy_hash(state.config):
        raise ValueError(
            "Scientific configuration, graph code, prompts, or Skills changed; "
            "start a new run instead of mixing policies"
        )
    return state


def _saved_inputs(
    run_dir: Path, state: RunState, revision: str
) -> tuple[PaperManifest, list[Any], list[dict | None]]:
    input_dir = run_dir / "inputs" / revision
    if state.input_sha256.get(revision) != directory_hash(input_dir):
        raise ValueError("Saved inputs changed; do not mix edited documents into an existing run")
    return _inputs(input_dir / "manifest.yaml")


def _set_execution_limits(
    config: PipelineConfig, jev_max_calls: int | None, max_api_responses: int | None
) -> None:
    if jev_max_calls is not None:
        if config.jev is None:
            raise ValueError("Jev overrides require a Jev run")
        config.jev = JevSettings.model_validate(
            {**config.jev.model_dump(), "max_calls": jev_max_calls}
        )
    if max_api_responses is not None:
        config.model = ModelSettings.model_validate(
            {**config.model.model_dump(), "max_api_responses_per_process": max_api_responses}
        )


def start_graph(
    manifest_path: Path,
    run_dir: Path,
    config_path: Path = DEFAULT_CONFIG,
    *,
    provider: str | None = None,
    model: str | None = None,
    jev: bool = False,
    jev_model: str | None = None,
    jev_max_calls: int | None = None,
    max_api_responses: int | None = None,
    cache_from: Path | None = None,
    sections_only: bool = False,
    fan_in: bool | None = None,
    fan_in_check: bool | None = None,
    subsection_rescue: bool | None = None,
    jev_long_context_retry: bool = False,
    close_call_margin: float | None = None,
    shortlist: int | None = None,
    role_retries: int | None = None,
) -> dict[str, Any]:
    if (provider is None) != (model is None):
        raise ValueError("Pass provider and model together, or use the saved configuration")
    manifest, documents, reviews = _inputs(manifest_path)
    if len(manifest.papers) < 2:
        raise ValueError("A new graph requires at least two prepared papers")
    config = load_pipeline_config(config_path)
    if (
        any(value is not None for value in (jev_model, jev_max_calls)) or jev_long_context_retry
    ) and not (jev or config.jev):
        raise ValueError("Jev overrides require --jev or a Jev configuration")
    if jev or config.jev:
        settings = config.jev or JevSettings()
        overrides = {}
        if jev_model is not None:
            overrides["model"] = jev_model
        if jev_long_context_retry:
            overrides["long_context_retry"] = True
        config.jev = JevSettings.model_validate({**settings.model_dump(), **overrides})
    if provider is not None:
        config.model = ModelSettings.model_validate(
            {
                **config.model.model_dump(),
                "provider": provider,
                "name": model,
            }
        )
    _set_execution_limits(config, jev_max_calls, max_api_responses)
    if fan_in is not None:
        config.fan_in = fan_in
    if fan_in_check is not None:
        config.fan_in_check = fan_in_check
    if subsection_rescue is not None:
        config.subsection_rescue = subsection_rescue
    if close_call_margin is not None:
        # 0 turns close-call handling off: the top option is always taken.
        if not 0 <= close_call_margin < 1:
            raise ValueError("--close-call-margin must be 0 (off) or between 0 and 1")
        if close_call_margin and not config.jev:
            raise ValueError("--close-call-margin needs Jev rankings; pass --jev")
        config.close_call_margin = close_call_margin or None
    if role_retries is not None:
        if role_retries < 0:
            raise ValueError("--role-retries must be 0 or more")
        config.role_retries = role_retries
    if shortlist is not None:
        # 0 turns the shortlist off: every eligible pair gets a yes/no question.
        if shortlist < 0:
            raise ValueError("--shortlist must be 0 (off) or a positive number")
        if shortlist and not config.jev:
            raise ValueError("--shortlist needs Jev rankings; pass --jev")
        config.shortlist = shortlist or None
    if config.jev:
        # Fail before buying role statement generation or creating a run with missing credentials.
        load_api_key(REPO_ROOT, "TYPESAFE_API_KEY")
        load_api_key(REPO_ROOT, f"{config.model.provider.upper()}_API_KEY")
    if sections_only and manifest.max_granularity == "paragraph":
        raise ValueError("A paragraph-only corpus has no section matching phase")
    state = RunState(
        config=config, max_granularity=manifest.max_granularity, policy_sha256=_policy_hash(config)
    )
    run_dir = run_dir.resolve()
    if cache_from is not None:
        cache_from = cache_from.resolve()
        if not (cache_from / "cache").is_dir() or not (
            (cache_from / "run.json").is_file()
            or any((cache_from / "revisions").glob("revision-*/sample.json"))
        ):
            raise ValueError("Cache source must be an existing run with saved judgments")
        if run_dir.is_relative_to(cache_from):
            raise ValueError("A new run must be outside its cache source run")
    run_dir.mkdir(parents=True, exist_ok=False)
    if cache_from is not None:
        # Entries remain subject to normal exact-request fingerprint and evidence validation.
        shutil.copytree(cache_from / "cache", run_dir / "cache")
        write_json(
            run_dir / "cache-source.json",
            {
                "run_dir": str(cache_from),
                "policy_sha256": read_json(cache_from / "run.json")["policy_sha256"]
                if (cache_from / "run.json").is_file()
                else None,
            },
        )
    return _execute(run_dir, state, manifest, documents, reviews, sections_only=sections_only)


def add_papers(manifest_path: Path, run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    state = _state(run_dir)
    if state.latest_revision != state.current_revision or state.current_revision is None:
        raise ValueError("Retry the unfinished revision before adding papers")
    previous, documents, reviews = _saved_inputs(run_dir, state, state.current_revision)
    incoming, added, added_reviews = _inputs(manifest_path)
    if incoming.max_granularity != state.max_granularity:
        raise ValueError("Added papers must use the graph's existing max_granularity")
    duplicates = {entry.paper_id for entry in previous.papers} & {
        entry.paper_id for entry in incoming.papers
    }
    if duplicates:
        raise ValueError(f"Papers already present: {sorted(duplicates)}")
    combined = PaperManifest(
        max_granularity=state.max_granularity, papers=[*previous.papers, *incoming.papers]
    )
    return _execute(run_dir, state, combined, [*documents, *added], [*reviews, *added_reviews])


def retry_graph(
    run_dir: Path,
    *,
    paper_index: int | None = None,
    stage_id: str | None = None,
    config_path: Path | None = None,
    jev_max_calls: int | None = None,
    max_api_responses: int | None = None,
    sections_only: bool = False,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    state = _state(run_dir)
    if state.latest_revision is None:
        raise ValueError("There is no revision to retry")
    manifest, documents, reviews = _saved_inputs(run_dir, state, state.latest_revision)
    if (paper_index is None) != (stage_id is None):
        raise ValueError("Provide both paper index and stage, or neither")
    if paper_index is not None and not 1 <= paper_index <= len(manifest.papers):
        raise ValueError("Paper index is outside the saved input sequence")
    if stage_id is not None and stage_id not in {stage.id for stage in state.config.stages}:
        raise ValueError(f"Unknown stage: {stage_id}")
    if config_path is not None:
        config = load_pipeline_config(config_path)
        if config.result_settings() != state.config.result_settings():
            raise ValueError(
                "Retry may change only execution guards and timeouts; "
                "scientific configuration changed, so start a new run"
            )
        state.config = config
    _set_execution_limits(state.config, jev_max_calls, max_api_responses)
    return _execute(
        run_dir,
        state,
        manifest,
        documents,
        reviews,
        paper_index,
        stage_id,
        sections_only=sections_only,
    )


def _execute(
    run_dir: Path,
    state: RunState,
    manifest: PaperManifest,
    documents: list[Any],
    reviews: list[dict | None],
    force_paper_index: int | None = None,
    force_stage_id: str | None = None,
    *,
    sections_only: bool = False,
) -> dict[str, Any]:
    state.revision_count += 1
    revision = f"revision-{state.revision_count:04d}"
    input_dir = run_dir / "inputs" / revision
    input_dir.mkdir(parents=True, exist_ok=False)
    entries = []
    for index, (entry, document, review) in enumerate(
        zip(manifest.papers, documents, reviews, strict=True), 1
    ):
        filename = f"paper-{index:04d}.json"
        write_json(input_dir / filename, document)
        if review is not None:
            write_json(review_path(input_dir / filename), review)
        entries.append({"paper_id": entry.paper_id, "title": entry.title, "file": filename})
    frozen_manifest = input_dir / "manifest.yaml"
    frozen_manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "max_granularity": state.max_granularity,
                "papers": entries,
            },
            sort_keys=False,
        ),
        encoding="utf8",
    )
    state.latest_revision = revision
    state.input_sha256[revision] = directory_hash(input_dir)
    write_json(run_dir / "run.json", state.model_dump(mode="json"))
    _, papers = load_manifest(frozen_manifest)
    config = state.config
    judge = CachedJudgments(
        PromptRepository(config.prompt_root, config.context_root),
        config.model,
        run_dir / "cache",
        config.skill_root,
        jev=config.jev,
        role_retries=config.role_retries,
    )
    revision_dir = run_dir / "revisions" / revision
    runner = IncrementalGraphRunner(
        config,
        judge,
        revision_dir,
        max_granularity=state.max_granularity,
        force_paper_index=force_paper_index,
        force_stage_id=force_stage_id,
    )
    try:
        # Preserve the actual limits for each attempt, even after a retry changes them.
        write_json(revision_dir / "config.json", config.model_dump(mode="json"))
        summary = runner.run(papers, sections_only=True) if sections_only else runner.run(papers)
    except Exception as error:
        write_json(
            revision_dir / "failure.json", {"type": type(error).__name__, "message": str(error)}
        )
        raise
    if not sections_only:
        state.current_revision = revision
    write_json(run_dir / "run.json", state.model_dump(mode="json"))
    return summary
