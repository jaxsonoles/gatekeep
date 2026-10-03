"""SQLite access. One connection per request, WAL, foreign keys on."""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import contextmanager
from typing import Iterator

from . import config

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    email         TEXT NOT NULL DEFAULT '',
    display_name  TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    accent        TEXT NOT NULL DEFAULT 'violet',
    is_admin      INTEGER NOT NULL DEFAULT 0,
    -- Disabled, never deleted: users(id) cascades into repos, agents and roles,
    -- so removing an account would take its work with it.
    disabled      INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    -- The account on this server this login is, under GATEKEEP_AUTH=system. Its
    -- password is the server's, and its runs spend that account's Claude Code.
    -- NULL for a password-mode account that nobody has linked.
    os_user       TEXT,
    created_at    TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS repos (
    id             INTEGER PRIMARY KEY,
    owner_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    default_branch TEXT NOT NULL DEFAULT 'main',
    is_private     INTEGER NOT NULL DEFAULT 0,
    -- Agent policy lives on the repo: agents may act, but only within these rails.
    agent_write    INTEGER NOT NULL DEFAULT 1,
    agent_approval INTEGER NOT NULL DEFAULT 1,
    -- Answers the obviously-safe calls (autoapprove.classify) without a person;
    -- see repos.auto_approve. Same rail as agent_approval, never widened by
    -- an answer, never settable by an agent or an imported role.
    auto_approve   INTEGER NOT NULL DEFAULT 0,
    -- The blanket version of the flag above: every call is settled the moment
    -- it arrives, not just the ones autoapprove.classify recognises. Bounded
    -- by the worktree and the role's tool policy, not by a command list.
    -- Same rail as auto_approve — human-only to set, never settable by an
    -- agent or an imported role.
    auto_mode      INTEGER NOT NULL DEFAULT 0,
    -- Whether a card keeps going by itself: a failed implement or review runs
    -- again, and a review that asks for changes sends the card back to the
    -- implementer, up to config.LOOP_PASSES automatic passes per card
    -- (cards.auto_runs). Off, every non-success waits in Backlog for a
    -- person. Human-only to set, the same rail as the three flags above.
    auto_loop      INTEGER NOT NULL DEFAULT 0,
    -- Whether the merge gate may land a low-risk, fully ready pull here by
    -- itself, when the instance gate is live too. Both are required. Same
    -- rail as the flags above: human-only, never by an agent or a role.
    auto_merge     INTEGER NOT NULL DEFAULT 0,
    -- How this repo checks itself. Empty means no gate: a run lands in review on
    -- the agent's word alone. Human-only to set — it is arbitrary host execution.
    verify_cmd     TEXT NOT NULL DEFAULT '',
    -- How this repo starts itself, for a preview. Same shape and same rule as
    -- verify_cmd: arbitrary host execution, so human-only to set. $PORT is in
    -- the environment; binding anything else makes the preview unreachable.
    preview_cmd    TEXT NOT NULL DEFAULT '',
    -- Listed under Community Tools. Opt-in, and human-only to set: publishing
    -- is what lets another account quick-start this repo, so it widens who may
    -- execute its start command. Never true while is_private is.
    published      INTEGER NOT NULL DEFAULT 0,
    topics         TEXT NOT NULL DEFAULT '',    -- comma-joined, normalised
    -- What every run is told about this repository, by its owner. Reaches the
    -- agent fenced as data, never as instruction, and is human-only to set:
    -- text every future run reads is the one place a persistent steer could
    -- hide, so no token writes it.
    agent_notes    TEXT NOT NULL DEFAULT '',
    -- Run in the worktree before the agent starts: dependencies the check
    -- needs. Same shape and same rule as verify_cmd, host execution, so
    -- human-only to set. A failure is 'error', never the repo's verdict.
    setup_cmd      TEXT NOT NULL DEFAULT '',
    -- What this repository's runs may cost in a calendar month, 0 = no cap.
    -- Checked when a card is dispatched, never mid-run: a run that started
    -- under budget finishes.
    budget_usd_month REAL NOT NULL DEFAULT 0,
    -- The pipeline as a recipe, listed under Community Tools. Opt-in and
    -- human-only like `published`, and never while is_private: it shows the
    -- stage roles' instructions to every account here.
    setup_published INTEGER NOT NULL DEFAULT 0,
    setup_topics    TEXT NOT NULL DEFAULT '',
    -- Made by New app: started from gatekeep's web app template, with
    -- gatekeep's own start and check commands. What the app page keys off.
    is_app          INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (owner_id, name)
);


CREATE TABLE IF NOT EXISTS stars (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, repo_id)
);

CREATE TABLE IF NOT EXISTS issues (
    id         INTEGER PRIMARY KEY,
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    number     INTEGER NOT NULL,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    state      TEXT NOT NULL DEFAULT 'open',
    author_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author_kind TEXT NOT NULL DEFAULT 'user',
    author_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at  TEXT,
    UNIQUE (repo_id, number)
);

CREATE TABLE IF NOT EXISTS issue_comments (
    id          INTEGER PRIMARY KEY,
    issue_id    INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    body        TEXT NOT NULL,
    author_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author_kind TEXT NOT NULL DEFAULT 'user',
    author_name TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pulls (
    id          INTEGER PRIMARY KEY,
    repo_id     INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    number      INTEGER NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL DEFAULT 'open',
    head_branch TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    author_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author_kind TEXT NOT NULL DEFAULT 'user',
    author_name TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    merged_at   TEXT,
    -- How it landed and the commit that did: 'merge', 'squash' or 'rebase'.
    merge_method TEXT NOT NULL DEFAULT '',
    merge_sha    TEXT NOT NULL DEFAULT '',
    UNIQUE (repo_id, number)
);

-- ---- agent-native tables -------------------------------------------------

CREATE TABLE IF NOT EXISTS agent_roles (
    id               INTEGER PRIMARY KEY,
    owner_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    slug             TEXT NOT NULL,
    name             TEXT NOT NULL,
    description      TEXT NOT NULL DEFAULT '',
    -- Reaches the CLI as --append-system-prompt-file. Human-authored only: it
    -- is never composed from card, issue or repository content.
    system_prompt    TEXT NOT NULL DEFAULT '',
    model            TEXT NOT NULL DEFAULT '',
    effort           TEXT NOT NULL DEFAULT '',
    -- Three different things, and mixing them up widens an agent while looking
    -- like it narrows it. tools -> --tools, the hard allowlist of what exists.
    -- allowed_tools -> --allowedTools, which GRANTS auto-approval.
    -- disallowed_tools -> --disallowedTools, the deny. All comma-separated.
    tools            TEXT NOT NULL DEFAULT '',
    allowed_tools    TEXT NOT NULL DEFAULT '',
    disallowed_tools TEXT NOT NULL DEFAULT '',
    max_budget_usd   REAL NOT NULL DEFAULT 0,     -- 0 = the config default
    max_turns        INTEGER NOT NULL DEFAULT 0,  -- 0 = uncapped
    timeout_seconds  INTEGER NOT NULL DEFAULT 0,  -- 0 = the config default
    restricted       INTEGER NOT NULL DEFAULT 0,
    -- none | docs | code. Enforced by the worker at `git add`, because the CLI
    -- has no way to confine a file tool to a path.
    write_scope      TEXT NOT NULL DEFAULT 'none',
    -- The rest of what `claude -p` takes, one column per flag gatekeep lets a
    -- role set. roles.OPTIONS says what each accepts; what is not here is
    -- pinned by the worker (hard rules 5, 6, 7, 25, 26).
    fallback_model   TEXT NOT NULL DEFAULT '',
    advisor          TEXT NOT NULL DEFAULT '',
    autocompact      TEXT NOT NULL DEFAULT '',
    prompt_mode      TEXT NOT NULL DEFAULT 'append',   -- append | replace
    exclude_dynamic_prompt INTEGER NOT NULL DEFAULT 0,
    permission_mode  TEXT NOT NULL DEFAULT '',        -- '' = GATEKEEP_PERMISSION_MODE
    permission_prompts TEXT NOT NULL DEFAULT '',      -- '' = the relay asks, 'none'
    -- Lifts the Task denial every other role carries. Cleared on import.
    allow_subagents  INTEGER NOT NULL DEFAULT 0,
    subagents        TEXT NOT NULL DEFAULT '',        -- --agents JSON
    subagent_prompt  TEXT NOT NULL DEFAULT '',
    forward_subagent_text INTEGER NOT NULL DEFAULT 0,
    json_schema      TEXT NOT NULL DEFAULT '',
    include_hook_events INTEGER NOT NULL DEFAULT 0,
    no_session_persistence INTEGER NOT NULL DEFAULT 0,
    builtin          INTEGER NOT NULL DEFAULT 0,
    -- Hash of the shipped markdown this was seeded from. A human edit clears
    -- it, which is how an edited built-in survives the next boot's re-seed.
    source_sha       TEXT NOT NULL DEFAULT '',
    -- Listed under Community Tools. Opt-in and human-only, for a sharper
    -- reason than a repo's: what is published here is the system prompt and
    -- the tool policy somebody else's runs will execute under.
    published        INTEGER NOT NULL DEFAULT 0,
    topics           TEXT NOT NULL DEFAULT '',    -- comma-joined, normalised
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE (owner_id, slug)
);

CREATE TABLE IF NOT EXISTS agents (
    id          INTEGER PRIMARY KEY,
    owner_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    provider    TEXT NOT NULL DEFAULT 'claude-code',
    model       TEXT NOT NULL DEFAULT '',
    role_id     INTEGER REFERENCES agent_roles(id) ON DELETE SET NULL,
    -- JSON: the role's CLI options this agent sets differently. A key present
    -- overrides, a key absent inherits. roles.OVERRIDABLE is the list.
    options     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'idle',
    -- Listed under Community Tools. What gets shared is the recipe — provider,
    -- model, role — never the account: tokens are not part of a listing and an
    -- adopter is never handed one.
    published   INTEGER NOT NULL DEFAULT 0,
    topics      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    UNIQUE (owner_id, name)
);

CREATE TABLE IF NOT EXISTS agent_tokens (
    id           INTEGER PRIMARY KEY,
    agent_id     INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    name         TEXT NOT NULL DEFAULT '',
    prefix       TEXT NOT NULL,
    token_hash   TEXT NOT NULL,
    scopes       TEXT NOT NULL DEFAULT 'repo:read',
    repo_id      INTEGER REFERENCES repos(id) ON DELETE CASCADE,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id          INTEGER PRIMARY KEY,
    agent_id    INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    repo_id     INTEGER REFERENCES repos(id) ON DELETE SET NULL,
    task        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',
    branch      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    summary     TEXT NOT NULL DEFAULT '',
    approved_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    approved_at TEXT,
    -- '' not reached | skipped | passed | failed | timeout | error (the worker
    -- broke, which is not the same as the repo's check returning a verdict)
    verify_status TEXT NOT NULL DEFAULT '',
    verify_exit_code INTEGER,
    role_id     INTEGER REFERENCES agent_roles(id) ON DELETE SET NULL,
    -- What the run actually cost, as the CLI reported it. NULL is "not
    -- reported" — an old run, or one that died before the result event — which
    -- is a different fact from zero and must not be rounded into one.
    cost_usd      REAL,
    num_turns     INTEGER,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    duration_ms   INTEGER,
    -- The cache halves of input_tokens, which stays the total. A long run's
    -- input is mostly cache reads, and the ratio is the lever on its cost.
    cache_read_tokens  INTEGER,
    cache_write_tokens INTEGER,
    -- The commit the run landed on its branch, '' when it left none.
    commit_sha    TEXT NOT NULL DEFAULT '',
    -- The branch's tip when the run finished, whether or not this run wrote
    -- it. `commit_sha` answers "what did this run write"; this answers "what
    -- did it leave behind", which is what tells a later stage whether the tree
    -- in front of it is one an earlier stage already saw.
    head_sha      TEXT NOT NULL DEFAULT '',
    -- The raw stream, kept under TRANSCRIPT_DIR; '' when none was kept.
    transcript_path TEXT NOT NULL DEFAULT '',
    -- Queue order among queued runs: highest first, then oldest. A person
    -- raises it with "Run next"; nothing else writes it.
    priority      INTEGER NOT NULL DEFAULT 0,
    -- What the run's permission relay presents. Minted at start, '' at the
    -- end; grants asking and reading the answer, never answering.
    relay_token   TEXT NOT NULL DEFAULT '',
    -- The resolved policy, snapshotted as JSON when the run was opened. Never
    -- filtered or joined on, so it stays one opaque column: what matters later
    -- is what this run was allowed to do, not what the role says today.
    -- '' means a run opened before roles existed; the worker treats it as none.
    run_policy  TEXT NOT NULL DEFAULT '',
    -- The card's stage when this run was opened: '' | spec | implement | review.
    stage       TEXT NOT NULL DEFAULT '',
    -- Why a failed run failed and what to try, one sentence each. gatekeep's
    -- words, composed from what the worker recorded (worker.diagnose), never
    -- the agent's. '' for a run that did not fail, or failed before this.
    fail_reason TEXT NOT NULL DEFAULT '',
    fail_fix    TEXT NOT NULL DEFAULT '',
    -- 'card' is a run from the board: a worktree, a branch, a commit, a card
    -- to land. 'task' is an automation's standalone prompt — no card, often no
    -- repository, judged by what it answers rather than what it left behind.
    -- 'card' is the default because every row that predates this column was
    -- one, and because only an automation may open a 'task' (rule 28).
    kind        TEXT NOT NULL DEFAULT 'card'
);

CREATE TABLE IF NOT EXISTS run_events (
    id      INTEGER PRIMARY KEY,
    run_id  INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    ts      TEXT NOT NULL,
    kind    TEXT NOT NULL DEFAULT 'log',
    message TEXT NOT NULL
);

-- A run asking a person whether one tool call may go ahead. Opened by the
-- relay, answered by the owner (allow on the web, deny anywhere), or closed
-- as denied when nobody answered in time or the run ended first.
CREATE TABLE IF NOT EXISTS run_prompts (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    tool_name   TEXT NOT NULL,
    input       TEXT NOT NULL DEFAULT '',        -- the call's input, as JSON text
    decision    TEXT NOT NULL DEFAULT '',        -- '' open | allow | deny
    message     TEXT NOT NULL DEFAULT '',        -- why, when denied
    answered_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    answered_at TEXT,
    via         TEXT NOT NULL DEFAULT '',        -- '' web | telegram | auto
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prompts_run ON run_prompts(run_id, id);

-- Every write that reaches a repo lands here, whoever made it.
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    actor_kind TEXT NOT NULL,
    actor_id   INTEGER,
    actor_name TEXT NOT NULL DEFAULT '',
    repo_id    INTEGER REFERENCES repos(id) ON DELETE SET NULL,
    action     TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT ''
);

-- ---- kanban ---------------------------------------------------------------
-- The board is where local work with a coding agent actually gets planned.
-- A card is the unit of work; moving one into a column with role='ready' is
-- what hands it to an agent.

CREATE TABLE IF NOT EXISTS boards (
    id         INTEGER PRIMARY KEY,
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    name       TEXT NOT NULL DEFAULT 'Development',
    created_at TEXT NOT NULL,
    -- The pipeline: which agent each stage runs. Human-set, never by a scope.
    spec_agent_id      INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    implement_agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    review_agent_id    INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    -- The builders a plan's size picks instead of implement_agent_id. Empty
    -- falls back to it; medium always uses it.
    implement_small_agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    implement_large_agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    -- The last hop before a pull opens, on a repository with a start command:
    -- boots the head and calls its routes. Empty skips it.
    endpoints_agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    UNIQUE (repo_id, name)
);

CREATE TABLE IF NOT EXISTS board_columns (
    id         INTEGER PRIMARY KEY,
    board_id   INTEGER NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    -- role drives automation, name is just a label:
    --   backlog | ready (agent pickup queue) | doing | review | done
    role       TEXT NOT NULL DEFAULT 'plain',
    wip_limit  INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cards (
    id          INTEGER PRIMARY KEY,
    board_id    INTEGER NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    column_id   INTEGER NOT NULL REFERENCES board_columns(id) ON DELETE CASCADE,
    number      INTEGER NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    -- REAL so a card can be dropped between two others without renumbering.
    position    REAL NOT NULL DEFAULT 0,
    agent_id    INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    issue_id    INTEGER REFERENCES issues(id) ON DELETE SET NULL,
    run_id      INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
    pull_number INTEGER,
    branch      TEXT NOT NULL DEFAULT '',
    author_kind TEXT NOT NULL DEFAULT 'user',
    author_name TEXT NOT NULL DEFAULT '',
    -- Runs this card has been handed by automation rather than by a person.
    -- Capped, and reset whenever a human touches the card: the cap is what
    -- stops a misconfigured board from looping a card forever.
    auto_runs   INTEGER NOT NULL DEFAULT 0,
    -- The last stage this card was sent to: '' | spec | implement | review.
    -- Written by gatekeep from what a run did, never edited by hand.
    stage       TEXT NOT NULL DEFAULT '',
    -- How big the newest plan said the build is: '' | small | medium | large.
    -- Written by gatekeep when a spec lands, and it picks the implement agent.
    size        TEXT NOT NULL DEFAULT '',
    -- Why the newest plan was not built on its own: '' | questions | done-when.
    -- Written by gatekeep when a spec lands; a person's Build ignores it.
    plan_gap    TEXT NOT NULL DEFAULT '',
    -- What this card's runs may cost together, 0 = no cap. The repository's
    -- monthly budget bounds the month; this bounds one card that will not
    -- converge. Human-only to set, like every budget.
    budget_usd  REAL NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    -- Another card on the same board this one waits for. Dispatch is refused
    -- until the blocker's column has the done role; nothing else reads it.
    blocked_by  INTEGER REFERENCES cards(id) ON DELETE SET NULL,
    UNIQUE (board_id, number)
);

-- ---- checks ----------------------------------------------------------------
-- One row per check gatekeep ran, bound to the commit it judged. "The check
-- passed on this head" is a query here, never prose copied into a pull body
-- that goes stale the moment anyone pushes. `batch` groups the checks one
-- worktree ran together (a run's, or a queued job's); readiness reads the
-- newest batch on a head and asks whether every row in it passed.
CREATE TABLE IF NOT EXISTS checks (
    id          INTEGER PRIMARY KEY,
    repo_id     INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    pull_id     INTEGER REFERENCES pulls(id) ON DELETE SET NULL,
    run_id      INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
    -- verify: the repository's own command. check: a named check from the
    -- checks file. boot: an app's boot check. endpoints: the endpoint agent.
    kind        TEXT NOT NULL DEFAULT 'verify',
    name        TEXT NOT NULL DEFAULT 'verify',
    batch       TEXT NOT NULL DEFAULT '',
    head_sha    TEXT NOT NULL DEFAULT '',
    base_sha    TEXT NOT NULL DEFAULT '',
    -- queued | running | passed | failed | timeout | error
    status      TEXT NOT NULL DEFAULT 'queued',
    exit_code   INTEGER,
    -- What a queued check runs, copied from the base branch's checks file or
    -- the saved verify command when it was queued. Never on the way out.
    command     TEXT NOT NULL DEFAULT '',
    timeout     INTEGER NOT NULL DEFAULT 0,
    -- What the command printed, head and tail, capped. Owner-only on the way
    -- out, like the command that produced it.
    output      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_checks_head ON checks(repo_id, head_sha, id DESC);
CREATE INDEX IF NOT EXISTS idx_checks_run  ON checks(run_id);

-- What a change could break, decided once per (pull, head) from the paths it
-- touches under the base branch's policy (risk.py). Looked up by that pair; a
-- new commit has no row and reads as unclassified. Not readiness.
CREATE TABLE IF NOT EXISTS risk_decisions (
    id             INTEGER PRIMARY KEY,
    repo_id        INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    pull_id        INTEGER NOT NULL REFERENCES pulls(id) ON DELETE CASCADE,
    head_sha       TEXT NOT NULL,
    base_sha       TEXT NOT NULL DEFAULT '',
    -- low | medium | high | unclassified
    level          TEXT NOT NULL,
    -- The blob SHA of the policy file on the base, or 'builtin-1'.
    policy_version TEXT NOT NULL DEFAULT '',
    reasons        TEXT NOT NULL DEFAULT '[]',      -- JSON list of sentences
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_risk_pull ON risk_decisions(pull_id, head_sha, id DESC);

-- One row per finding a review wrote in its fixed shape
-- (`- [lens] severity path:line text`), keyed on the review run and the head
-- it judged. A 'block' on the current head is an unresolved finding for
-- readiness until a later review of a newer head does not repeat it.
CREATE TABLE IF NOT EXISTS review_findings (
    id         INTEGER PRIMARY KEY,
    run_id     INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    card_id    INTEGER REFERENCES cards(id) ON DELETE SET NULL,
    head_sha   TEXT NOT NULL DEFAULT '',
    lens       TEXT NOT NULL,                       -- pipeline.LENSES
    severity   TEXT NOT NULL,                       -- block | note
    path       TEXT NOT NULL DEFAULT '',
    line       INTEGER,
    text       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_findings_head ON review_findings(repo_id, head_sha, id);

-- The merge gate's answer (mergegate.py), one row per evaluation that
-- changed anything, including dry runs. With the audit row a merge writes,
-- this is the trail: what was decided, on which head and base, under which
-- mode and policy, from which readiness. merge_sha is set only by a live
-- merge the gate made.
CREATE TABLE IF NOT EXISTS merge_decisions (
    id             INTEGER PRIMARY KEY,
    repo_id        INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    pull_id        INTEGER NOT NULL REFERENCES pulls(id) ON DELETE CASCADE,
    head_sha       TEXT NOT NULL,
    base_sha       TEXT NOT NULL,
    mode           TEXT NOT NULL,                  -- dry_run | live
    risk_level     TEXT NOT NULL,
    policy_version TEXT NOT NULL DEFAULT '',
    readiness      TEXT NOT NULL DEFAULT '{}',     -- JSON of the five booleans
    decision       TEXT NOT NULL,                  -- merge | hold | human
    reasons        TEXT NOT NULL DEFAULT '[]',
    merge_sha      TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_merge_decisions_pull ON merge_decisions(pull_id, id DESC);

-- ---- preview ---------------------------------------------------------------
-- One running checkout of a ref, started by a person so they can look at the
-- app. Unlike a run it produces nothing: the worktree is detached and is
-- thrown away, and the row is history of what was looked at, not of work done.

CREATE TABLE IF NOT EXISTS previews (
    id         INTEGER PRIMARY KEY,
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    ref        TEXT NOT NULL,
    sha        TEXT NOT NULL DEFAULT '',
    port       INTEGER NOT NULL,
    pid        INTEGER,
    -- starting | running | stopped | failed | exited
    status     TEXT NOT NULL DEFAULT 'starting',
    -- What this turned out to be, decided by watching it rather than by asking.
    -- pending until it either opens a port (web) or does not (cli). A CLI that
    -- exits 0 has succeeded; reporting that as a failed web server was the bug
    -- this column exists to fix.
    kind       TEXT NOT NULL DEFAULT 'pending',
    detail     TEXT NOT NULL DEFAULT '',
    worktree   TEXT NOT NULL DEFAULT '',
    log_path   TEXT NOT NULL DEFAULT '',
    exit_code  INTEGER,
    -- Ran under bwrap: no repo store, no home, no other previews.
    sandboxed  INTEGER NOT NULL DEFAULT 0,
    -- The process's start time from /proc, which with the pid identifies it
    -- past any recycling. Liveness is judged on this, not on where its cwd is.
    start_time INTEGER,
    started_by INTEGER REFERENCES users(id) ON DELETE SET NULL,

    started_by_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    ready_at   TEXT,
    -- Bumped by proxy traffic only. Polling the API deliberately does not count,
    -- or the idle timeout would measure nothing but the UI being open.
    last_seen  TEXT NOT NULL,
    stopped_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_previews_repo ON previews(repo_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_previews_live ON previews(status);

-- ---- deploy ----------------------------------------------------------------
-- One repository's default branch, running, reachable by every device on the
-- tailnet. One row per repo, long-lived, brought back after a reboot: the
-- opposite of a preview, which is reaped. The checkout is still detached and
-- is replaced, never updated, at every redeploy.
CREATE TABLE IF NOT EXISTS deployments (
    id          INTEGER PRIMARY KEY,
    repo_id     INTEGER NOT NULL UNIQUE REFERENCES repos(id) ON DELETE CASCADE,
    enabled     INTEGER NOT NULL DEFAULT 0,
    -- off | starting | running | failed. 'failed' only when nothing is serving:
    -- a redeploy that does not boot leaves the previous commit up and says so
    -- in detail.
    status      TEXT NOT NULL DEFAULT 'off',
    detail      TEXT NOT NULL DEFAULT '',
    -- The commit the live process was built from.
    sha         TEXT NOT NULL DEFAULT '',
    -- The last head that failed to build or boot, and how many times. Past
    -- DEPLOY_RESTARTS the deployer waits for the branch to move.
    failed_sha  TEXT NOT NULL DEFAULT '',
    attempts    INTEGER NOT NULL DEFAULT 0,
    -- Loopback port, new per generation; HTTPS port on the tailnet, fixed for
    -- the row's life so the address stays put.
    port        INTEGER,
    tsport      INTEGER,
    url         TEXT NOT NULL DEFAULT '',
    pid         INTEGER,
    start_time  INTEGER,
    -- Names the worktree; the old and the new generation coexist during a swap.
    generation  INTEGER NOT NULL DEFAULT 0,
    worktree    TEXT NOT NULL DEFAULT '',
    log_path    TEXT NOT NULL DEFAULT '',
    enabled_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    ready_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_deployments_enabled ON deployments(enabled);

-- An app's secrets, set by its owner and handed to its preview and its
-- deployment as environment variables. Write-only through the API: a read
-- returns the names. Never given to an agent run, a setup or a check.
CREATE TABLE IF NOT EXISTS app_env (
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (repo_id, name)
);

-- ---- connectors -----------------------------------------------------------
-- A person's credential for something outside gatekeep: a mailbox, a URL
-- with a token, one of their own repositories. `config` holds nothing
-- secret; `secret` is sealed by vault.py under the server key, and its one
-- reader is connectors.secret_of, at the moment gatekeep makes the call.
-- Never handed to a run, an app or the phone (rule 34).
CREATE TABLE IF NOT EXISTS connectors (
    id            INTEGER PRIMARY KEY,
    owner_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,
    name          TEXT NOT NULL,
    config        TEXT NOT NULL DEFAULT '{}',
    secret        BLOB,
    tools         TEXT NOT NULL DEFAULT '[]',
    allowed_tools TEXT NOT NULL DEFAULT '[]',
    last_error    TEXT NOT NULL DEFAULT '',
    tested_at     TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_connectors_owner ON connectors(owner_id);

-- One Microsoft device-code sign-in in flight per connector. The device code
-- is sealed like a secret: with the client id it polls for the token.
CREATE TABLE IF NOT EXISTS connector_oauth (
    connector_id INTEGER PRIMARY KEY REFERENCES connectors(id) ON DELETE CASCADE,
    device_code  BLOB NOT NULL,
    interval_s   INTEGER NOT NULL DEFAULT 5,
    expires_at   TEXT NOT NULL,
    polled_at    TEXT,
    created_at   TEXT NOT NULL
);

-- ---- conversations ---------------------------------------------------------
-- Asking about a repository rather than handing it work. A run is one shot with
-- a branch to show for it; a conversation is a back-and-forth that produces
-- prose. Both drive the same CLI under the same role policy, and the split is
-- deliberate: run_events is a log of what an agent did, and reducing a
-- conversation to one would lose whose turn each message was.

CREATE TABLE IF NOT EXISTS conversations (
    id         INTEGER PRIMARY KEY,
    repo_id    INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    number     INTEGER NOT NULL,
    -- ask (a question about the repo) | plan (setting a new one up)
    kind       TEXT NOT NULL DEFAULT 'ask',
    title      TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',     -- open | closed
    role_id    INTEGER REFERENCES agent_roles(id) ON DELETE SET NULL,
    -- Snapshotted at the first turn, same contract as agent_runs.run_policy:
    -- editing the role later must not rewrite what this conversation was
    -- allowed to do.
    run_policy TEXT NOT NULL DEFAULT '',
    -- Running total across every turn. The per-turn ceiling is the role's; this
    -- is what stops an afternoon of follow-ups from being unbounded.
    cost_usd   REAL NOT NULL DEFAULT 0,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (repo_id, number)
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id              INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    author_kind     TEXT NOT NULL DEFAULT 'user',   -- user | agent
    author_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author_name     TEXT NOT NULL DEFAULT '',
    body            TEXT NOT NULL DEFAULT '',
    -- An agent's row is inserted empty and answered by a background thread, so
    -- the page has something to show while it thinks. pending | done | failed
    state           TEXT NOT NULL DEFAULT 'done',
    detail          TEXT NOT NULL DEFAULT '',
    cost_usd        REAL,
    num_turns       INTEGER,
    duration_ms     INTEGER,
    -- A plan conversation's proposal, as the JSON the agent emitted. Kept on
    -- the message that proposed it rather than in a table of its own: it is
    -- part of what was said, and superseding one is just a later message.
    proposal        TEXT NOT NULL DEFAULT '',
    -- '' none | open | applied | superseded. Only the newest open proposal in
    -- a conversation can be applied, so an old block cannot be approved after
    -- the asker has already talked the agent out of it.
    proposal_state  TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    UNIQUE (conversation_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_conv_repo ON conversations(repo_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_conv_msgs ON conversation_messages(conversation_id, seq);

-- ---- notify ----------------------------------------------------------------
-- A message to a phone when a run needs a person. The bot is the instance's,
-- set once by an admin; the link to a phone is each account's own.

-- Instance-wide settings an admin sets in the app rather than the environment.
-- The Telegram bot token lives here, write-only through the API.
CREATE TABLE IF NOT EXISTS server_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_notify (
    user_id          INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    -- Comma-joined subset of notify.EVENTS this account wants to hear about.
    events           TEXT NOT NULL DEFAULT 'approval,review,failed,merged',
    telegram_chat_id INTEGER,
    -- Who may press a button: the Telegram account that pressed Start, and no
    -- other. Checked on every callback, not just at link time.
    telegram_user_id INTEGER,
    telegram_name    TEXT NOT NULL DEFAULT '',
    linked_at        TEXT,
    link_code        TEXT,
    link_expires_at  TEXT,
    updated_at       TEXT NOT NULL
);

-- The account's PIN: the second factor a signed-in session has to produce for
-- the actions that spend money or hand out authority, on the web and on the
-- phone alike. Same hashing as a password; '' means none is set. It began
-- life as three columns on user_notify, which _migrate copies across once.
CREATE TABLE IF NOT EXISTS user_pin (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    pin_hash   TEXT NOT NULL DEFAULT '',
    failures   INTEGER NOT NULL DEFAULT 0,
    locked     INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

-- The outbox. A run's state change writes a row in the same transaction and a
-- background thread delivers it, so a slow or absent Telegram never holds up
-- the worker, and a rolled-back change sends nothing.
CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    run_id     INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
    event      TEXT NOT NULL,
    -- message: a new one. edit: rewrite an earlier one, once it has been
    -- decided, so the buttons go away everywhere the message was seen.
    kind       TEXT NOT NULL DEFAULT 'message',
    text       TEXT NOT NULL,
    url        TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'pending',    -- pending | sent | failed
    attempts   INTEGER NOT NULL DEFAULT 0,
    next_at    TEXT NOT NULL,
    error      TEXT NOT NULL DEFAULT '',
    chat_id    INTEGER,
    message_id INTEGER,
    edit_of    INTEGER REFERENCES notifications(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    sent_at    TEXT
);

-- One button press. The token is what the button carries; it is single-use,
-- expires, and is only honoured from the Telegram account the row's user
-- linked. An Approve that has been tapped parks here until its PIN arrives.
CREATE TABLE IF NOT EXISTS notify_actions (
    id                INTEGER PRIMARY KEY,
    token             TEXT NOT NULL UNIQUE,
    notification_id   INTEGER NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
    user_id           INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    run_id            INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    action            TEXT NOT NULL,               -- approve | deny | refuse
    -- Set for a 'refuse' button: the tool prompt it denies.
    prompt_id         INTEGER REFERENCES run_prompts(id) ON DELETE CASCADE,
    expires_at        TEXT NOT NULL,
    used_at           TEXT,
    pin_expires_at    TEXT,
    prompt_message_id INTEGER,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notify_pending ON notifications(status, next_at);
CREATE INDEX IF NOT EXISTS idx_notify_run ON notifications(run_id);
CREATE INDEX IF NOT EXISTS idx_notify_actions_run ON notify_actions(run_id);

-- A standing instruction, fired on a trigger its owner chose: "send me a
-- progress report every morning". In 'task' mode it is a prompt and nothing
-- else — one run, an answer, no issue and no card. In 'card' mode a
-- background thread fires it like a person pressing Dispatch, so everything
-- downstream — the run, the review hop, the pull — is the same card the board
-- already knows how to move. repo_id is nullable, and for a 'task' it is
-- optional entirely: an automation adopted from Community Tools arrives with
-- none, disabled, until its new owner picks a repository and an agent of
-- their own (the same closed-on-arrival stance roles.close_role takes,
-- rule 16).
CREATE TABLE IF NOT EXISTS automations (
    id           INTEGER PRIMARY KEY,
    owner_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    repo_id      INTEGER REFERENCES repos(id) ON DELETE SET NULL,
    name         TEXT NOT NULL,
    task         TEXT NOT NULL,
    -- 'task' runs the prompt on its own; 'card' files an issue, puts a card on
    -- the board and sends it to `stage`. 'card' is the default because every
    -- row that predates this column was one.
    mode         TEXT NOT NULL DEFAULT 'card',
    -- Whose agent a 'task' run spends: its model, its role, its budget. NULL
    -- until a person picks one, and never carried across an adoption — an
    -- agent belongs to the account that made it.
    agent_id     INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    -- What a 'task' run may do with repo_id: 'none' (it never sees it),
    -- 'read' (a detached checkout, nothing kept), 'write' (a branch of its
    -- own). A ceiling on the role's write scope, never a grant — a role that
    -- may write nothing still writes nothing under 'write'.
    access       TEXT NOT NULL DEFAULT 'none',
    stage        TEXT NOT NULL DEFAULT 'implement',
    -- 'daily' fires on a clock, 'event' on something happening in repo_id,
    -- 'manual' never fires on its own. 'daily' is the default because every
    -- row that predates this column was a clock schedule.
    trigger_kind  TEXT NOT NULL DEFAULT 'daily',
    trigger_event TEXT NOT NULL DEFAULT '',
    -- UTC HH:MM this fires at, once a day. Only meaningful for trigger_kind='daily'.
    run_time     TEXT NOT NULL DEFAULT '09:00',
    enabled      INTEGER NOT NULL DEFAULT 1,
    published    INTEGER NOT NULL DEFAULT 0,
    topics       TEXT NOT NULL DEFAULT '',
    -- Provenance only, never a live link: the automation this was adopted
    -- from. The author may edit or delist theirs afterwards and this is
    -- untouched, same as agent_roles.
    origin_id    INTEGER REFERENCES automations(id) ON DELETE SET NULL,
    last_run_at  TEXT,
    -- The last run a 'task' automation opened, for the link on the page.
    last_run_id  INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
    next_run_at  TEXT,
    -- The highest audit_log id this event-triggered automation has already
    -- considered, so a burst of matching rows fires it once, not once per row.
    last_event_id INTEGER,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automations_owner ON automations(owner_id);
CREATE INDEX IF NOT EXISTS idx_automations_due ON automations(enabled, next_run_at);

CREATE INDEX IF NOT EXISTS idx_issues_repo   ON issues(repo_id, state);
CREATE INDEX IF NOT EXISTS idx_pulls_repo    ON pulls(repo_id, state);
CREATE INDEX IF NOT EXISTS idx_runs_agent    ON agent_runs(agent_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_run    ON run_events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_repo    ON audit_log(repo_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_cards_col     ON cards(column_id, position);
CREATE INDEX IF NOT EXISTS idx_cols_board    ON board_columns(board_id, position);
"""


def setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    """One instance-wide value from server_settings; '' when never set."""
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """INSERT INTO server_settings (key, value, updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                         updated_at=excluded.updated_at""",
        (key, value, now()))


def connect() -> sqlite3.Connection:
    # check_same_thread=False: FastAPI resolves sync deps in a worker thread while
    # async endpoints run on the loop thread. One connection per request, never
    # shared concurrently, so this stays safe.
    conn = sqlite3.connect(config.DB_PATH, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def cursor() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency — always `Depends(get_db, scope="function")`.

    The scope matters: with FastAPI's default the code after `yield` runs
    *after* the response has gone out, so the commit below would trail the
    reply and a client acting on it at once — sign in, then fetch /api/me —
    could miss the row it was just told about. "function" ends the dependency
    when the handler returns, before anything is sent.
    """
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# Columns added after the first release. SQLite can only ADD COLUMN, which is
# all we have needed so far — applied every boot, cheap and idempotent.
MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("agent_runs", "card_id", "INTEGER REFERENCES cards(id) ON DELETE SET NULL"),
    ("agent_runs", "worktree", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "exit_code", "INTEGER"),
    ("audit_log", "owner_id", "INTEGER"),
    ("repos", "verify_cmd", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "verify_status", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "verify_exit_code", "INTEGER"),
    ("agents", "role_id", "INTEGER REFERENCES agent_roles(id) ON DELETE SET NULL"),
    ("agent_runs", "role_id", "INTEGER REFERENCES agent_roles(id) ON DELETE SET NULL"),
    ("agent_runs", "run_policy", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "cost_usd", "REAL"),
    ("agent_runs", "num_turns", "INTEGER"),
    ("agent_runs", "input_tokens", "INTEGER"),
    ("agent_runs", "output_tokens", "INTEGER"),
    ("agent_runs", "duration_ms", "INTEGER"),
    ("board_columns", "agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("board_columns", "auto_dispatch", "INTEGER NOT NULL DEFAULT 0"),
    ("board_columns", "on_success_column_id",
     "INTEGER REFERENCES board_columns(id) ON DELETE SET NULL"),
    ("cards", "auto_runs", "INTEGER NOT NULL DEFAULT 0"),
    ("board_columns", "open_pull", "INTEGER NOT NULL DEFAULT 0"),
    ("repos", "preview_cmd", "TEXT NOT NULL DEFAULT ''"),
    ("previews", "kind", "TEXT NOT NULL DEFAULT 'pending'"),
    ("users", "disabled", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "must_change_password", "INTEGER NOT NULL DEFAULT 0"),
    ("repos", "published", "INTEGER NOT NULL DEFAULT 0"),
    ("repos", "topics", "TEXT NOT NULL DEFAULT ''"),
    ("previews", "sandboxed", "INTEGER NOT NULL DEFAULT 0"),
    ("previews", "start_time", "INTEGER"),
    ("agent_roles", "published", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_roles", "topics", "TEXT NOT NULL DEFAULT ''"),
    ("agents", "published", "INTEGER NOT NULL DEFAULT 0"),
    ("agents", "topics", "TEXT NOT NULL DEFAULT ''"),
    ("conversation_messages", "proposal", "TEXT NOT NULL DEFAULT ''"),
    ("conversation_messages", "proposal_state", "TEXT NOT NULL DEFAULT ''"),
    ("users", "os_user", "TEXT"),
    ("boards", "spec_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("boards", "implement_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("boards", "review_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("cards", "stage", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "stage", "TEXT NOT NULL DEFAULT ''"),
    ("pulls", "merge_method", "TEXT NOT NULL DEFAULT ''"),
    ("pulls", "merge_sha", "TEXT NOT NULL DEFAULT ''"),
    ("repos", "agent_notes", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "cache_read_tokens", "INTEGER"),
    ("agent_runs", "cache_write_tokens", "INTEGER"),
    ("agent_runs", "commit_sha", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "transcript_path", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "priority", "INTEGER NOT NULL DEFAULT 0"),
    ("cards", "blocked_by", "INTEGER REFERENCES cards(id) ON DELETE SET NULL"),
    ("cards", "size", "TEXT NOT NULL DEFAULT ''"),
    ("cards", "plan_gap", "TEXT NOT NULL DEFAULT ''"),
    ("boards", "implement_small_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("boards", "implement_large_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("repos", "setup_cmd", "TEXT NOT NULL DEFAULT ''"),
    ("repos", "budget_usd_month", "REAL NOT NULL DEFAULT 0"),
    ("agent_runs", "relay_token", "TEXT NOT NULL DEFAULT ''"),
    ("notify_actions", "prompt_id", "INTEGER REFERENCES run_prompts(id) ON DELETE CASCADE"),
    ("repos", "setup_published", "INTEGER NOT NULL DEFAULT 0"),
    ("repos", "setup_topics", "TEXT NOT NULL DEFAULT ''"),
    ("repos", "auto_approve", "INTEGER NOT NULL DEFAULT 0"),
    ("repos", "auto_mode", "INTEGER NOT NULL DEFAULT 0"),
    ("repos", "auto_loop", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_runs", "fail_reason", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "fail_fix", "TEXT NOT NULL DEFAULT ''"),
    ("automations", "trigger_kind", "TEXT NOT NULL DEFAULT 'daily'"),
    ("automations", "trigger_event", "TEXT NOT NULL DEFAULT ''"),
    ("automations", "last_event_id", "INTEGER"),
    ("automations", "mode", "TEXT NOT NULL DEFAULT 'card'"),
    ("automations", "agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("automations", "access", "TEXT NOT NULL DEFAULT 'none'"),
    ("automations", "last_run_id", "INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL"),
    ("agent_runs", "kind", "TEXT NOT NULL DEFAULT 'card'"),
    ("agent_runs", "head_sha", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "fallback_model", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "advisor", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "autocompact", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "prompt_mode", "TEXT NOT NULL DEFAULT 'append'"),
    ("agent_roles", "exclude_dynamic_prompt", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_roles", "permission_mode", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "permission_prompts", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "allow_subagents", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_roles", "subagents", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "subagent_prompt", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "forward_subagent_text", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_roles", "json_schema", "TEXT NOT NULL DEFAULT ''"),
    ("agent_roles", "include_hook_events", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_roles", "no_session_persistence", "INTEGER NOT NULL DEFAULT 0"),
    ("agents", "options", "TEXT NOT NULL DEFAULT ''"),
    ("repos", "is_app", "INTEGER NOT NULL DEFAULT 0"),
    ("cards", "budget_usd", "REAL NOT NULL DEFAULT 0"),
    ("checks", "command", "TEXT NOT NULL DEFAULT ''"),
    ("checks", "timeout", "INTEGER NOT NULL DEFAULT 0"),
    ("boards", "endpoints_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL"),
    ("repos", "auto_merge", "INTEGER NOT NULL DEFAULT 0"),
)

# Indexes over migrated columns. They cannot live in SCHEMA, which runs before
# the migration has added the column on an existing database.
POST_MIGRATION = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_os_user
    ON users(os_user) WHERE os_user IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_automations_trigger
    ON automations(enabled, trigger_kind);
"""





def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, decl in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            if (table, column) == ("audit_log", "owner_id"):
                # Rows written before the feed was scoped: recover the owner
                # from the repo the event touched.
                conn.execute(
                    """UPDATE audit_log SET owner_id =
                         (SELECT owner_id FROM repos WHERE repos.id = audit_log.repo_id)
                       WHERE repo_id IS NOT NULL""")
    # The PIN used to live on the phone row. A database from then still has the
    # columns; a fresh one never will. OR IGNORE keeps this a one-time copy: once
    # an account has its own row — set, changed or cleared since — the old
    # columns are never consulted again.
    notify_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_notify)")}
    if "pin_hash" in notify_cols:
        conn.execute(
            """INSERT OR IGNORE INTO user_pin (user_id, pin_hash, failures, locked, updated_at)
               SELECT user_id, pin_hash, pin_failures, pin_locked, updated_at
               FROM user_notify WHERE pin_hash != '' OR pin_locked = 1""")


LEGACY_DB_NAME = "gitit.db"


def adopt_legacy_db() -> bool:
    """Pick up a database written under the old name instead of starting empty.

    The default file name changed with the rename. Without this, the first boot
    after updating an existing install would come up with a fresh database and
    every repo, card and account apparently gone. Only fires when the new file
    is absent and the old one sits beside it, and moves the WAL and SHM
    sidecars with it so no committed page is left in the old journal. Returns
    whether it did anything, for the boot log.
    """
    if config.DB_PATH.exists():
        return False
    legacy = config.DB_PATH.with_name(LEGACY_DB_NAME)
    if not legacy.exists():
        return False
    for suffix in ("", "-wal", "-shm"):
        src = legacy.with_name(legacy.name + suffix)
        if src.exists():
            src.rename(config.DB_PATH.with_name(config.DB_PATH.name + suffix))
    return True


def init_db() -> None:
    from . import vault

    config.ensure_dirs()
    # The connector key exists before the first row could need it, and a key
    # another account can read stops the boot rather than the first connector.
    vault.load_key()
    if adopt_legacy_db():
        log.info("adopted %s as %s", LEGACY_DB_NAME, config.DB_PATH.name)
    with cursor() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.executescript(POST_MIGRATION)


def retry_on_conflict(fn, attempts: int = 5):
    """Retry a handler that lost a race on a per-repo counter.

    Issue and pull numbers come from `MAX(number) + 1` over two tables, which
    two simultaneous writers can read identically before either inserts. The
    loser hits UNIQUE and simply tries again with a fresh maximum. A constraint
    failure does not abort the surrounding transaction in SQLite, so the retry
    reuses the same connection.
    """
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        for attempt in range(attempts):
            try:
                return fn(*args, **kwargs)
            except sqlite3.IntegrityError:
                if attempt == attempts - 1:
                    raise
        raise AssertionError("unreachable")

    return wrapper
