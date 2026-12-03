"""Read a revision's journals, plain or compressed, and compact a finished revision.

While a run is going, its journals are plain files that grow line by line and each
stage result is its own JSON file. When the run finishes, ``compact_revision`` stores
the two journals as ``.xz`` (they repeat whole papers, so they shrink about 25x),
merges the stage results into ``stages.json.xz`` and drops the copies of the event
log that ``events.json`` and ``dataset/graph-replay.json`` used to hold. Readers use
the functions here, so runs saved in either form, and unfinished runs, keep loading.
The viewer dataset stays plain JSON.
"""

from __future__ import annotations

import json
import lzma
import os
from pathlib import Path
from typing import Any, TextIO

from ..files import read_json, write_json

COMPRESSED = ".xz"
STAGES_ARCHIVE = "stages.json.xz"
EVENTS_FILE = "provenance/events.jsonl"


def _open(path: Path) -> TextIO | None:
    """The plain file while it exists (an unfinished run), else its ``.xz`` copy."""
    if path.is_file():
        return path.open(encoding="utf-8")
    packed = path.with_name(path.name + COMPRESSED)
    if packed.is_file():
        return lzma.open(packed, "rt", encoding="utf-8")
    return None


def journal_path(path: Path) -> Path | None:
    """Whichever form of a journal exists on disk."""
    packed = path.with_name(path.name + COMPRESSED)
    return path if path.is_file() else packed if packed.is_file() else None


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    stream = _open(path)
    if stream is None:
        return []
    rows = []
    with stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                # An active run may still be appending its final line.
                if line.endswith("\n"):
                    raise
    return rows


def read_events(revision: Path) -> list[dict[str, Any]]:
    events = read_jsonl(revision / EVENTS_FILE)
    if not events and (revision / "events.json").is_file():
        return read_json(revision / "events.json")  # Runs from before the journal.
    return events


def read_attempts(revision: Path) -> list[dict[str, Any]]:
    return read_jsonl(revision / "provenance/attempts.jsonl")


def stage_name(paper_index: int, stage_id: str) -> str:
    return f"{paper_index:04d}-{stage_id.replace('/', '-').replace(chr(92), '-')}"


def read_stages(revision: Path) -> dict[str, Any]:
    """Every saved stage result by name (``0002-paragraph_matching``)."""
    stages = {}
    archive = revision / STAGES_ARCHIVE
    if archive.is_file():
        with lzma.open(archive, "rt", encoding="utf-8") as stream:
            stages.update(json.load(stream))
    folder = revision / "stages"
    if folder.is_dir():
        stages.update({path.stem: read_json(path) for path in sorted(folder.glob("*.json"))})
    return stages


def read_stage(revision: Path, paper_index: int, stage_id: str) -> Any | None:
    name = stage_name(paper_index, stage_id)
    path = revision / "stages" / f"{name}.json"
    if path.is_file():
        return read_json(path)
    return read_stages(revision).get(name)


def read_graph_replay(revision: Path) -> dict[str, Any]:
    """The replay payload with its events, which compacted runs keep only in the journal."""
    replay = read_json(revision / "dataset/graph-replay.json")
    if "events" not in replay:
        replay["events"] = read_events(revision)
    return replay


def _write_xz(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(lzma.compress(data))
    os.replace(temporary, path)


def compact_revision(revision: Path) -> dict[str, int]:
    """Shrink a finished revision in place; returns bytes before and after.

    Safe to run twice: each step checks that its compressed copy reads back the same
    before the plain file is removed.
    """
    before = sum(p.stat().st_size for p in revision.rglob("*") if p.is_file())
    for name in ("events.jsonl", "attempts.jsonl"):
        plain = revision / "provenance" / name
        if not plain.is_file():
            continue
        packed = plain.with_name(name + COMPRESSED)
        data = plain.read_bytes()
        _write_xz(packed, data)
        if lzma.decompress(packed.read_bytes()) != data:
            raise ValueError(f"Compressed {name} does not read back")
        plain.unlink()
    events = read_events(revision)
    copy = revision / "events.json"
    if copy.is_file():
        if read_json(copy) != events:
            raise ValueError("events.json disagrees with the event journal")
        copy.unlink()
    replay_path = revision / "dataset/graph-replay.json"
    if replay_path.is_file():
        replay = read_json(replay_path)
        if "events" in replay:
            if replay["events"] != events:
                raise ValueError("graph-replay.json disagrees with the event journal")
            del replay["events"]
            replay["events_file"] = EVENTS_FILE + COMPRESSED
            write_json(replay_path, replay)
    folder = revision / "stages"
    if folder.is_dir():
        stages = read_stages(revision)
        _write_xz(
            revision / STAGES_ARCHIVE,
            json.dumps(stages, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )
        with lzma.open(revision / STAGES_ARCHIVE, "rt", encoding="utf-8") as stream:
            if json.load(stream) != stages:
                raise ValueError("Compressed stages do not read back")
        for path in folder.glob("*.json"):
            path.unlink()
        folder.rmdir()
    after = sum(p.stat().st_size for p in revision.rglob("*") if p.is_file())
    return {"before": before, "after": after}


def compact_runs(runs: list[Path]) -> list[dict[str, Any]]:
    """Compact every finished revision of the given runs; unfinished ones are left alone."""
    results = []
    for run in runs:
        for revision in sorted((run / "revisions").glob("revision-*")):
            finished = (revision / "summary.json").is_file() or (
                revision / "section-checkpoint.json"
            ).is_file()
            if not finished or (revision / "failure.json").is_file():
                continue
            results.append({"revision": str(revision), **compact_revision(revision)})
    return results
