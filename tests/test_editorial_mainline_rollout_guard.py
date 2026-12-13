"""Frozen rollout: no duplicate scheduled jobs, publication or loss of owner rules."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MainlineRolloutGuardTests(unittest.TestCase):
    def test_new_workflow_cannot_create_parallel_schedules(self):
        workflows = ROOT / ".github/workflows"
        self.assertFalse((workflows / "editorial-production.yml").exists())
        intake = (workflows / "zen-core-intake-runner.yml").read_text(encoding="utf-8")
        self.assertIn("7,22,37,52 * * * *", intake)
        self.assertIn("ZEN_CORE_INTAKE_SCHEDULE_ENABLED", intake)
        self.assertIn("ZEN_CORE_PRODUCTION_ENABLED", intake)

    def test_release_and_agent_remain_frozen(self):
        site = json.loads((ROOT / "config/site.json").read_text(encoding="utf-8"))
        cfg = json.loads((ROOT / "config/zen_core.json").read_text(encoding="utf-8"))
        # The owner released the site on 2026-12-09 so the RSS feed could be
        # sent to Dzen for a check. The agent and the automatic RSS delivery
        # stay frozen: only an article the owner released reaches the feed.
        for flag in ("execution_enabled", "publication_enabled", "rss_enabled"):
            self.assertIs(cfg[flag], False)
        self.assertIs(site["auto_release_enabled"], True)

    def test_every_published_article_carries_an_owner_release(self):
        """The site may be open, but a material still needs its own release."""
        articles = ROOT / "content/articles"
        for path in sorted(articles.glob("*.json")):
            article = json.loads(path.read_text(encoding="utf-8"))
            if article.get("status") != "approved":
                continue
            if article.get("release_mode") == "owner_approved_private_publication":
                # The public record of a private article keeps the evidence of
                # its review and names the package it was built from.
                self.assertTrue(article.get("publication_authorized"))
                self.assertIs(article.get("release_hold"), False)
                self.assertTrue(article.get("publish_source", {}).get("article"))
                self.assertTrue(article.get("ai_checks"))
                continue
            # The pilot material of the earlier run stays frozen.
            self.assertIs(article.get("release_hold"), True)
            self.assertIs(article.get("publication_authorized"), False)

    def test_owner_layout_survives_integration(self):
        agent = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        editorial = (ROOT / "docs/EDITORIAL_AUTOMATION.md").read_text(encoding="utf-8")
        self.assertIn("Mandatory Dzen layout", agent)
        self.assertIn("Новый обязательный стандарт вёрстки от 23.11.2026", editorial)
        self.assertIn("Up to five genuine editorial-agent revisions", agent)


class DefaultBranchTriggerTests(unittest.TestCase):
    """The offline regression and the Studio preflight must run on the default branch.

    Both workflows used to fire only on branches that are not the default
    branch, so a merged change never produced a check on main.
    """

    def test_offline_regression_runs_on_the_default_branch(self):
        offline = (ROOT / ".github/workflows/zen-core-offline-tests.yml").read_text(encoding="utf-8")
        push = offline.split("pull_request:")[0]
        self.assertIn("branches: [main,", push)

    def test_private_delivery_steps_require_a_manual_dispatch(self):
        """A push checks layout and transfer code without sending owner files."""
        for name, script in (("layout-repair", "layout_repair"), ("dzen-transfer", "dzen_transfer_delivery")):
            with self.subTest(workflow=name):
                path = ROOT / f".github/workflows/zen-core-{name}.yml"
                workflow = path.read_text(encoding="utf-8")
                self.assertIn("  workflow_dispatch:", workflow)
                self.assertIn("  push:", workflow)
                self.assertIn("python -m unittest", workflow)
                command = f"python -u telegram-control/{script}.py"
                steps = [step for step in workflow.split("\n      - ") if command in step or "secrets." in step]
                self.assertEqual(len(steps), 1)
                self.assertIn(command, steps[0])
                self.assertIn("        if: github.event_name == 'workflow_dispatch'", steps[0].splitlines())

    def test_model_cutover_push_only_runs_offline_authorization(self):
        workflow = (ROOT / ".github/workflows/zen-control-model-cutover.yml").read_text(encoding="utf-8")
        self.assertIn("  push:", workflow)
        self.assertIn("  workflow_dispatch:", workflow)
        self.assertIn("node --test ./*.test.mjs", workflow)
        private = [step for step in workflow.split("\n      - ") if "secrets." in step
                   or "model_cutover.py " in step or "node deploy.mjs" in step]
        self.assertEqual(len(private), 4)
        manual = "        if: github.event_name == 'workflow_dispatch'"
        for step, gate in zip(private, (manual, manual + " && env.ZEN_MODEL_CUTOVER_DEPLOY == 'true'",
                                        manual + " && env.ZEN_MODEL_EDITOR_APPLY == 'true'", manual)):
            self.assertIn(gate, step.splitlines())

    def test_performance_order_requires_manual_confirmation_or_approved_schedule(self):
        workflow = (ROOT / ".github/workflows/zen-core-performance-validation.yml").read_text(encoding="utf-8")
        self.assertIn("    - cron: '11,26,41,56 * * * *'", workflow)
        job = workflow.split("  order:\n", 1)[1]
        conditions = [line.strip() for line in job.splitlines() if line.startswith("    if:")]
        self.assertEqual(len(conditions), 1)
        self.assertEqual(conditions[0], "if: github.repository == 'kaokshi/kaokshi.github.io' && "
                        "github.ref == 'refs/heads/main' && github.run_attempt == 1 && "
                        "((github.event_name == 'workflow_dispatch' && inputs.confirm) || "
                        "(github.event_name == 'schedule' && vars.ZEN_CHAT_RESUME_ENABLED == 'true'))")
        self.assertIn("ZEN_PROFILE_SCHEDULED: ${{ github.event_name != 'workflow_dispatch' }}", job)

    def test_a_mailbox_workflow_edit_does_not_consume_a_private_request(self):
        workflow = (ROOT / ".github/workflows/zen-core-chat-mailbox.yml").read_text(encoding="utf-8")
        self.assertIn("    - cron: '4,19,34,49 * * * *'", workflow)
        self.assertIn("python -m unittest tests.test_editorial_zen_chat_mailbox -q", workflow)
        private = [step for step in workflow.split("\n      - ")
                   if "secrets." in step or "python -m src.editorial_zen_chat_mailbox" in step]
        self.assertEqual(len(private), 1)
        self.assertIn("        if: github.event_name == 'workflow_dispatch' || github.event_name == 'schedule'",
                      private[0].splitlines())

    def test_studio_preflight_runs_on_the_default_branch(self):
        studio = (ROOT / ".github/workflows/zen-studio-deploy.yml").read_text(encoding="utf-8")
        push = studio.split("workflow_dispatch:")[0]
        self.assertIn("branches: [main,", push)

    def test_studio_preflight_cannot_update_the_worker_on_a_push(self):
        """A push may verify the Worker, never replace it."""
        deploy = (ROOT / "telegram-control/deploy-studio.mjs").read_text(encoding="utf-8")
        self.assertIn('ZEN_STUDIO_DEPLOY_MODE === "deploy"', deploy)
        self.assertIn("if (!deploy) return;", deploy)
        studio = (ROOT / ".github/workflows/zen-studio-deploy.yml").read_text(encoding="utf-8")
        self.assertIn("ZEN_STUDIO_DEPLOY_MODE: ${{ inputs.mode || 'preflight' }}", studio)

    def test_exclusive_browser_collection_is_not_displaced_by_a_push(self):
        """The Studio statistics workflow owns the browser account and stays manual."""
        sync = (ROOT / ".github/workflows/zen-studio-sync.yml").read_text(encoding="utf-8")
        push = sync.split("schedule:")[0]
        self.assertNotIn("branches: [main,", push)
        self.assertIn("zen-browser-account-exclusive", sync)


if __name__ == "__main__":
    unittest.main()
