import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pipeline.document import (
    ROLE_FIELD,
    role_word_cap,
    role_word_count,
    strip_annotations,
)
from pipeline.files import read_json, write_json
from pipeline.prepare_roles import prepare
from pipeline.prompts import PROMPT_ROOT


class WholePaperRolesTest(unittest.TestCase):
    def test_source_only_prefix_one_focus_per_call_and_offline_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = [
                {
                    "section_name": "Methods",
                    "section_number": "1",
                    "paragraphs": [],
                    "question_this_text_answers": "LEGACY QUESTION?",
                    "subsections": [
                        {
                            "section_name": "Recruitment",
                            "section_number": "1.1",
                            "paragraphs": [
                                {
                                    "paragraph_number": 0,
                                    "text": "We recruited volunteers.",
                                    ROLE_FIELD: "PREVIOUS STATEMENT.",
                                }
                            ],
                        }
                    ],
                }
            ]
            write_json(root / "clean.json", src)
            manifest = root / "input.yaml"
            write_json(
                manifest,
                {
                    "schema_version": 1,
                    "max_granularity": "section",
                    "papers": [{"paper_id": "test", "title": "Test", "file": "clean.json"}],
                },
            )
            sdk = Mock()
            calls = []

            def respond(**params):
                blocks = params["messages"][0]["content"]
                calls.append(blocks)
                return Mock(
                    model_dump=lambda **_: {
                        "stop_reason": "end_turn",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {ROLE_FIELD: "Describes participant selection."}
                                ),
                            }
                        ],
                        "usage": {
                            "cache_creation_input_tokens": 1000 if len(calls) == 1 else 0,
                            "cache_read_input_tokens": 0 if len(calls) == 1 else 1000,
                        },
                    }
                )

            sdk.messages.create.side_effect = respond
            out = root / "prepared"
            with (
                patch("pipeline.prepare_roles.Anthropic", return_value=sdk),
                patch("pipeline.prepare_roles.load_api_key", return_value="offline"),
            ):
                prepare(manifest, out)
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                [b[1]["text"].splitlines()[0] for b in calls],
                ["Focus: section: 1 Methods", "Focus: paragraph 1 of 1 Methods / 1.1 Recruitment"],
            )
            # The paper prefix names each unit by its printed heading, once.
            prefix = calls[0][0]["text"]
            self.assertEqual(prefix.count("[section: 1 Methods]"), 1)
            self.assertIn("[paragraph 1 of 1 Methods / 1.1 Recruitment] We recruited", prefix)
            self.assertTrue(
                all(
                    b[0] == calls[0][0] and b[0]["cache_control"] == {"type": "ephemeral"}
                    for b in calls
                )
            )
            self.assertEqual(calls[0][0]["text"].count("We recruited volunteers."), 1)
            self.assertNotIn("LEGACY QUESTION", str(calls))
            self.assertNotIn("PREVIOUS STATEMENT", str(calls))
            self.assertNotIn("Describes participant selection.", str(calls))
            self.assertEqual(
                strip_annotations(read_json(out / "test.json")), strip_annotations(src)
            )
            with patch(
                "pipeline.prepare_roles.Anthropic",
                side_effect=AssertionError("Contacted Claude on replay"),
            ):
                prepare(manifest, out)
            self.assertEqual(
                len((out / "responses.jsonl").read_text(encoding="utf-8").splitlines()), 5
            )
            self.assertEqual(read_json(root / "clean.json"), src)
            # A new paper can reuse the earlier preparation's exact request wording.
            log = out / "responses.jsonl"
            saved = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
            saved["prompts"]["section"] = "EARLIER SECTION WORDING."
            log.write_text(
                "\n".join([json.dumps(saved), *log.read_text(encoding="utf-8").splitlines()[1:]]),
                encoding="utf-8",
            )
            calls.clear()
            with (
                patch("pipeline.prepare_roles.Anthropic", return_value=sdk),
                patch("pipeline.prepare_roles.load_api_key", return_value="offline"),
            ):
                prepare(manifest, root / "again", policy_from=log)
            self.assertEqual(
                calls[0][1]["text"], "Focus: section: 1 Methods\nEARLIER SECTION WORDING."
            )


class RoleWordCapTest(unittest.TestCase):
    def run_prepare(self, root, answers, **kwargs):
        src = [
            {
                "section_name": "Methods",
                "section_number": "1",
                "paragraphs": [{"paragraph_number": 0, "text": "We recruited volunteers."}],
                "subsections": [],
            }
        ]
        write_json(root / "clean.json", src)
        manifest = root / "input.yaml"
        write_json(
            manifest,
            {
                "schema_version": 1,
                "max_granularity": "section",
                "papers": [{"paper_id": "test", "title": "Test", "file": "clean.json"}],
            },
        )
        sdk = Mock()
        calls = []

        def respond(**params):
            blocks = params["messages"][0]["content"]
            calls.append(blocks)
            focus = blocks[1]["text"].splitlines()[0]
            text = answers(focus, sum(1 for b in calls if b[1]["text"].startswith(focus)))
            return Mock(
                model_dump=lambda **_: {
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": json.dumps({ROLE_FIELD: text})}],
                    "usage": {
                        "cache_creation_input_tokens": 1000 if len(calls) == 1 else 0,
                        "cache_read_input_tokens": 0 if len(calls) == 1 else 1000,
                    },
                }
            )

        sdk.messages.create.side_effect = respond
        out = root / "prepared"
        with (
            patch("pipeline.prepare_roles.Anthropic", return_value=sdk),
            patch("pipeline.prepare_roles.load_api_key", return_value="offline"),
        ):
            prepare(manifest, out, **kwargs)
        return out, calls

    def test_word_count(self):
        self.assertEqual(role_word_count("  Motivates the problem\tby naming a gap. "), 7)
        self.assertEqual(role_word_cap("paragraph-role-statement/v2"), 15)
        self.assertEqual(role_word_cap("v2"), 15)
        self.assertIsNone(role_word_cap("group-role-statement/v1"))

    def test_v2_reasks_long_answers_and_keeps_the_short_one(self):
        long = " ".join(["word"] * 16)

        def answers(focus, attempt):
            if focus.startswith("Focus: paragraph") and attempt == 1:
                return long
            return "Describes how participants were recruited."

        with tempfile.TemporaryDirectory() as tmp:
            out, calls = self.run_prepare(Path(tmp), answers, role_retries=2)  # v2 by default.
            self.assertEqual(len(calls), 3)
            v2 = (PROMPT_ROOT / "graph/paragraph-role-statement/v2/system.md").read_text(
                encoding="utf-8"
            )
            self.assertIn(v2.strip(), calls[1][1]["text"])
            self.assertIn("previous answer was 16 words", calls[2][1]["text"])
            self.assertIn("at most 15 words", calls[2][1]["text"].splitlines()[-1])
            self.assertEqual(calls[2][0], calls[0][0])  # The cached paper prefix is reused.
            doc = read_json(out / "test.json")
            self.assertEqual(
                doc[0]["paragraphs"][0][ROLE_FIELD], "Describes how participants were recruited."
            )
            self.assertEqual(read_json(out / "over-cap.json"), [])
            header = json.loads((out / "responses.jsonl").read_text("utf-8").splitlines()[0])
            self.assertEqual(header["max_words"], 15)

    def test_still_long_after_retries_is_flagged_and_replays_offline(self):
        long = " ".join(["word"] * 20)

        def answers(focus, attempt):
            return long if focus.startswith("Focus: paragraph") else "Describes the method."

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out, calls = self.run_prepare(
                root, answers, prompt_version="v2", max_words=15, role_retries=2
            )
            self.assertEqual(len(calls), 2 + 2)
            self.assertEqual(
                read_json(out / "over-cap.json"),
                [{"paper": "test", "focus": "paragraph 1 of 1 Methods", "words": 20}],
            )
            with patch(
                "pipeline.prepare_roles.Anthropic",
                side_effect=AssertionError("Contacted Claude on replay"),
            ):
                prepare(root / "input.yaml", out, prompt_version="v2", max_words=15, role_retries=2)

    def test_v1_header_has_no_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, calls = self.run_prepare(
                Path(tmp), lambda f, a: " ".join(["word"] * 40), prompt_version="v1"
            )
            self.assertEqual(len(calls), 2)
            header = json.loads((out / "responses.jsonl").read_text("utf-8").splitlines()[0])
            self.assertNotIn("max_words", header)
            self.assertFalse((out / "over-cap.json").exists())

    def test_default_keeps_a_long_answer_without_reasking_and_flags_it(self):
        long = " ".join(["word"] * 18)

        def answers(focus, attempt):
            return long if focus.startswith("Focus: paragraph") else "Describes the method."

        with tempfile.TemporaryDirectory() as tmp:
            out, calls = self.run_prepare(Path(tmp), answers)
            self.assertEqual(len(calls), 2)  # One call per unit; no re-ask.
            self.assertEqual(read_json(out / "test.json")[0]["paragraphs"][0][ROLE_FIELD], long)
            self.assertEqual(
                read_json(out / "over-cap.json"),
                [{"paper": "test", "focus": "paragraph 1 of 1 Methods", "words": 18}],
            )
            header = json.loads((out / "responses.jsonl").read_text("utf-8").splitlines()[0])
            self.assertEqual(header["max_words"], 15)
            self.assertNotIn("role_retries", header)
