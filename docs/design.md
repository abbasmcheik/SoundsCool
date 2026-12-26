# Design notes

## Goal

Turn short educational videos (Instagram reels) about software into reusable Claude Code skills, at zero extra cost, with a human approving every change.

## Two repos, on purpose

| Repo | Visibility | Contains |
|---|---|---|
| this one (the tool) | can be public | pipeline, scripts, prompts, docs, tests |
| your library | **must be private** | `skills/`, `inbox/`, the reel queue (GitHub issues), the PRs |

Saved reels are personal data (a reading history), and the notes paraphrase other people's content. Keeping them out of the tool repo means the tool can be shared without leaking either. The code enforces this:

- `library_repo` must be configured; there is no default and the tool never uses its own folder as the library (`set_repo` refuses it).
- Before any run the tool checks `gh repo view <library> --json isPrivate` and stops if the library is not private.
- `/skills/` and `/inbox/` are git-ignored here as a last line of defence.

## Flow

```
phone share -> GitHub issue (label pending, optional note) [always on, free]
laptop: soundscool run
  -> yt-dlp (video + caption) -> whisper.cpp transcript + ffmpeg keyframes     [local]
  -> `claude -p` (your subscription) reads the material and files it
  -> branch reel/<id> -> commit -> push -> PR in the library                   [you review and merge]
  -> comment + label on the issue (processed / discarded / failed)
```

The laptop may be off when you share a reel: the queue is just GitHub issues, drained the next time you run it.

## Decisions

- **Capture**: an iOS Shortcut posts an issue straight to the GitHub API (no always-on service). The generated shortcut contains no secret; the token is entered once on import.
- **LLM**: Claude Code headless on your subscription. `ANTHROPIC_API_KEY` is stripped from its environment so it cannot bill the API. One call per reel does both "distill" and "route".
- **Review gate**: one PR per reel. Nothing reaches `main` unreviewed.
- **Scheduling**: on demand (`soundscool run`) or periodic until you stop it (`soundscool start` / `stop`). Nothing starts at boot.
- **Empty queue**: exits before touching Claude, so it costs no quota.
- **Retries**: a failed reel is retried up to 3 times; a usage-limit error stops the run and leaves everything pending.

## Safety model

- Claude gets only Read / Write / Edit / Glob / Grep. No shell, no web.
- Reel content (transcript, caption, frames) is untrusted. The prompt says so, and the code verifies the result: any changed path outside the strict library layout is reverted and the run fails.
- Only Instagram URLs and X post URLs are accepted from the queue (blocks internal-address and other-host URLs).
- X posts are read through the FxTwitter API (`x_api`); Instagram image and carousel posts through the public embed page. Media downloads are restricted to each service's own hosts, redirects included.
- PRs that need a human check are labelled `needs-verification`; `soundscool review --merge-all` never merges them.
- The tool refuses to push or open PRs if the active `gh` account does not own the library.
- Append/create/inbox labels are derived from the files that actually changed, not from what the model claims.

## Known limitations

- `yt-dlp` can break when Instagram changes things; upgrade it (`brew upgrade yt-dlp`).
- Notes are only as accurate as the reel. Every note records its source, a confidence level and a caveats section, but you are the reviewer.
- GitHub does not notify you about activity you cause yourself, so check the PR list after a run.
- macOS only for the scheduler script and the shortcut generator.
