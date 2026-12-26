#!/usr/bin/env python3
"""drain_queue: process reels and X posts queued as GitHub issues.

Capture (iPhone Shortcut) creates an issue titled with the reel or post URL and the
label `pending`; an optional note in the issue body tells Claude how to file it.
This script, run on the laptop (launchd or by hand), picks up
open `pending` issues, runs reel2skill on each, then reports back on the issue:

    PR opened   -> comment + label `processed` + close
    discarded   -> comment (with reason) + label `discarded` + close
    duplicate   -> comment + label `processed` + close
    failed      -> comment; stays `pending` for retry, `failed` after 3 attempts
    rate limit  -> stop the run, everything stays `pending`

It works in a clone of your PRIVATE library repo (config: library_repo), never in
the tool repo, and refuses to run if the library repo is public. No Claude call
happens when the queue is empty.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel2skill as r  # noqa: E402

ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "instagr.am", "www.instagr.am"}
MAX_ATTEMPTS = 3
FAIL_MARK = "<!-- soundscool:failed -->"
RETRY_MARK = "<!-- soundscool:retry -->"
MARK = "<!-- soundscool -->"

LABELS = {
    "pending": ("fbca04", "Queued reel, waiting for the laptop job"),
    "processed": ("0e8a16", "Reel handled; PR opened or already in library"),
    "discarded": ("cfd3d7", "Reel judged not worth keeping"),
    "failed": ("d73a4a", "Reel failed repeatedly; re-add `pending` to retry"),
}


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def redirect_output(path: Path, max_bytes: int = 1_000_000) -> None:
    """Send stdout+stderr (including child processes) to a size-capped log file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > max_bytes:
        path.replace(path.with_suffix(path.suffix + ".1"))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    sys.stdout.flush()
    sys.stderr.flush()
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.close(fd)


def with_retries(fn, attempts: int, delay_s: float):
    """Call fn(); on StepError wait and retry (network often isn't up right after login)."""
    for i in range(attempts):
        try:
            return fn()
        except r.PublicLibrary:
            raise  # a safety refusal, not a network blip: never retry
        except r.StepError as e:
            if i == attempts - 1:
                raise
            log(f"not ready ({str(e)[:120]}); retry {i + 1}/{attempts - 1} in {delay_s:.0f}s")
            time.sleep(delay_s)


def gh(*args: str, input: str | None = None) -> str:
    return r.run(["gh", *args], input=input, timeout=120)


# ---------------------------------------------------------------- pure helpers


def extract_url(title: str, body: str) -> str | None:
    """First http(s) URL in title/body that is an Instagram link or an X post."""
    for text in (title or "", body or ""):
        for m in re.finditer(r"https?://[^\s<>\"')\]]+", text):
            url = m.group(0).rstrip(".,;:!?")
            host = (urlparse(url).hostname or "").lower()
            if host in ALLOWED_HOSTS or r.x_post.post_id(url):
                return url
    return None


def extract_note(body: str, url: str) -> str:
    """The owner's instructions: the issue body without the shared URL."""
    return re.sub(re.escape(url) + r"(?![^\s])", "", body or "").strip()


def failures_so_far(comment_bodies: list[str]) -> int:
    """Failed attempts since the last `soundscool retry`."""
    for i in range(len(comment_bodies) - 1, -1, -1):
        if RETRY_MARK in (comment_bodies[i] or ""):
            comment_bodies = comment_bodies[i + 1:]
            break
    return sum(FAIL_MARK in (b or "") for b in comment_bodies)


def should_give_up(prior_failures: int) -> bool:
    """True when this failure is the last allowed attempt."""
    return prior_failures + 1 >= MAX_ATTEMPTS


# ---------------------------------------------------------------- GitHub side


def ensure_labels(slug: str) -> None:
    for name, (color, desc) in LABELS.items():
        gh("label", "create", name, "-R", slug, "--color", color,
           "--description", desc, "--force")


def pending_issues(slug: str) -> list[dict]:
    out = gh("issue", "list", "-R", slug, "--label", "pending", "--state", "open",
             "--limit", "50", "--json", "number,title,body,createdAt")
    return sorted(json.loads(out), key=lambda i: i["createdAt"])


def comment(slug: str, num: int, text: str, extra_mark: str = "") -> None:
    gh("issue", "comment", str(num), "-R", slug, "--body-file", "-",
       input=f"{MARK}{extra_mark}\n{text}\n")


def relabel(slug: str, num: int, add: str, remove: str = "pending") -> None:
    gh("issue", "edit", str(num), "-R", slug, "--add-label", add, "--remove-label", remove)


def close(slug: str, num: int) -> None:
    gh("issue", "close", str(num), "-R", slug)


def prior_failures(slug: str, num: int) -> int:
    out = gh("issue", "view", str(num), "-R", slug, "--json", "comments")
    return failures_so_far([c.get("body", "") for c in json.loads(out)["comments"]])


def has_friendly_title(title: str) -> bool:
    return bool(re.match(r"(Reel|Image|Text) from (X|Instagram) : ", title or ""))


# ---------------------------------------------------------------- retry


def requeue(slug: str, num: int) -> dict:
    """Put an issue back in the queue with a fresh set of attempts. Returns it."""
    issue = json.loads(gh("issue", "view", str(num), "-R", slug, "--json",
                          "number,title,body,createdAt,state,labels"))
    if issue["state"] == "CLOSED":
        gh("issue", "reopen", str(num), "-R", slug)
    edit = ["issue", "edit", str(num), "-R", slug, "--add-label", "pending"]
    for label in issue["labels"]:
        if label["name"] in ("failed", "discarded", "processed"):
            edit += ["--remove-label", label["name"]]
    gh(*edit)
    comment(slug, num, "Requeued by `soundscool retry`.", RETRY_MARK)
    return issue


def failed_issues(slug: str) -> list[int]:
    out = gh("issue", "list", "-R", slug, "--label", "failed", "--state", "open",
             "--limit", "50", "--json", "number")
    return sorted(i["number"] for i in json.loads(out))


def rename(slug: str, num: int, title: str, url: str, note: str) -> None:
    """Friendly title; the link moves to the first line of the description,
    so that a reopened issue can still be processed."""
    body = f"{r.x_post.canonical_url(url)}\n\n{note}".strip()
    try:
        gh("issue", "edit", str(num), "-R", slug, "--title", title, "--body-file", "-", input=body)
    except r.StepError as e:  # cosmetic: never fail a processed reel over it
        log(f"#{num}: could not rename: {e}")


# ---------------------------------------------------------------- one issue


def handle(slug: str, issue: dict, cfg: dict) -> str:
    """Process one issue. Returns 'ok', 'failed' or 'stop' (rate limited)."""
    num = issue["number"]
    url = extract_url(issue["title"], issue.get("body", ""))
    if not url:
        comment(slug, num, "No supported Instagram or X post URL found in the title or body, "
                           "so I can't process this. Fix the title and re-add `pending`.",
                FAIL_MARK)
        relabel(slug, num, "failed")
        return "failed"

    note = extract_note(issue.get("body", ""), url)
    ns = argparse.Namespace(dry_run=False, no_pr=False, force=False,
                            keep_work=False, from_dir=None, note=note)
    try:
        out = r.process(url, ns, cfg)
    except r.AlreadyIngested as e:
        ignored = "\n\nYour note was NOT applied, because this reel is already filed." if note else ""
        comment(slug, num, f"Skipped: {e}{ignored}")
        if not has_friendly_title(issue["title"]):
            rename(slug, num, r.duplicate_title(url, e.heading, cfg), url, note)
        relabel(slug, num, "processed")
        close(slug, num)
        return "ok"
    except r.RateLimited as e:
        log(f"#{num}: rate limited, stopping run: {e}")
        return "stop"
    except Exception as e:  # StepError or anything unexpected: report, maybe retry
        n = prior_failures(slug, num)
        if should_give_up(n):
            comment(slug, num, f"Failed (attempt {n + 1}/{MAX_ATTEMPTS}), giving up:\n\n"
                               f"```\n{str(e)[:1500]}\n```\n\nRe-add `pending` to retry.",
                    FAIL_MARK)
            relabel(slug, num, "failed")
        else:
            comment(slug, num, f"Failed (attempt {n + 1}/{MAX_ATTEMPTS}), will retry on the next run:\n\n"
                               f"```\n{str(e)[:1500]}\n```", FAIL_MARK)
        log(f"#{num}: failed: {e}")
        return "failed"

    res = out.result or {}
    title = out.title if out.pr_url else f"{out.title} (discarded)"
    if out.title:
        rename(slug, num, title, url, note)
    if out.pr_url:
        comment(slug, num, f"PR opened: {out.pr_url}\n\n**{res.get('title', '')}** "
                           f"({res.get('action')}, confidence {res.get('confidence', '?')})\n\n"
                           f"{res.get('summary', '')}"
                           + (f"\n\n**Needs verification** before merging ({len(out.verify)} reasons, "
                              f"listed in the PR)." if out.verify else ""))
        relabel(slug, num, "processed")
    else:
        comment(slug, num, f"Discarded: {res.get('reason', 'not worth keeping')}\n\n"
                           f"{res.get('summary', '')}\n\n"
                           "Think this was wrong? Reopen the issue, add your instruction to its "
                           "description (keep the link), and re-add `pending`.")
        relabel(slug, num, "discarded")
    close(slug, num)
    log(f"#{num}: {out.action} {out.pr_url}")
    return "ok"


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="drain_queue", description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="list what would be processed, change nothing")
    ap.add_argument("--retry", type=int, nargs="*", metavar="ISSUE",
                    help="requeue these issues (none given: all `failed` ones) and process them now")
    ap.add_argument("--max", type=int, help="max reels this run (default: config max_reels_per_run)")
    ap.add_argument("--init", action="store_true", help="create the queue labels and exit")
    ap.add_argument("--log-file", type=Path, help="append all output here (rotated at 1 MB)")
    ap.add_argument("--wait-network", type=int, default=0, metavar="N",
                    help="retry GitHub access N extra times, 15 s apart (for login-time runs)")
    args = ap.parse_args(argv)
    if args.log_file:
        redirect_output(args.log_file.expanduser())
    cfg = r.load_config()
    cfg["cache_dir"].mkdir(parents=True, exist_ok=True)

    lock = open(cfg["cache_dir"] / "drain.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another run is active; exiting")
        return 0

    try:
        try:
            slug = r.library_slug(cfg)
        except r.StepError as e:
            log(f"config error: {e}")
            return 2

        def reach_github() -> list[dict] | None:
            r.ensure_account(slug.split("/")[0])
            r.assert_private(slug, cfg)
            if args.init:
                ensure_labels(slug)
                return None
            if args.retry is not None:
                return args.retry or failed_issues(slug)
            return pending_issues(slug)

        try:
            issues = with_retries(reach_github, args.wait_network + 1, 15)
            if args.init:
                log(f"labels ready on {slug}")
                return 0
        except r.PublicLibrary as e:
            log(f"STOPPED: {e}")
            return 2
        except r.StepError as e:
            # offline right after wake/login is normal: log and retry next interval
            log(f"cannot reach GitHub (offline, or wrong gh account?): {e}")
            return 0

        if args.retry is not None and not args.dry_run:  # outside reach_github: never requeue twice
            try:
                issues = [requeue(slug, n) for n in issues]
            except r.StepError as e:
                log(f"retry failed: {e}")
                return 1

        if not issues:
            log("nothing to retry" if args.retry is not None else "queue empty")
            return 0  # no checkout, no Claude, no quota

        limit = args.max or (len(issues) if args.retry else int(cfg["max_reels_per_run"]))
        if args.dry_run:
            if args.retry is not None:
                log(f"would requeue: {', '.join(f'#{n}' for n in issues) or 'nothing'}")
                return 0
            for i in issues[:limit]:
                log(f"would process #{i['number']}: {extract_url(i['title'], i.get('body', '')) or 'NO URL'}")
            return 0

        r.ensure_library(cfg)
        log(f"{len(issues)} pending, processing up to {limit}")
        done = failed = 0
        for issue in issues[:limit]:
            status = handle(slug, issue, cfg)
            if status == "stop":
                break
            done += status == "ok"
            failed += status == "failed"
            time.sleep(1)
        log(f"run finished: {done} ok, {failed} failed")
        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
