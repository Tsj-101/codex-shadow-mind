from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
TEST_ROOT = ROOT / ".runtime-data" / "tests"

import shadow_config
from shadow_config import DEFAULT_CONFIG, ensure_initialized, load_config, load_shadows, parse_shadow
from shadow_mind import _replace_frontmatter_field
from shadow_runtime import _normalize_report, build_prompt, run_shadow, select_shadows, selection_rng
from shadow_trajectory import load_trajectory, record_tool_use, record_user_prompt, scrub_text


class TemporaryDirectoryMixin:
    def make_directory(self) -> Path:
        path = TEST_ROOT / uuid.uuid4().hex
        path.mkdir(parents=True)
        self.addCleanup(lambda: shutil.rmtree(path, ignore_errors=True))
        return path


class ShadowConfigTests(TemporaryDirectoryMixin, unittest.TestCase):
    def test_initialization_creates_pi_aligned_default(self) -> None:
        root = ensure_initialized(self.make_directory())
        config, error = load_config(root)
        shadows, errors = load_shadows(root)
        self.assertIsNone(error)
        self.assertFalse(errors)
        self.assertEqual(config["heartbeat_probability"], 1 / 3)
        self.assertEqual(config["default_shadow_timeout_seconds"], 300)
        self.assertEqual([shadow.id for shadow in shadows], ["completion-review"])
        self.assertEqual(shadows[0].tools, ("read", "grep", "find", "ls"))

    def test_invalid_config_falls_back_to_last_good(self) -> None:
        root = ensure_initialized(self.make_directory())
        valid, _ = load_config(root)
        (root / "config.json").write_text('{"heartbeat_probability": 2}', encoding="utf-8")
        fallback, error = load_config(root)
        self.assertIsNotNone(error)
        self.assertEqual(fallback, valid)

    def test_frontmatter_parser_supports_extended_fields(self) -> None:
        path = self.make_directory() / "review.md"
        path.write_text(
            """---
id: review
name: "Review: architecture"
activation_probability: 0.7
active_for_models: ["gpt-*"]
run_with_model: gpt-5.6-luna
thinking_level: medium
timeout_seconds: 120
tools: [read, grep]
debug: true
---
Check it.
""",
            encoding="utf-8",
        )
        parsed = parse_shadow(path)
        self.assertEqual(parsed.name, "Review: architecture")
        self.assertTrue(parsed.matches_model("gpt-5.6-sol"))
        self.assertEqual(parsed.run_with_model, "gpt-5.6-luna")
        self.assertEqual(parsed.thinking_level, "medium")
        self.assertTrue(parsed.debug)

    def test_frontmatter_rejects_string_boolean(self) -> None:
        path = self.make_directory() / "review.md"
        path.write_text('---\nid: review\nenabled: "false"\n---\nCheck it.', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "enabled must be boolean"):
            parse_shadow(path)

    def test_fallback_parser_handles_numbers_and_unquoted_lists(self) -> None:
        source = "---\nid: review\nactivation_probability: 0.7\ntools: [read, grep]\n---\nCheck it."
        with patch.object(shadow_config, "yaml", None):
            metadata, prompt = shadow_config._split_frontmatter(source)
        self.assertEqual(metadata["activation_probability"], 0.7)
        self.assertEqual(metadata["tools"], ["read", "grep"])
        self.assertEqual(prompt, "Check it.")

    def test_duplicate_ids_are_isolated(self) -> None:
        root = ensure_initialized(self.make_directory())
        duplicate = root / "shadow-minds" / "other.md"
        duplicate.write_text("---\nid: completion-review\n---\nCheck something else.", encoding="utf-8")
        shadows, errors = load_shadows(root)
        self.assertEqual(len(shadows), 1)
        self.assertIn("duplicate id", errors[0])


class TrajectoryTests(TemporaryDirectoryMixin, unittest.TestCase):
    def test_scrubs_common_secret_shapes(self) -> None:
        text = (
            'token=abc Bearer xyz.123 https://user:pass@example.com/path '
            '"api_key":"json-secret" -----BEGIN PRIVATE KEY-----\nsecret\n-----END PRIVATE KEY-----'
        )
        scrubbed = scrub_text(text)
        for secret in ("abc", "xyz.123", "user:pass", "json-secret", "BEGIN PRIVATE KEY"):
            self.assertNotIn(secret, scrubbed)

    def test_records_summary_without_tool_output(self) -> None:
        base = self.make_directory()
        payload = {"session_id": "s", "turn_id": "t", "prompt": "Fix it"}
        record_user_prompt(base, payload)
        record_tool_use(
            base,
            {
                "session_id": "s",
                "turn_id": "t",
                "tool_name": "Bash",
                "tool_input": {"command": "echo ok", "api_key": "secret"},
                "tool_response": "very private command output",
            },
        )
        trajectory = load_trajectory(base, {**payload, "last_assistant_message": "Done"}, 12000)
        self.assertIn("Fix it", trajectory)
        self.assertIn("[REDACTED]", trajectory)
        self.assertIn("27 characters", trajectory)
        self.assertNotIn("very private", trajectory)

    def test_trajectory_covers_multiple_turns_in_one_session(self) -> None:
        base = self.make_directory()
        record_user_prompt(base, {"session_id": "s", "turn_id": "turn-b", "prompt": "First"})
        record_user_prompt(base, {"session_id": "s", "turn_id": "turn-a", "prompt": "Second"})
        trajectory = load_trajectory(base, {"session_id": "s", "turn_id": "turn-a"}, 12000)
        self.assertIn("User: First", trajectory)
        self.assertIn("User: Second", trajectory)
        self.assertLess(trajectory.index("First"), trajectory.index("Second"))


class RuntimeTests(TemporaryDirectoryMixin, unittest.TestCase):
    def test_selection_honors_probability_model_and_limit(self) -> None:
        root = ensure_initialized(self.make_directory())
        shadows, _ = load_shadows(root)
        config = {**DEFAULT_CONFIG, "heartbeat_probability": 1.0, "max_parallel_shadows": 1}
        selected = select_shadows(shadows, "gpt-5.6-sol", config, random.Random(1))
        self.assertEqual([shadow.id for shadow in selected], ["completion-review"])

        only_other_model = shadows[0].__class__(
            **{**shadows[0].__dict__, "active_for_models": ("o3",)}
        )
        self.assertEqual(select_shadows([only_other_model], "gpt-5.6-sol", config, random.Random(1)), [])

    def test_prompt_contains_protocol_definition_and_tool_scope(self) -> None:
        root = ensure_initialized(self.make_directory())
        shadow = load_shadows(root)[0][0]
        prompt = build_prompt(shadow, "User: test", DEFAULT_CONFIG)
        self.assertIn("NOT_RELEVANT", prompt)
        self.assertIn("<main-agent-trajectory>", prompt)
        self.assertIn("read, grep, find, ls", prompt)
        self.assertIn("Independently verify", prompt)

    def test_seed_is_reproducible_per_turn_but_varies_between_turns(self) -> None:
        config = {**DEFAULT_CONFIG, "random_seed": 42}
        first = selection_rng(config, "session", "turn-1").random()
        repeated = selection_rng(config, "session", "turn-1").random()
        other_turn = selection_rng(config, "session", "turn-2").random()
        self.assertEqual(first, repeated)
        self.assertNotEqual(first, other_turn)

    def test_report_normalization_treats_fenced_not_relevant_as_silent(self) -> None:
        self.assertIsNone(_normalize_report("```text\nNOT_RELEVANT\n```"))
        self.assertEqual(_normalize_report("Concrete issue"), "Concrete issue")

    def test_default_shadow_model_is_forwarded_to_codex(self) -> None:
        root = ensure_initialized(self.make_directory())
        shadow = load_shadows(root)[0][0]
        captured: list[str] = []

        def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            captured.extend(command)
            output = Path(command[command.index("-o") + 1])
            output.write_text("NOT_RELEVANT", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")

        config = {**DEFAULT_CONFIG, "default_shadow_model": "gpt-5.6-luna", "codex_command": "codex"}
        with patch("shadow_runtime.subprocess.run", side_effect=fake_run):
            result = run_shadow(shadow, "User: test", root, config)
        self.assertIsNone(result.report)
        self.assertEqual(captured[captured.index("--model") + 1], "gpt-5.6-luna")
        self.assertIn('model_reasoning_effort="low"', captured)


class ManagementTests(unittest.TestCase):
    def test_enable_update_preserves_other_frontmatter(self) -> None:
        source = "---\nid: review\nname: Review\nactivation_probability: 0.7\n---\nCheck it.\n"
        updated = _replace_frontmatter_field(source, "enabled", "false")
        self.assertIn("enabled: false", updated)
        self.assertIn("activation_probability: 0.7", updated)
        self.assertIn("Check it.", updated)


if __name__ == "__main__":
    unittest.main()
