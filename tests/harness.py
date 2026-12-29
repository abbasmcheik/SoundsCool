"""A throwaway SoundsCool install for integration tests.

Each test gets its own copy of pipeline/ and scripts/ with its own config, HOME,
library (a real git repo acting as GitHub) and fake external tools. Nothing here
can reach your config, your library, your launchd job or the network.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "fakes" / "tool.py"
TOOLS = ("gh", "git", "claude", "yt-dlp", "ffmpeg", "ffprobe", "whisper-cli",
         "launchctl", "plutil")
SKILL = "skills/backend/transactions"
REEL = "https://www.instagram.com/reel/AbC123/"


def skill_md(name="transactions", description="Use when writing to two tables at once"):
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# Transactions\n"


def note_md(url=REEL, extra=""):
    return (f"# Wrap related writes\n\n- Source: {url}\n- Author: someone\n\n"
            f"## Main idea\nUse a transaction.\n{extra}")


def plan(action="append", files=None, **result):
    """What the fake Claude should do: the files it writes and its result."""
    if files is None:
        files = {f"{SKILL}/references/wrap-writes.md": note_md()}
    return {"files": files, "result": {
        "action": action, "title": "Wrap related writes", "summary": "Use a transaction.",
        "confidence": "high", "reason": "useful", "needs_verification": False,
        "verify": [], **result}}


class Sandbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        tmp = Path(temp.name).resolve()
        self.tool, self.home, self.state = tmp / "tool", tmp / "home", tmp / "state"
        self.origin, self.cache, bindir = tmp / "origin.git", tmp / "cache", tmp / "bin"
        self.checkout = self.cache / "checkout"
        for d in (self.home, self.state, self.cache, bindir):
            d.mkdir()

        for part in ("pipeline", "scripts"):
            shutil.copytree(ROOT / part, self.tool / part,
                            ignore=shutil.ignore_patterns("config.toml", "__pycache__"))
        (tmp / "model.bin").touch()
        (self.tool / "pipeline" / "config.toml").write_text(
            f'library_repo = "me/library"\ncache_dir = "{self.cache}"\n'
            f'whisper_model = "{tmp / "model.bin"}"\n')

        for name in TOOLS:
            self.executable(bindir / name, f'exec "{sys.executable}" "{FAKE}" {name} "$@"')
        self.executable(bindir / "python3", f'exec "{sys.executable}" "$@"')

        dead_proxy = "http://127.0.0.1:9"
        self.env = {
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.home), "LANG": "en_US.UTF-8", "USER": "me",
            "FAKE_STATE": str(self.state), "FAKE_ORIGIN": str(self.origin),
            "FAKE_GIT": shutil.which("git"),
            "GIT_CONFIG_GLOBAL": str(tmp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
            "http_proxy": dead_proxy, "https_proxy": dead_proxy,
            "SOUNDSCOOL_PYTHON": str(bindir / "python3"),
            "ANTHROPIC_API_KEY": "must-not-reach-claude",
        }
        # the code points origin at github.com; send that to the local repo instead
        (tmp / "gitconfig").write_text(
            f'[url "{self.origin}"]\n\tinsteadOf = https://github.com/me/library.git\n'
            "[user]\n\tname = me\n\temail = me@example.invalid\n"
            "[init]\n\tdefaultBranch = main\n")
        self.make_library(tmp / "seed")
        self.save_github({"user": "me", "private": True, "labels": [], "issues": [], "prs": []})
        self.claude(plan())

    # ------------------------------------------------------------ setup

    @staticmethod
    def executable(path, command):
        path.write_text(f"#!/bin/sh\n{command}\n")
        path.chmod(0o755)

    def git(self, *args, cwd=None):
        return subprocess.run([self.env["FAKE_GIT"], *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def make_library(self, seed):
        self.git("init", "-q", "--bare", str(self.origin))
        self.git("clone", "-q", str(self.origin), str(seed))
        (seed / "README.md").write_text("library\n")
        (seed / SKILL).mkdir(parents=True)
        (seed / SKILL / "SKILL.md").write_text(skill_md())
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-q", "-m", "seed", cwd=seed)
        self.git("push", "-q", "origin", "main", cwd=seed)
        self.seed = seed

    def add_to_main(self, path, text):
        target = self.seed / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        self.git("add", "-A", cwd=self.seed)
        self.git("commit", "-q", "-m", f"add {path}", cwd=self.seed)
        self.git("push", "-q", "origin", "main", cwd=self.seed)

    # ------------------------------------------------------------ state

    def github(self):
        return json.loads((self.state / "gh.json").read_text())

    def save_github(self, db):
        (self.state / "gh.json").write_text(json.dumps(db))

    def queue(self, url=REEL, note="", comments=(), label="pending"):
        db = self.github()
        number = len(db["issues"]) + 1
        db["issues"].append({
            "number": number, "title": url, "body": note, "state": "OPEN",
            "createdAt": f"2026-01-01T00:00:{number:02d}Z", "labels": [{"name": label}],
            "comments": [{"body": c} for c in comments]})
        self.save_github(db)
        return number

    def issue(self, number=1):
        return self.github()["issues"][number - 1]

    def labels(self, item):
        return [lb["name"] for lb in item["labels"]]

    def claude(self, what):
        (self.state / "claude.json").write_text(json.dumps(what))

    def calls(self, tool):
        log = self.state / "calls.jsonl"
        lines = log.read_text().splitlines() if log.exists() else []
        return [c for c in map(json.loads, lines) if c["tool"] == tool]

    def branches(self):
        return self.git("--git-dir", str(self.origin), "branch", "--format=%(refname:short)").split()

    def show(self, branch, path):
        return self.git("--git-dir", str(self.origin), "show", f"{branch}:{path}")

    # ------------------------------------------------------------ run

    def run_cmd(self, cmd, code=0):
        p = subprocess.run(cmd, env=self.env, cwd=self.tool, capture_output=True, text=True,
                           timeout=120)
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, code, out)
        return out

    def script(self, name, *args, code=0):
        return self.run_cmd([sys.executable, str(self.tool / "pipeline" / f"{name}.py"), *args], code)

    def drain(self, *args, code=0):
        return self.script("drain_queue", *args, code=code)

    def cli(self, *args, code=0):
        return self.run_cmd(["bash", str(self.tool / "scripts" / "soundscool"), *args], code)
