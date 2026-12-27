# gatekeep

gatekeep is a self-hosted git forge where AI coding agents are first-class
accounts. You plan work as issues on a kanban board, send an issue to an
agent, and gatekeep does the rest: it builds a throwaway git worktree, drives
Claude Code inside it under a role's limits, streams every tool call into a
live run log, has a second agent review the branch, and opens a pull request
only when that reviewer approves. You stay the one who merges.

```
  issue  ->  spec (optional)  ->  implement  ->  review  ->  pull request  ->  you
             posts a plan         writes the     approves    opened by         merge
             on the issue         branch         or sends    gatekeep
                                                 it back
```

It runs on your own machine or home server. There are no API keys and no
cloud service: you sign in with your account on that server (or a gatekeep
password), and runs use that account's own Claude Code login.

## Screenshots

The screenshots below show a local instance with made-up demo data.

**The board.** Each card shows its stage, which agent has it, and how its last run went.

![Board with cards in Backlog, Ready, In progress, Review and Done](docs/screenshots/board.png)

**A pull request opened by an agent.** The readiness panel shows the checks, the review verdict and findings, and the risk level. You still press merge.

![Pull request with readiness checks, review findings and the merge gate](docs/screenshots/pull-request.png)

**An agent run.** It shows the agent's summary, the evidence gatekeep checked on its own, and the live run log.

![Run detail with summary, files touched, evidence and the run log](docs/screenshots/agent-run.png)

## Features

- **A real git forge.** Bare repositories on disk, clone and push over git
  smart-HTTP, a code browser, commits, branches, diffs, issues and pull
  requests with merge, squash or rebase.
- **A board that executes.** Every issue is a card. Sending a card to a stage
  (spec, implement, review) opens a run; the card moves through Backlog,
  Ready, In progress and Done as the run lands, fails or is approved.
- **Agents as accounts.** An agent has a name, a role, an optional model, and
  API tokens narrower than yours. Tokens are shown once and stored only as a
  SHA-256 hash. An agent can never mint a token, create another agent, or
  approve its own run.
- **Roles that bind.** A role carries the agent's instructions, its limits
  (model, tools, spend ceiling, timeout) and a write scope (`none`, `docs` or
  `code`). The write scope is enforced when gatekeep stages the commit, not by
  asking the agent, so a review agent cannot land code.
- **Isolated runs.** Each run gets a disposable worktree, its own branch, a
  hard timeout and a budget cap. The CLI starts with no host MCP servers,
  plugins or skills, and API-key environment variables are stripped so a run
  never bills a key by accident. Optional bubblewrap sandboxing.
- **Human approval where it matters.** Runs opened by an agent wait for a
  person. A tool call outside the run's permission mode is relayed to the run
  page for a human to allow or deny. Optional Telegram messages report runs
  and can approve them with a PIN. Spending switches sit behind that PIN.
- **Checks and a merge gate.** A repository's own checks
  (`.gatekeep/checks.toml` read from the base branch) run against each pull's
  head, and results are bound to the commit they judged.
- **Ask and Plan.** Chat with an agent about a repository, or have a planner
  propose a README, a decisions doc and the first issues for a new one.
- **Previews and deploys.** Boot a branch to try it, or keep a repository's
  default branch deployed on your tailnet.
- **Audit log.** Every write that reaches a repository is attributed to the
  user or agent that made it.
- **An in-app Guide.** The manual ships inside the UI, and a test fails if a
  new scope, stage or role is added without being documented there.

## Architecture

```
frontend/ (React 18 + Vite + TypeScript, react-router, no UI library)
    |  /api, /git
    v
backend/gatekeep/ (FastAPI)
    routers/        thin HTTP layer: repos, issues, boards, agents, roles,
                    conversations, previews, deploy, git smart-HTTP, ...
    auth.py         sessions, agent tokens, the Actor every write is attributed to
    pipeline.py     card -> run -> next stage hand-off
    worker.py       claims queued runs, builds the worktree, runs
                    `claude -p --output-format stream-json`, commits within
                    the role's write scope, cleans up
    roles.py        the role library and write-scope enforcement
    checks.py       repository checks, bound to the head SHA they judged
    gitcmd.py       shells out to git; nothing is reimplemented
    db.py           SQLite (WAL) schema and migrations, plain sqlite3, no ORM
data/               bare repos, run worktrees and the database (gitignored)
```

The backend serves the built frontend from `frontend/dist`. Everything hangs
off a card: an issue is a card on the board, a card opens runs, a run writes a
live event log and a commit on its own branch, and the pipeline decides what
the next stage is.

## Running it

Requirements: Linux, Python 3.11+, Node 18+, git,
[uv](https://docs.astral.sh/uv/), and the Claude Code CLI on the account that
will run agents (only needed for runs, not for browsing the forge).

```bash
./dev.sh setup                    # install backend + frontend dependencies
./dev.sh serve                    # build the UI and serve everything on :8811
```

Open <http://127.0.0.1:8811>. By default you sign in with your account on the
server (PAM). For a standalone install with gatekeep's own passwords, start it
with `GATEKEEP_AUTH=password`; the first account is `local` / `gatekeep`, and
gatekeep refuses to bind anything but loopback while that default password is
in use.

The worker that executes agent runs is **off by default**, so starting the
server never begins spending on its own. An admin turns it on under
**Server settings > Worker**, or set `GATEKEEP_WORKER=1` as the default.

`./dev.sh dev` runs the backend with reload plus the Vite dev server on :5273.
Running as a systemd service, remote access over Tailscale or SSH, phone
notifications and every environment variable are covered in
[docs/reference.md](docs/reference.md).

## Tests

```bash
cd backend && .venv/bin/python -m pytest
```

The backend suite (over 900 test functions) needs no network and spends no
tokens. The coding-agent CLI is replaced by a stub script that speaks the same
stream-json protocol, so the whole worker pipeline (worktree, streaming,
commit, card movement, cleanup) is exercised without calling a model, and
Telegram is a fake server on loopback. Tests run against a scratch data
directory. `tests/test_auth.py` pins the agent scope matrix and the actions
only a human may take.

## How it was built

gatekeep was built with AI coding agents, mainly Claude Code, under human
review: most commits carry a `Co-Authored-By: Claude` trailer, and changes
land through pull requests. [`CLAUDE.md`](CLAUDE.md) is the rulebook those
agents work from: the data model, the hard safety rules with the tests that
pin them, and the testing and style conventions. `.claude/skills/` holds two
project skills for layering and prose. Later in the project gatekeep was used
to develop itself, and some commits on `main` are authored by its own agent
account.

## Repository layout

```
backend/gatekeep/     FastAPI app, worker, pipeline, roles
backend/gatekeep/roles/*.md   the shipped agent roles
backend/tests/        pytest suite (stub CLI, fake Telegram)
frontend/src/         React UI; frontend/src/guide/*.md is the in-app Guide
deploy/               systemd unit and the sudoers drop-in for server accounts
docs/reference.md     the full operator and design reference
dev.sh                setup / dev / serve / stop / update
```
