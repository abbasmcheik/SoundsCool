import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import drain_queue as d  # noqa: E402


class ExtractUrl(unittest.TestCase):
    def test_title(self):
        self.assertEqual(
            d.extract_url("https://www.instagram.com/reel/AbC_1/?igsh=x", ""),
            "https://www.instagram.com/reel/AbC_1/?igsh=x")

    def test_body_fallback_and_trailing_punct(self):
        self.assertEqual(
            d.extract_url("save this", "look: https://instagram.com/reel/Q1/."),
            "https://instagram.com/reel/Q1/")

    def test_rejects_other_hosts(self):
        for t in ("http://169.254.169.254/latest", "https://evil.com/?u=instagram.com/reel/x",
                  "https://instagram.com.evil.com/reel/x", "file:///etc/passwd", "no url"):
            self.assertIsNone(d.extract_url(t, ""), t)

    def test_skips_bad_then_finds_good(self):
        self.assertEqual(
            d.extract_url("https://evil.com/x", "https://www.instagram.com/p/Z9/"),
            "https://www.instagram.com/p/Z9/")


class ExtractNote(unittest.TestCase):
    URL = "https://www.instagram.com/reel/AbC/"

    def test_empty_body(self):
        for body in ("", None, "  \n", self.URL):
            self.assertEqual(d.extract_note(body, self.URL), "", body)

    def test_note_without_the_url(self):
        self.assertEqual(d.extract_note("put it in future music player", self.URL),
                         "put it in future music player")
        self.assertEqual(d.extract_note(f"{self.URL}\nas a checklist", self.URL), "as a checklist")


class Retries(unittest.TestCase):
    def test_counts_only_marked_comments(self):
        bodies = [f"x {d.FAIL_MARK}", "human comment", f"{d.MARK}\nPR opened", d.FAIL_MARK]
        self.assertEqual(d.failures_so_far(bodies), 2)

    def test_give_up_on_third(self):
        self.assertFalse(d.should_give_up(0))
        self.assertFalse(d.should_give_up(1))
        self.assertTrue(d.should_give_up(2))


class Retry(unittest.TestCase):
    def test_retries_then_succeeds(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise d.r.StepError("offline")
            return "ok"

        self.assertEqual(d.with_retries(flaky, 5, 0), "ok")
        self.assertEqual(len(calls), 3)

    def test_gives_up(self):
        def bad():
            raise d.r.StepError("offline")

        with self.assertRaises(d.r.StepError):
            d.with_retries(bad, 2, 0)


if __name__ == "__main__":
    unittest.main()
