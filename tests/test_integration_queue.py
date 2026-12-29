"""The queue from issue to pull request, with fake external tools and real git."""
import unittest

from harness import REEL, SKILL, Sandbox, note_md, plan, skill_md

NOTE = f"{SKILL}/references/wrap-writes.md"
OTHER_REEL = "https://www.instagram.com/reel/XyZ789/"


class Filed(Sandbox):
    def test_reel_becomes_a_pull_request_and_the_issue_closes(self):
        self.queue()
        out = self.drain()

        self.assertIn("1 ok, 0 failed", out)
        [pr] = self.github()["prs"]
        self.assertEqual(pr["title"], "Reel from Instagram : Wrap related writes")
        self.assertEqual(pr["headRefName"], "reel/AbC123")
        self.assertEqual(self.labels(pr), [])
        self.assertIn(REEL, pr["body"])
        self.assertIn("Use a transaction", self.show("reel/AbC123", NOTE))
        issue = self.issue()
        self.assertEqual((issue["state"], self.labels(issue)), ("CLOSED", ["processed"]))
        self.assertEqual(issue["title"], pr["title"])
        self.assertIn(pr["url"], issue["comments"][-1]["body"])
        self.assertNotIn("reel/AbC123", self.git("branch", cwd=self.checkout))

    def test_nothing_reaches_main(self):
        self.queue()
        self.drain()
        with self.assertRaises(Exception):
            self.show("main", NOTE)

    def test_claude_gets_file_tools_only_and_no_api_key(self):
        self.queue(note="file it under backend")
        self.drain()

        [context] = self.calls("claude-context")
        self.assertEqual(context["api_keys"], [])
        self.assertEqual(context["cwd"], str(self.checkout))
        self.assertIn("file it under backend", context["prompt"])
        [call] = self.calls("claude")
        args = call["args"]
        self.assertEqual(args[args.index("--allowedTools") + 1], "Read,Write,Edit,Glob,Grep")
        denied = args[args.index("--disallowedTools") + 1].split(",")
        self.assertTrue({"Bash", "WebFetch", "WebSearch"} <= set(denied))

    def test_install_command_is_flagged_even_if_claude_says_it_is_fine(self):
        self.claude(plan(files={NOTE: note_md(extra="Run `npm install left-pad`.\n")}))
        self.queue()
        self.drain()

        [pr] = self.github()["prs"]
        self.assertEqual(self.labels(pr), ["needs-verification"])
        self.assertIn("install or download-and-run", pr["body"])

    def test_unsafe_description_is_quoted_before_commit(self):
        path = "skills/backend/queues/SKILL.md"
        self.claude(plan("create", files={
            path: skill_md("queues", "Use for jobs: retries"),
            "skills/backend/queues/references/retry.md": note_md()}))
        self.queue()
        self.drain()

        self.assertIn('description: "Use for jobs: retries"', self.show("reel/AbC123", path))

    def test_discard_closes_the_issue_without_a_branch(self):
        self.claude(plan("discard", files={}, reason="an ad"))
        self.queue()
        self.drain()

        self.assertEqual(self.github()["prs"], [])
        self.assertEqual(self.branches(), ["main"])
        issue = self.issue()
        self.assertEqual((issue["state"], self.labels(issue)), ("CLOSED", ["discarded"]))
        self.assertIn("an ad", issue["comments"][-1]["body"])

    def test_already_filed_reel_does_not_call_claude(self):
        self.add_to_main(NOTE, note_md())
        self.queue()
        self.drain()

        self.assertEqual(self.calls("claude"), [])
        self.assertEqual(self.labels(self.issue()), ["processed"])


class Refused(Sandbox):
    def assert_nothing_kept(self):
        self.assertEqual(self.github()["prs"], [])
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(self.git("status", "--porcelain", cwd=self.checkout), "")
        issue = self.issue()
        self.assertEqual((issue["state"], self.labels(issue)), ("OPEN", ["pending"]))
        self.assertIn("attempt 1/3", issue["comments"][-1]["body"])

    def test_writing_outside_the_library_layout_is_reverted(self):
        self.claude(plan(files={NOTE: note_md(), ".github/workflows/x.yml": "on: push\n"}))
        self.queue()
        self.assertIn("disallowed paths", self.drain())
        self.assert_nothing_kept()

    def test_broken_skill_is_reverted(self):
        self.claude(plan("create", files={"skills/backend/queues/SKILL.md": skill_md("wrong")}))
        self.queue()
        self.assertIn("must equal folder", self.drain())
        self.assert_nothing_kept()

    def test_third_failure_gives_up(self):
        self.claude({"error": "boom"})
        self.queue(comments=["<!-- soundscool --><!-- soundscool:failed -->"] * 2)
        self.drain()

        self.assertEqual(self.labels(self.issue()), ["failed"])

    def test_usage_limit_stops_the_run_and_keeps_the_queue(self):
        self.claude({"error": "Claude usage limit reached"})
        self.queue()
        self.queue(OTHER_REEL)
        self.drain()

        self.assertEqual(len(self.calls("claude")), 1)
        for number in (1, 2):
            issue = self.issue(number)
            self.assertEqual((self.labels(issue), issue["comments"]), (["pending"], []))

    def test_public_library_is_never_used(self):
        self.save_github({**self.github(), "private": False})
        self.queue()
        self.assertIn("PUBLIC", self.drain(code=2))
        self.assertEqual(self.calls("claude"), [])
        self.assertFalse(self.checkout.exists())

    def test_wrong_github_account_does_nothing(self):
        self.save_github({**self.github(), "user": "work-account"})
        self.queue()
        self.assertIn("work-account", self.drain())
        self.assertEqual(self.calls("claude"), [])
        self.assertEqual(self.issue()["comments"], [])


class Modes(Sandbox):
    def test_empty_queue_costs_nothing(self):
        self.assertIn("queue empty", self.drain())
        self.assertFalse(self.checkout.exists())
        self.assertEqual(self.calls("claude"), [])

    def test_dry_run_changes_nothing(self):
        self.queue()
        before = self.github()
        self.assertIn("would process #1", self.drain("--dry-run"))
        self.assertEqual(self.github(), before)

    def test_retry_requeues_failed_issues_and_runs_them(self):
        number = self.queue(label="failed")
        self.drain("--retry")

        self.assertEqual(self.labels(self.issue(number)), ["processed"])
        self.assertEqual(len(self.github()["prs"]), 1)

    def test_init_creates_the_queue_labels(self):
        self.drain("--init")
        self.assertEqual(self.github()["labels"], ["discarded", "failed", "pending", "processed"])

    def test_single_link_with_no_pr_stays_local(self):
        out = self.script("reel2skill", "--no-pr", REEL)

        self.assertIn("branch: reel/AbC123", out)
        self.assertEqual(self.branches(), ["main"])
        self.assertIn("reel/AbC123", self.git("branch", cwd=self.checkout))


if __name__ == "__main__":
    unittest.main()
