import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import reel2skill as r  # noqa: E402


class ReelId(unittest.TestCase):
    def test_instagram_forms(self):
        for url in (
            "https://www.instagram.com/reel/DAbc123_-x/",
            "https://www.instagram.com/reels/DAbc123_-x/?igsh=zzz",
            "https://instagram.com/someuser/reel/DAbc123_-x",
            "https://www.instagram.com/p/DAbc123_-x/",
        ):
            self.assertEqual(r.reel_id(url), "DAbc123_-x", url)

    def test_other_url_hashed_and_safe(self):
        rid = r.reel_id("https://youtube.com/shorts/abc")
        self.assertRegex(rid, r"^[0-9a-f]{10}$")

    def test_rejects_non_http(self):
        with self.assertRaises(r.StepError):
            r.reel_id("file:///etc/passwd")
        with self.assertRaises(r.StepError):
            r.reel_id("--exec=evil")


class Paths(unittest.TestCase):
    def test_parse_porcelain(self):
        z = " M skills/ui/SKILL.md\0?? inbox/a.md\0R  skills/b.md\0skills/old.md\0"
        self.assertEqual(r.parse_changed_paths(z),
                         ["skills/ui/SKILL.md", "inbox/a.md", "skills/b.md", "skills/old.md"])

    def test_allowed(self):
        ok = ["skills/ui-ux/visual-design/SKILL.md",
              "skills/ui-ux/visual-design/references/concentric-radius.md",
              "inbox/abc-some-note.md"]
        self.assertEqual(r.disallowed_paths(ok), [])

    def test_disallowed(self):
        bad = ["pipeline/reel2skill.py", "README.md", "skills/../pipeline/x.py",
               "/etc/passwd", "skillsX/a.md", ".github/workflows/x.yml",
               "skills/ui-design/SKILL.md",                      # missing category level
               "skills/ui-ux/visual-design/scripts/x.sh",         # not a reference
               "skills/ui-ux/visual-design/references/a.py",      # not markdown
               "skills/UI/visual-design/SKILL.md",                # not kebab-case
               "skills/ui-ux/a/b/SKILL.md",                       # too deep
               "skills/README.md", "inbox/sub/x.md"]
        self.assertEqual(r.disallowed_paths(bad), bad)

    def test_touched_skills(self):
        paths = ["skills/ui-ux/visual-design/SKILL.md",
                 "skills/ui-ux/visual-design/references/a.md",
                 "skills/performance/web-performance/references/b.md", "inbox/x.md"]
        self.assertEqual(r.touched_skills(paths),
                         ["ui-ux/visual-design", "performance/web-performance"])


class Library(unittest.TestCase):
    def make(self, tmp, entries):
        for key, name in entries:
            d = Path(tmp) / "skills" / key
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: does things\n---\n# x\n")

    def test_valid(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            self.make(t, [("ui-ux/visual-design", "visual-design"),
                          ("performance/web-performance", "web-performance")])
            r.validate_library(Path(t))
            self.assertEqual(set(r.list_skills(Path(t))),
                             {"ui-ux/visual-design", "performance/web-performance"})
            self.assertEqual(r.list_categories(Path(t)), {"ui-ux", "performance"})

    def test_duplicate_name_across_categories(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            self.make(t, [("ui-ux/caching", "caching"), ("performance/caching", "caching")])
            with self.assertRaisesRegex(r.StepError, "duplicate skill name"):
                r.validate_library(Path(t))

    def test_name_must_match_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            self.make(t, [("ui-ux/visual-design", "something-else")])
            with self.assertRaisesRegex(r.StepError, "must equal folder"):
                r.validate_library(Path(t))

    def test_missing_description(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "skills" / "ui-ux" / "x"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text("---\nname: x\n---\n")
            with self.assertRaisesRegex(r.StepError, "missing description"):
                r.validate_library(Path(t))


class Description(unittest.TestCase):
    def fix(self, value):
        out = r.yaml_safe_description(f"---\nname: x\ndescription: {value}\n---\n# x: y\n")
        self.assertTrue(out.startswith("---\nname: x\ndescription: "))
        self.assertTrue(out.endswith("\n---\n# x: y\n"))
        return out.split("\n")[2][len("description: "):]

    def test_safe_values_are_untouched(self):
        for value in ("Use when caching", "Use for http://a.b and C# code",
                      '"already: quoted"', "'it''s: quoted'", ">"):
            self.assertEqual(self.fix(value), value)

    def test_unsafe_values_are_quoted(self):
        for value in ("Use for forms: labels", "ends with:", "a #comment", "[x] items",
                      'says "hi": twice'):
            self.assertEqual(json.loads(self.fix(value)), value)

    def test_words_appended_after_the_quote_are_kept(self):
        self.assertEqual(json.loads(self.fix('"Use when a. " Also use when b.')),
                         "Use when a.  Also use when b.")

    def test_unterminated_quote(self):
        self.assertEqual(json.loads(self.fix('"Use when a: b')), "Use when a: b")


class Json(unittest.TestCase):
    def test_extract_from_noise(self):
        txt = 'Sure!\n{"action":"inbox","skill":null}\nTL;DR: done'
        self.assertEqual(r.extract_json(txt)["action"], "inbox")

    def test_missing(self):
        with self.assertRaises(r.StepError):
            r.extract_json("nothing here {not json}")


class LibrarySafety(unittest.TestCase):
    def test_library_slug_required_and_validated(self):
        for bad in ("", "nonsense", "a/b/c", "../x", None):
            with self.assertRaises(r.StepError):
                r.library_slug({"library_repo": bad or ""})
        self.assertEqual(r.library_slug({"library_repo": "me/private-lib"}), "me/private-lib")

    def test_set_repo_refuses_tool_repo(self):
        for p in (r.TOOL_DIR, r.TOOL_DIR / "skills", r.TOOL_DIR / "pipeline"):
            with self.assertRaisesRegex(r.StepError, "separate from the tool repo"):
                r.set_repo(p)

    def test_set_repo_accepts_other_dir(self):
        import tempfile
        old = r.REPO
        try:
            with tempfile.TemporaryDirectory() as t:
                r.set_repo(Path(t))
                self.assertEqual(r.REPO, Path(t).resolve())
        finally:
            r.REPO = old

    def test_git_without_library_fails_closed(self):
        old, r.REPO = r.REPO, None
        try:
            with self.assertRaises(r.StepError):
                r.git("status")
        finally:
            r.REPO = old

    def test_assert_private(self):
        real = r.run
        try:
            r.run = lambda *a, **k: "true\n"
            r.assert_private("me/lib", {})  # private: ok
            for out in ("false\n", "", "garbage"):
                r.run = lambda *a, _o=out, **k: _o
                with self.assertRaises(r.PublicLibrary):
                    r.assert_private("me/lib", {})
            r.assert_private("me/lib", {"allow_public_library": True})  # explicit override
        finally:
            r.run = real

    def test_already_ingested_handles_missing_dirs(self):
        import tempfile
        old = r.REPO
        try:
            with tempfile.TemporaryDirectory() as t:
                r.set_repo(Path(t))
                self.assertIsNone(r.already_ingested("https://www.instagram.com/reel/Abc123/", "Abc123"))
                d = Path(t) / "inbox"
                d.mkdir()
                (d / "n.md").write_text("Source: https://www.instagram.com/reel/Abc123/?x=1\n")
                self.assertEqual(r.already_ingested("https://www.instagram.com/reel/Abc123/", "Abc123"),
                                 "inbox/n.md")
        finally:
            r.REPO = old


class SplitCharacters(unittest.TestCase):
    """whisper-cli can cut a multi-byte character in two, leaving invalid UTF-8."""

    # The Devanagari letter U+0924 is three bytes; a line break lands after the second.
    SPLIT = b"\xe0\xa4\n\xa4 ok"

    def test_run_replaces_invalid_bytes_in_output(self):
        out = r.run([sys.executable, "-c",
                     f"import sys; sys.stdout.buffer.write({self.SPLIT!r})"])
        self.assertIn("\ufffd", out)
        self.assertTrue(out.endswith(" ok"))

    def test_transcribe_survives_an_invalid_transcript_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)

            def fake_run(cmd, **kwargs):
                if cmd[0] == "whisper-cli":
                    (wd / "transcript.txt").write_bytes(self.SPLIT)
                return ""

            with mock.patch.object(r, "run", fake_run):
                text = r.transcribe(wd, {"video": "video.mp4"}, {"whisper_model": wd})
            self.assertIn("\ufffd", text)
            self.assertTrue(text.endswith(" ok"))
            # what is saved for Claude to read must be valid UTF-8
            self.assertEqual((wd / "transcript.txt").read_bytes().decode("utf-8"), text)


class FrameTimes(unittest.TestCase):
    def test_scales_with_length_and_covers_the_whole_video(self):
        for duration, total in ((5, 6), (30, 10), (63, 20), (900, 20)):
            times = r.frame_times(duration, 20)
            self.assertEqual(len(times) + 1, total, duration)  # + the last frame
            self.assertEqual(times, sorted(times))
            self.assertTrue(0 < times[0] and times[-1] < duration)

    def test_respects_a_small_limit(self):
        self.assertEqual(len(r.frame_times(63, 3)), 2)
        self.assertEqual(r.frame_times(63, 1), [])


class Prompt(unittest.TestCase):
    def test_note_is_inserted_and_not_expanded(self):
        p = r.build_prompt("https://x/1", "ID1", Path("/tmp/w"), "use {{URL}} literally")
        self.assertIn("<owner-note>\nuse {{URL}} literally\n</owner-note>", p)

    def test_no_note_and_length_cap(self):
        self.assertIn("<owner-note>\n(none)\n</owner-note>",
                      r.build_prompt("https://x/1", "ID1", Path("/tmp/w")))
        p = r.build_prompt("https://x/1", "ID1", Path("/tmp/w"), "z" * 5000)
        self.assertIn("z" * r.MAX_NOTE + "\n</owner-note>", p)
        self.assertNotIn("z" * (r.MAX_NOTE + 1), p)


if __name__ == "__main__":
    unittest.main()
