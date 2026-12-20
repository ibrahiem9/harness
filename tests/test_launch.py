"""Launch routing without starting subscription sessions or paid workers."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness_cli import cli, launch


class LaunchTests(unittest.TestCase):
    def test_regular_launch_uses_native_claude_profile_and_model(self):
        for argv in ([], ["--model", "opus"], ["--model", "opus-5.5"],
                     ["--model", "claude-opus-5-5"]):
            with self.subTest(argv=argv), patch("harness_cli.core.launch_args", return_value=(["claude"], {"A": "B"})) as resolve, \
                 patch("harness_cli.launch.os.execvpe") as execvpe:
                self.assertEqual(cli.main(["launch", *argv]), 0)
                resolve.assert_called_once_with("claude", ["--model", "claude-opus-5-5"], profile="native")
                execvpe.assert_called_once_with("claude", ["claude"], {"A": "B"})

    def test_claude_plan_uses_native_permission_mode(self):
        with patch("harness_cli.core.launch_args", return_value=(["claude"], {})) as resolve, \
             patch("harness_cli.launch.os.execvpe"):
            self.assertEqual(cli.main(["launch", "--plan", "--model", "opus"]), 0)
        resolve.assert_called_once_with("claude", ["--model", "claude-opus-5-5", "--permission-mode", "plan"], profile="native")

    def test_default_plan_starts_codex_read_only_with_xhigh_and_planning_instructions(self):
        for argv in (["--plan"], ["--plan", "--model", "astra"]):
            with self.subTest(argv=argv), patch("harness_cli.core.launch_args", return_value=(["codex"], {})) as resolve, \
                 patch("harness_cli.launch.os.execvpe") as execvpe:
                self.assertEqual(cli.main(["launch", *argv]), 0)
                call = resolve.call_args
                self.assertEqual(call.args[0], "codex")
                native = call.args[1]
                self.assertEqual(native[:2], ["--model", "gpt-6-astra"])
                self.assertIn('model_provider="openai"', native)
                self.assertIn('forced_login_method="chatgpt"', native)
                self.assertIn(["--sandbox", "read-only", "--ask-for-approval", "never"],
                              [native[i:i + 4] for i in range(len(native) - 3)])
                self.assertIn('model_reasoning_effort="xhigh"', native)
                instructions = next(value.split("=", 1)[1] for value in native if value.startswith("developer_instructions="))
                self.assertIn("Do not modify files", json.loads(instructions))
                self.assertEqual(call.kwargs, {"profile": "native"})
                execvpe.assert_called_once()

    def test_plan_model_override_keeps_codex_planning_controls(self):
        with patch("harness_cli.core.launch_args", return_value=(["codex"], {})) as resolve, \
             patch("harness_cli.launch.os.execvpe"):
            self.assertEqual(cli.main(["launch", "--plan", "--model", "gpt-6-sol"]), 0)
        self.assertEqual(resolve.call_args.args[1][:2], ["--model", "gpt-6-sol"])
        self.assertIn('model_reasoning_effort="xhigh"', resolve.call_args.args[1])

    def test_gpt_aliases_route_to_codex(self):
        for alias in ("astra", "gpt-astra-6", "gpt-6-astra"):
            with self.subTest(alias=alias), patch("harness_cli.core.launch_args", return_value=(["codex"], {})) as resolve, \
                 patch("harness_cli.launch.os.execvpe"):
                self.assertEqual(cli.main(["launch", "--model", alias]), 0)
                resolve.assert_called_once_with("codex", ["--model", "gpt-6-astra", "-c", 'model_provider="openai"',
                                                          "-c", 'forced_login_method="chatgpt"'], profile="native")

    def test_configured_provider_model_uses_its_cli_profile_and_reasoning(self):
        providers = {"profiles": {"native": {"provider": "native"},
                                  "deepseek": {"cli": "codex", "provider": "deepseek",
                                               "model": "deepseek-flash", "reasoning": "high"}},
                     "providers": {"deepseek": {"env_key": "DEEPSEEK_API_KEY",
                                               "codex_base_url": "https://example.invalid"}}}
        with patch("harness_cli.core.cfg", return_value=({"codex": {"reasoning": "medium"}}, providers, {}, {})), \
             patch("harness_cli.core.launch_args", return_value=(["codex"], {})) as resolve, \
             patch("harness_cli.launch.os.execvpe"):
            self.assertEqual(cli.main(["launch", "--plan", "--model", "deepseek-flash"]), 0)
        call = resolve.call_args
        self.assertEqual(call.kwargs, {"profile": "deepseek"})
        native = call.args[1]
        self.assertNotIn("--model", native)
        self.assertIn('model_reasoning_effort="high"', native)
        self.assertNotIn('model_provider="openai"', native)
        self.assertNotIn('forced_login_method="chatgpt"', native)
        self.assertIn(["--sandbox", "read-only", "--ask-for-approval", "never"],
                      [native[i:i + 4] for i in range(len(native) - 3)])

    def test_opencode_provider_plan_uses_profile_model_and_native_plan_agent(self):
        providers = {"profiles": {"native": {"provider": "native"},
                                  "qwen": {"cli": "opencode", "provider": "dashscope", "model": "qwen3-coder-plus"}},
                     "providers": {"dashscope": {"env_key": "DASHSCOPE_API_KEY",
                                                "openai_base_url": "https://example.invalid/v1",
                                                "protocol": "chat-completions"}}}
        with patch("harness_cli.core.cfg", return_value=({"codex": {}}, providers, {}, {})), \
             patch("harness_cli.core.launch_args", return_value=(["opencode"], {})) as resolve, \
             patch("harness_cli.launch.os.execvpe"):
            self.assertEqual(cli.main(["launch", "--plan", "--model", "qwen3-coder-plus"]), 0)
        resolve.assert_called_once_with("opencode", ["--agent", "plan"], profile="qwen")

    def test_ambiguous_configured_model_is_rejected(self):
        providers = {"profiles": {"native": {"provider": "native"},
                                  "one": {"cli": "codex", "provider": "deepseek", "model": "same"},
                                  "two": {"cli": "codex", "provider": "deepseek", "model": "same"}},
                     "providers": {"deepseek": {"env_key": "DEEPSEEK_API_KEY",
                                               "codex_base_url": "https://example.invalid"}}}
        with patch("harness_cli.core.cfg", return_value=({"codex": {}}, providers, {}, {})), \
             patch("harness_cli.core.launch_args") as resolve:
            self.assertEqual(cli.main(["launch", "--model", "same"]), 1)
        resolve.assert_not_called()

    def test_run_keeps_legacy_direct_launch(self):
        with patch("harness_cli.core.launch_args", return_value=(["codex"], {})) as resolve, \
             patch("harness_cli.cli.os.execvpe"):
            self.assertEqual(cli.main(["run", "codex", "--", "--model", "existing"]), 0)
        resolve.assert_called_once_with("codex", ["--model", "existing"])

    def test_launch_keeps_legacy_direct_cli_and_separator(self):
        for argv, expected in ((["codex", "--", "--model", "existing"], ["--model", "existing"]),
                               (["claude", "--model", "existing"], ["--model", "existing"])):
            with self.subTest(argv=argv), patch("harness_cli.core.launch_args", return_value=([argv[0]], {})) as resolve, \
                 patch("harness_cli.launch.os.execvpe") as execvpe:
                self.assertEqual(cli.main(["launch", *argv]), 0)
                resolve.assert_called_once_with(argv[0], expected)
                execvpe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
