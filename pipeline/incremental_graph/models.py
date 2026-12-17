"""Typed contracts shared by the incremental graph pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_serializer,
    model_validator,
)

from ..prompts import REPO_ROOT, repo_relative
from ..providers.jev import JevSettings
from ..providers.settings import ModelSettings

Level = Literal["section", "paragraph"]
StructuralKind = Literal["section"]
Granularity = Literal["section", "paragraph"]
Phase = Literal["structural", "paragraph"]
MatchDirection = Literal["new_to_group", "group_to_new", "singleton_to_group", "group_to_singleton"]


class StrictModel(BaseModel):
    """Reject unknown fields and coercion at application boundaries."""

    model_config = ConfigDict(extra="forbid", strict=True)


def _schema_version(value: Any) -> int:
    if type(value) is not int or value != 1:
        raise ValueError("Only integer schema_version 1 is supported")
    return value


SchemaVersion = Annotated[int, BeforeValidator(_schema_version)]
WirePath = Annotated[
    Path, BeforeValidator(lambda value: Path(value) if isinstance(value, str) else value)
]


class Paragraph(StrictModel):
    id: str
    label: str = ""
    text: str
    role_statement: str = ""
    ordinal: int = Field(default=1, ge=1)


class Subsection(StrictModel):
    """A source subsection's heading; its paragraphs stay in the parent section."""

    id: str
    number: str = ""
    label: str = ""


class Section(StrictModel):
    id: str
    number: str = ""
    label: str = ""
    text: str
    paragraphs: list[Paragraph] = Field(default_factory=list)
    role_statement: str = ""
    ordinal: int = Field(default=1, ge=1)
    kind: StructuralKind = "section"
    parent_id: str | None = None
    family_id: str = ""
    subsections: list[Subsection] = Field(default_factory=list)

    @model_validator(mode="after")
    def default_family(self) -> "Section":
        if not self.family_id:
            self.family_id = self.parent_id or self.id
        return self


class Paper(StrictModel):
    paper_id: str
    title: str
    sections: list[Section]

    @model_validator(mode="after")
    def validate_unit_ids(self) -> "Paper":
        section_ids = [section.id for section in self.sections]
        paragraph_ids = [
            paragraph.id for section in self.sections for paragraph in section.paragraphs
        ]
        if len(section_ids) != len(set(section_ids)):
            raise ValueError(f"Paper {self.paper_id} has duplicate section IDs")
        if len(paragraph_ids) != len(set(paragraph_ids)):
            raise ValueError(f"Paper {self.paper_id} has duplicate paragraph IDs")
        known_sections = set(section_ids)
        for section in self.sections:
            if section.parent_id and section.parent_id not in known_sections:
                raise ValueError(
                    f"Paper {self.paper_id} has unknown parent section {section.parent_id}"
                )
            if section.kind == "section" and section.parent_id:
                raise ValueError(f"Top-level section {section.id} cannot have a parent")
        return self


class PaperManifestEntry(StrictModel):
    paper_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    title: str
    file: WirePath


class PaperManifest(StrictModel):
    schema_version: SchemaVersion = 1
    max_granularity: Granularity = "section"
    papers: list[PaperManifestEntry]

    @model_validator(mode="after")
    def validate_papers(self) -> "PaperManifest":
        ids = [paper.paper_id for paper in self.papers]
        if not ids:
            raise ValueError("The paper manifest must contain at least one paper")
        if len(ids) != len(set(ids)):
            raise ValueError("The paper manifest contains duplicate paper IDs")
        return self


class StageConfig(StrictModel):
    id: str
    handler: str
    phase: Phase
    prompt: str | None = None
    context: str | None = None
    prompts: dict[str, str] = Field(default_factory=dict)
    contexts: dict[str, str] = Field(default_factory=dict)
    skill: str | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    max_input_tokens: int | None = Field(default=None, gt=0)


class PipelineConfig(StrictModel):
    schema_version: SchemaVersion = 1
    pipeline_id: str
    prompt_root: WirePath
    context_root: WirePath
    skill_root: WirePath = Path("prompts/skills")
    model: ModelSettings = Field(default_factory=ModelSettings)
    jev: JevSettings | None = None
    # Fan-in, at every level: a one-way pick may join a group beside its reciprocal
    # same-paper neighbor (the "core"). False keeps only reciprocal matches.
    fan_in: bool = True
    # Jev only: before any fan-in join (forward, reverse or in singleton recovery), ask
    # one fresh yes/no whether the moving unit fits the target group as it stands then.
    # The join happens only on a yes (> 0.5). Saved runs from before Dec 3 did not check.
    fan_in_check: bool = True
    # After a paper's paragraphs are matched and recovered, a subsection with fewer than
    # half of its paragraphs matched asks, as one unit, whether it belongs to another
    # section group; on a pick its paragraphs are matched again inside that group.
    # On by default since Dec 3; saved runs without the setting did not rescue.
    subsection_rescue: bool = True
    # Rescue offers the subsection's own section group as a candidate ("stay"), shown
    # without this paper's own sections; the subsection moves only if another group wins.
    # On by default since Dec 17; saved runs without the setting did not offer it.
    rescue_stay_option: bool = True
    # A rescue move is kept only if at least as many of the subsection's paragraphs end
    # up grouped (mutual, recovery or fan-in) as before; otherwise it is reverted.
    # On by default since Dec 17; saved runs without the setting kept every move.
    rescue_keep_if_helps: bool = True
    # Jev only: when another option is within this probability of the top one, re-ask
    # among just those options; if still close, leave the source without a pick.
    # None always takes the top option.
    close_call_margin: float | None = Field(default=0.10, gt=0, lt=1)
    # Jev only, every level, paper 3+: when a unit has more options than this, one
    # ranking over all of them keeps this many; yes/no questions go only to those.
    # None asks every pair.
    shortlist: int | None = Field(default=10, gt=0)
    # Re-asks when a capped role statement is over its word cap. 0 (default since Dec 16)
    # keeps the first answer and flags it; runs started earlier on Dec 16 used 2.
    role_retries: int = Field(default=0, ge=0)
    stages: list[StageConfig]

    @field_serializer("prompt_root", "context_root", "skill_root", when_used="json")
    def _portable_root(self, root: Path) -> str:
        return repo_relative(root)

    def resolve_roots(self) -> "PipelineConfig":
        """Saved runs keep repository-relative roots; read them from this checkout."""
        for name in ("prompt_root", "context_root", "skill_root"):
            root = getattr(self, name)
            if not root.is_absolute():
                setattr(self, name, REPO_ROOT / root)
        return self

    def result_settings(self) -> dict:
        """Scientific configuration shared by policy checks and retry validation."""
        settings = self.model_dump(mode="json")
        for optional in ("close_call_margin", "shortlist"):
            if settings[optional] is None:
                settings.pop(optional)  # Keep saved runs' settings unchanged.
        if not settings["role_retries"]:
            settings.pop("role_retries")  # Saved runs without the setting stay unchanged.
        settings["model"] = self.model.result_settings()
        settings["jev"] = self.jev.result_settings() if self.jev else None
        for stage in settings["stages"]:
            stage.pop("max_input_tokens")
        return settings

    @model_validator(mode="before")
    @classmethod
    def read_older_names(cls, data: Any) -> Any:
        """Saved runs before Nov 19 used level-specific names; a missing setting was off."""
        if isinstance(data, dict) and ("section_fan_in" in data or "paragraph_shortlist" in data):
            data = dict(data)
            if "section_fan_in" in data:
                data.setdefault("fan_in", data.pop("section_fan_in"))
            data.setdefault("shortlist", data.pop("paragraph_shortlist", None))
            data.setdefault("close_call_margin", None)
        return data

    @model_validator(mode="after")
    def validate_stages(self) -> "PipelineConfig":
        ids = [stage.id for stage in self.stages]
        if len(ids) != len(set(ids)):
            raise ValueError("Pipeline stage IDs must be unique")
        return self


class JudgmentRequest(StrictModel):
    key: str
    paper_index: int
    stage_id: str
    output_kind: Literal["role_statement", "match"]
    prompt_ref: str
    context_ref: str
    context: dict[str, Any]
    allowed_match_ids: list[str] = Field(default_factory=list)
    skill_ref: str | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    max_input_tokens: int | None = Field(default=None, gt=0)
    force: bool = False


class JudgmentResult(StrictModel):
    fingerprint: str
    normalized: dict[str, Any]
    raw_response: dict[str, Any]
    rendered_system: str
    rendered_user: str
    prompt_hash: str
    context_hash: str
    schema_hash: str
    model: dict[str, Any]
    cache_hit: bool = False


class MatchDecision(StrictModel):
    source_id: str
    target_id: str | None
    direction: MatchDirection
    attempt_id: str


@dataclass
class MatchBatch:
    existing_group_ids: list[str]
    new_unit_ids: list[str]
    forward: dict[str, MatchDecision] = field(default_factory=dict)
    reverse: dict[str, MatchDecision] = field(default_factory=dict)


@dataclass
class InsertionState:
    paper: Paper
    paper_index: int
    stage_results: dict[str, Any] = field(default_factory=dict)
    section_matches: MatchBatch | None = None
    section_assignments: dict[str, str] = field(default_factory=dict)
    paragraph_matches: dict[str, MatchBatch] = field(default_factory=dict)
    paragraph_assignments: dict[str, str] = field(default_factory=dict)
    # Older papers' sections moved into another section group while this paper was
    # reconciled (reverse section fan-in); their paragraphs are re-matched there.
    absorbed_sections: list[dict[str, str]] = field(default_factory=list)
    # Paragraphs a rescued subsection took to another section group: paragraph -> group.
    paragraph_owners: dict[str, str] = field(default_factory=dict)
