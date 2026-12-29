"""The `soundscool` command: every subcommand reaches its script, and review and
cleanup keep their promises."""
import plistlib
import unittest

from harness import SKILL, Sandbox, note_md

LABEL = [{"name": "needs-verification"}]


class Commands(Sandbox):
    def test_run_processes_the_queue(self):
        self.queue()
        self.assertIn("1 ok, 0 failed", self.cli("run"))

    def test_retry_takes_issue_numbers(self):
        number = self.queue(label="failed")
        self.cli("retry", str(number))
        self.assertEqual(self.labels(self.issue(number)), ["processed"])

    def test_status_lists_the_queue(self):
        self.queue()
        out = self.cli("status")
        self.assertIn("periodic job: stopped", out)
        self.assertIn("would process #1", out)

    def test_start_schedules_a_command_that_works_then_stop_removes_it(self):
        self.assertIn("started", self.cli("start"))
        self.assertIn("RUNNING", self.cli("status"))
        path = self.home / ".cache/soundscool/launchd/com.soundscool.drain.plist"
        job = plistlib.loads(path.read_bytes())

        # run exactly what launchd would, so a renamed flag fails here
        self.queue()
        self.run_cmd(job["ProgramArguments"])
        log = self.home / ".cache/soundscool/logs/drain.log"
        self.assertIn("1 ok, 0 failed", log.read_text())

        self.assertIn("stopped", self.cli("stop"))
        self.assertFalse(path.exists())

    def test_install_and_uninstall_the_command(self):
        link = self.home / ".local/bin/soundscool"
        self.cli("install-cli")
        self.assertEqual(link.resolve(), self.tool / "scripts/soundscool")
        self.cli("uninstall-cli")
        self.assertFalse(link.is_symlink())

    def test_help(self):
        out = self.cli("help")
        for name in ("run", "start", "stop", "status", "review", "retry", "cleanup"):
            self.assertIn(f"soundscool {name}", out)


class Review(Sandbox):
    def open_pr(self, number, branch, labels=()):
        self.git("push", "-q", "origin", f"main:{branch}", cwd=self.seed)
        db = self.github()
        db["prs"].append({
            "number": number, "title": f"PR {number}", "body": "", "labels": list(labels),
            "headRefName": branch, "files": [], "url": f"https://example.invalid/{number}",
            "headRefOid": self.git("rev-parse", "HEAD", cwd=self.seed).strip(),
            "isCrossRepository": False, "state": "OPEN"})
        self.save_github(db)

    def states(self):
        return {p["number"]: p["state"] for p in self.github()["prs"]}

    def test_merge_all_never_merges_a_labelled_or_foreign_pull_request(self):
        self.open_pr(1, "reel/a")
        self.open_pr(2, "reel/b", LABEL)
        self.open_pr(3, "someones-branch")
        out = self.cli("review", "--merge-all")

        self.assertEqual(self.states(), {1: "MERGED", 2: "OPEN", 3: "OPEN"})
        self.assertIn("NOT merged", out)

    def test_list_shows_what_needs_checking(self):
        self.open_pr(2, "reel/b", LABEL)
        self.assertIn("NEEDS VERIFICATION", self.cli("review", "--list"))
        self.assertEqual(self.states(), {2: "OPEN"})


class Cleanup(Sandbox):
    OLD = f"{SKILL}/references/one.md"
    COPY = f"{SKILL}/references/two.md"

    def setUp(self):
        super().setUp()
        self.add_to_main(self.OLD, note_md("https://www.instagram.com/reel/AAA111/"))
        self.add_to_main(self.COPY, note_md("https://www.instagram.com/reel/BBB222/"))

    def test_opens_a_labelled_pull_request(self):
        merged = note_md("https://www.instagram.com/reel/AAA111/",
                         "- Source: https://www.instagram.com/reel/BBB222/\n")
        self.claude({"files": {self.OLD: merged},
                     "result": {"title": "merge notes", "summary": "s", "delete": [self.COPY]}})
        self.cli("cleanup")

        [pr] = self.github()["prs"]
        self.assertTrue(pr["headRefName"].startswith("cleanup/"))
        self.assertEqual([lb["name"] for lb in pr["labels"]], ["needs-verification"])
        with self.assertRaises(Exception):
            self.show(pr["headRefName"], self.COPY)

    def test_refuses_to_drop_a_source_link(self):
        self.claude({"result": {"title": "delete", "summary": "s", "delete": [self.COPY]}})
        out = self.cli("cleanup", code=1)

        self.assertIn("dropped the source link", out)
        self.assertEqual(self.github()["prs"], [])
        self.assertEqual(self.git("status", "--porcelain", cwd=self.checkout), "")


if __name__ == "__main__":
    unittest.main()
