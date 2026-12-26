"""Read an Instagram image or carousel post from its public embed page.

yt-dlp only handles videos. The embed page needs no login and lists the
caption and every slide. Everything returned here is untrusted content.

Stdlib only.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

import web

PAGE_HOSTS = {"www.instagram.com"}
MEDIA_HOSTS = {".cdninstagram.com", ".fbcdn.net"}
MAX_PAGE_BYTES = 5_000_000
MAX_PHOTOS = 20  # the most slides a carousel has
MAX_VIDEOS = 3
MAX_PHOTO_BYTES = 15_000_000
MAX_VIDEO_BYTES = 300_000_000
_POST_RE = re.compile(r"instagram\.com/(?:[A-Za-z0-9_.]+/)?p/([A-Za-z0-9_-]+)")


def shortcode(url: str) -> str | None:
    """The code of a /p/ link (image, carousel or video post). Reels are not /p/."""
    m = _POST_RE.search(url)
    return m.group(1) if m else None


def _text(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment)
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def _from_data(page: str) -> dict | None:
    """The structured data the page sometimes carries (always seen for carousels)."""
    m = re.search(r'"contextJSON":("(?:[^"\\]|\\.)*")', page)
    if not m:
        return None
    try:
        node = json.loads(json.loads(m.group(1)))["gql_data"]["shortcode_media"]
        edges = (node.get("edge_media_to_caption") or {}).get("edges") or []
        children = (node.get("edge_sidecar_to_children") or {}).get("edges")
        slides = [e["node"] for e in children] if children else [node]
        return {
            "type": "carousel" if children else "video" if node.get("is_video") else "image",
            "author": (node.get("owner") or {}).get("username") or "",
            "caption": edges[0]["node"]["text"] if edges else "",
            "slides": [{"video": s.get("video_url") if s.get("is_video") else None,
                        "image": s.get("display_url") or "",
                        "alt": s.get("accessibility_caption") or ""} for s in slides],
        }
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def parse_embed(page: str) -> dict | None:
    """{type, author, caption, slides} or None. type "unknown" means only the
    cover image is visible: it may be a single image, a video or a carousel."""
    data = _from_data(page)
    if data:
        return data
    img = re.search(r'<img[^>]*class="EmbeddedMediaImage"[^>]*>', page)
    src = img and re.search(r'\ssrc="([^"]+)"', img.group(0))
    if not src:
        return None
    caption = re.search(r'<div class="Caption">(.*?)(?:<div class="CaptionComments"|</div>)', page, re.S)
    body = caption.group(1) if caption else ""
    author = re.search(r'class="UsernameText">([^<]+)<', page)
    return {
        "type": "unknown",
        "author": _text(author.group(1)) if author else "",
        "caption": _text(re.sub(r'<a class="CaptionUsername".*?</a>', "", body, flags=re.S)),
        "slides": [{"video": None, "image": html.unescape(src.group(1)), "alt": ""}],
    }


def read_embed(code: str) -> dict | None:
    chunks: list[bytes] = []
    try:
        web.read(f"https://www.instagram.com/p/{code}/embed/captioned/", PAGE_HOSTS,
                 MAX_PAGE_BYTES, chunks.append, agent="Mozilla/5.0")
    except web.FetchError:
        return None
    return parse_embed(b"".join(chunks).decode("utf-8", "replace"))


def save(data: dict, wd: Path) -> dict:
    """Write wd/post.md, images into wd/frames/ and slide videos into wd/.
    Returns {"author", "title", "photos", "videos": [file names]}."""
    frames = wd / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    slides = data["slides"]
    lines = [f"## Instagram post by @{data['author'] or 'unknown'}", "", data["caption"], ""]
    photos, videos = 0, []
    for n, slide in enumerate(slides, 1):
        head = f"Slide {n} of {len(slides)}: "
        if slide["video"] and len(videos) < MAX_VIDEOS:
            name = f"video_{len(videos) + 1}.mp4"
            web.download(slide["video"], wd / name, MEDIA_HOSTS, MAX_VIDEO_BYTES)
            videos.append(name)
            lines.append(head + f"[video {len(videos)}: see transcript.txt and frames/v{len(videos)}_*.jpg]")
        elif not slide["video"] and slide["image"] and photos < MAX_PHOTOS:
            photos += 1
            name = f"photo_{photos:02d}.jpg"
            web.download(slide["image"], frames / name, MEDIA_HOSTS, MAX_PHOTO_BYTES)
            alt = f" (alt text: {slide['alt']})" if slide["alt"] else ""
            lines.append(head + f"[photo: frames/{name}]{alt}")
        else:
            lines.append(head + "[not downloaded]")
    if data["type"] == "unknown":
        lines += ["", "(Only the first image could be read. If this post was a carousel, "
                      "the other slides are missing.)"]
    (wd / "post.md").write_text("\n".join(lines) + "\n")
    return {"author": f"@{data['author']}" if data["author"] else "",
            "title": " ".join(data["caption"].split())[:80],
            "photos": photos, "videos": videos}
