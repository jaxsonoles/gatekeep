# gatekeep — repo rules

A local git forge for developing with coding agents: **issues and a kanban
board** to plan on, **agents as first-class accounts**, and a **worker** that
executes a card by driving Claude Code in a disposable worktree, stage by stage.

Read this before editing. `~/.claude/CLAUDE.md` still applies; this file wins
where they disagree.

## Stack

- **Backend** — FastAPI + SQLite (WAL), Python 3.13 in `backend/.venv`.
  No ORM. Plain `sqlite3`, one connection per request, `conn.row_factory = Row`.
- **Frontend** — React 18 + Vite 5 + TypeScript, `react-router-dom` v6.
  No state library, no component library, no CSS framework.
- **git** — shelled out to, never reimplemented. Repos on disk are ordinary bare
  repos.
- `uv` is at `~/.local/bin/uv` and is not on the default PATH in scripts.

## The model

Everything hangs off a card, and a card is an issue's shadow on the board.

```
issue --> card --send to a stage--> run --worker--> worktree --> commit on the run's branch
            |                        |                              |
            └── board                └── run_events (live log)      └── advance_card, by stage:
                                                                        spec      -> issue comment, then implement
                                                                        implement -> review run (or a pull)
                                                                        review    -> pull on approve, else Backlog
```

- **Board** — one per repo, created lazily on first read. Columns carry a
  `role` (`backlog`/`ready`/`doing`/`review`/`done`); the *name* is cosmetic,
  the **role is what gatekeep moves cards by**. Never key behaviour off a
  column name. The board's only settings are the three stage agents and the
  two sized builders.
- **Card** — the unit of work. `position` is a REAL so a card can be dropped
  between two others without renumbering the column. `stage` is the last stage
  it was sent to, written by gatekeep from what a run did, never edited by hand;
  `size` is what the newest plan said the build is, written the same way.
- **Run** — one execution. Immutable history in `run_events`.
- **Check** — one row per check gatekeep ran (`checks.py`), bound to the
  head SHA it judged and grouped in a batch with the checks that ran beside
  it. The run's own `verify_status` stays, because rule 22 reads it to decide
  a retry; everything that asks "did this commit pass" reads the rows. A pull
  reads the newest batch on its tip as it is now (`checks.pull_state`): a
  tip with no rows is not checked, and one the branch or base moved past is
  stale. Neither is passed. `pipeline.evidence` is the run's bundle, read the
  same way, and the pull body links it rather than pasting a verdict.
  What runs is `checks.plan`: `.gatekeep/checks.toml` read from the **base**
  branch (rule 31), else the saved `verify_cmd`, then an app's boot check.
  A push that moves an open pull's head or base queues one batch on the new
  (head, base) pair (`checks.after_push`, from the git endpoint and from
  `merge_pull_row`); the worker claims it after every waiting run
  (`checks.claim_batch`, `worker.execute_batch`) and runs it in a detached
  worktree with no CLI, no commit and no branch.
- **Actor** — a user or an agent. Both flow through the same struct so every
  write path can attribute itself without special-casing.

Where a run's context lives, and nowhere else: `CLAUDE.md` for rules (root
and per directory, the CLI's own per-path mechanism), `docs/` for what a
plan cites, `repos.agent_notes` for what the owner wants every run told,
fenced, and a role for what a kind of run must do. A card's own cap is
`cards.budget_usd`, summed over its runs and refused at dispatch like the
month's (`pipeline.check_card_budget`).

## Hard rules

1. **Never widen what an agent can do without a human.** Minting tokens,
   creating agents, deleting repos, and approving runs are `require_human`.
   If you add an endpoint that grants authority, it gets `require_human` too.
2. **Every write path calls `audit()`.** It takes the `Actor`, so attribution is
   automatic. An unaudited write is a bug.
3. **New agent capability = new scope.** Add it to `ALL_SCOPES` and gate it with
   `check_write(repo, actor, "the:scope")`. Don't widen an existing scope's
   meaning.
4. **A private repo 404s, it never 403s**, to anyone who can't read it. Do not
   leak existence through a status code.
5. **Subscription auth only — never an API key.** The worker strips
   `ANTHROPIC_*` from the environment before starting the CLI. That list is
   `worker.BANNED_ENV`; it exists on purpose, and there is a test on it.
6. **The worker only ever writes the run's own branch.** No default-branch
   writes, no force pushes, no reaching outside the worktree. There is a test
   asserting the default branch is untouched — keep it green.
7. **`acceptEdits`, not `bypassPermissions`.** The worktree being disposable is
   not a reason to loosen the permission mode.
8. **Per-repo counters are allocated inside the INSERT.** Card numbers use a
   subquery so the write lock covers the read; issue and pull numbers use
   `@retry_on_conflict`. Never reintroduce a bare `SELECT MAX(n)+1` followed by
   a separate INSERT — two agents posting at once will collide, and they do.
9. **Schema changes go in `SCHEMA` *and* `MIGRATIONS`.** `SCHEMA` is
   `CREATE TABLE IF NOT EXISTS` for fresh databases; `MIGRATIONS` is the
   idempotent `ADD COLUMN` list for existing ones. Both run every boot.
10. **Destructive git is off-limits.** `gitcmd.delete_repo` refuses paths
    outside the repo store. Keep that check; don't add anything that rewrites
    history on a user's behalf. `preview._under_preview_dir` and
    `deploy._under_deploy_dir` are the same guard on the same reasoning — every
    `rmtree` goes through one of them.
11. **A preview only ever reads.** Its checkout is `--detach`, so it has no
    branch to move; it binds `PREVIEW_HOST` (loopback) and is reached only
    through the proxy, which requires the signed-in owner. Don't give it a
    branch, don't bind it wider, and don't let anything but a human start one.
12. **A preview's referrer wins over gatekeep's own routes.** `/api/…` from inside
    a preview is the *app's* API. Reserving gatekeep's prefixes in
    `attach_preview_referer` would break every previewed app that has one —
    only `/preview/` is reserved, and that is deliberate.
13. **A suggested start command is gatekeep's sentence, never the branch's.**
    `preview.suggest_commands` reads a ref to compose shell a human is one click
    from saving as host execution. Detection reads *facts* — a file exists, a
    manifest has this key, an entry file mentions `--port`. The only repo-derived
    values that reach a command are single tokens matched against `_SAFE_SCRIPT`
    or `_SAFE_MODULE`, and a name that does not fit is **dropped, not escaped**.
    Never interpolate repo text, and never mine the README's run block — it is
    the most tempting signal and the one that hands a branch author a command
    line. There are tests on all three.
14. **Not every preview is a web server.** `preview.kind` is decided by watching
    the command: opens the port -> `web`, exits first -> `cli` and its exit code
    is the verdict, neither but still printing -> `cli` and running. Only silent
    *and* portless is `failed`. Don't widen `failed` back out — a build or a test
    run that exits 0 has succeeded, and calling that a broken server is the bug
    this column was added to fix.
15. **The probe owns a `starting` row.** `sweep()` and `_reconcile()` skip rows
    inside the boot window (`_probe_owns`). They judge liveness from `/proc`,
    which reads "gone" identically for a crash and for a command that finished a
    millisecond ago — so a sweep landing there records `exit_code` NULL and
    throws away the code the probe was about to read.
16. **Anything adopted from the catalog arrives closed.** `roles.close_role` is
    the one door for foreign role text — a pasted subagent file and a role
    copied from Community Tools both go through it — and it forces
    `write_scope='none'` and clears `allowed_tools`. That second one is the
    subtle half: `allowed_tools` *grants* auto-approval, so carrying an author's
    list across lets them decide what your runs never stop to ask about.
    `close_role` also turns subagents off and a replacing system prompt back
    into an appended one. Adopting an agent copies the recipe only: never a
    token, never runs, never spend, its role only if that was published too,
    and of its overrides only `roles.ADOPTABLE_OVERRIDES`. There are tests on
    all of it.

17. **A conversation answers, it never lands.** `chat.py` has no staging or
    commit step, its checkout is `--detach`, and `open_conversation` forces
    `write_scope='none'` onto the snapshot regardless of what the role says —
    the role file is editable and that line is not. Asking is `require_human`
    because a turn spends money, and spend is bounded twice: the role caps one
    answer, `CHAT_MAX_BUDGET_USD` caps the thread. The status brief is composed
    from SQL, never from the model's impression, and everything the repo says
    about itself — including the agent's own earlier replies — is fenced as
    data. There are tests on all of it.

18. **A plan is proposed by an agent and written by gatekeep.** The planner has
    no writing tools; it emits a `gatekeep-plan` block, and `apply_proposal` is
    what commits it — human-only, audited, and the same act `create_repo`
    already performs when it seeds a README. That is why it may write the
    default branch, and *only* for a repository with no commits: one with
    history gets a branch and a pull request. Proposals are refused whole, never
    filtered — a non-doc path, an absolute path, a `..`, or `.claude/**` fails
    the lot. Only the newest open proposal is applicable; talking the planner
    into something else supersedes the previous one. There are tests on each.

19. **A run spends its owner's Claude Code, as its owner.** Under
    `GATEKEEP_AUTH=system` (the default) a gatekeep account *is* a server account,
    signed in through PAM by `hostaccount.verify`. Everything done on an
    account's behalf — a run, an answer, installing or signing in to Claude
    Code — goes through `hostaccount.command`: directly for the account gatekeep
    runs as, `sudo -n -u` for anyone else, always via `hostside.py`, which
    refuses any path outside that account's own `~/.cache/gatekeep`. gatekeep refuses
    to run as root and refuses a non-loopback bind. Work crosses accounts only
    as data — a bundle in, a patch out (`homecopy`) — and gatekeep never runs git
    inside a directory another account controls, because its `.git` is theirs to
    rewrite. Another account's process starts from an empty environment and is
    stopped by closing its stdin, never by a signal gatekeep may not send. A login
    that is not a Claude subscription is refused before a run starts (rule 5).
    Tests never reach real PAM or real sudo: conftest refuses the first and
    points the second at `/bin/false`. There are tests on all of it.

20. **A phone message is a second door to a decision, so it is narrower than
    the first.** `notify.py` sends over Telegram; the bot is admin-set in the
    database, never env, and its token is write-only through the API. Linking
    a phone is `require_human` and not a scope. A button is a random
    single-use token, expiring, honoured only from the Telegram account that
    redeemed the owner's link — every other case answers "Not available" and
    confirms nothing (rule 4's reasoning). Approve asks for the account PIN
    through `pin.check` (rule 21); Deny is one tap. Both, and the web, are
    `runs.decide`: one function, as the same user, audited with
    `via telegram`. Messages are title-level — repo, card, agent, outcome,
    cost — never a diff, a log line, the task body or the agent's words, and
    everything repo-derived is escaped. `emit()` writes an outbox row on the
    caller's connection; the threads in `Notifier` deliver, and the worker
    never waits on Telegram. Tests never reach it: conftest points
    `GATEKEEP_TELEGRAM_API` at a dead port and `tests/faketelegram.py` stands in.
    There are tests on all of it.

21. **The PIN is the account's second factor, and one factor: one secret, one
    guess count, one lock.** `pin.py` owns it (`user_pin`). What spends money
    or hands out authority asks for it on top of the session — approve a run,
    mint a token, delete a repo, flip the worker — by calling `pin.demand`
    *after* its own 404 and ownership checks, so a stranger's run is still a
    404 and never a prompt; `require_pin` is the same thing as a dependency
    for handlers with nothing of their own to check first. Deny, reads and
    everything an agent does never ask, and no scope can reach a PIN. The web
    and the phone share `pin.check`, so a wrong guess anywhere counts
    everywhere and a lock holds on both; `check` commits the count before it
    raises, because the request connection rolls back on the error it is
    about to cause. The first PIN needs only the session; every change or
    removal needs the current PIN or the password (`verify_account_password`
    — PAM under system auth, throttled like the login form), and a locked PIN
    is no proof of anything, so only the password reopens it. `/api/me`
    carries the state, never the hash. The worker switch is `server_settings`
    `worker.enabled`, admin plus PIN, read on every poll; it wins over
    `GATEKEEP_WORKER` once set and never interrupts a run in flight. There are
    tests on all of it (`tests/test_pin.py`).

22. **The pipeline is a fixed shape, and every hop gatekeep makes alone is
    counted or free by rule.** `pipeline.STAGES` is `spec`, `implement`,
    `review`, `endpoints`; a person sends a card to `pipeline.SENDABLE` (the
    first three; the dispatch endpoint refuses `endpoints`, which boots an
    app on this machine and is never a button), and `worker.advance_card`
    opens the next one after a stage lands: implement after a plan, review
    after an implement, endpoints after an approve when the repository has
    a `preview_cmd`, the board names an `endpoints_agent_id` and this head
    has not already passed it (`pipeline.wants_endpoints`). All three
    handoffs are free: once per run that landed, and never after a retry.
    An endpoints run is the head booted by `worker.boot_app` the way
    `smoke.py` boots it, loopback, no secrets, a scratch `APP_DATA_DIR`,
    stopped when the run ends, and the CLI given the relay's second tool,
    `fetch` (`relay.FETCH_TOOL`), which takes a path and reaches that port
    and nothing else; the tool is listed only when the relay has a port.
    Its report ends in `Verdict: pass|fail` (`pipeline.endpoint_verdict`,
    absent or hedged is fail), goes on the issue as `## Endpoints`, and is
    a `checks` row of kind `endpoints` on the head. Pass opens the pull;
    fail, and an app that did not start, send the card back exactly as a
    review that asked for changes. A plan is built only when its
    `## Open questions` section is absent or "None"
    (`pipeline.open_questions`) *and* it has a `## Done when` list
    (`pipeline.spec_done_when`); otherwise it waits in Backlog for a person,
    because a question the agent could not answer is the one thing a plan
    must not guess past, and a plan that cannot say what done means has
    asked one without writing it down. Which of the two held it is
    `cards.plan_gap`, so the page can say. Only the automatic hop refuses: a
    person pressing **Build** on such a card is the decision, and the button
    warns rather than stops. The plan's `## Checks` (`pipeline.spec_checks`)
    are evidence the reviewer reads, never commands gatekeep runs (rule 13);
    the card's check is still the repository's own. A plan also ends with
    `## Size` — `small`, `medium` or `large`, parsed by `pipeline.spec_size`
    like the verdict and '' for anything else — which gatekeep writes on the
    card when the spec lands, and `pipeline.stage_agent` sends a small or
    large implement to the board's `implement_<size>_agent_id` when a person
    named one, else to the default. Only a spec sets it, only implement reads it, and the size is
    the plan's estimate of the build, never a choice of reviewer: a plan can
    only pick between builders a human put under Pipeline. The reviewer's
    role cannot write. A pull opens only on an explicit `Verdict: approve`
    (`pipeline.review_verdict` — hedged, absent or anything else is
    "changes"). By default a rejected card and every non-success go to
    Backlog for a person, never to `ready`, because `ready` means queued.
    With the repo's `auto_loop` on (human-only, `PUT /agent-policy`, the same
    rail as `auto_mode`), `pipeline.auto_dispatch` opens the next run
    instead — a failed stage again, or `implement` after "changes" — and
    every such run counts against `cards.auto_runs`, capped at
    `config.LOOP_PASSES` and reset by any dispatch a person makes. The cap is
    the safety story: a card that cannot converge stops spending and waits.
    What is never retried: a run a person stopped, a spec, a setup command
    that failed, a check that timed out or could not start, the worker
    breaking, and an account that could not answer — a session or usage
    limit, an expired sign-in (`worker.blocked_by_account`), which is not the
    card's failure and whose retry would only reach the same limit three
    seconds later, spending the card's passes on it. That one is also kept
    off the issue: a quota notice is not context for the next agent.
    `worker.hand_back` decides that with `again=`; `advance_card` decides the
    send-back. An implement that changed nothing is not reviewed and not
    retried, and neither is one that left the branch exactly as the last
    review found it (`pipeline.reviewed_tip`) — the reviewer has already
    answered that tree, so asking again is the loop, not a pass at it. A
    review that stopped early after writing its verdict still delivers it:
    `worker.salvage_review` posts it under the review's own heading, because
    a review's words are its product and the next pass reads the thread. Stage agents are set through `PUT /board/pipeline`,
    `require_human` for the same reason automation was: an agent must not
    name itself the reviewer of its own work. What a stage *says* goes on the
    issue as a comment from the agent, and reaches the next stage fenced as
    data; a failed run's cause and fix (`worker.diagnose`, gatekeep's
    sentences, never the agent's) travel the same road, and the reviewer is
    told the check's verdict so it does not re-run the suite. There are tests
    on all of it (`tests/test_pipeline.py`).

23. **The Server agent page reads, and the login never crosses over.** It is
    one hostside op, `claude-inspect`, run as the account (rule 19): the plan's
    usage and profile are fetched *there*, with the token in that account's
    own credentials file, and what comes back is percentages, reset times and
    plan names. No token, no account or org id, and from settings only
    `env` *names* — a value in there may be a secret. The CLI's auth block is
    not passed through; `claudecode.inspect` picks the fields `status` already
    shows. MCP servers come from `claude mcp list`, plugins and marketplaces
    from the registry files, sessions from the account's own transcripts
    (deduplicated on message id, bounded by `CLAUDE_SESSION_DAYS` and by
    bytes). Nothing on the page changes anything; installing and signing in
    stay under Account. Tests point `GATEKEEP_CLAUDE_OAUTH_API` at a dead port
    and stand up a fake for the one test that reads usage.

24. **A tool prompt is one call, answered by a person.** `relay.py` is the
    one MCP server a run is given (`--mcp-config` beside `--strict-mcp-config`,
    named as `--permission-prompt-tool`), shipped as source like `hostside.py`
    and stdlib-only, because it runs as the account. It posts the call to
    `routers/relay.py` with the run's `relay_token` — minted at start, `''` at
    `_finish` — which lets a run ask and read its own answer and nothing else;
    `prompts.decide` is the only way to answer, `require_human`, after the
    run's own 404, audited `run.prompt.*`. Allow is for that call: nothing is
    written to the role or the policy snapshot. No answer in `PROMPT_SECONDS`
    is a deny, and `_finish` closes whatever is still open as denied. The
    phone (rule 20) gets the tool's *name* and a Deny button, never the
    input; allowing means reading the call, on the page. `PROMPT_RELAY=0`
    restores the old answer, which is no. Tests never reach a real CLI: a
    script speaks MCP to the real relay against a loopback server
    (`tests/test_prompts.py`).

    A repo's `auto_mode` is the second setting on the same door: where
    `auto_approve` only settles what `autoapprove.classify` calls safe,
    `ask` (`routers/relay.py`) checks `auto_mode` first and, when it is set,
    settles *every* call through `prompts.auto_allow(..., reason="auto_mode")`
    the same way — no ceiling check, no notification, distinct wording and a
    distinct audit action (`run.prompt.auto_mode`) so a reviewer can tell it
    apart from a safe-list allow. It is human-only, off by default, set only
    through `PUT /agent-policy` alongside the other three policy flags, and
    it does not touch the role's tool policy or `--tools`/`--disallowedTools`
    — the CLI still refuses whatever the role disallows before the relay is
    ever consulted. `PROMPT_RELAY=0` outranks it exactly as it outranks
    `auto_approve`: the kill switch wins regardless of either setting.

25. **The run sandbox names what a run needs and nothing else.**
    `worker.sandbox_argv` builds on `preview.bwrap_base` (system dirs
    read-only, fresh /proc, /dev, /tmp, nothing from `/`) and adds exactly:
    the account's `$HOME` as an empty tmpfs with `~/.claude` and
    `~/.claude.json` bound writable and the CLI bound readable; the bare repo
    read-only with its `worktrees/<run>` entry writable; the worktree, as the
    cwd; the run's own prompt and relay files, each read-only. No
    `--unshare-net`: the CLI needs Anthropic and the relay needs loopback.
    Same-account runs only — another account's run already runs as that
    account. `GATEKEEP_RUN_SANDBOX` on without a usable bwrap fails the run
    before the CLI starts, the same stance a visitor's preview takes. Setup
    and verify commands stay outside: they are the owner's. Tests use real
    bwrap and a looking-around stub, and skip where bwrap cannot build a
    namespace (`tests/test_sandbox.py`).

26. **A skill is a person's, and a run gets none.** `--disable-slash-commands`
    stays in `worker.build_command`: with it the CLI discards the project
    skills it has already found on disk, and the Skill tool with them
    (verified on CLI 2.1.270), and
    `--restricted` roles never scan the directory at all. `.claude/**` is
    human-authored by construction because `roles.CODE_DENY` drops it from
    every commit. Anything a run must follow goes in this file or in a role,
    never in a skill. There is a test on the flag (`tests/test_worker.py`).

27. **A deployment is the one thing gatekeep runs that anyone on the tailnet
    can reach, so it is the narrowest thing to turn on.** `deploy.py` owns it:
    one row per repository (`deployments`), the default branch only, a
    detached checkout replaced at every push and never committed to (rule 11's
    reasoning), the owner's own saved `setup_cmd` then `preview_cmd` with
    `PORT` on loopback (rule 13: nothing from the branch reaches a shell),
    `BANNED_ENV` stripped (rule 5). It reaches the tailnet through
    `tailscale serve`, one HTTPS port per repository on the node's own name,
    and every call to `tailscale` goes through `tailnet.py` behind
    `config.TAILSCALE_BIN`; conftest points that at `/bin/false` and the
    suite at a stub, never at the daemon. Turning it on is `require_human`,
    owner-only after the repository's own 404, refused with a sentence before
    the PIN is ever asked for, and then asks for it (rule 21); turning it off
    and every redeploy never ask. Not a scope. The instance switch is
    `server_settings` `deploy.enabled`, admin plus PIN, off until touched, and
    it wins over `GATEKEEP_DEPLOY`; off starts nothing and stops nothing. Only
    the `Deployer` thread starts a process; the API writes intent and pokes
    it. It reconciles rather than reacts — process alive, `sha` equal to the
    branch head, serve entry present — so one path covers a push, a merge, a
    crash and a reboot, and it follows the *ref*: whoever may move the
    default branch gets deployed. A redeploy starts the new copy on a fresh
    port, waits until it answers, re-points the serve entry, then stops the
    old one, so a push that does not boot leaves the last good commit serving
    and says so. One commit gets `DEPLOY_RESTARTS` starts and then waits for
    the branch to move. An app that binds every interface instead of `$HOST`
    is stopped, not served. Every `rmtree` goes through `_under_deploy_dir`
    (rule 10), and only serve entries inside both of gatekeep's own port
    ranges are ever cleared. Unlike a preview it outlives a gatekeep restart
    and comes back after a reboot, and it does so only because a person
    turned it on with their PIN. An app's **Deploy** is this same switch
    plus a merge, behind the same PIN (rule 30), and `POST /api/repos` with
    `deploy` is the switch at creation: `deploy.instance_refusal` decides
    before the PIN and before the disk, a refusal is a `note` on the new
    repository and never a failed creation, and a wrong PIN makes nothing.
    The form ticks it, with the dashboard template (`template`, which is
    `is_app` plus the app's own start and check commands); the API leaves
    both off. There are tests on all of it (`tests/test_deploy.py`).

28. **An automation fires unattended, so setting one up is `require_human`.**
    `automations.py` owns it: create, edit, delete, publish, adopt and
    Run now all sit behind `require_human` in `routers/automations.py`, the
    same class of authority as approving a run (rule 1); reading your own
    rides on `current_actor` like a card does, so an agent may look but never
    write. What an automation may *reach* is set on the same door and nowhere
    else, because it is the same authority: a `task` automation names the
    agent whose Claude Code it spends and an `access` of `none`, `read` or
    `write`, and `task_policy` reads that as a ceiling on the role's write
    scope, never a grant.

    An automation has two shapes, and the plain one is the default. A `task`
    is a prompt and an answer: `open_task_run` queues one `agent_runs` row
    with `kind='task'`, `card_id` null and often `repo_id` null, and
    `worker._execute_task` runs it — no issue, no card, no board, and the
    run's own summary is what the owner reads. The prompt reaches the CLI at
    the top level, unfenced, because a `require_human` endpoint is the only
    way it can have been written; only the repository's notes are fenced.
    `access` decides the workspace: an empty directory, a `--detach`
    checkout that keeps nothing, or a branch of its own that
    `commit_worktree` stages under the role's scope and
    `pipeline.open_pull_for_run` puts in front of a person. The default
    branch is never written (rule 6). Nothing but an automation opens a
    `kind='task'` run: `POST /api/runs` still writes `card` and still fails
    without a repository, because a repo-less run has no `agent_approval` to
    gate it and a token must not reach that shape. A `card` automation is the
    older shape and unchanged: it files an issue, puts it on the board and
    sends it to a stage through `pipeline.dispatch_stage`, and `STAGES` is
    `spec` and `implement` only, never `review`, which is gatekeep's own hop
    (rule 22).

    Its trigger is one of three: a UTC clock (`daily`), an event in its own
    repository (`event`, off the closed list in `automations.EVENTS`), or
    nothing but a person's own **Run now** (`manual`). An event trigger reads
    `audit_log` off its own cursor (`last_event_id`) and counts only rows a
    person made themselves (`actor_kind='user'`) — no agent's push, issue or
    run, including the automation's own, ever counts as the event that fires
    it again. Firing only ever queues a run, so it is not a second door
    around the worker switch: a disabled worker leaves it waiting exactly as
    a hand-dispatched card would. `blocker()` is the one place that says why
    an automation cannot fire, so the sweep, Run now and the page agree.
    An automation adopted from Community Tools arrives through
    `close_automation` — `repo_id` and `agent_id` null, `access` back to
    `none`, disabled, unpublished, its schedule and its event cursor both
    cleared — the same closed-on-arrival stance `roles.close_role` takes
    (rule 16): it cannot fire until the new owner has picked their own and
    turned it on. There are tests on all of it
    (`tests/test_automations.py`).

29. **A role sets every `claude -p` option the rules above leave open, and no
    other.** `roles.OPTIONS` is the list, `roles.check_option` the one
    validator, shared by the API, the role file and an agent's overrides.
    `permission_mode` offers only modes no wider than `acceptEdits`, and
    `worker.permission_mode` runs the narrower of the role's and the server's,
    so a role can tighten rule 7 and never loosen it. Subagents are the one
    opt-in that widens: `allow_subagents` lifts `ALWAYS_DENIED`, is human-only
    like every role edit, and is cleared on import and adopt (rule 16). An
    agent's `options` override its role through `resolve_policy`, never the
    write scope. Anything pinned in `build_command` stays pinned — add a flag
    to `OPTIONS` only if no rule here fixes it. There are tests on all of it
    (`TestCliOptions`, `TestAgentOverrides`, `TestCommandBuilding`).

30. **An app is two human acts, and its secrets reach only what the owner
    runs.** `apps.py` owns it. **New app** (`POST /api/apps`, `require_human`)
    is one act: the template, gatekeep's own `PREVIEW_CMD` and `VERIFY_CMD`
    (fixed strings, rule 13), `auto_approve` (never `auto_mode`), an App
    planner on `spec` and an App builder on `app` named as the board's Plan
    and Build agents with no reviewer, one issue from the sentence, and a
    dispatch to Plan. The plan builds itself (rule 22). An app's check is
    `verify_cmd` followed by gatekeep's boot check (`smoke.py`), appended by
    `apps.check_command` at run time and passed as source like `hostside.py`,
    so neither the owner's command nor the branch can drop it; it boots the
    app with no secrets and requires `/` to answer. **Deploy**
    (`POST .../app/deploy`) is the second act: owner-only after the
    repository's 404, refused with a sentence before the PIN (a waiting pull
    whose check did not pass, or anything `deploy.refusal` says), then the
    switch, then `pipeline.merge_pull_row` on the waiting pull — the switch
    first because it only writes rows, and a merge moves a ref no rollback
    puts back. Secrets are `app_env`, set and removed only through
    `require_human` owner-only endpoints, audited by name, and write-only:
    nothing in the API returns a value. `apps.secret_env` is the one reader,
    and it feeds exactly two places: a deployment's start command (not its
    setup) and a preview the owner started. Never an agent run, a setup or
    check command, a visitor's preview, or the phone. `APP_DATA_DIR` is one
    folder per repository under `config.APP_DATA_DIR`, given to deployments
    only, and gatekeep never removes it. The names the page asks for are read
    from the plan's `## Needs` and from `NEEDS` in `app/config.py` by
    `ast.literal_eval`, never by running it, and are field labels only.
    There are tests on all of it (`tests/test_apps.py`).

31. **A check is chosen by the base and bound to the head.** The checks file
    (`.gatekeep/checks.toml`, `checks.parse_checks`) is read from the base
    branch and never from the branch under test, which is what keeps rule 13
    true one level up: the head cannot choose the command that checks it, and
    a command in the file was landed on the default branch by a person.
    `checks.plan` is the one place the list is composed: the file, else the
    saved `verify_cmd`, then an app's boot check last, which nothing in the
    repository can drop. Every check runs even after one fails, so the next
    pass reads all of them; a file that cannot be read is one check named
    `checks.toml` recorded as `error`, never a pass and never retried. A
    check's verdict is a `checks` row on the head SHA it ran against; the
    pull reads the newest batch on its tip and nothing else, so a push after
    the check is stale, not passed. A push that moves a pull's head or its
    base queues one batch per (head, base) pair, run by the worker with no
    CLI in a detached worktree that commits nothing and writes no branch
    (rule 6), as the owner's account (rule 19), after every waiting run. A
    check's `command` and `output` are the owner's alone on the way out, as
    `verify_cmd` is. There are tests on all of it
    (`tests/test_checks_file.py`, `tests/test_evidence.py`).

32. **Risk and readiness are two answers, and neither is the other.**
    `risk.classify` is pure: changed paths in, one of `low`, `medium`,
    `high`, `unclassified` out, with reasons. The policy is
    `.gatekeep/risk.toml` read from the base branch (rule 31's reasoning),
    and a repository's file can add globs to `high` and `low` and set the
    size cap but never remove a default `high`; the defaults are the
    built-in list and executables. What the classifier cannot see through,
    an empty diff, a binary, a policy that could not be read, is
    `unclassified`, never `low`. A decision is a `risk_decisions` row keyed
    on `(pull_id, head_sha)`; a new commit has no row, and nothing
    invalidates because nothing was ever valid for another SHA. A review's
    findings are the lines in `pipeline.review_findings`' shape,
    `- [lens] severity path:line text`, lenses from `pipeline.LENSES`,
    severities `block` and `note`, kept in `review_findings` against the
    head the review judged. `pipeline.readiness` is five named booleans
    over rows and refs, computed on every read: `check_passed` (the newest
    batch on the tip, plus the endpoint verdict where the repository is
    owed one), `no_blocking_findings` (the newest review of this tip),
    `up_to_date`, `mergeable`, `approved` (a landed review of this exact
    tip). Risk is not in it. Both ride on `GET /pulls/{n}` and the page;
    nothing here moves a ref. There are tests on all of it
    (`tests/test_risk.py`).

33. **The gate is not the worker, and it moves the default branch only under
    a decision row.** Rule 6 stays true and tested: the worker never writes
    a default branch. `mergegate.decide` composes risk, readiness and the
    opt-ins into `merge`, `hold` or `human` with reasons, and `merge` needs
    all of: risk `low`, every readiness boolean true, every path in the
    diff inside the policy's `auto_merge` globs (the low globs unless
    `.gatekeep/risk.toml` says otherwise), the repository's `auto_merge`
    on, and the instance mode `live`. Missing, stale, failed or
    unclassified evidence is `hold`, never a guess; a medium or high
    change is `human`. Every evaluation that changes anything is a
    `merge_decisions` row bound to `(head_sha, base_sha)`, and with the
    audit row a merge writes that is the whole trail. The mode is
    `server_settings` `merge_gate.mode`, `dry_run` until an admin touches
    it, and there is no environment variable that turns it live; in dry
    run the gate only ever writes rows. `auto_merge` is a sixth flag on
    `PUT /agent-policy`, human-only like the other five. The gate runs in
    two places: `worker.advance_card` the moment a pull opens, and
    `mergegate.sweep` on the automations tick, both as gatekeep. The Merge
    button stays a person's, and merging or closing over the gate's
    answer appends the decision id to the audit row. Merging is its own
    scope, `pulls:merge`, never implied by `repo:write` or `pulls:write`:
    a token that merged before is minted again with it named.

    Live is `PUT /api/server/merge-gate`, admin plus PIN (rule 21). A
    merge happens only in `mergegate.sweep`, and only when the pull's
    newest decision already says `merge` and a fresh decision from freshly
    resolved refs says `merge` on the same `(head_sha, base_sha)`: two
    sweeps agreeing is the recheck. `merge_pull_row` is then called with
    `expect_head` and `expect_base`, which `gitcmd.merge_branch` refuses to
    deviate from (`RefMoved`) before git's own compare-and-swap on the
    base; a merge that cannot proceed writes a hold row and waits for the
    next sweep. Always `merge`, never a rebase or a squash, which rewrite
    the SHAs the decision named. At most `config.MERGE_GATE_MAX` merges per
    sweep. The merge commit is the repository owner's; the audit action is
    `pull.auto_merge` naming `system pipeline` and the decision id; the
    decision row gets the `merge_sha`; and `notify.emit_merge` tells the
    owner's phone, title-level, with no button. There are tests on all of
    it (`tests/test_mergegate.py`, `tests/test_mergegate_live.py`,
    `tests/test_auth.py`).

34. **A connector is a person's credential, and a run never holds it.**
    `connectors.py` owns them (`connectors`, one row per account): every
    route in `routers/connectors.py` is `require_human`, reads included,
    never a scope, and a stranger's is a 404 (rule 4). The secret is
    sealed by `vault.seal` under `DATA_DIR/secrets.key`, made 0600 on
    first boot and refused if another account can read it; it is
    write-only through the API, audited by name, and `connectors.secret_of`
    is the one reader, called by `connectors.call` and `probe` and by
    nothing that answers a request. `vault.py` is the one place gatekeep
    uses `cryptography`; `relay.py` and `hostside.py` stay stdlib because
    they run as the account. A URL is checked against loopback, private and
    link-local space when it is saved and again on every redirect
    (`host_problem`, `_RedirectGuard`), because gatekeep itself answers
    there without asking who is calling. Mail is read over IMAP with the
    folder opened read-only and `BODY.PEEK`, and a search is composed from
    a whitelist of words (`connectors_mail.parse_query`), never a raw
    string. The Outlook sign-in is Microsoft's device-code flow
    (`msoauth`), the refresh token sealed like any secret and the rotated
    one sealed back on every use. What a call returns is data, capped at
    `OUTPUT_MAX`, and nothing calls `call` yet but a test: an automation's
    step will, and that is the only caller it will ever have. There are tests on all of it
    (`tests/test_connectors.py`).

## Style

- Match the file you're in. Comment density here is low but deliberate: comments
  explain *why*, never *what*. If a comment restates the code, delete it.
- Backend: `from __future__ import annotations`, type hints on signatures,
  routers stay thin and push git work into `gitcmd.py`.
- Frontend: `useAsync` for loading, `api.*` for calls, inline `Icon` from
  `ui.tsx` — no icon or component dependency. Design tokens live in
  `:root` in `app.css`; use the variables, don't hardcode colours.
- Prefer editing an existing file over creating a new one.

## Testing

```bash
cd backend && .venv/bin/python -m pytest      # about 1010 tests, ~6 min
```

- Tests run against a scratch data dir set in `conftest.py` **before** gatekeep is
  imported, because `config` reads the environment at import time. Never let a
  test touch `data/`.
- The worker suite swaps `config.AGENT_CLI` for a stub shell script that speaks
  stream-json. **Tests must never invoke a real model** — it makes the suite
  slow, non-deterministic, and expensive.
- `claim_next()` takes the oldest queued run in the whole database, so worker
  tests clear the queue first (`quiet_queue`). Keep that in mind when adding
  tests that dispatch cards.
- `tests/test_preview.py` starts real servers (`python -m http.server`), because
  the failures worth catching — a command that never binds, a proxy that mangles
  a response, a checkout left behind — do not show up against a mock. Real
  server, never a real model: the rule above still holds.
- `tests/test_auth.py` is the file that matters. It pins the scope matrix and
  the human-only controls. If a change makes it fail, the change is wrong until
  proven otherwise.
- `tests/test_rename.py` pins what an install from before the rename keeps:
  `gitit_` tokens, `gitit-*` role keys, and a `gitit.db` picked up on boot.
  Those are the only places in code the old name may appear, and they are
  read-only — don't "clean them up", and don't add a fourth without a test.

## The guide

The app carries its own manual: the **Guide** in the profile menu (`/guide`),
read in the app instead of this file or `docs/reference.md`. Its text is
`frontend/src/guide/*.md`, one file per section, in the order
`frontend/src/guide/index.ts` lists them; `pages/Guide.tsx` only lays it out.
It is part of every change that a person would notice, not a follow-up:

- **A new feature, page, control or setting is explained in the Guide in the
  same PR.** Put it in the section it belongs to; if none fits, add a file and
  a row in `index.ts`. `tests/test_guide.py` fails when a scope, a stage, a
  column role or a shipped role is missing from the text, so a new one of those
  cannot land unexplained.
- **When behaviour changes, the paragraph that describes it changes.** A
  renamed button, a moved setting, a new default, a rule added or dropped:
  find the sentence and fix it. Grep the guide for the old name before you
  finish. Removing a feature removes its text.
- **Write it for the person using the app.** What they see, what to press,
  what happens next, and where the limits are. Name controls exactly as the UI
  labels them, in bold. The *why* behind a rule belongs here only as far as it
  changes what the reader should do; the reasoning for maintainers stays in
  this file and `docs/reference.md`.
- **Plain writing.** Short sentences, concrete nouns, no marketing, no em
  dashes, no "simply", no paragraph that could be about any other product.
  One idea per paragraph; a table when the reader will look something up.
- The Guide ships in `frontend/dist`, so it needs the same rebuild as any other
  frontend change, and a section's `id` is a link people may have saved.

## Frontend build

`npm run build` runs `tsc -b` first, so a type error fails the build. The
backend serves `frontend/dist` when it exists, so **rebuild the frontend after
changing it** or the served UI will be stale.

## Running it

```bash
./dev.sh dev                    # backend reload + Vite on :5273
GATEKEEP_WORKER=1 ./dev.sh serve   # build, then serve everything on :8811
./dev.sh stop
./dev.sh update                 # pull, rebuild, reinstall, restart the service
```

The worker is **off by default**. `GATEKEEP_WORKER=1` is only the default for a
database whose switch has never been touched; an admin flips it under Server
(`worker.enabled` in `server_settings`, PIN-gated) and that wins from then on.
Leave the default off — starting the server should never begin executing AI
runs on its own.

Don't use `pkill -f "python -m gatekeep"`; the pattern matches the shell running it
and kills your own session. `./dev.sh stop` finds the process by port.

## Git

- Conventional commits, scoped: `feat(board): …`, `fix(worker): …`.
- Branch names: `feature/<slug>`, `fix/<slug>`. Never commit to `main`.
- Push the branch and open a pull request; the maintainer reviews and merges.
  Never merge one yourself.
- `data/` is gitignored and holds real repos and the database. Never commit it,
  never delete it to "reset" without asking.

## Skill routing

When the user's request matches an available skill, invoke it via the Skill tool. When in doubt, invoke the skill.
Key routing rules:
- Product ideas/brainstorming → invoke /office-hours
- Strategy/scope → invoke /plan-ceo-review
- Architecture → invoke /plan-eng-review
- Design system/plan review → invoke /design-consultation or /plan-design-review
- Full review pipeline → invoke /autoplan
- Bugs/errors → invoke /investigate
- QA/testing site behavior → invoke /qa or /qa-only
- Code review/diff check → invoke /review
- Visual polish → invoke /design-review
- Ship/deploy/PR → invoke /ship or /land-and-deploy
- Save progress → invoke /context-save
- Resume context → invoke /context-restore
- Author a backlog-ready spec/issue → invoke /spec

## Skills

`.claude/skills/` holds project skills, and they are for people. A run never
loads them: the worker starts the CLI with `--disable-slash-commands`
(`worker.build_command`, pinned by `tests/test_worker.py`), which removes the
Skill tool and empties the skill list even though the files are on disk. What
a run must follow lives in this file and in its role.

The two shipped skills are also house rules. A run is not told to read them
up front, because every file it must read first is time and tokens on every
card; it reads one as a file when its change touches what the skill covers:

- `.claude/skills/code-structure/SKILL.md` says where a backend change belongs
  and what the reviewer should and should not flag about layering.
- `.claude/skills/unslop/SKILL.md` says how prose a person will read is
  written: a run summary, a spec, a review, an issue comment, a doc.

Only a person adds or edits a skill. `roles.CODE_DENY` drops `.claude/**`
from every run's commit, so a skill can never arrive on a run's branch.
