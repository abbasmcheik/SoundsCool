"""Read one X (Twitter) post: text, thread, quoted post, Article, photos and videos.

The data comes from the FxTwitter API (unofficial open source, no key, no X
account). Media is downloaded only from X's own image and video hosts.
Everything returned here is untrusted content written by strangers.

Stdlib only.
"""
from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

X_HOSTS = {"x.com", "www.x.com", "mobile.x.com",
           "twitter.com", "www.twitter.com", "mobile.twitter.com"}
MEDIA_HOSTS = {"pbs.twimg.com", "video.twimg.com"}
_PATH_RE = re.compile(r"^/(i/web|[A-Za-z0-9_]{1,30})/status(?:es)?/(\d{1,25})(?:/|$)")

USER_AGENT = "soundscool"
MAX_THREAD_CALLS = 5      # one call truncates long threads; follow from the last post
MAX_POSTS = 100
MAX_PHOTOS = 12           # each one costs Claude quota to read
MAX_VIDEOS = 3
MAX_BITRATE = 2_500_000   # enough for speech and on-screen text
MAX_JSON_BYTES = 10_000_000
MAX_PHOTO_BYTES = 15_000_000
MAX_VIDEO_BYTES = 300_000_000


class XError(RuntimeError):
    """Reading a post failed. `status` is the HTTP status, when there was one."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- URLs


def post_ref(url: str) -> tuple[str, str] | None:
    """(user, post id) for an X/Twitter post URL, else None."""
    try:
        parts = urlparse(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in X_HOSTS:
        return None
    m = _PATH_RE.match(parts.path)
    if not m:
        return None
    user = "i" if m.group(1) == "i/web" else m.group(1)
    return user, m.group(2)


def post_id(url: str) -> str | None:
    ref = post_ref(url)
    return ref[1] if ref else None


def canonical_url(url: str) -> str:
    """One spelling per post, without the share-tracking query parameters."""
    ref = post_ref(url)
    return f"https://x.com/{ref[0]}/status/{ref[1]}" if ref else url


# ---------------------------------------------------------------- HTTP


class _SameHosts(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: set[str]):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check(url: str, hosts: set[str]) -> None:
    parts = urlparse(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in hosts:
        raise XError(f"refusing to fetch from {parts.scheme}://{parts.hostname}")


def _read(url: str, hosts: set[str], limit: int, sink) -> None:
    """GET url (https, allowed hosts only, redirects included) into sink(chunk)."""
    _check(url, hosts)
    opener = urllib.request.build_opener(_SameHosts(hosts))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    size = 0
    try:
        with opener.open(req, timeout=60) as resp:
            while chunk := resp.read(1 << 16):
                size += len(chunk)
                if size > limit:
                    raise XError(f"response larger than {limit} bytes")
                sink(chunk)
    except urllib.error.HTTPError as e:
        raise XError(f"HTTP {e.code} from {urlparse(url).hostname}", e.code) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise XError(f"cannot reach {urlparse(url).hostname}: {e}") from e


def api_get(api: str, path: str) -> dict:
    api = api.rstrip("/")
    chunks: list[bytes] = []
    _read(api + path, {(urlparse(api).hostname or "").lower()}, MAX_JSON_BYTES, chunks.append)
    try:
        data = json.loads(b"".join(chunks))
    except ValueError as e:
        raise XError("the X post API did not return JSON") from e
    if not isinstance(data, dict):
        raise XError("unexpected reply from the X post API")
    return data


def download(url: str, dest: Path, limit: int) -> None:
    with open(dest, "wb") as f:
        _read(url, MEDIA_HOSTS, limit, f.write)


# ---------------------------------------------------------------- thread


def _usable(post) -> bool:
    return (isinstance(post, dict) and post.get("type") != "tombstone"
            and str(post.get("id", "")).isdigit())


def load_thread(api: str, pid: str, get=api_get) -> tuple[list[dict], bool]:
    """(posts in order, complete). Posts are the shared one, its parents and
    the author's follow-ups."""
    try:
        data = get(api, f"/2/thread/{pid}")
    except XError as e:
        if e.status in (404, 429):
            raise
        data = get(api, f"/2/status/{pid}")  # the thread lookup failed; take the one post
    status = data.get("status")
    if not _usable(status):
        reason = (status or {}).get("reason") or (status or {}).get("message") or "not found"
        raise XError(f"post is unavailable: {str(reason)[:200]}")

    posts = {str(p["id"]): p for p in [*(data.get("thread") or []), status] if _usable(p)}
    asked = {pid}
    complete = True
    for _ in range(MAX_THREAD_CALLS - 1):
        last = max(posts, key=int)
        if last in asked:
            break
        asked.add(last)
        try:
            more = get(api, f"/2/thread/{last}")
        except XError:
            complete = False
            break
        for p in more.get("thread") or []:
            if _usable(p):
                posts.setdefault(str(p["id"]), p)
    else:
        complete = max(posts, key=int) in asked

    ordered = [posts[k] for k in sorted(posts, key=int)]
    if len(ordered) > MAX_POSTS:
        start = max(0, min(sorted(posts, key=int).index(pid), len(ordered) - MAX_POSTS))
        ordered, complete = ordered[start:start + MAX_POSTS], False
    return ordered, complete


# ---------------------------------------------------------------- render


def pick_video_url(video: dict) -> str:
    """The best mp4 up to MAX_BITRATE, else the smallest one offered."""
    mp4 = [f for f in video.get("formats") or []
           if f.get("container") == "mp4" and f.get("url") and f.get("codec") in (None, "h264")]
    if not mp4:
        return video.get("url") or ""
    rate = lambda f: f.get("bitrate") or 0  # noqa: E731
    small = [f for f in mp4 if rate(f) <= MAX_BITRATE]
    return (max(small, key=rate) if small else min(mp4, key=rate))["url"]


def _photo(url: str) -> tuple[str, str]:
    """(download url, file suffix). 'large' is sharp enough and much smaller than 'orig'."""
    parts = urlparse(url)
    suffix = PurePosixPath(parts.path).suffix.lower()
    if parts.path.startswith("/media/"):
        url = parts._replace(query="name=large").geturl()
    return url, suffix if suffix in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"


class Media:
    """Photos and videos to download, within the limits."""

    def __init__(self, max_video_s: int):
        self.max_video_s = max_video_s
        self.photos: list[tuple[str, str]] = []  # (url, file name)
        self.videos: list[tuple[str, str, float]] = []  # (url, file name, seconds)

    def photo(self, url: str, alt: str = "") -> str:
        if not url:
            return ""
        if len(self.photos) >= MAX_PHOTOS:
            return "[photo not downloaded: too many]"
        url, suffix = _photo(url)
        name = f"photo_{len(self.photos) + 1:02d}{suffix}"
        self.photos.append((url, name))
        return f"[photo: frames/{name}]" + (f" (alt text: {alt})" if alt else "")

    def video(self, video: dict) -> str:
        seconds = float(video.get("duration") or 0)
        url = pick_video_url(video)
        if not url:
            return ""
        if seconds > self.max_video_s:
            return f"[video not downloaded: {seconds:.0f}s is over the {self.max_video_s}s limit]"
        if len(self.videos) >= MAX_VIDEOS:
            return "[video not downloaded: too many]"
        n = len(self.videos) + 1
        self.videos.append((url, f"video_{n}.mp4", seconds))
        return f"[video {n}: see transcript.txt and frames/v{n}_*.jpg]"


def render_article(article: dict, media: Media) -> list[str]:
    content = article.get("content") or {}
    raw = content.get("entityMap") or []
    pairs = raw.items() if isinstance(raw, dict) else ((e.get("key"), e.get("value")) for e in raw)
    entities = {str(k): v or {} for k, v in pairs}
    prefixes = {"header-one": "## ", "header-two": "## ", "header-three": "### ",
                "unordered-list-item": "- ", "ordered-list-item": "1. ", "blockquote": "> "}
    lines = [f"# Article: {article.get('title') or '(untitled)'}", ""]
    blocks = content.get("blocks") or []
    if not blocks:
        lines += [article.get("preview_text") or "", "(full article text not available)", ""]
    for block in blocks:
        refs = [entities.get(str(r.get("key")), {}) for r in block.get("entityRanges") or []]
        text = block.get("text") or ""
        if block.get("type") == "atomic":  # code, embedded post, divider, image
            for e in refs:
                data = e.get("data") or {}
                if data.get("markdown"):  # code blocks arrive as markdown
                    lines += [data["markdown"], ""]
            continue
        links = [e["data"]["url"] for e in refs
                 if e.get("type") == "LINK" and (e.get("data") or {}).get("url")]
        if links:
            text += f" (links: {', '.join(links)})"
        lines += [prefixes.get(block.get("type"), "") + text, ""]
    for item in article.get("media_entities") or []:
        lines.append(media.photo((item.get("media_info") or {}).get("original_img_url") or ""))
    return lines


def render_post(post: dict, media: Media) -> list[str]:
    lines = [post.get("text") or (post.get("raw_text") or {}).get("text") or "", ""]
    attached = post.get("media") or {}
    for p in attached.get("photos") or []:
        lines.append(media.photo(p.get("url") or "", p.get("altText") or ""))
    for v in attached.get("videos") or []:
        lines.append(media.video(v))
    external = (attached.get("external") or {}).get("url")
    if external:
        lines.append(f"External video (not downloaded): {external}")
    card = post.get("card") or {}
    if card.get("url"):
        lines.append(f"Link card: {card.get('title') or ''} - {card.get('description') or ''} "
                     f"<{card['url']}>")
    poll = post.get("poll") or {}
    for c in poll.get("choices") or []:
        lines.append(f"Poll choice: {c.get('label')} ({c.get('percentage')}%)")
    note = (post.get("community_note") or {}).get("text")
    if note:
        lines.append(f"Community note (added by X users as a correction): {note}")
    if post.get("article"):
        lines += ["", *render_article(post["article"], media)]
    return lines


def _handle(post: dict) -> str:
    return "@" + str((post.get("author") or {}).get("screen_name") or "unknown")


def render(posts: list[dict], shared_id: str, max_video_s: int) -> tuple[str, Media]:
    """Markdown of the thread plus the media it references."""
    media = Media(max_video_s)
    # The shared post gets the media budget first; the rest follow in thread order.
    order = sorted(range(len(posts)), key=lambda i: str(posts[i].get("id")) != shared_id)
    blocks: dict[int, list[str]] = {}
    for i in order:
        post = posts[i]
        mark = " (the shared post)" if str(post.get("id")) == shared_id else ""
        lines = [f"## Post {i + 1} of {len(posts)} by {_handle(post)}{mark}", "",
                 *render_post(post, media)]
        quote = post.get("quote")
        if quote and quote.get("type") != "tombstone":
            lines += ["", f"### Quoted post by {_handle(quote)}", "", *render_post(quote, media)]
        blocks[i] = lines
    text = "\n".join("\n".join(blocks[i]).rstrip() + "\n" for i in range(len(posts)))
    return re.sub(r"\n{3,}", "\n\n", text), media


def has_media(post: dict) -> bool:
    """False means yt-dlp may still find a video. It also follows quotes, so
    media in the quoted post counts, or the same video is processed twice."""
    for p in (post, post.get("quote") or {}):
        attached = p.get("media") or {}
        if attached.get("photos") or attached.get("videos") or p.get("article"):
            return True
    return False


def post_kind(post: dict) -> str:
    """"Reel" (has video), "Image" or "Text", counting the quoted post."""
    attached = [p.get("media") or {} for p in (post, post.get("quote") or {})]
    if any(a.get("videos") for a in attached):
        return "Reel"
    return "Image" if any(a.get("photos") for a in attached) else "Text"


def fetch_kind(url: str, api: str) -> str:
    """post_kind without downloading anything."""
    pid = post_id(url)
    posts, _ = load_thread(api, pid)
    return post_kind(next(p for p in posts if str(p["id"]) == pid))


# ---------------------------------------------------------------- fetch


def fetch(url: str, wd: Path, api: str, max_video_s: int) -> dict:
    """Write wd/post.md, photos into wd/frames/ and videos into wd/.

    Returns the post facts plus "videos": [(file name, seconds)] and
    "has_media": whether the shared post or its quote carried media or an article."""
    pid = post_id(url)
    if not pid:
        raise XError("not an X post URL")
    posts, complete = load_thread(api, pid)
    shared = next(p for p in posts if str(p["id"]) == pid)
    text, media = render(posts, pid, max_video_s)
    if not complete:
        text += "\n(The thread may be incomplete.)\n"

    frames = wd / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    for src, name in media.photos:
        download(src, frames / name, MAX_PHOTO_BYTES)
    for src, name, _ in media.videos:
        download(src, wd / name, MAX_VIDEO_BYTES)
    (wd / "post.md").write_text(text)

    title = ((shared.get("article") or {}).get("title")
             or " ".join((shared.get("text") or "").split())[:80])
    return {
        "author": _handle(shared),
        "title": title,
        "posts": len(posts),
        "photos": len(media.photos),
        "videos": [(name, seconds) for _, name, seconds in media.videos],
        "has_media": has_media(shared),
        "kind": post_kind(shared),
    }
