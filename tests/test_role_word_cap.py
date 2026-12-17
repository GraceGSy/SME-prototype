"""Capped role prompts re-ask long answers, cache the accepted one, and keep v1 uncapped."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_incremental_graph import CONFIG_PATH

from pipeline.incremental_graph.configuration import PromptRepository, load_pipeline_config
from pipeline.incremental_graph.judgments import CachedJudgments
from pipeline.incremental_graph.models import JudgmentRequest
from pipeline.providers.contracts import SkillRef

LONG = " ".join(["word"] * 20)
SHORT = "Describes how participants were recruited."


class RoleWordCapJudgmentTest(unittest.TestCase):
    def judge(self, directory, answers, role_retries=2):
        config = load_pipeline_config(CONFIG_PATH)
        prompts = []

        def run_json(skills, user_prompt, schema, **kwargs):
            prompts.append(user_prompt)
            return SimpleNamespace(
                value={"role_statement": answers[min(len(prompts), len(answers)) - 1]},
                raw_response={"id": f"r{len(prompts)}"},
            )

        patcher = patch("pipeline.incremental_graph.judgments.create_skill_client")
        client = patcher.start()
        self.addCleanup(patcher.stop)
        client.return_value.register.return_value = SkillRef(
            "generate-role-statement", "skill", "v1", "hash"
        )
        client.return_value.run_json.side_effect = run_json
        provider = CachedJudgments(
            PromptRepository(config.prompt_root, config.context_root),
            config.model,
            Path(directory),
            config.skill_root,
            role_retries=role_retries,
        )
        return provider, prompts

    def request(self, version="v2"):
        return JudgmentRequest(
            key="paper:section_role_statements:s1",
            paper_index=0,
            stage_id="section_role_statements",
            output_kind="role_statement",
            prompt_ref=f"section-role-statement/{version}",
            context_ref="section-role-statement",
            context={"paper": {"title": "Title"}, "section": {"full_text": "We recruited."}},
            skill_ref="generate-role-statement",
        )

    def test_long_answer_is_reasked_and_the_short_one_is_cached(self):
        with tempfile.TemporaryDirectory() as directory:
            provider, prompts = self.judge(directory, [LONG, SHORT])
            result = provider.judge(self.request())
            self.assertEqual(result.normalized["role_statement"], SHORT)
            self.assertEqual(len(prompts), 2)
            self.assertIn("previous answer was 20 words", prompts[1])
            self.assertTrue(prompts[1].endswith("Answer again in at most 15 words."))
            replay = provider.judge(self.request())
            self.assertTrue(replay.cache_hit)
            self.assertEqual(replay.normalized["role_statement"], SHORT)
            self.assertEqual(len(prompts), 2)

    def test_answer_still_long_after_retries_is_kept_and_replays_free(self):
        with tempfile.TemporaryDirectory() as directory:
            provider, prompts = self.judge(directory, [LONG])
            result = provider.judge(self.request())
            self.assertEqual(result.normalized["role_statement"], LONG)
            self.assertEqual(len(prompts), 3)
            provider.judge(self.request())
            self.assertEqual(len(prompts), 3)

    def test_default_is_one_call_and_the_long_answer_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            provider, prompts = self.judge(directory, [LONG, SHORT], role_retries=0)
            result = provider.judge(self.request())
            self.assertEqual(result.normalized["role_statement"], LONG)
            self.assertEqual(len(prompts), 1)

    def test_pipeline_config_defaults_to_no_reasks(self):
        config = load_pipeline_config(CONFIG_PATH)
        self.assertEqual(config.role_retries, 0)
        self.assertNotIn("role_retries", config.result_settings())

    def test_v1_role_prompts_are_not_capped(self):
        with tempfile.TemporaryDirectory() as directory:
            provider, prompts = self.judge(directory, [LONG])
            result = provider.judge(self.request("v1"))
            self.assertEqual(result.normalized["role_statement"], LONG)
            self.assertEqual(len(prompts), 1)


class DefaultRolePromptsTest(unittest.TestCase):
    def test_every_role_stage_uses_a_capped_prompt(self):
        from pipeline.document import role_word_cap

        config = load_pipeline_config(CONFIG_PATH)
        role_stages = [s for s in config.stages if s.prompt]
        self.assertTrue(role_stages)
        for stage in role_stages:
            self.assertEqual(role_word_cap(stage.prompt), 15, stage.id)


class GroupRoleCachePrefixTest(unittest.TestCase):
    def test_latest_paper_is_the_cached_prefix_and_members_stay_dynamic(self):
        config = load_pipeline_config(CONFIG_PATH)
        prompts = PromptRepository(config.prompt_root, config.context_root)
        paper = {"paper_key": "paper-2", "title": "Beta", "sections": [{"section_label": "Intro"}]}

        def render(members):
            return prompts.render(
                "group-role-statement/v2",
                "group-role-statement",
                {
                    "scope": {"level": "section", "parent_group_id": None},
                    "group": {"members": members},
                    "latest_paper": paper,
                    "latest_paper_members": [{"section_label": m} for m in members],
                },
            )

        first, second = render(["Intro"]), render(["Methods"])
        self.assertIn('"latest_paper"', first.cacheable_context)
        self.assertNotIn("latest_paper_members", first.cacheable_context)
        self.assertEqual(first.cacheable_context, second.cacheable_context)
        self.assertNotEqual(first.user, second.user)
        self.assertNotIn('"latest_paper":', first.user)
