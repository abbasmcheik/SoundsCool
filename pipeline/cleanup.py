#!/usr/bin/env python3
"""cleanup: let Claude tidy the library (merge overlapping notes, flag stale ones), as a PR.

Run by hand: `soundscool cleanup`. Nothing changes on main until you merge the PR,
which is always labelled `needs-verification` because it rewrites your notes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel2skill as r  # noqa: E402

PROMPT_FILE = r.TOOL_DIR / "pipeline" / "prompts" / "cleanup.md"
_POST_LINK = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:instagram\.com|instagr\.am|x\.com|twitter\.com)/[^\s<>\"')\]`]+")


def notes(root: Path) -> list[Path]:
    return [f for sub in ("skills", "inbox") if (root / sub).is_dir()
            for f in sorted((root / sub).rglob("*.md"))]


def sources(root: Path) -> set[str]:
    """Ids of every post the library cites. Losing one loses provenance, and
    the same link would be filed a second time."""
    return {r.reel_id(u.rstrip(".,;:")) for f in notes(root)
            for u in _POST_LINK.findall(f.read_text(errors="ignore"))}


def delete_listed(root: Path, paths) -> None:
    """Claude cannot delete files, so it lists them. Only library files qualify."""
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise r.StepError("`delete` must be a list of paths")
    bad = r.disallowed_paths(paths)
    if bad:
        raise r.StepError(f"refusing to delete outside the library layout: {bad}")
    for p in paths:
        (root / os.path.normpath(p)).unlink(missing_ok=True)


def check_library(root: Path, cited_before: set[str]) -> None:
    r.repair_descriptions(r.list_skills(root).values())
    r.validate_library(root)
    for refs in (root / "skills").glob("*/*/references"):
        if any(refs.glob("*.md")) and not (refs.parent / "SKILL.md").exists():
            raise r.StepError(f"{refs.parent.name}: notes left without a SKILL.md")
    lost = cited_before - sources(root)
    if lost:
        raise r.StepError(f"cleanup dropped the source link of: {', '.join(sorted(lost)[:5])}")


def cleanup(cfg: dict, no_pr: bool = False) -> str:
    """Returns the PR URL, or "" when there was nothing to do (or with no_pr)."""
    base = cfg["base_branch"]
    root = r.REPO
    if len(notes(root)) < 2:
        r.log("nothing to tidy")
        return ""
    wd = cfg["cache_dir"] / "work" / "cleanup"
    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True)
    branch = f"cleanup/{dt.datetime.now():%Y%m%d-%H%M%S}"
    cited = sources(root)
    start = r.git("rev-parse", "--abbrev-ref", "HEAD")
    r.git("switch", "-c", branch)
    keep = False
    try:
        r.log("asking Claude (subscription) to tidy the library")
        prompt = PROMPT_FILE.read_text().replace("{{WORKDIR}}", str(wd)).replace(
            "{{DATE}}", dt.date.today().isoformat())
        r.run_claude(prompt, wd, cfg)
        result_file = wd / "result.json"
        if not result_file.exists():
            raise r.StepError("Claude wrote no result file")
        result = json.loads(result_file.read_text())
        delete_listed(root, result.get("delete") or [])

        changed = r.parse_changed_paths(
            r.git("status", "--porcelain", "-z", "--untracked-files=all", raw=True))
        bad = r.disallowed_paths(changed)
        if bad:
            raise r.StepError(f"Claude touched disallowed paths: {bad}")
        if not changed:
            r.log("nothing to tidy")
            return ""
        check_library(root, cited)

        r.git("add", "-A", "--", *[d for d in ("skills", "inbox") if (root / d).exists()])
        title = f"Cleanup : {r.one_line(result.get('title') or 'tidy the library', 150)}"
        summary = str(result.get("summary", ""))[:4000]
        r.git("commit", "-q", "-m", f"{title}\n\n{summary}\n")
        if no_pr:
            keep = True
            r.log(f"committed on local branch {branch} (no push)")
            return ""
        r.ensure_verify_label(r.library_slug(cfg))
        r.git("push", "-q", "-u", "origin", branch)
        body = (r.verify_section(["Rewrites existing notes: compare the diff before merging"])
                + f"**What changed:**\n\n{summary}\n\n**Files:**\n"
                + "\n".join(f"- `{p}`" for p in changed) + "\n")
        return r.run(["gh", "pr", "create", "--base", base, "--head", branch, "--title", title,
                      "--body", body, "--label", r.VERIFY_LABEL], cwd=root).strip()
    finally:
        if not keep:
            r.git("reset", "-q", "--hard", check=False)
            r.git("clean", "-fdq", "--", "skills", "inbox", check=False)
        r.git("switch", start, check=False)
        if not keep:
            r.git("branch", "-D", branch, check=False)
        shutil.rmtree(wd, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cleanup", description=__doc__.split("\n")[0])
    ap.add_argument("--no-pr", action="store_true", help="commit on a local branch, do not push")
    args = ap.parse_args(argv)
    cfg = r.load_config()
    cfg["cache_dir"].mkdir(parents=True, exist_ok=True)
    lock = open(cfg["cache_dir"] / "drain.lock", "w")  # same checkout as the queue
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("a queue run is active; try again when it finishes")
        return 1
    try:
        r.ensure_library(cfg)
        url = cleanup(cfg, args.no_pr)
    except (r.StepError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        lock.close()
    if url:
        print(f"PR: {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
