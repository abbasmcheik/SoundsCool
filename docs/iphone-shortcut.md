# iPhone capture: "Save Reel" Shortcut

## Easy way: import the generated shortcut

```bash
python3 scripts/make_shortcut.py --icloud   # builds + signs "Save Reel.shortcut", copies it to iCloud Drive/SoundsCool
```

On the iPhone: Files app > iCloud Drive > SoundsCool > tap **Save Reel.shortcut** > **Add Shortcut**. It asks once for your GitHub token (step 1 below). Then skip to "Use it". The file itself contains no token.

If the import fails or the confirmation notification shows an empty number, the manual steps below still work.

---

Sharing a reel creates a GitHub issue labelled `pending` in your **private library repo** (the one set as `library_repo`; never the public tool repo). The laptop job (`pipeline/drain_queue.py`) picks it up later. GitHub holds the queue, so nothing is lost while the laptop is off.

## 1. Create a token (GitHub, personal account)

Sign in to the GitHub account that owns your **private library repo** (not a work account).

GitHub > Settings > Developer settings > Personal access tokens > **Fine-grained tokens** > Generate new token.

- Repository access: **Only select repositories** > your library repo
- Permissions > Repository permissions > **Issues: Read and write** (Metadata read is added automatically). Nothing else.
- Expiration: 1 year. Put a reminder in your calendar.

Copy the token (`github_pat_...`). It only works for issues on this one repo. If the phone is lost, revoke it in the same settings page.

## 2. Build the Shortcut (Shortcuts app)

New shortcut, name it **Save Reel**. Open its details (the "i" button):

- Turn on **Show in Share Sheet**.
- Share Sheet Types: keep **URLs** and **Text**, untick the rest.

Add these actions:

1. **Get Contents of URL**
   - URL: `https://api.github.com/repos/<owner>/<library-repo>/issues`
   - Expand "Show More":
     - Method: **POST**
     - Headers:
       - `Authorization` = `Bearer github_pat_...` (your token)
       - `Accept` = `application/vnd.github+json`
       - `X-GitHub-Api-Version` = `2022-11-28`
     - Request Body: **JSON**
       - `title` (Text) = the **Shortcut Input** variable
       - `labels` (Array) with one Text item: `pending`
2. **Get Dictionary Value** > Value for `number` > in **Contents of URL**
3. **Show Notification**: `Queued as #` + the number from step 2

If something is wrong (bad token, no network) step 2 finds no `number` and the notification will be empty or the shortcut shows an error. That is your signal it did not queue.

## 3. Use it

Instagram > open the reel > paper-plane Share > **Share to...** (the iOS share sheet; wording varies by version) > **Save Reel**.

You should see the notification within a second or two. The issue appears in your library repo's Issues tab and the laptop job handles it next time it runs.

## No-token variant

If you do not want a token on the phone: build the Shortcut as

1. **URL Encode** the Shortcut Input
2. **Open URLs**: `https://github.com/<owner>/<library-repo>/issues/new?labels=pending&title=` + the encoded text

Safari opens a pre-filled new-issue page (you must be signed in to GitHub in Safari). Tap **Submit new issue**. One extra tap per reel, no secret stored.

## What happens next

| Issue ends up | Meaning |
|---|---|
| closed, `processed`, comment with PR link | Review and merge the PR |
| closed, `discarded`, comment with reason | Claude judged it not worth keeping |
| open, `pending`, failure comment | Will retry on the next run (up to 3 attempts) |
| open, `failed` | Gave up. Fix the cause, then re-add `pending` |

Note: GitHub does not notify you about activity you cause yourself, so check the issues/PRs list (or the GitHub app) after a run.
