import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import drain_queue as d  # noqa: E402
import reel2skill as r  # noqa: E402
import web  # noqa: E402
import x_post as x  # noqa: E402


def post(pid, text="hi", user="ann", **extra):
    return {"id": str(pid), "type": "status", "text": text,
            "author": {"screen_name": user}, **extra}


class Urls(unittest.TestCase):
    def test_forms_share_one_id_and_url(self):
        for url in ("https://x.com/ann/status/123?s=46&t=abc",
                    "https://twitter.com/ann/status/123",
                    "https://mobile.twitter.com/ann/status/123/photo/1"):
            self.assertEqual(r.reel_id(url), "x-123", url)
            self.assertEqual(x.canonical_url(url), "https://x.com/ann/status/123", url)
        self.assertEqual(x.canonical_url("https://x.com/i/web/status/9"), "https://x.com/i/status/9")

    def test_queue_accepts_posts_only(self):
        self.assertEqual(d.extract_url("look https://x.com/ann/status/123?s=1", ""),
                         "https://x.com/ann/status/123?s=1")
        for bad in ("https://x.com/home", "https://x.com/ann", "https://x.com/i/article/5",
                    "https://x.com@evil.com/ann/status/1", "https://evil.com/x.com/a/status/1",
                    "https://x.com.evil.com/ann/status/1", "ftp://x.com/ann/status/1"):
            self.assertIsNone(d.extract_url(bad, ""), bad)

    def test_already_ingested_across_domains(self):
        old = r.REPO
        try:
            with tempfile.TemporaryDirectory() as t:
                r.set_repo(Path(t))
                (Path(t) / "inbox").mkdir()
                (Path(t) / "inbox" / "n.md").write_text("Source: https://twitter.com/bob/status/123\\n")
                self.assertEqual(r.already_ingested("https://x.com/i/status/123", "x-123"), "inbox/n.md")
                self.assertIsNone(r.already_ingested("https://x.com/i/status/12", "x-12"))
        finally:
            r.REPO = old


class Thread(unittest.TestCase):
    def test_follows_truncated_thread_in_order(self):
        pages = {"1": [1, 2], "2": [1, 2, 3, 4], "4": [3, 4]}

        def get(api, path):
            pid = path.rsplit("/", 1)[1]
            return {"status": post(pid), "thread": [post(i) for i in pages[pid]]}

        posts, complete = x.load_thread("https://api.test", "1", get)
        self.assertEqual([p["id"] for p in posts], ["1", "2", "3", "4"])
        self.assertTrue(complete)

    def test_failed_follow_up_keeps_posts(self):
        def get(api, path):
            if path.endswith("/2"):
                raise x.XError("boom", 500)
            return {"status": post(1), "thread": [post(1), post(2)]}

        posts, complete = x.load_thread("https://api.test", "1", get)
        self.assertEqual(len(posts), 2)
        self.assertFalse(complete)

    def test_single_status_fallback_and_unavailable(self):
        def get(api, path):
            if "/thread/" in path:
                raise x.XError("boom", 500)
            return {"status": post(7)}

        self.assertEqual(len(x.load_thread("https://api.test", "7", get)[0]), 1)
        gone = lambda api, path: {"status": {"type": "tombstone", "reason": "deleted"}}
        with self.assertRaisesRegex(x.XError, "deleted"):
            x.load_thread("https://api.test", "7", gone)


class Render(unittest.TestCase):
    def test_text_media_quote(self):
        shared = post(2, "two", media={"photos": [{"url": "https://pbs.twimg.com/media/a.png?name=orig"}],
                                       "videos": [{"url": "https://video.twimg.com/v.mp4", "duration": 5},
                                                  {"url": "https://video.twimg.com/long.mp4", "duration": 999}]},
                      quote=post(1, "quoted words", user="bob"))
        text, media = x.render([post(1, "one"), shared], "2", 900)
        for want in ("Post 2 of 2 by @ann (the shared post)", "quoted words", "Quoted post by @bob",
                     "[photo: frames/photo_01.png]", "[video 1:", "over the 900s limit"):
            self.assertIn(want, text)
        self.assertEqual(media.photos, [("https://pbs.twimg.com/media/a.png?name=large", "photo_01.png")])
        self.assertEqual(len(media.videos), 1)

    def test_shared_post_gets_the_photo_budget_first(self):
        photo = lambda n: {"photos": [{"url": f"https://pbs.twimg.com/media/{n}.jpg"}]}
        posts = [post(i, media=photo(i)) for i in range(1, x.MAX_PHOTOS + 3)]
        _, media = x.render(posts, posts[-1]["id"], 900)
        self.assertEqual(len(media.photos), x.MAX_PHOTOS)
        self.assertIn(f"/{posts[-1]['id']}.jpg", media.photos[0][0])

    def test_article(self):
        article = {"title": "T", "content": {
            "blocks": [{"type": "header-two", "text": "Head", "entityRanges": []},
                       {"type": "unstyled", "text": "see docs", "entityRanges": [{"key": 0}]},
                       {"type": "atomic", "text": " ", "entityRanges": [{"key": 1}]}],
            "entityMap": [{"key": "0", "value": {"type": "LINK", "data": {"url": "http://d.test"}}},
                          {"key": "1", "value": {"type": "MARKDOWN", "data": {"markdown": "```\\nls\\n```"}}}]}}
        text, _ = x.render([post(1, article=article)], "1", 900)
        for want in ("# Article: T", "## Head", "see docs (links: http://d.test)", "```\\nls\\n```"):
            self.assertIn(want, text)

    def test_quoted_media_counts(self):
        video = {"videos": [{"url": "https://video.twimg.com/v.mp4"}]}
        self.assertTrue(x.has_media(post(1, quote=post(2, media=video))))
        self.assertFalse(x.has_media(post(1, quote=post(2))))

    def test_video_variant(self):
        f = lambda rate: {"container": "mp4", "bitrate": rate, "url": f"u{rate}"}
        self.assertEqual(x.pick_video_url({"formats": [f(100), f(2_000_000), f(9_000_000)]}), "u2000000")
        self.assertEqual(x.pick_video_url({"formats": [f(9_000_000), f(5_000_000)]}), "u5000000")
        self.assertEqual(x.pick_video_url({"url": "plain"}), "plain")


class Titles(unittest.TestCase):
    def test_kind(self):
        video = {"videos": [{"url": "v"}], "photos": [{"url": "p"}]}
        self.assertEqual(x.post_kind(post(1, media=video)), "Reel")
        self.assertEqual(x.post_kind(post(1, quote=post(2, media={"photos": [{}]}))), "Image")
        self.assertEqual(x.post_kind(post(1)), "Text")

    def test_format_has_no_link(self):
        self.assertEqual(r.friendly_title("https://x.com/a/status/1", "Text", "Use  https://a.test  wisely"),
                         "Text from X : Use wisely")
        self.assertEqual(r.friendly_title("https://www.instagram.com/reel/A/", "Reel", "Tips"),
                         "Reel from Instagram : Tips")
        self.assertLessEqual(len(r.friendly_title("https://x.com/a/status/1", "Text", "y" * 500)), 200)

    def test_renamed_issue_can_be_processed_again(self):
        calls, real = [], d.gh
        d.gh = lambda *a, input=None: calls.append((a, input))
        try:
            d.rename("me/lib", 3, "Reel from X : t", "https://x.com/a/status/1?s=1", "as a checklist")
        finally:
            d.gh = real
        args, body = calls[0]
        title = args[args.index("--title") + 1]
        url = d.extract_url(title, body)
        self.assertEqual(url, "https://x.com/a/status/1")
        self.assertEqual(d.extract_note(body, url), "as a checklist")


class MediaHosts(unittest.TestCase):
    def test_only_x_media_hosts_over_https(self):
        for bad in ("http://pbs.twimg.com/a.jpg", "https://evil.com/a.jpg", "file:///etc/passwd",
                    "https://pbs.twimg.com.evil.com/a.jpg"):
            with self.assertRaisesRegex(x.XError, "refusing"):
                web.check(bad, x.MEDIA_HOSTS)


if __name__ == "__main__":
    unittest.main()
