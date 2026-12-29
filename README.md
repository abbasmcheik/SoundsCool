<h1 align="center">SoundsCool</h1>

<p align="center">
  <em>"Sounds cool, might try it later."</em><br>
  Turn the Instagram reels and X posts you save into Claude Code skills you can actually reuse.
</p>

<p align="center">
  <img src="docs/images/hero.png" alt="Someone scrolling in bed at night: sounds cool, might try it later" width="760">
</p>

---

## What it does

You find a useful reel or X post about UI, architecture, performance or devops. Instead of forgetting it, you share it to a shortcut on your phone. Later, a job on your laptop watches it for you, works out the main idea, and proposes a note for your skills library as a pull request. You review it and merge. Junk (ads, hype, engagement bait) gets discarded with a reason. You can attach a short note when sharing ("put this in my future music player folder", "write it as a checklist") and Claude follows it.

```mermaid
flowchart LR
    A["📱 Share a reel or post<br/>iPhone Shortcut"] --> B["GitHub issue<br/>label: pending"]
    B --> C["💻 soundscool run"]
    C --> D["yt-dlp · Whisper · keyframes"]
    D --> E{"Claude:<br/>worth keeping?"}
    E -- yes --> F["Pull request<br/>skills/ or inbox/"]
    E -- no --> G["Issue closed<br/>discarded + reason"]
    F --> H["👀 You review and merge"]
```

**Costs nothing extra.** Download, transcription and frames run locally. Claude runs through your existing subscription (never the API). The laptop can be off when you share a reel; the queue is just GitHub issues.

## Status

| Piece | State |
|---|---|
| Phone capture (iPhone Shortcut → GitHub issue) | ✅ working |
| Reel → transcript + keyframes → Claude → PR | ✅ working |
| X text, threads, Articles, photos and videos → PR | ✅ new |
| Queue runner with retries and rate-limit handling | ✅ working |
| `soundscool` start / stop / status command | ✅ working |
| Categorized skills library (in your own private repo) | ✅ working |
| Using the skills inside projects | ⏳ not built yet |

## Quick start

<details>
<summary><b>One-time setup (macOS)</b></summary>

```bash
git clone https://github.com/abbasmcheik/SoundsCool.git && cd SoundsCool
brew install yt-dlp ffmpeg whisper-cpp gh
mkdir -p ~/.cache/soundscool/models
curl -L -o ~/.cache/soundscool/models/ggml-small.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin
claude                  # Claude Code, logged in with your subscription
gh auth login           # your personal account; organization-owned libraries are not supported

# Your skills live in a SEPARATE, PRIVATE repo (see "Privacy" below).
# --add-readme matters: the tool fails on an empty repo, which has no main branch.
gh repo create <you>/soundscool-library --private --add-readme
cp pipeline/config.example.toml pipeline/config.toml   # set library_repo = "<you>/soundscool-library"

gh auth status                            # the active account must own the library repo
scripts/soundscool install-cli            # puts `soundscool` on your PATH
python3 pipeline/drain_queue.py --init    # creates the queue labels in the library repo
```

Phone side: [docs/iphone-shortcut.md](docs/iphone-shortcut.md) (generate the shortcut with `python3 scripts/make_shortcut.py --icloud`).

If Instagram asks for login, set `cookies_browser = "chrome"` (or `safari`, `firefox`) in `pipeline/config.toml`.

</details>

### PRs that need checking

Claude has no web access, so it cannot fact-check. A PR is labelled **`needs-verification`** when Claude says a claim should be checked, and also, decided in code so a post cannot talk its way out, when the added text names a CVE, contains an install or download-and-run command, links somewhere other than the source, or has low confidence. The PR lists the reasons. `soundscool review --merge-all` never merges a labelled PR; remove the label (or use `soundscool review`) once you have checked it. Cleanup PRs are always labelled.

### Instagram image and carousel posts

Share them like a reel. `yt-dlp` only handles video, so these are read from Instagram's public embed page: caption, every slide (images, and up to 3 videos), no login. If Instagram shows only the cover, the note says the other slides are missing.

### X (Twitter) posts

Share an X post the same way as a reel. No X account or API key.

| In the post | What Claude gets |
|---|---|
| Text, long posts, threads, quoted posts, Articles | `post.md` |
| Photos and screenshots | the images (up to 12) |
| Videos | transcript and keyframes (up to 3, each at most 15 minutes) |

Post data comes from [FxEmbed](https://github.com/FxEmbed/FxEmbed)'s public API (`api.fxtwitter.com`), an unofficial open-source service. **It sees which posts you save**, and it can change or stop working. To avoid that, run your own instance and set `x_api` in `pipeline/config.toml`. Media is downloaded from X's own hosts.

A thread is what the API returns around the shared post; very long threads may be cut off. Sharing two posts of one thread files it twice unless Claude notices.

### Everyday use

```bash
soundscool run       # process the queue once, now
soundscool start     # run now, then every 30 min, until you stop it
soundscool stop      # stop the periodic job
soundscool status    # running? how many reels waiting? last log lines
soundscool logs      # follow the log
soundscool review    # merge, diff or close open PRs (--list, --merge-all)
soundscool retry     # requeue failed links (or: soundscool retry 12 14) and run them
soundscool cleanup   # merge overlapping notes, flag stale ones; opens a PR
```

Nothing starts by itself. `start` is not a login item, so it ends at logout or reboot. While it runs it checks every 30 minutes, and an empty queue never calls Claude.

Processed issues and their PRs are titled `{Reel|Image|Text} from {Instagram|X} : {description}`, and the link moves to the issue description. (`Reel` means any video.)

Each processed issue gets a comment: a PR link, the discard reason, or a failure note (3 attempts, then labelled `failed`). If Claude hits your usage limit, the run stops and the rest stay `pending`.

<details>
<summary><b>Process a single reel by hand</b></summary>

```bash
# fetch + transcript + frames only (no Claude, no git, no quota)
python3 pipeline/reel2skill.py --dry-run "https://www.instagram.com/reel/XXXX/"

# full run: opens a PR on branch reel/<id>
python3 pipeline/reel2skill.py "https://www.instagram.com/reel/XXXX/"

# commit locally on reel/<id>, no push, no PR
python3 pipeline/reel2skill.py --no-pr "https://www.instagram.com/reel/XXXX/"
```

Flags: `--force` re-ingest, `--keep-work` keep downloaded material in `~/.cache/soundscool/work/<id>`, `--json` machine-readable output, `--from-dir DIR` reuse prepared material.

</details>

## The skills library

```
skills/<category>/<skill>/SKILL.md
skills/<category>/<skill>/references/<topic>.md     # one note per reel
```

Categories are plain folders (`ui-ux`, `performance`, `devops`, `architecture`, `security`, ...). A skill is a sub-domain inside one, with a trigger-focused description. Adding a note to an existing skill only adds a new file, so parallel PRs don't conflict. Every note records its source URL, author, date and a confidence level, plus a **Caveats** section where Claude flags opinions, shaky claims and promo. Full layout and category list: [docs/library-layout.md](docs/library-layout.md).

## Privacy

Your saved reels are personal, and the notes paraphrase other people's videos. So the **library lives in its own private repo**, never in this one. That repo holds the skills, the inbox, the reel queue (GitHub issues) and the PRs. This repo holds only code.

- The tool will not run without `library_repo` set, and never treats its own folder as the library.
- It checks that the library repo is private on every run and stops if it is not.
- `skills/` and `inbox/` are git-ignored here as a last line of defence.

## Disclaimer

Personal-use tooling. Downloading reels and posts may be restricted by Instagram's and X's terms and by creators' rights; you are responsible for how you use it. Don't publish a library built from other people's content.

## Safety

- Claude runs headless with only Read / Write / Edit / Glob / Grep. No shell, no web, and `ANTHROPIC_API_KEY` is stripped so it can never bill the API.
- Refuses to run if the library repo is public.
- Reel and post content is treated as untrusted data. Anything it writes outside the strict `skills/` and `inbox/` layout is reverted and the run fails.
- Only Instagram URLs and X post URLs are accepted from the queue. X media is fetched only from X's image and video hosts.
- The tool works in its own clone of the library, so no checkout of yours is ever touched.
- It refuses to push if the active `gh` account isn't the library's owner.
- Nothing reaches `main` without your review of the PR.

## Repo map

```
pipeline/    reel2skill.py (one link), x_post.py (X), ig_post.py (IG images), web.py (safe downloads)
             drain_queue.py (queue, retry), review.py, cleanup.py, prompts/
scripts/     soundscool (run/start/stop CLI), make_shortcut.py (iPhone shortcut generator)
docs/        design notes, library layout, phone setup
tests/       unit tests
```

## Tests

```bash
python3 -I -m unittest discover -s tests -v
```

The integration tests run the real commands against a throwaway library (real `git`), with stand-ins for `gh`, `claude`, `yt-dlp`, `ffmpeg`, `whisper-cli` and `launchctl`: no network, no quota, and your own config and queue are never touched. GitHub Actions runs everything on each pull request. They do not prove the real tools still behave the same; for that, run `python3 pipeline/reel2skill.py --dry-run <link>`.

---

<p align="center"><sub>Built for the reels you'll definitely get to eventually.</sub></p>
