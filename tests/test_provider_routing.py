"""Provider selection is explicit, and saved judgments are reused on add and retry."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_graph_runs import manifest
from test_incremental_graph import CONFIG_PATH

from pipeline.document import ROLE_FIELD
from pipeline.files import read_json
from pipeline.incremental_graph.runs import add_papers, retry_graph, start_graph
from pipeline.providers.contracts import SkillRef
from pipeline.providers.factory import create_skill_client


class ProviderRoutingTest(unittest.TestCase):
    def test_selection_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = root / "skill-registry.json"
            with patch("pipeline.providers.anthropic.ClaudeSkills") as claude:
                self.assertIs(
                    create_skill_client(root, registry, "claude-sonnet-5"), claude.return_value
                )
                self.assertEqual(claude.call_args.args[1], registry)
                with self.assertRaises(ValueError):
                    create_skill_client(root, registry, "x", provider="typo")
                self.assertEqual(claude.call_count, 1)

    def test_start_add_and_retry_reuse_saved_judgments(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = manifest(root, ["a", "b"], "first")
            third = manifest(root, ["c"], "third")
            final_hashes, calls = [], {}
            for provider, model in (("anthropic", "claude-sonnet-5-5"),):
                calls[provider] = []

                def answer(skills, prompt, schema, **kwargs):
                    calls[provider].append((prompt, schema, kwargs))
                    value = (
                        {
                            "target_id": None,
                            "basis": "No common role",
                            "evidence": {"focus": [], "target": []},
                        }
                        if "target_id" in schema["properties"]
                        else {ROLE_FIELD: "Introduces the approach."}
                    )
                    return SimpleNamespace(value=value, raw_response={"id": "response"})

                client = Mock()
                client.register.return_value = SkillRef("skills/test", provider, "1", "a" * 64)
                client.run_json.side_effect = answer
                run_dir = root / provider
                with patch(
                    "pipeline.incremental_graph.judgments.create_skill_client", return_value=client
                ) as factory:
                    start_graph(first, run_dir, CONFIG_PATH, provider=provider, model=model)
                    added = add_papers(third, run_dir)
                    before = client.run_json.call_count
                    retried = retry_graph(run_dir)
                    self.assertEqual(client.run_json.call_count, before)
                    self.assertEqual(added["graph_hash"], retried["graph_hash"])
                    self.assertTrue(
                        all(call.kwargs["provider"] == provider for call in factory.call_args_list)
                    )
                saved = read_json(run_dir / "run.json")["config"]["model"]
                self.assertEqual((saved["provider"], saved["name"]), (provider, model))
                final_hashes.append(added["graph_hash"])
