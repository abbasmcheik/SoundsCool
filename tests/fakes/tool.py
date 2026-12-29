"""Stand-ins for the external programs, used by the integration tests.

Run as `tool.py <name> <args...>`. State lives in $FAKE_STATE:
    gh.json       issues, pull requests, repo visibility, logged-in account
    claude.json   what the next `claude -p` should write and answer
    calls.jsonl   every call, for assertions
An unknown command or subcommand fails loudly: if the code starts calling
something new, a test should say so.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_STATE"])


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def opts(args, name):
    return [args[i + 1] for i, a in enumerate(args) if a == name]


def real_git(*args, cwd=None):
    return subprocess.run([os.environ["FAKE_GIT"], *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


def fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------- gh


def gh(args):
    path = STATE / "gh.json"
    db = json.loads(path.read_text())
    group, verb, rest = args[0], args[1], args[2:]
    out = ""

    if (group, verb) == ("api", "user"):
        out = db["user"]
    elif (group, verb) == ("repo", "view"):
        out = "true" if db["private"] else "false"
    elif (group, verb) == ("repo", "clone"):
        real_git("clone", "-q", os.environ["FAKE_ORIGIN"], rest[1])
    elif (group, verb) == ("label", "create"):
        db["labels"] = sorted(set(db["labels"]) | {rest[0]})
    elif group == "issue":
        out = gh_issue(db, verb, rest)
    elif group == "pr":
        out = gh_pr(db, verb, rest)
    else:
        fail(f"fake gh: unknown command {args[:2]}")

    path.write_text(json.dumps(db, indent=2))
    if out:
        print(out)


def gh_issue(db, verb, rest):
    if verb == "list":
        label = opt(rest, "--label")
        return json.dumps([i for i in db["issues"] if i["state"] == "OPEN"
                           and label in [lb["name"] for lb in i["labels"]]])
    issue = next(i for i in db["issues"] if str(i["number"]) == rest[0])
    if verb == "view":
        return json.dumps(issue)
    if verb == "comment":
        issue["comments"].append({"body": sys.stdin.read()})
    elif verb == "edit":
        names = [lb["name"] for lb in issue["labels"]]
        names = [n for n in names if n not in opts(rest, "--remove-label")]
        names += [n for n in opts(rest, "--add-label") if n not in names]
        issue["labels"] = [{"name": n} for n in names]
        issue["title"] = opt(rest, "--title", issue["title"])
        if "--body-file" in rest:
            issue["body"] = sys.stdin.read()
    elif verb in ("close", "reopen"):
        issue["state"] = "CLOSED" if verb == "close" else "OPEN"
    else:
        fail(f"fake gh: unknown issue verb {verb}")
    return ""


def origin_sha(branch):
    return real_git("--git-dir", os.environ["FAKE_ORIGIN"], "rev-parse",
                    f"refs/heads/{branch}").strip()


def gh_pr(db, verb, rest):
    if verb == "create":
        branch = opt(rest, "--head")
        number = 100 + len(db["prs"])
        db["prs"].append({
            "number": number, "title": opt(rest, "--title"), "body": opt(rest, "--body"),
            "labels": [{"name": n} for n in opts(rest, "--label")], "headRefName": branch,
            "headRefOid": origin_sha(branch),  # fails unless the branch was pushed
            "files": [], "url": f"https://github.com/me/library/pull/{number}",
            "isCrossRepository": False, "state": "OPEN"})
        return db["prs"][-1]["url"]
    if verb == "list":
        return json.dumps([p for p in db["prs"] if p["state"] == "OPEN"])
    pr = next(p for p in db["prs"] if str(p["number"]) == rest[0])
    if verb == "view":
        return json.dumps(pr)
    if verb == "merge":
        if opt(rest, "--match-head-commit") != pr["headRefOid"]:
            fail("fake gh: head commit does not match")
        pr["state"] = "MERGED"
        return ""
    fail(f"fake gh: unknown pr verb {verb}")


# ---------------------------------------------------------------- claude and media tools


def claude(args):
    prompt = sys.stdin.read()
    record({"tool": "claude-context", "cwd": os.getcwd(), "prompt": prompt,
            "api_keys": [k for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
                         if k in os.environ]})
    plan = json.loads((STATE / "claude.json").read_text())
    if "error" in plan:
        fail(plan["error"])
    for name, text in plan.get("files", {}).items():
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_text(text)
    workdir = Path(opts(args, "--add-dir")[-1])
    (workdir / "result.json").write_text(json.dumps(plan["result"]))
    print("done")


def yt_dlp(args):
    video = Path(opt(args, "-o").replace("%(ext)s", "mp4"))
    video.write_bytes(b"video")
    video.with_name("video.info.json").write_text(json.dumps(
        {"uploader": "someone", "title": "A tip", "description": "caption", "duration": 12}))


def ffmpeg(args):
    if args[-1] != "-":  # "-" is the thumbnail pipe: no bytes means "not a duplicate"
        Path(args[-1]).write_bytes(b"data")


def whisper_cli(args):
    Path(opt(args, "-of") + ".txt").write_text("use a transaction for both writes")


def record(entry):
    with open(STATE / "calls.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


def main():
    name, args = sys.argv[1], sys.argv[2:]
    if name == "git":  # real git, except origin must look like GitHub
        if args == ["remote", "get-url", "origin"]:
            print("https://github.com/me/library.git")
            return
        os.execv(os.environ["FAKE_GIT"], ["git", *args])
    record({"tool": name, "args": args})
    if name == "ffprobe":
        print("12.0")
    elif name in ("launchctl", "plutil"):
        if name == "launchctl" and args[0] == "print" and not (STATE / "loaded").exists():
            sys.exit(113)
        if name == "launchctl" and args[0] == "bootstrap":
            (STATE / "loaded").touch()
        if name == "launchctl" and args[0] == "bootout":
            (STATE / "loaded").unlink(missing_ok=True)
    else:
        {"gh": gh, "claude": claude, "yt-dlp": yt_dlp, "ffmpeg": ffmpeg,
         "whisper-cli": whisper_cli}[name](args)


if __name__ == "__main__":
    main()
