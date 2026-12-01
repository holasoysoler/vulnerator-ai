"""Tests for the omp profile generator (cloud Chinese / local LLM modes)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import profile  # noqa: E402


class CloudProfileTests(unittest.TestCase):
    def test_defaults_are_chinese_deepseek(self):
        env = {"OPENROUTER_API_KEY": "sk-test"}
        cfg = profile.render_cloud_config(env)
        self.assertIn('default: "openrouter/deepseek/deepseek-v4.1-flash"', cfg)
        self.assertIn('slow: "openrouter/deepseek/deepseek-v4-pro"', cfg)
        self.assertIn('smol: "openrouter/z-ai/glm-5.3-flash"', cfg)
        # The banned vendors may appear only in disabledProviders, never as a role selector.
        role_lines = [line for line in cfg.splitlines() if line.startswith(("  default:", "  slow:", "  smol:", "  plan:", "  judge:", "  task:"))]
        self.assertTrue(role_lines)
        for line in role_lines:
            for banned in ("mistral", "anthropic", "openai", "google", "xai"):
                self.assertNotIn(banned, line)

    def test_env_overrides_and_enabled_models(self):
        env = {
            "OMP_MODEL": "openrouter/qwen/qwen3.8-flash",
            "OMP_MODEL_SLOW": "openrouter/z-ai/glm-5.3",
            "OMP_MODEL_SMALL": "openrouter/deepseek/deepseek-v4-flash",
            "OMP_MODEL_FALLBACK": "openrouter/z-ai/glm-5.3",
        }
        cfg = profile.render_cloud_config(env)
        self.assertIn('default: "openrouter/qwen/qwen3.8-flash"', cfg)
        self.assertIn('  - "openrouter/qwen/qwen3.8-flash"', cfg)
        self.assertIn('  - "openrouter/deepseek/deepseek-v4-flash"', cfg)

    def test_judge_and_web_chains_closed(self):
        cfg = profile.render_cloud_config({})
        self.assertIn("    judge: []", cfg)
        self.assertIn("    web: []", cfg)
        self.assertIn("  noJudge: true", cfg)
        self.assertIn("  noSpotlight: true", cfg)
        self.assertIn("  - mistral", cfg)
        self.assertIn("  - anthropic", cfg)

    def test_fallback_chain_is_chinese(self):
        cfg = profile.render_cloud_config({})
        self.assertIn('      - "openrouter/z-ai/glm-5.3"', cfg)
        self.assertNotIn("typesafe", cfg.lower())


class LocalProfileTests(unittest.TestCase):
    def test_local_config_routes_every_role_and_disables_fallback(self):
        cfg = profile.render_local_config({}, "llamacpp", "Qwen3.5-32B-Instruct")
        self.assertIn('default: "llamacpp/Qwen3.5-32B-Instruct"', cfg)
        self.assertIn('judge: "llamacpp/Qwen3.5-32B-Instruct"', cfg)
        self.assertIn("  modelFallback: false", cfg)
        self.assertIn("    default: []", cfg)
        self.assertIn("    judge: []", cfg)
        self.assertNotIn("openrouter/", cfg)

    def test_local_models_file_is_openai_compatible(self):
        models = profile.render_local_models("llamacpp", "http://127.0.0.1:8080/v1")
        self.assertIn("  llamacpp:", models)
        self.assertIn('    baseUrl: "http://127.0.0.1:8080/v1"', models)
        self.assertIn("    auth: none", models)
        self.assertIn("    api: openai-completions", models)
        self.assertIn("      type: openai-models-list", models)

    def test_write_profile_switches_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cloud = profile.write_profile(home, {"OPENROUTER_API_KEY": "sk-test"})
            self.assertFalse(cloud["local"])
            self.assertTrue((home / "config.yml").is_file())
            self.assertFalse((home / "models.yml").exists())

            local = profile.write_profile(
                home,
                {
                    "OMP_LOCAL_BASE_URL": "http://127.0.0.1:8080/v1",
                    "OMP_LOCAL_MODEL": "Qwen3.5-32B-Instruct",
                },
            )
            self.assertTrue(local["local"])
            self.assertEqual(local["model"], "llamacpp/Qwen3.5-32B-Instruct")
            models = (home / "models.yml").read_text()
            self.assertIn("openai-completions", models)
            cfg = (home / "config.yml").read_text()
            self.assertNotIn("openrouter", cfg)

    def test_local_requires_both_url_and_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = profile.write_profile(Path(tmp), {"OMP_LOCAL_BASE_URL": "http://x:1/v1"})
            self.assertFalse(summary["local"])


class McpJsonTests(unittest.TestCase):
    def test_mcp_json_shape_and_defaults(self):
        import json

        doc = json.loads(profile.render_mcp_json({}))
        self.assertEqual(set(doc["mcpServers"]), {"kali", "playwright"})
        self.assertEqual(doc["mcpServers"]["kali"]["type"], "http")
        self.assertIn("kali:8900", doc["mcpServers"]["kali"]["url"])

    def test_mcp_json_env_override(self):
        import json

        doc = json.loads(profile.render_mcp_json({"OMP_MCP_KALI_URL": "http://lab:9000"}))
        self.assertEqual(doc["mcpServers"]["kali"]["url"], "http://lab:9000")


if __name__ == "__main__":
    unittest.main()
