"""Canonical document contract shared by extraction, matching, and graphing.

Documents stay in the nested HCI JSON shape. Stable unit IDs are derived from
array positions so model-generated labels and role statements never become identity.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterator, Literal

ROLE_FIELD = "role_statement"
# Role prompt versions whose answers are capped in code (words), keyed by prompt folder.
ROLE_WORD_CAPS = {"v2": 15}
# Re-asks per role when an answer is over the cap. Default 0: the prompt asks for the cap,
# and an answer over it is kept and flagged (over-cap.json, role_statement_over_word_cap).
DEFAULT_ROLE_RETRIES = 0
LEGACY_QUESTION_FIELD = "question_this_text_answers"
ANNOTATION_FIELDS = {ROLE_FIELD, LEGACY_QUESTION_FIELD}

_PARAGRAPH_FIELDS = {"paragraph_number", "text", *ANNOTATION_FIELDS}
_SUBSECTION_FIELDS = {"section_name", "section_number", "paragraphs", *ANNOTATION_FIELDS}
_SECTION_FIELDS = {*_SUBSECTION_FIELDS, "subsections"}


def content_schema() -> dict[str, Any]:
    paragraph = {
        "type": "object",
        "properties": {
            "paragraph_number": {"type": "integer", "minimum": 0},
            "text": {"type": "string", "minLength": 1},
        },
        "required": ["paragraph_number", "text"],
        "additionalProperties": False,
    }
    subsection = {
        "type": "object",
        "properties": {
            "section_name": {"type": "string", "minLength": 1},
            "section_number": {"type": ["string", "null"]},
            "paragraphs": {"type": "array", "items": paragraph},
        },
        "required": ["section_name", "section_number", "paragraphs"],
        "additionalProperties": False,
    }
    return {
        "type": "array",
        "minItems": 1,
        "items": {
            "type": "object",
            "properties": {
                **subsection["properties"],
                "subsections": {"type": "array", "items": subsection},
            },
            "required": [*subsection["required"], "subsections"],
            "additionalProperties": False,
        },
    }


@dataclass(frozen=True)
class StructuralUnit:
    """One section or subsection plus its deterministic identity and evidence."""

    unit_id: str
    unit_type: Literal["section", "subsection"]
    name: str
    parent_unit_id: str | None
    source: dict[str, Any]
    own_paragraphs: list[dict[str, Any]]
    evidence: list[dict[str, str]]


def strip_annotations(value: Any) -> Any:
    """Remove generated labels without changing document content or order."""

    if isinstance(value, dict):
        return {
            key: strip_annotations(child)
            for key, child in value.items()
            if key not in ANNOTATION_FIELDS
        }
    if isinstance(value, list):
        return [strip_annotations(child) for child in value]
    return value


def section_unit_id(section_index: int) -> str:
    return f"s{section_index + 1:04d}"


def relabel_extraction(document: Any) -> list[dict[str, Any]]:
    """Normalize paragraph numbering and heading prefixes; keep printed section numbers.

    A section number is the paper's own printed number, or null when the paper leaves
    the heading unnumbered. Unit identity comes from document order, never from it.
    """
    result = deepcopy(document)
    if not isinstance(result, list):
        raise ValueError("A document must be a JSON array")

    def label(unit):
        if not isinstance(unit, dict) or not isinstance(unit.get("paragraphs"), list):
            raise ValueError("Expected an ordered structural unit and its paragraphs")
        old = unit.setdefault("section_number", None)
        if old is not None and not isinstance(old, str):
            raise ValueError("Invalid source section number")
        if old and isinstance(unit.get("section_name"), str):
            unit["section_name"] = re.sub(
                r"^" + re.escape(old) + r"[.):]?\s+", "", unit["section_name"]
            )
        for i, paragraph in enumerate(unit["paragraphs"]):
            if (
                not isinstance(paragraph, dict)
                or type(paragraph.get("paragraph_number")) is not int
                or paragraph["paragraph_number"] < 0
            ):
                raise ValueError("Paragraph number must be a non-negative integer")
            paragraph["paragraph_number"] = i

    for section in result:
        label(section)
        if not isinstance(section.get("subsections"), list):
            raise ValueError("Expected an ordered list of subsections")
        for subsection in section["subsections"]:
            label(subsection)
    validate_document(result)
    return result


def subsection_unit_id(section_index: int, subsection_index: int) -> str:
    return f"{section_unit_id(section_index)}.ss{subsection_index + 1:04d}"


def paragraph_unit_id(owner_unit_id: str, paragraph_index: int) -> str:
    return f"{owner_unit_id}.p{paragraph_index + 1:04d}"


def _paragraph_evidence(
    owner_unit_id: str,
    paragraphs: list[dict[str, Any]],
) -> list[dict[str, str]]:
    return [
        {
            "paragraph_id": paragraph_unit_id(owner_unit_id, index),
            "text": paragraph["text"],
        }
        for index, paragraph in enumerate(paragraphs)
    ]


def iter_structural_units(document: list[dict[str, Any]]) -> Iterator[StructuralUnit]:
    """Yield sections and their subsections once, in document order."""

    for section_index, section in enumerate(document):
        section_id = section_unit_id(section_index)
        section_evidence = _paragraph_evidence(section_id, section["paragraphs"])
        for subsection_index, subsection in enumerate(section["subsections"]):
            subsection_id = subsection_unit_id(section_index, subsection_index)
            section_evidence.extend(_paragraph_evidence(subsection_id, subsection["paragraphs"]))
        yield StructuralUnit(
            unit_id=section_id,
            unit_type="section",
            name=section["section_name"],
            parent_unit_id=None,
            source=section,
            own_paragraphs=section["paragraphs"],
            evidence=section_evidence,
        )
        for subsection_index, subsection in enumerate(section["subsections"]):
            subsection_id = subsection_unit_id(section_index, subsection_index)
            yield StructuralUnit(
                unit_id=subsection_id,
                unit_type="subsection",
                name=subsection["section_name"],
                parent_unit_id=section_id,
                source=subsection,
                own_paragraphs=subsection["paragraphs"],
                evidence=_paragraph_evidence(subsection_id, subsection["paragraphs"]),
            )


def validate_document(
    document: Any,
    *,
    require_structural_role_statements: bool = False,
    require_paragraph_role_statements: bool = False,
) -> None:
    """Validate the sole nested document schema used by the active pipeline."""

    if not isinstance(document, list) or not document:
        raise ValueError("A document must be a non-empty JSON array")
    for section_index, section in enumerate(document):
        _validate_unit(
            section,
            f"section {section_index}",
            allowed_fields=_SECTION_FIELDS,
        )
        subsections = section.get("subsections")
        if not isinstance(subsections, list):
            raise ValueError(f"section {section_index} subsections must be an array")
        for subsection_index, subsection in enumerate(subsections):
            _validate_unit(
                subsection,
                f"section {section_index} subsection {subsection_index}",
                allowed_fields=_SUBSECTION_FIELDS,
            )

    if require_structural_role_statements:
        for unit in iter_structural_units(document):
            # Subsections are source structure only; roles belong to top-level sections.
            if unit.unit_type == "section":
                _validate_role_statement(unit.source, bool(unit.evidence), unit.unit_id)
    if require_paragraph_role_statements:
        for unit in iter_structural_units(document):
            for paragraph_index, paragraph in enumerate(unit.own_paragraphs):
                _validate_role_statement(
                    paragraph,
                    True,
                    paragraph_unit_id(unit.unit_id, paragraph_index),
                )


def _validate_unit(
    unit: Any,
    label: str,
    *,
    allowed_fields: set[str],
) -> None:
    if not isinstance(unit, dict):
        raise ValueError(f"{label} must be an object")
    unexpected = set(unit) - allowed_fields
    if unexpected:
        raise ValueError(f"{label} has unsupported fields: {sorted(unexpected)}")
    if not isinstance(unit.get("section_name"), str) or not unit["section_name"].strip():
        raise ValueError(f"{label} needs a non-empty section_name")
    if unit.get("section_number") is not None and not isinstance(unit["section_number"], str):
        raise ValueError(f"{label} section_number must be a string or null")
    paragraphs = unit.get("paragraphs")
    if not isinstance(paragraphs, list):
        raise ValueError(f"{label} paragraphs must be an array")
    for paragraph_index, paragraph in enumerate(paragraphs):
        _validate_paragraph(
            paragraph,
            f"{label} paragraph {paragraph_index}",
            paragraph_index,
        )
    if ROLE_FIELD in unit:
        role_statement = unit[ROLE_FIELD]
        if role_statement is not None and not is_role_statement(role_statement):
            raise ValueError(f"{label} has an invalid {ROLE_FIELD}")


def _validate_paragraph(
    paragraph: Any,
    label: str,
    expected_number: int,
) -> None:
    if not isinstance(paragraph, dict):
        raise ValueError(f"{label} must be an object")
    unexpected = set(paragraph) - _PARAGRAPH_FIELDS
    if unexpected:
        raise ValueError(f"{label} has unsupported fields: {sorted(unexpected)}")
    if (
        type(paragraph.get("paragraph_number")) is not int
        or paragraph["paragraph_number"] != expected_number
    ):
        raise ValueError(f"{label} number must be zero-indexed and contiguous")
    if not isinstance(paragraph.get("text"), str) or not paragraph["text"].strip():
        raise ValueError(f"{label} needs non-empty text")
    if ROLE_FIELD in paragraph:
        _validate_role_statement(paragraph, True, label)


def is_role_statement(value: Any) -> bool:
    """Catch empty, multiline, and interrogative outputs without guessing their meaning."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value.strip().splitlines()) == 1
        and not value.rstrip().endswith("?")
    )


def _validate_role_statement(
    value: dict[str, Any],
    has_evidence: bool,
    label: str,
) -> None:
    if ROLE_FIELD not in value:
        raise ValueError(f"{label} is missing {ROLE_FIELD}")
    role_statement = value[ROLE_FIELD]
    if has_evidence and not is_role_statement(role_statement):
        raise ValueError(f"{label} needs a non-empty {ROLE_FIELD}")
    if not has_evidence and role_statement is not None:
        raise ValueError(f"{label} must use null {ROLE_FIELD} without evidence")


def role_word_count(text: str) -> int:
    return len(text.split())


def role_word_cap(prompt_ref: str) -> int | None:
    """Return the word cap for a role prompt such as ``paragraph-role-statement/v2`` or ``v2``."""
    return ROLE_WORD_CAPS.get(prompt_ref.rstrip("/").rsplit("/", 1)[-1])


def role_retry_note(previous: str, cap: int) -> str:
    """Feedback appended to a re-ask; the paper and instructions stay unchanged."""
    return (
        f"\n\nYour previous answer was {role_word_count(previous)} words: "
        f"{json.dumps(previous, ensure_ascii=False)}. Answer again in at most {cap} words."
    )
