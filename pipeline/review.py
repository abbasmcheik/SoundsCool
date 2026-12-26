#!/usr/bin/env python3
"""review: go through the open pull requests of your library.

    soundscool review               one by one: merge, diff, close or skip
    soundscool review --list        just list them
    soundscool review --merge-all   merge everything NOT labelled needs-verification
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel2skill as r  # noqa: E402

TOOL_BRANCHES = ("reel/", "cleanup/")
_FIELDS = "number,title,body,labels,headRefName,headRefOid,files,url,isCrossRepository"


def clean(text: str) -> str:
    """Pull request text comes from strangers' posts: no terminal control codes."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text or "")


def gh(*args: str) -> str:
    return r.run(["gh", *args], timeout=120)


def open_prs(slug: str) -> list[dict]:
    prs = json.loads(gh("pr", "list", "-R", slug, "--state", "open", "--limit", "100",
                        "--json", _FIELDS))
    return sorted(prs, key=lambda p: p["number"])


def view(slug: str, number: int) -> dict:
    return json.loads(gh("pr", "view", str(number), "-R", slug, "--json", _FIELDS))


def marked(pr: dict) -> bool:
    return any(label["name"] == r.VERIFY_LABEL for label in pr.get("labels") or [])


def ours(pr: dict) -> bool:
    return not pr.get("isCrossRepository") and pr["headRefName"].startswith(TOOL_BRANCHES)


def part(body: str, start: str, end: str) -> str:
    m = re.search(re.escape(start) + r"(.*?)(?=" + end + r"|\Z)", body or "", re.S)
    return m.group(1).strip() if m else ""


def describe(pr: dict) -> str:
    body = pr.get("body") or ""
    lines = [f"#{pr['number']} {pr['title']}", f"  {pr['url']}"]
    if marked(pr):
        lines.append("  ! NEEDS VERIFICATION")
        for line in part(body, "## Needs verification", r"\n\*\*").splitlines():
            if line.startswith("- "):
                lines.append("    " + line)
    summary = part(body, "**Summary:**", r"\n\n") or part(body, "**What changed:**", r"\n\*\*Files")
    if summary:
        lines.append("  " + summary.replace("\n", "\n  "))
    lines += [f"    {f['path']}" for f in pr.get("files") or []]
    return clean("\n".join(lines))


def merge(slug: str, pr: dict) -> None:
    """Squash-merge exactly the commit that was looked at."""
    gh("pr", "merge", str(pr["number"]), "-R", slug, "--squash", "--delete-branch",
       "--subject", f"{pr['title']} (#{pr['number']})", "--match-head-commit", pr["headRefOid"])


def merge_all(slug: str) -> tuple[list[int], list[tuple[dict, str]]]:
    """Merge the unmarked pull requests in order. Returns (merged, [(held, why)])."""
    merged, held = [], []
    for listed in open_prs(slug):
        try:
            pr = view(slug, listed["number"])  # fresh: the label may have just changed
            if not ours(pr):
                held.append((pr, "not opened by soundscool"))
            elif marked(pr):
                held.append((pr, "needs verification"))
            else:
                merge(slug, pr)
                merged.append(pr["number"])
        except r.StepError as e:
            held.append((listed, f"merge failed: {e}"))
    return merged, held


def one_by_one(slug: str) -> None:
    prs = open_prs(slug)
    if not prs:
        print("no open pull requests")
    for listed in prs:
        pr = view(slug, listed["number"])
        print("\n" + describe(pr))
        while True:
            choice = input("[m]erge  [d]iff  [o]pen  [c]lose  [s]kip  [q]uit > ").strip().lower()
            try:
                if choice == "d":
                    print(clean(gh("pr", "diff", str(pr["number"]), "-R", slug)))
                elif choice == "o":
                    webbrowser.open(pr["url"])
                elif choice == "m":
                    if marked(pr) and input("Checked the points above? Type 'verified' to merge: ") != "verified":
                        print("not merged")
                        continue
                    merge(slug, pr)
                    print("merged")
                    break
                elif choice == "c":
                    gh("pr", "close", str(pr["number"]), "-R", slug, "--delete-branch")
                    print("closed")
                    break
                elif choice == "s":
                    break
                elif choice == "q":
                    return
            except r.StepError as e:
                print(f"error: {e}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="review", description=__doc__.split("\n")[0])
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--list", action="store_true", help="list open pull requests")
    how.add_argument("--merge-all", action="store_true",
                     help="merge every open pull request that is not labelled needs-verification")
    args = ap.parse_args(argv)
    try:
        cfg = r.load_config()
        slug = r.library_slug(cfg)
        r.ensure_account(slug.split("/")[0])
        if args.list:
            prs = open_prs(slug)
            print("\n\n".join(describe(p) for p in prs) or "no open pull requests")
        elif args.merge_all:
            merged, held = merge_all(slug)
            print("merged: " + (", ".join(f"#{n}" for n in merged) or "none"))
            if held:
                print("\nNOT merged, review these yourself:")
                for pr, why in held:
                    print(f"\n({why})\n" + describe(pr))
        elif not sys.stdin.isatty():
            print("run in a terminal, or use --list / --merge-all", file=sys.stderr)
            return 2
        else:
            one_by_one(slug)
    except r.StepError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
