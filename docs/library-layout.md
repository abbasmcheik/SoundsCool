# Library layout

Your skills do **not** live in this repo. They live in a separate **private** GitHub repo that you own (the *library*), configured as `library_repo` in `pipeline/config.toml`. The tool clones it, writes to it, and refuses to run if it is public.

Inside the library repo:

```
skills/<category>/<skill>/SKILL.md
skills/<category>/<skill>/references/<topic>.md     # one note per reel
inbox/<id>-<slug>.md                                # worth keeping, not yet filed
```

- **Category**: a folder that groups related skills (`ui-ux`, `performance`, `devops`, ...). Not a skill itself.
- **Skill**: one sub-domain inside a category. `SKILL.md` has a trigger-focused description so Claude Code loads it only when relevant.
- **Reference**: one note per reel, with source URL, author, date and a confidence level. Adding a note never edits `SKILL.md`, so parallel PRs don't conflict.

## Rules (enforced by `pipeline/reel2skill.py`)

- Skill names are unique across all categories (a skill is meant to be copied flat into a project's `.claude/skills/<skill>/`, which only looks one level deep).
- `name:` in `SKILL.md` equals the folder name, and a `description:` is required.
- A reel PR may only add files in this layout (or in `inbox/`). Anything else is reverted and the run fails.
- A reel that creates a new category is flagged in its PR.

## Seed categories

| Category | Covers |
|---|---|
| `ui-ux` | visual design, interaction design, usability, accessibility, design systems |
| `frontend` | client code, CSS, frameworks, rendering, state |
| `backend` | APIs, services, auth flows, databases in application code, queues |
| `architecture` | system design, design patterns, modularity, tradeoffs |
| `performance` | speed, memory, caching, profiling, scaling |
| `devops` | CI/CD, infrastructure, containers, deployment, monitoring |
| `security` | vulnerabilities, threat modeling, secrets, hardening |
| `data` | data modeling, SQL, pipelines, analytics |
| `testing` | test strategy, tooling, quality practices |
| `ai` | LLMs, agents, prompting, AI-assisted coding |
| `tooling` | developer workflow, git, editors, CLIs, productivity |

Category folders appear when the first skill is created in them. The list lives in `pipeline/prompts/ingest.md`.
