#!/usr/bin/env python3
"""reel2skill: turn one Instagram reel or X post into a skill update, as a PR.

    fetch (yt-dlp; FxTwitter API for X) -> transcribe (whisper.cpp) + keyframes (ffmpeg)
    -> Claude (`claude -p`, subscription) decides append/create/inbox/discard
    -> branch reel/<id> -> commit -> push -> PR

Stdlib only. External tools: yt-dlp, ffmpeg, whisper-cli, claude, git, gh.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ig_post  # noqa: E402
import web  # noqa: E402
import x_post  # noqa: E402

TOOL_DIR = Path(__file__).resolve().parent.parent
# REPO is the PRIVATE LIBRARY checkout (skills + inbox). It is never the tool repo:
# set_repo() refuses TOOL_DIR so notes can't leak into the public code repository.
REPO: Path | None = None
PROMPT_FILE = TOOL_DIR / "pipeline" / "prompts" / "ingest.md"
CONFIG_FILE = TOOL_DIR / "pipeline" / "config.toml"
# Library layout. Categories are plain folders; a skill is <category>/<skill>.
_SLUG = r"[a-z0-9][a-z0-9-]*"
_LAYOUT = [
    re.compile(rf"^skills/{_SLUG}/{_SLUG}/SKILL\.md$"),
    re.compile(rf"^skills/{_SLUG}/{_SLUG}/references/[a-z0-9][a-z0-9._-]*\.md$"),
    re.compile(r"^inbox/[A-Za-z0-9][A-Za-z0-9._-]*\.md$"),
]
ACTIONS = {"append", "create", "inbox", "discard"}
MAX_NOTE = 2000  # characters of the owner's note passed to Claude
SECONDS_PER_FRAME = 3
MIN_FRAMES = 6
THUMB = 128              # frames are compared as THUMB x THUMB grayscale
PIXEL_CHANGE = 24        # a pixel "changed" when its gray level moves by more
SAME_FRAME = 0.002       # near duplicate: fewer than this share of pixels changed
VERIFY_LABEL = "needs-verification"

DEFAULTS = {
    "cache_dir": "~/.cache/soundscool",
    "whisper_model": "~/.cache/soundscool/models/ggml-small.bin",
    "cookies_browser": "",  # e.g. "chrome" or "safari"; needed if Instagram demands login
    "max_frames": 20,  # per video
    "claude_model": "",  # empty = Claude Code default
    "claude_timeout_s": 900,
    "x_api": "https://api.fxtwitter.com",  # or your own FxEmbed instance
    "x_max_video_s": 900,  # longer X videos are skipped
    "base_branch": "main",
    "max_reels_per_run": 5,  # used by drain_queue.py
    "library_repo": "",  # "owner/name" of YOUR PRIVATE GitHub repo that holds the skills
    "library_path": "",  # local clone of it; default <cache_dir>/checkout
    "allow_public_library": False,  # leave False: a public library would publish your reels
}


class StepError(RuntimeError):
    """A pipeline step failed; message is safe to show to the user."""


class AlreadyIngested(StepError):
    """Reel already in the library, or a PR for it is already open."""

    def __init__(self, message: str, heading: str = ""):
        super().__init__(message)
        self.heading = heading  # title of the note that already cites it


class PublicLibrary(StepError):
    """The library repo is public (or not provably private); never proceed."""


class RateLimited(StepError):
    """Claude subscription limit (or overload) hit; retry later, not a reel problem."""


_RATE_RE = re.compile(r"rate.?limit|usage limit|limit reached|quota|overloaded|\b429\b", re.I)


def set_repo(path: Path) -> None:
    """Point all git/Claude work at the library checkout. Never the tool repo."""
    global REPO
    p = Path(path).resolve()
    if p == TOOL_DIR or p.is_relative_to(TOOL_DIR):
        raise StepError(f"library checkout must be separate from the tool repo ({TOOL_DIR})")
    REPO = p


def require_repo() -> Path:
    if REPO is None:
        raise StepError("library checkout not set (internal error)")
    return REPO


# ---------------------------------------------------------------- helpers


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        cfg.update(tomllib.loads(CONFIG_FILE.read_text()))
    cfg["cache_dir"] = Path(cfg["cache_dir"]).expanduser()
    cfg["whisper_model"] = Path(cfg["whisper_model"]).expanduser()
    cfg["library_path"] = (Path(cfg["library_path"]).expanduser() if cfg["library_path"]
                           else cfg["cache_dir"] / "checkout")
    return cfg


def log(msg: str) -> None:
    print(f"[reel2skill] {msg}", file=sys.stderr, flush=True)


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None,
        input: str | None = None, timeout: int | None = None) -> str:
    try:
        # errors="replace": whisper-cli can cut a multi-byte character in two
        p = subprocess.run(cmd, cwd=cwd, env=env, input=input, text=True,
                           encoding="utf-8", errors="replace",
                           capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise StepError(f"missing tool: {cmd[0]}")
    except subprocess.TimeoutExpired:
        raise StepError(f"timeout after {timeout}s: {cmd[0]}")
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-8:]
        raise StepError(f"{cmd[0]} failed ({p.returncode}): " + " | ".join(tail))
    return p.stdout


def git(*args: str, check: bool = True, raw: bool = False) -> str:
    """Run git in the repo. raw=True keeps whitespace (needed for porcelain -z)."""
    repo = require_repo()
    if check:
        out = run(["git", *args], cwd=repo)
    else:
        out = subprocess.run(["git", *args], cwd=repo, text=True,
                             capture_output=True).stdout
    return out if raw else out.strip()


_IG_RE = re.compile(
    r"instagram\.com/(?:[A-Za-z0-9_.]+/)?(?:reels?|p|tv)/([A-Za-z0-9_-]+)")


def reel_id(url: str) -> str:
    """Stable, filesystem/branch-safe id for a URL."""
    if not re.match(r"^https?://", url):
        raise StepError("url must start with http(s)://")
    pid = x_post.post_id(url)
    if pid:
        return f"x-{pid}"
    m = _IG_RE.search(url)
    if m:
        return m.group(1)
    return hashlib.sha1(url.encode()).hexdigest()[:10]


def source_name(url: str) -> str:
    if x_post.post_id(url):
        return "X"
    host = (urlparse(url).hostname or "").lower()
    if host == "instagr.am" or host.removeprefix("www.") in ("instagram.com", "instagr.am"):
        return "Instagram"
    return host.removeprefix("www.") or "the web"


def friendly_title(url: str, kind: str, description: str) -> str:
    """Issue, PR and commit title: "{Reel/Image/Text} from {Instagram/X} : {description}".
    Never contains a link: the queue takes the first link it finds in an issue title."""
    description = " ".join(re.sub(r"https?://\S+", "", description or "").split()) or "untitled"
    text = f"{kind} from {source_name(url)} : {description}"
    return text if len(text) <= 200 else text[:199].rstrip() + "\u2026"


def duplicate_title(url: str, heading: str, cfg: dict) -> str:
    kind = "Reel"
    code = ig_post.shortcode(url)
    if code and (ig_post.read_embed(code) or {}).get("type") in ("image", "carousel"):
        kind = "Image"
    if x_post.post_id(url):
        try:
            kind = x_post.fetch_kind(url, cfg["x_api"])
        except x_post.XError:
            kind = "Text"
    return friendly_title(url, kind, f"{heading} (duplicate)" if heading else "already in the library")


def parse_changed_paths(porcelain_z: str) -> list[str]:
    """Paths from `git status --porcelain -z`. Renames list both paths."""
    paths: list[str] = []
    parts = porcelain_z.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in status or "C" in status:  # next field is the origin path
            if i < len(parts) and parts[i]:
                paths.append(parts[i])
            i += 1
    return paths


def disallowed_paths(paths: list[str]) -> list[str]:
    """Paths Claude may not write: anything outside the library layout."""
    bad = []
    for p in paths:
        norm = os.path.normpath(p)
        escapes = os.path.isabs(norm) or ".." in Path(norm).parts
        if escapes or not any(rx.match(norm) for rx in _LAYOUT):
            bad.append(p)
    return bad


def touched_skills(paths: list[str]) -> list[str]:
    """Distinct '<category>/<skill>' keys among changed paths, in order."""
    seen: list[str] = []
    for p in paths:
        parts = Path(p).parts
        if len(parts) >= 3 and parts[0] == "skills":
            key = f"{parts[1]}/{parts[2]}"
            if key not in seen:
                seen.append(key)
    return seen


def parse_frontmatter(text: str) -> dict:
    m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    out: dict = {}
    if m:
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep:
                out[k.strip()] = v.strip()
    return out


def yaml_safe_description(text: str) -> str:
    """Quote a SKILL.md description that strict YAML would reject, such as one
    with ': ' in it. parse_frontmatter is lenient, so nothing else would notice."""
    m = re.match(r"\A---\n.*?\n---\n", text, re.S)
    line = m and re.search(r"(?m)^description:[ \t]+(.*?)[ \t]*$", m.group(0))
    if not line:
        return text
    value = line.group(1)
    if not value or value[0] in "|>" or re.fullmatch(r"'(?:[^']|'')*'", value):
        return text
    if value.startswith('"'):
        try:
            quoted, end = json.JSONDecoder().raw_decode(value)
        except ValueError:
            value = value[1:]
        else:
            if end == len(value):
                return text
            value = quoted + value[end:]  # words appended after the closing quote
    elif not (re.search(r":(\s|$)|\s#", value) or value[0] in "-?:,[]{}#&*!%@`'"):
        return text
    fixed = json.dumps(value, ensure_ascii=False)  # a JSON string is valid YAML
    return text[:line.start(1)] + fixed + text[line.end(1):]


def repair_descriptions(files) -> None:
    for f in files:
        text = f.read_text(encoding="utf-8")
        fixed = yaml_safe_description(text)
        if fixed != text:
            f.write_text(fixed, encoding="utf-8")


def list_skills(root: Path) -> dict[str, Path]:
    """'<category>/<skill>' -> SKILL.md path."""
    return {f"{f.parent.parent.name}/{f.parent.name}": f
            for f in sorted((root / "skills").glob("*/*/SKILL.md"))}


def list_categories(root: Path) -> set[str]:
    base = root / "skills"
    return {d.name for d in base.iterdir() if d.is_dir()} if base.exists() else set()


def validate_library(root: Path) -> None:
    """Skill names must be unique across categories (they are linked flat),
    equal their folder name, and have a description."""
    owner: dict[str, str] = {}
    for key, f in list_skills(root).items():
        cat, name = key.split("/")
        if name in owner:
            raise StepError(f"duplicate skill name '{name}' in categories "
                            f"'{owner[name]}' and '{cat}'; names must be unique")
        owner[name] = cat
        fm = parse_frontmatter(f.read_text())
        if fm.get("name") != name:
            raise StepError(f"{key}: frontmatter name {fm.get('name')!r} must equal folder '{name}'")
        if not fm.get("description"):
            raise StepError(f"{key}: missing description in frontmatter")


def extract_json(text: str) -> dict:
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict) and "action" in obj:
            return obj
    raise StepError("no result JSON found")


# ---------------------------------------------------------------- stage 1: fetch + understand


def fetch(url: str, rid: str, wd: Path, cfg: dict) -> dict:
    log("downloading reel")
    cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--write-info-json",
           "-f", "mp4/best", "-o", str(wd / "video.%(ext)s")]
    if cfg["cookies_browser"]:
        cmd += ["--cookies-from-browser", cfg["cookies_browser"]]
    run(cmd + ["--", url], timeout=300)
    vids = [p for p in wd.glob("video.*") if not p.name.endswith(".info.json")]
    if not vids:
        raise StepError("yt-dlp produced no video file")
    info_path = wd / "video.info.json"
    info = json.loads(info_path.read_text()) if info_path.exists() else {}
    meta = {
        "url": url,
        "id": rid,
        "kind": "Reel",
        "author": info.get("uploader") or info.get("channel") or "",
        "title": info.get("title") or "",
        "caption": info.get("description") or "",
        "duration": info.get("duration") or 0,
        "video": vids[0].name,
    }
    (wd / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return meta


def transcribe(wd: Path, meta: dict, cfg: dict) -> str:
    """Transcript of wd/<meta video>, written to wd/transcript.txt."""
    out = wd / "transcript.txt"
    wav = wd / "audio.wav"
    log("extracting audio")
    try:
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wd / meta["video"]),
             "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)])
    except StepError:
        log("no audio track; empty transcript")
        out.write_text("")
        return ""
    if not cfg["whisper_model"].exists():
        raise StepError(f"whisper model missing: {cfg['whisper_model']}")
    log("transcribing")
    run(["whisper-cli", "-m", str(cfg["whisper_model"]), "-f", str(wav),
         "-l", "auto", "-nt", "-otxt", "-of", str(wd / "transcript")],
        timeout=600)
    text = out.read_text(encoding="utf-8", errors="replace").strip() if out.exists() else ""
    out.write_text(text, encoding="utf-8")
    wav.unlink(missing_ok=True)
    return text


def probe_duration(video: str) -> float:
    """Duration in seconds from the file itself (Instagram metadata often says 0)."""
    try:
        out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                   "-of", "default=nw=1:nk=1", video])
        return float(out.strip())
    except (StepError, ValueError):
        return 0.0


def frame_times(duration: float, max_frames: int) -> list[float]:
    """Timestamps spread evenly over the video, about one per SECONDS_PER_FRAME,
    between MIN_FRAMES and max_frames. One slot is left for the very last frame."""
    wanted = math.ceil(duration / SECONDS_PER_FRAME)
    n = max(min(MIN_FRAMES, max_frames), min(max_frames, wanted))
    return [round((i + 0.5) * duration / n, 2) for i in range(n - 1)]


def thumbnail(image: Path) -> bytes:
    p = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(image), "-vf",
                        f"scale={THUMB}:{THUMB},format=gray", "-f", "rawvideo", "-"],
                       capture_output=True)
    return p.stdout if p.returncode == 0 else b""


def near_duplicate(a: bytes, b: bytes) -> bool:
    if not a or len(a) != len(b):
        return False
    return sum(abs(x - y) > PIXEL_CHANGE for x, y in zip(a, b)) < SAME_FRAME * len(a)


def drop_near_duplicates(images: list[Path]) -> int:
    """Delete frames that look like the one after them. Walks backwards, so the
    last (most complete) frame of a still stretch is the one kept."""
    kept, dropped = b"", 0
    for image in reversed(images):
        thumb = thumbnail(image)
        if near_duplicate(thumb, kept):
            image.unlink()
            dropped += 1
        else:
            kept = thumb
    return dropped


def keyframes(wd: Path, meta: dict, cfg: dict, prefix: str = "f") -> int:
    """Images of wd/<meta video> in time order, as wd/frames/<prefix>_NN.jpg.
    Sampled by time, not by scene change: slides that look alike were skipped."""
    frames = wd / "frames"
    frames.mkdir(exist_ok=True)
    for old in frames.glob(f"{prefix}_*.jpg"):
        old.unlink()
    video = str(wd / meta["video"])
    duration = probe_duration(video) or float(meta.get("duration") or 0) or 12.0

    log("extracting keyframes")
    shots = [(["-ss", f"{t:.2f}"], ["-frames:v", "1"])
             for t in frame_times(duration, int(cfg["max_frames"]))]
    # The last frame often holds the summary. -update overwrites one file until the end.
    shots.append((["-sseof", "-1"], ["-update", "1"]))
    for i, (seek, output) in enumerate(shots, 1):
        try:
            run(["ffmpeg", "-y", "-loglevel", "error", *seek, "-i", video,
                 "-vf", "scale='min(720,iw)':-2", *output, "-q:v", "4",
                 str(frames / f"{prefix}_{i:02d}.jpg")])
        except StepError:
            pass  # a video track shorter than the file: keep the other frames
    dropped = drop_near_duplicates(sorted(frames.glob(f"{prefix}_*.jpg")))
    if dropped:
        log(f"dropped {dropped} near-duplicate frames")
    return len(list(frames.glob(f"{prefix}_*.jpg")))


def ytdlp_x_video(url: str, wd: Path, cfg: dict) -> float | None:
    """Some older promo videos are invisible to the X API but not to yt-dlp.
    Only X's own extractors are allowed, so links inside a post are never followed.
    Returns the duration in seconds, or None when there is no video to take."""
    target = wd / "video_1.mp4"
    try:
        run(["yt-dlp", "--ignore-config", "--use-extractors", "twitter,twitter:card,twitter:amplify",
             "--no-playlist", "--no-warnings", "-f", "mp4/best", "--max-filesize", "300M",
             "--match-filter", f"duration <=? {int(cfg['x_max_video_s'])}",
             "-o", str(target), "--", url], timeout=300)
    except StepError as e:
        if "No video could be found" not in str(e):
            log(f"yt-dlp found no usable video: {str(e)[:200]}")
        return None
    return probe_duration(str(target)) if target.exists() else None


def understand_x(url: str, rid: str, wd: Path, cfg: dict) -> dict:
    """An X post: post.md, photos and video frames in frames/, speech in transcript.txt."""
    shutil.rmtree(wd / "frames", ignore_errors=True)
    for old in wd.glob("video_*"):
        old.unlink()
    log("reading X post")
    try:
        post = x_post.fetch(url, wd, cfg["x_api"], int(cfg["x_max_video_s"]))
    except x_post.XError as e:
        if e.status == 429:
            raise RateLimited(str(e)) from e
        raise StepError(str(e)) from e

    videos = post["videos"]
    if not post["has_media"]:
        seconds = ytdlp_x_video(url, wd, cfg)
        if seconds is not None:
            videos = [*videos, ("video_1.mp4", seconds)]
            with open(wd / "post.md", "a") as f:
                f.write("\nVideo of the shared post: see transcript.txt and frames/v1_*.jpg\n")

    meta = {"url": url, "id": rid, "source": "x", "author": post["author"],
            "title": post["title"], "posts": post["posts"],
            "kind": "Reel" if videos else post["kind"]}
    return finish_post(wd, cfg, meta, videos)


def finish_post(wd: Path, cfg: dict, meta: dict, videos: list[tuple[str, float]]) -> dict:
    """Transcribe and frame each video of a post, then write meta.json."""
    speech = []
    for n, (name, seconds) in enumerate(videos, 1):
        video = {"video": name, "duration": seconds}
        text = transcribe(wd, video, cfg)
        speech.append(f"## Video {n}\n{text}\n")
        keyframes(wd, video, cfg, prefix=f"v{n}")
    (wd / "transcript.txt").write_text("\n".join(speech))

    meta["duration"] = sum(s for _, s in videos)
    (wd / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    images = len(list((wd / "frames").glob("*")))
    log(f"material ready: {len(videos)} videos, {images} images")
    return meta


def understand_ig_images(url: str, rid: str, wd: Path, cfg: dict, data: dict) -> dict:
    """An Instagram image or carousel post, laid out like an X post."""
    try:
        post = ig_post.save(data, wd)
    except web.FetchError as e:
        raise StepError(str(e)) from e
    videos = [(name, probe_duration(str(wd / name))) for name in post["videos"]]
    meta = {"url": url, "id": rid, "source": "instagram", "author": post["author"],
            "title": post["title"], "kind": "Reel" if videos else "Image"}
    return finish_post(wd, cfg, meta, videos)


def understand(url: str, rid: str, wd: Path, cfg: dict) -> dict:
    wd.mkdir(parents=True, exist_ok=True)
    if x_post.post_id(url):
        return understand_x(url, rid, wd, cfg)
    shutil.rmtree(wd / "frames", ignore_errors=True)
    data = ig_post.read_embed(ig_post.shortcode(url)) if ig_post.shortcode(url) else None
    if data and data["type"] in ("image", "carousel"):
        return understand_ig_images(url, rid, wd, cfg, data)
    try:
        meta = fetch(url, rid, wd, cfg)
    except StepError as e:
        # the embed page did not say what it is; yt-dlp says there is no video
        if data and data["type"] == "unknown" and "no video" in str(e).lower():
            return understand_ig_images(url, rid, wd, cfg, data)
        raise
    transcript = transcribe(wd, meta, cfg)
    nframes = keyframes(wd, meta, cfg)
    log(f"material ready: {len(transcript.split())} words, {nframes} frames")
    return meta


# ---------------------------------------------------------------- stage 2: Claude


def build_prompt(url: str, rid: str, wd: Path, note: str = "") -> str:
    text = PROMPT_FILE.read_text()
    # NOTE goes last, so "{{...}}" typed inside a note is never expanded
    for k, v in {"URL": url, "ID": rid, "WORKDIR": str(wd),
                 "DATE": dt.date.today().isoformat(),
                 "NOTE": note.strip()[:MAX_NOTE] or "(none)"}.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def claude_env() -> dict:
    """Subscription auth only: drop API-key vars so nothing bills the API."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    return env


def run_claude(prompt: str, wd: Path, cfg: dict) -> str:
    """Headless Claude in the library checkout: file tools only, plus wd."""
    cmd = ["claude", "-p", "--output-format", "text", "--no-session-persistence",
           "--setting-sources", "project,local",
           "--permission-mode", "acceptEdits",
           "--allowedTools", "Read,Write,Edit,Glob,Grep",
           "--disallowedTools", "Bash,WebFetch,WebSearch,Task,NotebookEdit"]
    if cfg["claude_model"]:
        cmd += ["--model", cfg["claude_model"]]
    cmd += ["--add-dir", str(wd)]
    try:
        return run(cmd, cwd=REPO, env=claude_env(), input=prompt,
                   timeout=int(cfg["claude_timeout_s"]))
    except StepError as e:
        if _RATE_RE.search(str(e)):
            raise RateLimited(str(e)) from e
        raise


def ingest(url: str, rid: str, wd: Path, cfg: dict, note: str = "") -> dict:
    log("asking Claude (subscription) to file it")
    result_file = wd / "result.json"
    result_file.unlink(missing_ok=True)
    out = run_claude(build_prompt(url, rid, wd, note), wd, cfg)
    if result_file.exists():
        result = extract_json(result_file.read_text())
    else:
        result = extract_json(out)  # fallback: model answered inline
    if result.get("action") not in ACTIONS:
        raise StepError(f"bad action in result: {result.get('action')!r}")
    return result


# ---------------------------------------------------------------- what needs a human check

_CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}", re.I)
_INSTALL_RE = re.compile(
    r"\b(?:npm (?:i|install)|npx|pnpm (?:add|dlx)|yarn (?:add|dlx)|pip3? install|uvx?|brew install|"
    r"cargo install|go install|gem install|apt(?:-get)? install)[ \t]+[@A-Za-z0-9]"
    r"|\b(?:curl|wget)\b[^\n|]*\|[ \t]*(?:sudo[ \t]+)?(?:ba|z)?sh\b")


def one_line(text: str, limit: int = 200) -> str:
    return " ".join(str(text).split())[:limit]


def verification_reasons(result: dict, added: str, url: str) -> list[str]:
    """Why a person should check this before merging. Empty: nothing flagged.
    Claude's own flag, plus checks in code that reel content cannot talk it out of."""
    reasons: list[str] = []
    flag = result.get("needs_verification")
    if flag is not False:
        listed = result.get("verify")
        listed = [one_line(v) for v in listed if str(v).strip()][:10] if isinstance(listed, list) else []
        if flag is True:
            reasons += listed or ["Claude flagged this without details"]
        else:
            reasons.append("Claude did not say whether this needs checking")
    cves = sorted({c.upper() for c in _CVE_RE.findall(added)})
    if cves:
        reasons.append(f"Names a CVE: {', '.join(cves[:5])}")
    if _INSTALL_RE.search(added):
        reasons.append("Contains an install or download-and-run command")
    if str(result.get("confidence", "")).lower() == "low":
        reasons.append("Low confidence")
    links = {u.rstrip(".,;:)>`'\"") for u in re.findall(r"https?://[^\s<>\"')\]`]+", added)}
    other = sorted(u for u in links if u.split("?")[0].rstrip("/") != url.split("?")[0].rstrip("/"))
    if other:
        reasons.append(f"Links elsewhere: {', '.join(other[:3])}")
    return reasons


def added_lines() -> str:
    """Text the staged change adds to the library."""
    diff = git("diff", "--cached", "-U0", raw=True)
    return "\n".join(line[1:] for line in diff.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def ensure_verify_label(slug: str) -> None:
    run(["gh", "label", "create", VERIFY_LABEL, "-R", slug, "--color", "d93f0b",
         "--description", "Read and check this yourself before merging", "--force"], timeout=60)


def verify_section(reasons: list[str]) -> str:
    if not reasons:
        return ""
    return ("## Needs verification\nCheck these yourself before merging:\n"
            + "\n".join(f"- {r}" for r in reasons) + "\n\n")


# ---------------------------------------------------------------- git / PR


def origin_owner() -> str:
    url = git("remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+)/", url)
    if not m:
        raise StepError(f"origin is not a github remote: {url}")
    return m.group(1)


def ensure_account(owner: str | None = None) -> None:
    """Refuse to push/PR as the wrong GitHub account (e.g. a work account)."""
    owner = owner or origin_owner()
    active = run(["gh", "api", "user", "--jq", ".login"]).strip()
    if active.lower() != owner.lower():
        raise StepError(
            f"gh active account is '{active}' but repo owner is '{owner}'. "
            f"Run: gh auth switch --user {owner}")


# ---------------------------------------------------------------- the private library repo


_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def library_slug(cfg: dict) -> str:
    slug = (cfg.get("library_repo") or os.environ.get("SOUNDSCOOL_LIBRARY") or "").strip()
    if not _SLUG_RE.match(slug) or any(set(part) <= {"."} for part in slug.split("/")):
        raise StepError('set library_repo = "owner/name" in pipeline/config.toml '
                        "(a PRIVATE GitHub repo that will hold your skills and the reel queue)")
    return slug


def assert_private(slug: str, cfg: dict) -> None:
    """A public library would publish every saved reel (issues, PRs, notes). Refuse."""
    if cfg.get("allow_public_library"):
        return
    out = run(["gh", "repo", "view", slug, "--json", "isPrivate", "--jq", ".isPrivate"],
              timeout=60).strip()
    if out != "true":
        raise PublicLibrary(f"library repo {slug} is PUBLIC; refusing to use it (your saved reels "
                        "and notes would become public). Make it private.")


def ensure_library(cfg: dict) -> Path:
    """Clone/refresh the private library repo and point the pipeline at it."""
    slug = library_slug(cfg)
    owner = slug.split("/")[0]
    ensure_account(owner)
    assert_private(slug, cfg)
    path: Path = cfg["library_path"]
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        run(["gh", "repo", "clone", slug, str(path)], timeout=300)
    base = cfg["base_branch"]
    for cmd in (
        ["remote", "set-url", "origin", f"https://github.com/{slug}.git"],
        ["config", "user.name", owner],
        ["config", "user.email", f"{owner}@users.noreply.github.com"],
        ["fetch", "-q", "origin", base],
        ["switch", "-q", "-f", base],
        ["reset", "-q", "--hard", f"origin/{base}"],
        ["clean", "-fdq"],
    ):
        run(["git", *cmd], cwd=path)
    set_repo(path)
    return path


def already_ingested(url: str, rid: str) -> str | None:
    """Return the file that already cites this reel or post, if any."""
    pid = x_post.post_id(url)
    if pid:  # x.com and twitter.com, any user spelling
        terms = [rf"(?:x|twitter)\.com/(?:i/web|[A-Za-z0-9_]+)/status(?:es)?/{pid}(?!\d)"]
    else:
        terms = [re.escape(url.split("?")[0].rstrip("/"))]
        if _IG_RE.search(url):
            terms.append(r"/(?:reels?|p|tv)/" + re.escape(rid) + r"(?![A-Za-z0-9_-])")
    needle = re.compile("|".join(terms))
    for sub in ("skills", "inbox"):
        if not (REPO / sub).is_dir():
            continue
        for f in (REPO / sub).rglob("*.md"):
            if needle.search(f.read_text(errors="ignore")):
                return str(f.relative_to(REPO))
    return None


@dataclass
class Outcome:
    action: str = ""
    branch: str = ""
    pr_url: str = ""
    title: str = ""
    verify: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    result: dict = field(default_factory=dict)


def process(url: str, args: argparse.Namespace, cfg: dict) -> Outcome:
    url = x_post.canonical_url(url)  # drops X share tracking before it reaches notes
    rid = reel_id(url)
    wd = Path(args.from_dir).resolve() if args.from_dir else cfg["cache_dir"] / "work" / rid
    base = cfg["base_branch"]
    out = Outcome()

    if not args.force:
        hit = already_ingested(url, rid)
        if hit:
            heading = re.search(r"^# (.+)$", (REPO / hit).read_text(errors="ignore"), re.M)
            raise AlreadyIngested(f"already in the library: {hit}",
                                  heading.group(1).strip() if heading else "")

    if args.from_dir and not (wd / "meta.json").exists():
        raise StepError(f"--from-dir needs {wd}/meta.json (and transcript.txt, frames/)")

    if args.dry_run:
        meta = understand(url, rid, wd, cfg)
        log(f"dry run done. Material in {wd}")
        out.action = "dry-run"
        out.result = meta
        return out

    # preflight before spending any quota
    if git("status", "--porcelain"):
        raise StepError("repo working tree is dirty; commit or stash first")
    if not args.no_pr:
        ensure_account()
    start_ref = git("rev-parse", "--abbrev-ref", "HEAD")
    branch = f"reel/{rid}"
    if git("branch", "--list", branch):
        raise StepError(f"branch {branch} already exists locally; delete it first")
    if not args.no_pr and not args.force and git("ls-remote", "--heads", "origin", branch, check=False):
        raise AlreadyIngested(f"{branch} already exists on origin (a PR is probably open)")

    if not args.from_dir:
        understand(url, rid, wd, cfg)
    try:  # read before Claude runs, which can write in this folder
        kind = json.loads((wd / "meta.json").read_text()).get("kind") or "Reel"
    except (OSError, ValueError):
        kind = "Reel"

    git("fetch", "origin", base, check=False)
    base_ref = f"origin/{base}" if git("rev-parse", "--verify", f"origin/{base}", check=False) else base
    git("switch", "-c", branch, base_ref)
    out.branch = branch
    keep_branch = False
    try:
        skills_before = set(list_skills(REPO))
        cats_before = list_categories(REPO)
        note = (args.note or "").strip()[:MAX_NOTE]
        result = ingest(url, rid, wd, cfg, note)
        out.result, out.action = result, result["action"]
        out.title = friendly_title(url, kind, result.get("title") or rid)

        changed = parse_changed_paths(
            git("status", "--porcelain", "-z", "--untracked-files=all", raw=True))
        bad = disallowed_paths(changed)
        if bad:
            git("checkout", "--", ".", check=False)
            git("clean", "-fdq", check=False)
            raise StepError(f"Claude touched disallowed paths, reverted: {bad}")

        if result["action"] == "discard" or not changed:
            log(f"nothing to commit ({result.get('reason', '')})")
            return out

        try:
            # only what this run changed, so the PR stays about this post
            repair_descriptions(REPO / p for p in changed
                                if Path(p).name == "SKILL.md" and (REPO / p).is_file())
            validate_library(REPO)
        except StepError:
            git("checkout", "--", ".", check=False)
            git("clean", "-fdq", check=False)
            raise

        # don't trust the model's labels: derive them from what actually changed
        touched = touched_skills(changed)
        if touched:
            result["skill"] = ", ".join(touched)
            result["action"] = "create" if any(t not in skills_before for t in touched) else "append"
        else:
            result["skill"], result["action"] = None, "inbox"
        out.action = result["action"]
        new_cats = sorted((list_categories(REPO) - cats_before))

        out.files = changed
        git("add", "--", *[d for d in ("skills", "inbox") if (REPO / d).exists()])
        out.verify = verification_reasons(result, added_lines(), url)
        label = []
        if out.verify and not args.no_pr:
            ensure_verify_label(library_slug(cfg))  # before the push: it must not get lost
            label = ["--label", VERIFY_LABEL]
        msg = (f"{out.title}\n\n"
               f"Source: {url}\nAction: {result['action']}\n"
               f"Confidence: {result.get('confidence', '?')}\n"
               + (f"New category: {', '.join(new_cats)}\n" if new_cats else "") +
               f"\n{result.get('summary', '')}\n")
        git("commit", "-q", "-m", msg)
        keep_branch = True

        if args.no_pr:
            log(f"committed on local branch {branch} (no push)")
            return out

        git("push", "-q", "-u", "origin", branch)
        quoted = "\n".join(f"> {line}" for line in note.splitlines())
        body = (verify_section(out.verify) +
                f"**Source:** {url}\n\n"
                + (f"**Your note:**\n\n{quoted}\n\n" if note else "") +
                f"**Action:** `{result['action']}`"
                f"{' -> `' + str(result.get('skill')) + '`' if result.get('skill') else ''}\n"
                f"**Confidence:** {result.get('confidence', '?')}\n\n"
                + (f"> **New category:** `{'`, `'.join(new_cats)}`. Check it is not a "
                   f"duplicate of an existing category.\n\n" if new_cats else "") +
                f"**Summary:** {result.get('summary', '')}\n\n"
                f"**Why:** {result.get('reason', '')}\n\n"
                f"**Files:**\n" + "\n".join(f"- `{f}`" for f in changed) +
                "\n\n_Review the claims before merging; the source content is unverified._\n")
        out.pr_url = run(["gh", "pr", "create", "--base", base, "--head", branch,
                          "--title", out.title, "--body", body, *label],
                         cwd=REPO).strip()
        keep_branch = False  # the PR holds the remote branch; drop the local one
        return out
    finally:
        # always return to where we started; drop branch if nothing worth keeping
        if not keep_branch:  # drop any half-finished edits (tree was clean at start)
            git("reset", "-q", "--hard", check=False)
            git("clean", "-fdq", "--", "skills", "inbox", check=False)
        git("switch", start_ref, check=False)
        if not keep_branch:
            git("branch", "-D", branch, check=False)
        if not args.keep_work and not args.from_dir:
            shutil.rmtree(wd, ignore_errors=True)


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reel2skill", description=__doc__.split("\n")[0])
    ap.add_argument("url", help="Instagram reel or X post URL (other yt-dlp supported URLs work too)")
    ap.add_argument("--dry-run", action="store_true",
                    help="fetch + transcribe + frames only; no Claude, no git")
    ap.add_argument("--no-pr", action="store_true",
                    help="commit on a local reel/<id> branch, do not push or open a PR")
    ap.add_argument("--force", action="store_true", help="re-ingest even if already present")
    ap.add_argument("--from-dir", metavar="DIR",
                    help="reuse prepared material (meta.json, transcript.txt, frames/) instead of downloading")
    ap.add_argument("--keep-work", action="store_true", help="keep downloaded material")
    ap.add_argument("--note", default="",
                    help="your own instructions for this reel (where to file it, how to write it)")
    ap.add_argument("--json", action="store_true", help="print outcome as JSON on stdout")
    args = ap.parse_args(argv)
    cfg = load_config()
    try:
        ensure_library(cfg)
        out = process(args.url, args, cfg)
    except StepError as e:
        hint = " (use --force to redo)" if isinstance(e, AlreadyIngested) else ""
        print(f"error: {e}{hint}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out.__dict__, ensure_ascii=False))
    else:
        print(f"action: {out.action}")
        if out.pr_url:
            print(f"PR: {out.pr_url}")
        elif out.branch and out.files:
            print(f"branch: {out.branch}")
        for f in out.files:
            print(f"  {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
