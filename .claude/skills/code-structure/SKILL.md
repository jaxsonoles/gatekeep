---
name: code-structure
description: Where a backend change belongs in gatekeep. Use when adding or moving Python under backend/gatekeep, when a router is about to spawn git or decide a board rule, when a query or git step is about to be written a second time, or when reviewing a diff for layering.
---

# Code structure

gatekeep's backend is FastAPI over SQLite with no ORM and no data-access
layer. It has one orchestration layer, the routers and the worker, and a
handful of modules that each own a mechanism. This skill does not ask for a
layer the repo does not have. It asks that new code land in the module that
already owns its concern, and that the boundaries that exist stay sharp.

## Who owns what

| Concern | Owner | Not here |
|---|---|---|
| The HTTP shape: parse the body, choose the actor dependency, 404 or ownership, the work, `audit()`, the response | `routers/*.py` | `pipeline.py`, `gitcmd.py` |
| Board mechanics the API and the worker share: cards, runs, landing, dispatch, `pull_body`, `report_to_issue`, `file_issue` | `pipeline.py` | a router, `worker.py` |
| Anything against a bare repo: init, tree, blob, branches, merge, `commit_files`, delete | `gitcmd.py` | a router. A router never spawns `git` |
| What an agent may do: role text, limits, write scope, `partition_paths`, `CODE_DENY`, seeding | `roles.py` | `worker.py`, a router |
| Repo lookup plus `check_read` / `check_write` / `check_participate` | `access.py` | copied into a handler |
| Driving the CLI: worktree, `build_command`, the event loop, the commit on the run's branch, verify, `advance_card` | `worker.py` | a router |
| One mechanism each: `autoapprove.py` (is this tool call safe), `prompts.py` (a question to a person), `notify.py` (the phone), `pin.py` (the second factor), `preview.py`, `chat.py` | that module | inline in a router or the worker |

The worker is the one place outside `gitcmd.py` that runs `git`, and only
inside the run's own worktree, on the run's own branch (rule 6). Everything
that touches a bare repo goes through `gitcmd.py`.

## A router, in order

1. Parse. A pydantic body, path params, nothing clever.
2. The actor. `Depends(current_actor)` for reads and scoped writes,
   `Depends(require_human)` for anything that grants authority,
   `require_pin` or `pin.demand` after the 404 for anything that spends money
   or hands out power (rule 21).
3. The 404, then ownership. `load_repo` first, so a private repo is a 404 to
   a stranger before any other check can leak it (rule 4). Then
   `check_write(repo, actor, "the:scope")`.
4. The work. Call `pipeline.*` or `gitcmd.*` where a shared mechanism exists.
   SQL that only this handler needs is written here, plainly.
5. `audit()` on every write path (rule 2). If the write is inside a
   `pipeline` function, the audit row is too; do not audit twice.
6. Return a dict. No ORM objects, no Row objects.

`routers/issues.py` `create_issue` is the shape to copy: parse, three checks,
then `pipeline.file_issue` does the SQL and the audit. `routers/agents.py`
`run_again` inlines three SELECTs and an INSERT into `run_events`; that is
acceptable today and is the shape not to grow.

## SQL: the rule

There is no repository layer and you do not add one. Not `dal.py`, not
`repository.py`, not a `queries` package.

- A query one handler needs lives in that handler.
- A query two callers need moves into the module that owns the concept and
  takes `conn` as its first argument: board things into `pipeline.py`, repo
  access into `access.py`, roles into `roles.py`, runs into `runs.py`. Search
  for it before you write it; `pipeline.py` probably has it.
- The transaction is the caller's. One connection per request, `Row`
  factory, and the handler decides when it commits. Two rules depend on
  seeing that: per-repo counters are allocated inside the INSERT (rule 8),
  and `pin.check` commits its count before it raises (rule 21). Do not wrap
  either in something that hides the connection.
- Schema changes go in `SCHEMA` and in `MIGRATIONS`, both (rule 9).

## Anti-patterns

| Pattern | Why it is wrong here |
|---|---|
| A router spawning `git` or `subprocess` | The forge's git is `gitcmd.py`; it is where the path guard and the history rules live (rule 10). |
| A second copy of a query `pipeline.py` already has | The next fix lands in one of them. |
| A policy decision outside `roles.py` | Write scope, tool lists and path partitioning are one door; a second one is how `.claude/**` gets committed. |
| Board logic keyed off a column name | Columns carry a `role`; the name is cosmetic. |
| A bare `SELECT MAX(n)+1` then an INSERT | Two agents posting at once collide. Rule 8. |
| A write with no `audit()` | Rule 2. An unaudited write is a bug, not a style issue. |
| A new module for one caller | Over-abstraction. Extract when the second caller appears, not before. |
| A "service" or "repository" layer | Not a finding in review. The repo is built without one, deliberately. |

## For the reviewer

Flag: a router running git, a duplicated query, a policy check outside
`roles.py`, a write without `audit()`, a column-name comparison, a
missing migration. Do not flag: inline SQL in a handler, the absence of a
data-access layer, or a helper that has one caller staying where it is.
