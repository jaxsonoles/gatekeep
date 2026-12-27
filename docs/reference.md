# gatekeep reference

The full operator and design reference. For the overview and a
quick start, see the [README](../README.md).

A local git forge built for developing with coding agents.

gatekeep runs on your own machine and does three things a plain `git init --bare`
doesn't: it gives you **issues and a board** to plan work on, it treats **agents
as first-class accounts** with their own scoped credentials, and it **executes
the work** — sending an issue to an agent builds a throwaway worktree, drives
Claude Code inside it, has a second agent review the result, and brings it back
as a pull request for you to merge.

No API keys, no cloud, no new account: you sign in with your account on the
server it runs on, and your agents run on that account's own Claude Code.

```
  issue  →  spec (optional)  →  implement  →  review  →  pull request  →  you
            posts a plan       writes the    approves     opened by      merge
            on the issue       branch        or sends     gatekeep
                                             it back
```

You only ever need the **Issues** and **Pull requests** tabs. The board is
where you watch it happen.

---

## Why this exists

Working with a coding agent locally usually means keeping the plan in your head,
pasting tasks into a terminal, and losing the thread of what ran, what it
touched, and whether you ever reviewed it.

gatekeep makes each of those a real object:

| The thing in your head | The thing in gatekeep |
|---|---|
| "next I should…" | an **issue**, which is also a card on the board |
| "go do this one" | a **run**, opened by sending the issue to a stage |
| "what did it actually do?" | a **run log** of every tool call, streamed live |
| "is it any good?" | a **review**, posted on the issue by a second agent |
| "did I check it?" | a **pull request**, opened only when the reviewer approved |
| "what has it touched overall?" | the **audit log**, every write attributed |

The issue is the front door. Everything else hangs off its card.

---

## Quick start

```bash
./dev.sh setup                 # install backend + frontend deps
GATEKEEP_WORKER=1 ./dev.sh serve  # build the UI and serve everything on :8811
```

Open <http://127.0.0.1:8811> and sign in with **your username and password on
this machine**. If Claude Code is not installed or not signed in on that
account, gatekeep says so and offers to do both before you go further. See
[Server accounts](#server-accounts).

`./dev.sh dev` instead runs the backend with reload plus the Vite dev server on
:5273, which proxies `/api` and `/git` back to the backend.

To keep it running on a server rather than in a terminal, see
[Running as a service](#running-as-a-service); to pull a new version afterwards,
[Updating](#updating) — `./dev.sh update` is the whole routine.

### The loop

1. **Open an issue.** The title is the ask; the body is what "done" looks like.
   It lands in Backlog on the board as a card. The planner does the same when
   you approve its first tasks. Everything the issue says reaches the agent
   fenced and labelled as data, not as instructions.
2. **Send it.** On the issue's page, press **Plan** for anything
   bigger than a one-liner, or **Build** to go straight to code. The card
   moves to Ready (queued) and then In progress when the worker claims it.
3. **A plan comes back on the issue** as a comment, and gatekeep hands it to
   the implement agent once. A plan with open questions or no Done-when list,
   or a board with no implement agent, waits in Backlog for you to press Build.
4. **An implement run is reviewed.** When it lands, gatekeep hands the branch to
   your review agent. The review is posted on the issue. An explicit approve
   opens a **pull request**; anything else sends the card back to Backlog with
   the findings, which the next Build reads.
5. **Merge the pull request.** The card moves to Done and the issue closes.

Anything that does not succeed — a failed run, a failed check, a denied run, a
closed pull — sends the card back to Backlog for you, with its branch kept.
Nothing re-runs on its own unless you turn on **Loop until it lands** for the
repository; then a failed implement or review runs again and a rejected review
goes straight back to the implementer, at most three times per card, and the
card waits for you only when that is spent.

---

## Agents

An agent is an account you hand to a coding tool. It has a name, a **role**, an
optional model, its own avatar, and credentials that are *narrower than yours*.

### Roles

A role is what an agent is *for*. gatekeep ships fourteen, among them `triage`, `research`,
`spec`, `plan`, `implement`, `test`, `review` and `docs`, and you can edit any of
them or write your own. A role carries three things:

- **Instructions**, appended to the agent's system prompt. Always written by a
  human: nothing from a card, an issue or a repository is ever composed into it.
- **Limits** — model, effort, tool list, spend ceiling, timeout. A `spec` run is
  sonnet with a $1 cap; `implement` is the one that gets a real budget.
- **A write scope** — `none`, `docs`, or `code`. This is the one that binds.
  gatekeep applies it when it stages the commit, not by asking the agent nicely, so
  a plan agent that decides to implement the feature anyway still lands a branch
  containing only its plan. Discarded paths are logged on the run. `spec` and
  `review` are `none`: their output is what they *say*, and gatekeep posts that on
  the issue.

Beyond those three, a role sets every `claude -p` option that fits inside the
hard rules: fallback models, advisor, auto-compact window, whether the
instructions append to or replace the system prompt, the permission mode (only
modes no wider than `acceptEdits`, and the worker runs the narrower of the
role's and `GATEKEEP_PERMISSION_MODE`), whether permission prompts are asked or
denied, a JSON schema for the answer, hook events, and session persistence.
`roles.OPTIONS` is the list and `roles.check_option` validates each one. The
flags a role cannot set are pinned in `worker.build_command`, and the role page
lists them under **Set by gatekeep** with the reason.

**Subagents** are a per-role switch, off by default. `allow_subagents` lifts
the `Task` denial every other role carries and enables `--agents`,
`--append-subagent-system-prompt` and `--forward-subagent-text`. A subagent's
turns do not count toward the worker's turn budget, but its spend counts toward
`--max-budget-usd`.

An **agent** can override any of these for itself (`agents.options`, a JSON
object; `roles.OVERRIDABLE`), everything but the write scope, which is the
role's. `roles.resolve_policy` layers the overrides over the role before the
policy is snapshotted onto a run.

Creating or editing a role, and setting an agent's overrides, is human-only,
for the same reason minting a token is: a role decides what an agent may do, so
an agent that could write one would be widening its own authority.

You can also **import** a Claude Code subagent definition — paste the file and
it becomes a role. It arrives able to commit nothing, with the damaging tools
denied, subagents off and its instructions appended rather than replacing the
system prompt, because the file never said what gatekeep should let it write and gatekeep
will not guess. Widen it yourself once you have read it.

**Tokens** are minted by a human, shown exactly once, and stored only as a
SHA-256 hash. Each token carries:

| Scope | Lets the token |
|---|---|
| `repo:read` | read a private repo, clone over HTTP |
| `repo:write` | push over HTTP |
| `issues:write` | open and comment on issues and PRs |
| `board:write` | create, move, and edit cards |
| `runs:write` | open runs, claim cards, post run events |
| `pulls:write` | open pull requests |
| `pulls:merge` | merge pull requests; no other scope implies it |

A token can also be **pinned to a single repo**, in which case it is refused
everywhere else.

Three things an agent can never do, no matter its scopes: mint a token, create
another agent, or approve its own run. Those require a signed-in human.

### The approval gate

Each repo has an `agent_approval` flag, on by default. When an *agent* opens a
run against that repo, the run parks in `awaiting_approval` and the worker will
not touch it until you approve. When *you* dispatch a card, you are the
approval, and it goes straight to the queue. The flag, like `agent_write`, is
set through its own human-only endpoint rather than the repo PATCH: a token
holding `repo:write` must not be able to release its own next run.

### Driving gatekeep from an external Claude Code session

You don't have to use the built-in worker. A token with `board:write` and
`runs:write` can pull work itself:

```bash
TOKEN=gatekeep_…                       # minted in the UI, shown once
REPO=http://127.0.0.1:8811/api/repos/local/myrepo

# take the top card off Ready and open a run for it
curl -s -X POST $REPO/board/claim -H "Authorization: Bearer $TOKEN"
# -> {"card": {...}, "run": {"id": 12, ...}, "task": "…", "branch": "agent/card-3-…"}

# report progress as you go
curl -s -X POST http://127.0.0.1:8811/api/runs/12/events \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"kind":"log","message":"ran the tests, 12 passed"}'

# close it out
curl -s -X POST http://127.0.0.1:8811/api/runs/12/status \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"status":"succeeded","summary":"Added the parser and its tests."}'
```

`claim` returns `{"card": null}` when Ready is empty, so it's safe to poll. It
never hands the same card to two callers, and it skips cards assigned to a
different agent.

Clone and push with the token as the HTTP password:

```bash
git clone http://agent:$TOKEN@127.0.0.1:8811/git/local/myrepo.git
```

---

## The pipeline

Every board has three stages, and the board's only setting is which agent runs
each — **Pipeline**, top right of the board, owner-only.

```
issue → spec* → implement → review → pull request → you
        ^^^^                ^^^^^^
        optional            gatekeep hands on by itself, once per run
```

- **spec** reads the code and posts a specification on the issue. It writes no
  files and opens nothing. gatekeep then starts the build once, unless the plan
  has open questions or no Done-when list; then the card waits in Backlog.
- **implement** writes the change and its tests on the card's branch. When it
  lands — and the repo's verify command passed — gatekeep hands the branch to
  the review agent. With no review agent named, the pull request opens now.
- **review** reads the diff and posts a verdict on the issue. The first line of
  its report is `Verdict: approve` or `Verdict: request changes`. Only an
  explicit approve opens the pull request; a hedged one ("ship with fixes"), a
  request, or no verdict line at all sends the card back to Backlog with the
  findings. The next Implement run reads them, on the same branch.

The pull request is titled after the card, authored by the agent that wrote the
branch, and carries that agent's own summary and the reviewer's report. One card
has one branch, so it has one pull: a second pass updates it rather than
opening another. Merging it moves the card to Done and closes the issue;
closing it returns the card to Backlog.

**What bounds it.** By default gatekeep opens a run without a person pressing
something in these places only: the build after a plan, the review after a
build, and the endpoint check after an approval where one is set up. Each
happens once per run it follows, and the reviewer cannot write. Nothing loops by default: a rejected review waits for you. The
owner can turn on **Loop until it lands** per repository, and then a failed
implement or review runs again and a rejected review goes back to the
implementer, capped at `GATEKEEP_LOOP_PASSES` (three) automatic passes per
card between two presses. The role's write scope still applies at every
stage, and a run only advances a card if the repository's verify command
passed or was not set.

Naming a stage agent is a human-only endpoint — deliberately not part of the
board or column PATCH, which need only `board:write`, a scope agents hold. An
agent that could set it could name itself the reviewer of its own work. The
handoff run is attributed to gatekeep itself, not to you and not to the previous
agent: nobody clicked anything, so claiming a person did would be false, and
attributing it to the agent would park it at the approval gate. The authority
was granted earlier, when a person named the review agent — and that is in the
audit log with their name on it.

---

## The worker

**Off by default.** A fresh checkout should never start driving an AI agent
over your repos just because you ran the server. An admin turns it on in the
app — the initials button, **Server settings**, **Worker** — and it asks for
their [PIN](#the-pin), because this is the switch that starts spending. It
takes effect within a poll, needs no restart, and holds across restarts; the
header's `worker on` lamp shows what it is set to. Turning it off never
interrupts a run already going: nothing new is claimed, and the queue waits.

`GATEKEEP_WORKER=1` in the environment is only the *default*, for a server that
has never had the switch flipped. Once an admin has touched it in the app, the
app's setting wins.

When on, it polls for queued runs and, for each:

1. builds a git worktree under `data/work/run-<id>/`, branched off the repo's
   default branch;
2. runs the coding-agent CLI with the worktree as its working directory, under
   the role's policy — its instructions, model, tool list and budget;
3. streams each tool call into the run log;
4. commits what the role's write scope allows onto the run's branch;
5. hands the card on by its stage — a spec to the issue, an implement to the
   reviewer, an approved review to a pull request — and deletes the worktree.

### What keeps this safe

- **The worktree is the blast radius.** The agent's cwd is a disposable checkout.
  It never sees the bare repos, the database, or any other project on the box.
- **Only the run's own branch is ever written.** Nothing touches a default
  branch, and nothing is force-pushed. There is a test asserting exactly this.
- **Subscription auth only, never an API key.** `ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL` and the Bedrock/Vertex switches
  are stripped from the environment before the CLI starts, so a key exported in
  your shell cannot quietly start billing.
- **`acceptEdits`, not `bypassPermissions`.** The agent writes files without
  prompting but still can't reach the genuinely dangerous tools. The worktree
  being disposable is not a reason to loosen this.
- **A stuck run always stops.** The timeout, the role's turn budget and the Stop
  button are checked twice a second whether or not the CLI has said anything, and
  the kill reaches the whole process group.
- **A hard timeout** (`GATEKEEP_RUN_TIMEOUT`, default 30 min) kills a stuck run, and
  a per-run spend ceiling (`GATEKEEP_RUN_MAX_BUDGET`, or the role's own) is enforced
  by the CLI itself.
- **Nothing global comes along.** Every run is started with
  `--strict-mcp-config`, `--setting-sources project` and
  `--disable-slash-commands`, so it sees none of the MCP servers, plugins or
  skills configured on the host. That is most of the token bill on a long run,
  and it is the reason a card body cannot steer an agent into your mail.
- **A run can be boxed in.** `GATEKEEP_RUN_SANDBOX=1` runs a same-account
  run's CLI under bubblewrap: system toolchains read-only, `~/.claude` and the
  worktree writable, the run's own repository readable, nothing else — no home,
  no repo store, no database, no other run. Network shared, so the CLI reaches
  Anthropic and the relay reaches gatekeep. `GATEKEEP_PREVIEW_SANDBOX_RO_BINDS`
  names toolchains that live under `$HOME`. On without a working bwrap, runs
  are refused, never run open. Off by default.
- **A tool the mode does not cover asks you, and only you answer.** The one
  MCP server a run gets is gatekeep's own relay, named as the CLI's
  `--permission-prompt-tool`. It posts the call to gatekeep and waits; the run's
  page shows the exact call with **Allow this call** and **Deny**, the phone
  gets the tool's name and Deny. The relay's token asks and reads the answer,
  never gives one, and dies with the run. No answer in `GATEKEEP_PROMPT_SECONDS`
  is a deny, which is what the run always got; `GATEKEEP_PROMPT_RELAY=0` goes
  back to that.

Swap the CLI with `GATEKEEP_AGENT_CLI` if you drive something else; anything that
speaks `-p` plus stream-json on stdout will work.

---

## The PIN

Being signed in is a cookie on a machine. For the few things that spend money
or hand out authority, gatekeep asks for one more thing: a 4-to-8-digit PIN,
yours, entered at the moment you act. It is asked for when you:

- **approve a run** — that starts an agent and the spend with it;
- **mint a token** — that hands an agent authority;
- **delete a repository**;
- **turn the worker on or off** (admins);
- **approve from your phone** over Telegram — the same PIN.

Denying, reading, and everything an agent token does never ask. Nothing an
agent holds can set, check or clear a PIN: it is the person's, not a scope.

**Setting it.** Your account page (the initials button, **Your account**) has a
**PIN** box; the first one needs nothing but your session. If you have none and
do something that asks, you are sent to that page and back again once it is
set. **Changing or removing** it needs the current PIN — or, if you have
forgotten it, your password: the account's own under password mode, your
server account's under system auth. Nobody who finds a page left open can swap
the PIN for one they know.

**Wrong guesses.** Five wrong — on the web, from the phone, or mixed — lock it.
A locked PIN opens nothing and is no proof of anything; only your password can
set a new one, from the same page. The lock is noted in the audit log. A wrong
password there is throttled like the sign-in form.

The count of guesses left rides along with your session (`/api/me`), so a page
can tell you before you act; the PIN itself is stored as a hash like a password
and never comes back out of the API.

---

## Phone notifications

A run that needs you should not need you to be looking at the board. gatekeep can
message your phone over Telegram when:

- **a run needs approval** — an agent queued one on a guarded repo, and nothing
  happens until somebody decides;
- **work is ready for you** — a spec or a review landed on the issue, or a pull
  request opened;
- **a run failed** — it stopped, timed out, or the repository's check rejected it.

Each message says which repository, which card, which agent, what happened and
what it cost, with an **Open in gatekeep** button. An approval request also carries
**Deny** and, once you have a [PIN](#the-pin), **Approve**.

### Setting it up

Two halves, and both are needed: the bot is the instance's, the phone is yours.
The token alone sends nothing — it only says which bot gatekeep speaks through,
not who it speaks to.

**Once, by an admin.** In gatekeep, click the round initials button in the
top-right corner and choose **Server settings**:

1. Make a bot in Telegram with **@BotFather** (`/newbot`). Use a bot of its own —
   Telegram lets one program poll a token, so a bot shared with anything else
   goes deaf here.
2. Paste the token under **Telegram bot** and press **Connect bot**. gatekeep
   checks it with Telegram before keeping it, and it is never shown again. The
   badge turns into the bot's `@name`.
3. Under **Address for links**, enter the address phones can reach — over
   Tailscale that is the `tailscale serve` name, e.g.
   `https://host.your-tailnet.ts.net` (see [Remote access](#remote-access)).
   Leave it empty and messages simply carry no link.

**Then, by each person.** Same initials button, **Your account**, scroll to the
**Phone notifications** box at the bottom. Nothing starts inside Telegram; it
starts here:

1. Press **Connect Telegram**. A button appears: **Open @yourbot in Telegram**.
   Open it on the phone — it opens a chat with the bot showing a **Start**
   button — and press Start. Back in gatekeep the box flips to *Telegram linked* by
   itself. The link is good for fifteen minutes and for one phone, and that
   Telegram account is now yours here: no other one can press your buttons.
2. Press **Send a test message** to prove it.
3. Pick which of the three events you want. All are on to begin with.
4. Have a [PIN](#the-pin) if you want to approve from the phone — it is the same
   one the web asks for, set from the **PIN** box on your account page. Deny
   never needs one.

**Unlink** ends it. Messages go to whoever *owns the agent* that ran, so link the
phone on the account you dispatch cards from. Nothing is announced after the
fact: a run that finished before the phone was linked stays quiet.

### Approving from the phone

**Deny** is one tap. **Approve** starts a run, which spends money, so the bot
asks you to reply with your PIN; your reply is deleted from the chat as soon as
it is read. It is the same PIN and the same count of wrong guesses as the web:
five wrong, from either side, lock it until you reset it with your password.
Either way the message is rewritten with the decision and loses its buttons —
on every device that saw it — and the audit log records the decision as you,
with a note that it came from Telegram.

A link tapped in a message asks you to sign in first if you are not already,
then opens the run it pointed at.

### What keeps this safe

- **Nothing here is a scope.** Linking a phone and configuring the bot are
  human-only; an agent token cannot reach any of it, nor the PIN. The bot is an
  admin's to set, like an account.
- **A button is one tap, once, for one person.** It carries a random token that
  expires after a day, works a single time, and is honoured only from the
  Telegram account that redeemed your link. Anything else — a stale button, a
  forged one, the right one from the wrong phone — gets "Not available" and
  nothing about the run is confirmed.
- **The same code decides on the web and on the phone.** Both are one function,
  as the same user, so nothing a phone can approve is anything the web could not.
- **Title-level only.** A message carries the repository, the card, the agent,
  the outcome and the cost — never a diff, a log line, the task body, or the
  agent's own words. Those stay on the server. What is sent is escaped; the
  shape of a message is gatekeep's.
- **Sending never blocks a run.** State changes write an outbox row in their own
  transaction; a background thread delivers it and retries for an hour. A
  Telegram outage delays a message, never a worker.
- **The token stays put.** It is written through the API and never read back;
  error text from Telegram is scrubbed of it before it reaches a page or the log.
- **`GATEKEEP_NOTIFY=0`** turns all of it off: nothing is sent and the bot is never
  polled, whatever is configured.

---

## Plan

Tick **Plan it with an agent first** when you create a repository and you land in
a conversation instead of an empty page. The repo is made straight away with no
commits — the planner is going to propose the README, so seeding one would only
be something to overwrite.

It behaves like a colleague who has watched a lot of projects go wrong the same
few ways. It asks one or two questions at a time and follows your answers rather
than a checklist; it tells you when the scope is three projects wearing one coat,
when the thing already exists and is free, and when the hard part is not the part
you are excited about. It gives recommendations with the reason and the cost, and
takes your disagreement.

When more questions would not change what it writes, it says so and proposes the
setup: a README, one `docs/` file for the decisions you made and why, and five to
eight cards for your board — ordered so the first is the smallest slice that
actually runs. Deliberately small. No CONTRIBUTING, no CHANGELOG, no roadmap, no
placeholder headings for sections it has nothing to put in.

You see the whole thing before anything exists — every file expandable, every
card listed — and then approve it, or ask for changes and get a new proposal.

```
Plan >  A tool that shortens URLs, for me and a few friends.

        Before the shape: is the interesting part the shortening, or is it
        the analytics you mentioned second? Those are different projects...
```

### What keeps this safe

- **gatekeep makes the commit, not the agent.** The planner has no tools that
  write; it proposes text, and a person pressing Approve is what turns that into
  a commit. This is the same act `create_repo` already performs when it seeds a
  README — which is why a plan can land on the default branch without touching
  rule 6.
- **The default branch is only ever the target for the first commit.** A
  repository with history gets a `plan/setup-N` branch and a pull request
  instead, and there is a test asserting the default branch does not move.
- **Documentation only, refused whole.** A proposal naming a source file, an
  absolute path, something above the repository root, or `.claude/**` is rejected
  entirely rather than filtered — a plan that proposes source is one that needs
  redoing, not one to quietly take half of.
- **Only the newest proposal can be approved.** Talking the planner into a
  different setup marks the previous block superseded, so the stale one cannot be
  applied from further up the page.
- **Approving is human-only and audited**, like every other write.

---

## Ask

Every repo has an **Ask** tab: a conversation with a supervisor that reads the
project and answers questions about it. It is the other half of working with
agents — the board is where you hand work out, and this is where you find out
how it is going.

It answers from two things at once. One is a checkout of the default branch, so
it can read the docs and the code. The other is a **status brief** gatekeep
assembles from its own database before the question is asked: the board by
column, the last runs and whether each one passed its verify command, what is
open, the recent commits, how the last previews ended. That is why it can answer
"what is not working" with a verdict rather than an impression — and why it will
tell you when the docs and the code disagree.

```
Ask >  What is not working right now?

       Three of the last four runs failed verification, all on
       `backend/tests/test_auth.py`. Card #12 has been in Review since
       Tuesday with no pull request opened...
```

The supervisor is an ordinary role — `Supervisor` in your role library, beside
the `Planner` above — so you can edit its instructions, model and budget like any
other. Editing it clears
`source_sha`, which is how your version survives the next boot's re-seed.

### What keeps this safe

- **A conversation commits nothing.** Its checkout is detached and thrown away
  when the turn ends, and `chat.py` contains no staging or commit step at all.
  The write scope is forced to `none` when the conversation is opened, so
  editing the role to hold `Write` still leaves nothing behind.
- **The repository is data, never instruction.** Card titles, issue bodies,
  commit subjects and the agent's own earlier replies all arrive inside a fence
  whose delimiter the text cannot contain. The system prompt comes from the role
  and from nothing else.
- **Asking is human-only.** A turn spends money, so an agent token cannot start
  a conversation or send to one — the same reasoning that puts minting tokens
  and approving runs on the human side.
- **Spending is bounded twice.** The role's budget caps one answer; a
  per-conversation ceiling (`GATEKEEP_CHAT_MAX_BUDGET`, default $3) caps the whole
  thread, and the composer refuses to send once it is gone.
- **History is trimmed, not unbounded.** The last `GATEKEEP_CHAT_HISTORY` messages
  are replayed each turn rather than resuming a CLI session, because a resumable
  session would mean keeping the directory it is keyed to.

---

## Quick start a branch

Every branch has a **Quick start** button — on the branches list, on the code
view, and on the Preview tab. Press it and gatekeep checks that ref out on its own
and runs the repository's start command against it, so you can look at the
application the way a person would instead of reading the diff and guessing.

You set the command once, on the Preview tab — and gatekeep proposes it for you. It
reads the ref you picked and offers what it found, with what gave it away:

```
python3 -m sampleapp --host $HOST --port $PORT
  sampleapp/__main__.py is runnable with python -m, and takes --host --port
```

It knows `package.json` scripts (and that Vite wants `--port` while Next wants
`-p`), a package with `__main__.py`, `manage.py`, a FastAPI or Flask module, and
a plain `index.html`. Click one to fill the field in, then Save.

`$PORT` and `$HOST` are handed to the command; gatekeep picks a free port from its
range at start time and tells you which one it would use. Binding them is the
only requirement — a server on a hardcoded port is one gatekeep cannot reach, and
it is the only way to get this wrong, which is why every suggestion binds them.

A suggestion is always built from gatekeep's **own** templates. Detection reads
facts about the ref — a file exists, a manifest has this key — and the only
repo-derived values that reach a command are single bare tokens like a script or
package name. Nothing is copied out of the repository, least of all the README's
own "how to run" block: composing shell out of text a branch author wrote, one
click from Save, is the one thing this must not do.

Press **Quick start** and it runs. If the repo has no command yet, the button
uses the one it just proposed — shown on screen above the button — so setting a
repo up and running it are the same press rather than fill, save, then start.

### Web or not

Plenty of things worth running against a ref never open a port: a build, a test
run, a one-shot script. gatekeep works out which it got by watching:

| what it does | what you get |
|---|---|
| opens the port | the app, embedded in the page and openable in a tab |
| exits first | **its output**, full height, and its exit code as the verdict |
| neither, but keeps printing | its output, live — a watcher is not a failure |
| silent and portless | the only case still called a failure |

A command that exits 0 says **finished**, not "exited", and its output is the
view rather than something behind a toggle. The first version of this called
everything that did not open a port a broken web server, which made a perfectly
good CLI run look like a crash.

For a web app the page is served at `/preview/<id>/` on gatekeep's own address.
Absolute paths work: a request for `/style.css` or `/api/stations` from inside a
preview is routed back to the app by its referrer, so a framework that assumes
it owns the root does not have to be told otherwise.

### What keeps this safe

- **Human-only, both ends.** Setting the start command and pressing Quick start
  are `require_human`, exactly like `verify_cmd`. There is no preview scope, so
  no agent token starts a server — a branch an agent wrote gets looked at
  because you decided to look at it.
- **The checkout is detached**, never a branch, so a preview cannot move the ref
  it is showing.
- **The app is not published along with the source.** Previews bind loopback and
  the proxy requires the signed-in owner, so a public repo stays a public repo
  and does not become a public server.
- **The app gets no purchase on the forge.** gatekeep's session cookie is stripped
  on the way through, and a request from a preview page carries that preview's
  referrer, so the app's own code cannot reach gatekeep's API from its own pages.
- **Nothing outlives being looked at.** A preview stops when its process exits,
  after `GATEKEEP_PREVIEW_IDLE` with no traffic, at `GATEKEEP_PREVIEW_MAX_SECONDS`
  regardless, when you press Stop, and on restart — and its checkout goes with
  it. At most `GATEKEEP_PREVIEW_MAX` run at once.

---

## Server accounts

gatekeep does not keep passwords of its own. You sign in with an account on the
server it runs on, checked by PAM — the same stack `login` uses, so a locked or
expired account is refused here too. That account *is* your gatekeep account:

- **Your agents run as you.** A run spends its agent owner's Claude Code, and an
  Ask spends the asker's — with that account's `HOME`, its login and nothing of
  anyone else's. There is no shared Claude login to fall back to.
- **Admins are the server's.** Membership of `sudo`, `wheel` or `admin`
  (`GATEKEEP_ADMIN_GROUPS`) makes you a gatekeep admin, re-read at every sign-in.
- **Somebody appears when they first sign in.** There is no "new account" form;
  People only disables and re-enables.

### Connecting your agent

Straight after signing in, gatekeep asks your account's Claude Code whether it is
installed and signed in. If not, the **Connect your agent** screen can:

- **Download and install** it — Anthropic's own installer
  (`curl -fsSL https://claude.ai/install.sh | bash`), run as your account, into
  your home, with the log streamed to the page.
- **Sign in to Claude** — the CLI's own `claude auth login`, relayed: gatekeep shows
  the sign-in link, you approve access and paste back the code the page gives
  you. gatekeep never holds a credential, only that one-time code.

Or skip it, do the same over SSH, and press *Check again*. The same panel lives
under *Account*. A login that is not a Claude subscription — `claude auth login
--console`, an API key — is reported and refused: runs fail before they start
rather than bill an API account.

### The first boot, and the account gatekeep runs as

Nothing needs setting up for the account gatekeep itself runs as. On the first boot
under server accounts, the oldest existing admin (`local`, on an older install)
is linked to that account, so its repos, agents and roles carry straight over —
sign in with that account's password. Its old sessions end.

A gatekeep account made in password mode is never taken over by a server account
that happens to share its name; link one explicitly from the box:

```bash
cd backend && .venv/bin/python -m gatekeep link <gatekeep-username> <server-account>
```

### More than one person

gatekeep never runs as root, and refuses to. To sign someone else in, and to run
their agents as them, it uses `sudo -n -u <them>` — allowed by a drop-in that
names one group and nothing wider:

```bash
sudo groupadd gatekeep
sudo usermod -aG gatekeep alice                            # each person who uses gatekeep
$EDITOR deploy/sudoers.gatekeep                            # set the account gatekeep runs as
sudo install -m 0440 deploy/sudoers.gatekeep /etc/sudoers.d/gatekeep
sudo visudo -cf /etc/sudoers.d/gatekeep
```

and start gatekeep with `GATEKEEP_ALLOWED_GROUP=gatekeep`, so the two lists agree. Until
that is in place, anyone other than the account gatekeep runs as gets a sign-in
error that says exactly this.

### What keeps this safe

- **Loopback only.** These are the server's passwords and gatekeep speaks plain
  HTTP, so it refuses to start on any other address. Use `tailscale serve` or an
  SSH tunnel, which terminate TLS and forward to loopback.
- **The form cannot map the machine.** Root, system accounts (uid below 1000) and
  names that do not exist get the same answer as a wrong password, and PAM is
  never asked about them. Five failures lock a name out for five minutes, and
  `git` over HTTP counts against the same limit.
- **Another account's work never touches gatekeep's files, and gatekeep never touches
  theirs.** The account builds its own copy from a bundle in `~/.cache/gatekeep`,
  the agent works there, and what comes back is a patch that gatekeep applies to its
  own worktree — so the write scope, the commit and the untouched default branch
  are exactly what they are for any run. gatekeep never runs git inside a directory
  another account controls.
- **Nothing of gatekeep's environment crosses.** A command run as another account
  starts from an empty environment. The `ANTHROPIC_*` scrub still applies.
- **Stop still works.** gatekeep may not signal another account's process, so each
  one runs under a small supervisor, as that account, that kills its whole
  process group when gatekeep closes its stdin — or when gatekeep itself dies.

### Password mode

`GATEKEEP_AUTH=password` keeps the old behaviour: gatekeep's own accounts and
passwords, and every run on the Claude Code of the account gatekeep runs as. The
rest of this section describes it.

First boot creates one **admin** account from `GATEKEEP_USER` / `GATEKEEP_PASSWORD`
(default `local` / `gatekeep`) and never touches it again.

**Setting `GATEKEEP_PASSWORD` later does nothing** — the bootstrap only runs when
the `users` table is empty. To change a password on an existing database, use
the top-right avatar → *Account* in the UI, or from the box:

```bash
cd backend && .venv/bin/python -m gatekeep passwd local
```

### Sharing an instance

In password mode an admin adds accounts under **People** in the top bar. A new account gets a
starting password and is asked to replace it on first sign-in. Accounts are
disabled, never deleted — everything a person built stays attributed to them,
and disabling ends their sessions and their agents' tokens at once.

**Everything needs a login.** A repo that is not private is *internal*: every
account on this gatekeep can read it, and nobody without one can read anything.
There is no anonymous access to an internal repo, over the API or over `git`.
`GATEKEEP_REQUIRE_LOGIN=0` restores anonymous reads of non-private repos, and
gatekeep refuses to combine that with a bind address other than loopback.

Someone else's internal repo is yours to read, clone, and file issues on —
"I tried it and it broke" is the point of sharing it. Writing to it, putting
work on its board, opening a pull or starting a preview stay the owner's.
Agents never cross accounts: a token reads only its owner's repos, whatever
its neighbours publish.

Admin means one thing — managing accounts. It does not grant a read on anyone
else's private repo, and it is not something an agent token can carry.

### Community Tools

Readable is not the same as recommended. **Community** in the top bar lists
only the repos their owners chose to publish — *Settings → Community Tools*,
with up to eight topics to file it under. A private repo cannot be published,
and making a published repo private delists it.

Publishing is a human-only control, deliberately not part of the general repo
update: it is the step that will let another account quick-start the tool, so
no agent token — whatever its scopes — can do it on your behalf.

Shared means readable, not vetted. Everyone on the instance has an account, so
you always know *who* built a tool; you still read it before you run it.

### Sharing roles and agents

The catalog has three tabs, because a repo is not the only thing worth handing
to the next person. A **role** you got right — the instructions, the model, the
budget, the scope — and the **agent** you wired up around it both publish the
same way: *the role's page → Community Tools*, *the agent's page → Community
Tools*, human-only, up to eight topics. A built-in role is refused until you
edit it; seeding already put that exact role in every account here.

What comes back is a **copy**, not a link. Copying a shared role puts it in your
own library, and the author can edit or delist theirs afterwards without
touching yours. The copy arrives closed, exactly the way a pasted subagent file
does:

- **it commits nothing** — whatever the original's write scope was;
- **it pre-approves nothing** — `allowed-tools` *grants* auto-approval, so
  carrying the author's list across would let them decide what your runs never
  stop to ask about;
- **it spawns nothing** — subagents are switched off and their definitions
  dropped, and a replaced system prompt becomes an appended one;
- the denials, the instructions and the limits come across as written.

Widening it is a separate, deliberate edit, made by you, after you have read it.

Copying an **agent** copies the recipe — provider, model, role, and the
overrides in `roles.ADOPTABLE_OVERRIDES`, the ones that shape an answer without
widening its reach — and nothing else. An agent is an account, so this cannot hand one over: no token comes with
it, the copy starts idle with no runs behind it, and the listing itself never
shows what the original has spent or how many credentials it holds. Its role
comes along only if the owner published that too, closed the same way; an agent
whose role was kept private arrives with no role rather than a borrowed one.

### Sharing a setup

The fourth tab, **Setups**, is a repository's pipeline as a recipe: its board
columns, the role behind each stage with its instructions, the notes for
agents and the monthly budget. **Publish the pipeline as a Setup** on the
repository's Settings tab lists it; a private repository's cannot be. **Copy
setup** puts it onto a repository of yours whose board has no cards yet: the
columns are copied, each stage gets a fresh agent on a closed copy of the role
(`roles.close_role`, the same pass an import gets), and the notes and budget
come across. The setup, verify and start commands never do — a command is
shell a person runs on their own machine, and rule 13 stands: gatekeep's
sentence, never someone else's.

### Quick-starting someone else's tool

A published tool gets a **Quick start** button for everyone, and pressing it
runs the owner's saved command — on this machine, as gatekeep's own user. That is
the whole risk of the feature, so a visitor's preview runs inside a
[bubblewrap](https://github.com/containers/bubblewrap) sandbox:

- it sees the system's toolchains (`/usr`, `/etc`, …) read-only and **exactly
  one writable directory, its own checkout** — not the repo store, not this
  account's home (no `~/.ssh`, no `~/.claude`), not another preview;
- it gets an empty `$HOME` on a tmpfs and an allowlisted environment — `PATH`,
  `HOME`, locale, `PORT`, `HOST` — rather than gatekeep's own;
- it has its own pid namespace, so stopping the preview stops everything it
  started.

**What it deliberately shares is the network.** gatekeep's proxy reaches the app
over loopback, so the sandbox keeps the host's network namespace, and a
sandboxed command can therefore open a connection to anything listening on
this machine's loopback — gatekeep itself included. Every gatekeep endpoint needs a
session or a token the sandbox does not have; whether *other* loopback
services on the box are as careful is a question about the box. Real network
isolation needs a userspace stack such as `pasta`, which is the next step if
this matters where you run it.

Two more things worth knowing. A checkout's `.git` is a file pointing into the
repo store the sandbox cannot see, so a start command that shells out to `git`
fails inside it. And the sandbox never quietly falls back: if `bwrap` is
missing or the kernel refuses unprivileged namespaces, a visitor's Quick start
is refused with a sentence, not run unsandboxed.

`GATEKEEP_PREVIEW_SANDBOX` is `auto` by default — your own repos run as before,
anyone else's is sandboxed. `always` sandboxes yours too, which is the right
setting for a team; `off` means nobody quick-starts anyone else's repo. There
is no value that runs a stranger's command unsandboxed. A visitor's preview
belongs to them: only they and the repo's owner can view or stop it, and it
closes the moment the repo is unpublished or made private.

Previews are capped per account (`GATEKEEP_PREVIEW_MAX`) and per instance
(`GATEKEEP_PREVIEW_MAX_TOTAL`).




gatekeep is multi-*account*, not multi-*tenant*: it runs as one OS user, and every
account's repos, runs and previews live in that user's data directory. That is
the right shape for a home server or a small team, and the wrong one for
strangers.


---

## Remote access

gatekeep binds `127.0.0.1` by default and is not reachable from anywhere else.

**Over Tailscale (recommended)** — keeps it on localhost, real TLS, tailnet only:

```bash
sudo tailscale serve --bg 8811     # then https://<host>.<tailnet>.ts.net/
tailscale serve status             # shows the name it is serving on
```

Requires HTTPS Certificates enabled for the tailnet. Use `serve`, never
`funnel` — funnel publishes to the public internet. The `--bg` form persists
across reboots. Put that `https://…ts.net` name in **Server → Address for
links** so phone messages can open the run; every device on the tailnet can then
reach the sign-in page, and nothing past it without an account.

**Deploy to tailnet** puts a repository's default branch on the same node name,
one HTTPS port per repository (`https://<host>.<tailnet>.ts.net:8443` and up),
reachable by every tailnet device without signing in. gatekeep changes the serve
config itself, which needs its account to be the Tailscale operator — once, as
root:

```bash
sudo tailscale set --operator=<the user gatekeep runs as>
```

Then turn deployments on under **Server**, and flip **Deploy to tailnet** on a
repository page. `tailscale serve status` lists every deployed port. They are
`--bg` entries, so they persist past a reboot and past an uninstall;
`tailscale serve --https=<port> off` removes one by hand.

**Over SSH** — nothing exposed at all, works if you already SSH to the box:

```bash
ssh -L 8811:127.0.0.1:8811 you@host    # then http://localhost:8811
```

**Bound to an interface** — only in password mode: with server accounts gatekeep
refuses anything but loopback, because a server password would cross the network
in the clear. In password mode, set `GATEKEEP_HOST` to a specific address (e.g. the
machine's Tailscale IP) and avoid `0.0.0.0` unless you mean it.

---

## Configuration

Every setting is an environment variable, so the same code runs from a checkout,
a systemd unit, or a container.

| Variable | Default | What it does |
|---|---|---|
| `GATEKEEP_HOST` | `127.0.0.1` | bind address |
| `GATEKEEP_PORT` | `8811` | port |
| `GATEKEEP_DATA_DIR` | `./data` | bare repos, worktrees, and the database |
| `GATEKEEP_DB_PATH` | `$DATA_DIR/gatekeep.db` | SQLite file |
| `GATEKEEP_AUTH` | `system` | `system` signs in with server accounts; `password` keeps gatekeep's own |
| `GATEKEEP_ALLOWED_GROUP` | — | only members may sign in; match it to `deploy/sudoers.gatekeep` |
| `GATEKEEP_ADMIN_GROUPS` | `sudo,wheel,admin` | membership of any makes a gatekeep admin |
| `GATEKEEP_MIN_UID` | `1000` | below this is a system account, never signed in |
| `GATEKEEP_PAM_SERVICE` | `login` | the PAM stack passwords are checked against |
| `GATEKEEP_LOGIN_MAX_FAILURES` / `GATEKEEP_LOGIN_WINDOW` | `5` / `300` | failed sign-ins before a name is locked, and for how long |
| `GATEKEEP_SUDO` | `sudo` | how gatekeep becomes another account |
| `GATEKEEP_HOST_PYTHON` | `/usr/bin/python3` | runs gatekeep's small helper as that account |
| `GATEKEEP_USER` / `GATEKEEP_PASSWORD` | `local` / `gatekeep` | first-boot account, password mode only |
| `GATEKEEP_SESSION_TTL_DAYS` | `30` | session cookie lifetime |
| `GATEKEEP_REQUIRE_LOGIN` | `1` | `0` allows anonymous reads of non-private repos (loopback only) |
| `GATEKEEP_WORKER` | off | `1` executes runs *by default*; the switch under Server settings wins once an admin has flipped it |
| `GATEKEEP_PIN_MAX_FAILURES` | `5` | wrong PIN guesses, web and phone together, before it locks (the old `GATEKEEP_NOTIFY_PIN_FAILURES` is still read) |
| `GATEKEEP_WORKER_POLL` | `3` | seconds between queue checks |
| `GATEKEEP_WORKER_SLOTS` | `3` | runs executing at once, across all repositories |
| `GATEKEEP_REPO_SLOTS` | `3` | of those, how many may belong to one repository |
| `GATEKEEP_AGENT_CLI` | `claude` | the coding-agent binary |
| `GATEKEEP_PERMISSION_MODE` | `acceptEdits` | passed to the CLI |
| `GATEKEEP_RUN_MAX_BUDGET` | `5.0` | USD ceiling for a run whose role sets none |
| `GATEKEEP_RUN_TIMEOUT` | `1800` | seconds before a run is killed |
| `GATEKEEP_RUN_BASH_SECONDS` | `300` | longest one shell command in a run may take; runs get no background shells |
| `GATEKEEP_RUN_STALL_SECONDS` | `600` | a run silent this long is stopped (never less than a prompt's wait) |
| `GATEKEEP_WORK_DIR` | `$DATA_DIR/work` | where run checkouts are built |
| `GATEKEEP_PREVIEW_DIR` | `$DATA_DIR/previews` | where preview checkouts are built |
| `GATEKEEP_CHAT_DIR` | `$DATA_DIR/chat` | where an Ask checkout is built |
| `GATEKEEP_CHAT_MAX_BUDGET` | `3.0` | USD ceiling for one whole conversation |
| `GATEKEEP_CHAT_TIMEOUT` | `300` | seconds before one answer is killed |
| `GATEKEEP_CHAT_HISTORY` | `20` | messages replayed to the model each turn |
| `GATEKEEP_PREVIEW_HOST` | `127.0.0.1` | what a previewed app binds |
| `GATEKEEP_PREVIEW_PORT_MIN` / `_MAX` | `8900` / `8949` | ports handed to previews |
| `GATEKEEP_PREVIEW_MAX` | `3` | previews one account may run at once |
| `GATEKEEP_PREVIEW_MAX_TOTAL` | `max(4×MAX, 12)` | previews the whole instance may run at once |
| `GATEKEEP_PREVIEW_SANDBOX` | `auto` | `always` sandboxes your own too; `off` disables cross-account previews |
| `GATEKEEP_BWRAP` | `bwrap` | the bubblewrap binary |
| `GATEKEEP_PREVIEW_SANDBOX_RO_BINDS` | — | extra `src:dst` read-only paths inside the sandbox, comma-separated |
| `GATEKEEP_PREVIEW_BOOT` | `90` | seconds to wait for one to start listening |
| `GATEKEEP_PREVIEW_IDLE` | `1800` | seconds of no traffic before it is stopped |
| `GATEKEEP_PREVIEW_MAX_SECONDS` | `14400` | hard lifetime cap |
| `GATEKEEP_DEPLOY` | `0` | default for the Server switch that allows deployments at all |
| `GATEKEEP_DEPLOY_DIR` | `$DATA_DIR/deploys` | where deployment checkouts are built |
| `GATEKEEP_APP_DATA_DIR` | `$DATA_DIR/appdata` | one folder per repository, handed to its deployment as `APP_DATA_DIR`; never removed |
| `GATEKEEP_DEPLOY_PORT_MIN` / `_MAX` | `8950` / `8999` | loopback ports handed to deployed apps |
| `GATEKEEP_DEPLOY_TSPORT_MIN` / `_MAX` | `8443` / `8499` | HTTPS ports served on the tailnet, one per deployment |
| `GATEKEEP_DEPLOY_MAX` | `5` | deployments the instance may keep running |
| `GATEKEEP_DEPLOY_SETUP` | `600` | seconds a deployment's setup command may take |
| `GATEKEEP_DEPLOY_BOOT` | `180` | seconds to wait for a deployed app to start listening |
| `GATEKEEP_DEPLOY_POLL` | `5` | seconds between checks of every deployment against its branch and process |
| `GATEKEEP_DEPLOY_RESTARTS` | `3` | starts of one commit before the deployer waits for a push |
| `GATEKEEP_TAILSCALE_BIN` | `tailscale` | the tailscale binary; tests point it at a stub |
| `GATEKEEP_MAX_BLOB_BYTES` | `2097152` | largest file rendered in the browser |
| `GATEKEEP_NOTIFY` | `1` | `0` sends no phone messages and never polls the bot |
| `GATEKEEP_NOTIFY_RETRY` | `3600` | seconds a message keeps being retried |
| `GATEKEEP_NOTIFY_ACTION_TTL` | `86400` | seconds a phone button keeps working |
| `GATEKEEP_NOTIFY_PIN_TTL` | `300` | how long a tapped Approve waits for its PIN |
| `GATEKEEP_TELEGRAM_API` | `https://api.telegram.org` | the Bot API; tests point it at a fake |

The Telegram bot token and the address messages link to are not environment
variables: an admin sets them under **Server** and they live in the database.

---

## Running as a service

```bash
mkdir -p ~/.config/systemd/user
cp deploy/gatekeep.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now gatekeep
loginctl enable-linger "$USER"      # so it survives logout and reboot
```

The worker is off in the shipped copy; turn it on from **Server settings** in
the app once it is running (`GATEKEEP_WORKER=1` in the unit is only the
default, see [The worker](#the-worker)). It runs as your account, which is the
account that signs in without any further setup; see
[Server accounts](#server-accounts) for everyone else.

Once installed it starts on boot, restarts itself after a crash, and keeps the
worker, the preview reaper and the phone notifier running whether or not anyone
is logged in. `./dev.sh serve` is then only for development — do not run both,
they want the same port.

```bash
systemctl --user status gatekeep       # is it up, and what did it last print
journalctl --user -u gatekeep -f       # follow the log
```

---

## Updating

`git pull` is still how you update. What a pull does not do is rebuild the UI
(the backend serves `frontend/dist`, which is built output), install a new
dependency, or reload the running process — so the routine is:

```bash
./dev.sh update
```

which is exactly:

```bash
cd ~/gatekeep && git pull --ff-only
cd frontend && npm install && npm run build && cd ..
cd backend && ~/.local/bin/uv pip install -e . && cd ..
systemctl --user restart gatekeep
```

Database migrations run on the restart; there is nothing to do by hand. Two
things to know about the restart: a run in flight is closed as failed and its
card holds (the worker reconciles on startup), so update between runs if you
can, and queued phone messages survive it — they sit in the database until the
service is back.

If you run `./dev.sh serve` in a terminal instead of the service, `update` does
everything but the restart and says so; stop and start it yourself.

### Coming from gitit

gatekeep used to be called gitit. An install from before the rename keeps
its data — the database is picked up under its old file name on the first
boot, tokens minted with the old `gitit_` prefix still authenticate, and role
files that say `gitit-write-scope` still parse — but everything *outside* the
repository that carried the name has to be moved by hand, once:

```bash
systemctl --user disable --now gitit                      # stop the old unit
rm ~/.config/systemd/user/gitit.service
mv ~/gitit ~/gatekeep && cd ~/gatekeep
git remote set-url origin https://github.com/jaxsonoles/gatekeep.git
git pull --ff-only
./dev.sh setup                                            # the venv still points at the old package name
cd frontend && npm run build && cd ..
cp deploy/gatekeep.service ~/.config/systemd/user/         # then re-apply any GITIT_* edits as GATEKEEP_*
systemctl --user daemon-reload
systemctl --user enable --now gatekeep
```

Every environment variable is renamed `GITIT_*` → `GATEKEEP_*`, with no
fallback, so an old variable set in the unit or a shell is silently ignored —
check `systemctl --user cat gatekeep` before you trust the bind address or the
worker switch. If you used `deploy/sudoers.gitit`, the group and the sudoers
file are named `gatekeep` now; install the new file, then remove
`/etc/sudoers.d/gitit`. Everyone signs in again (the session cookie changed
name), and leftover `~/.cache/gitit` directories on server accounts are just
old run scratch and can be deleted.

---

## Tests

```bash
cd backend && .venv/bin/python -m pytest
```

Over 900 test functions across 29 files, several minutes on a laptop, no network and no tokens spent — the coding-agent
CLI is replaced by a stub that speaks the same stream-json protocol, so the whole
worker pipeline (worktree, streaming, commit, card movement, cleanup) is covered
without calling a model, and Telegram is a fake on loopback
(`tests/faketelegram.py`), so no message ever leaves the box.

The suite runs against a scratch data directory, never your real one. The file
worth keeping green is `tests/test_auth.py`: it pins the agent scope matrix and
the three things an agent must never be able to do.

---

## Layout

```
backend/gatekeep/
  main.py         app wiring, SPA serving, worker startup
  config.py       every environment variable
  db.py           schema, migrations, connection handling
  auth.py         passwords, sessions, agent tokens, the Actor type
  access.py       repo lookup and the read/write rules
  gitcmd.py       a thin wrapper around the git CLI
  worker.py       run execution — worktree, CLI, commit, cleanup
  pipeline.py     board mechanics the worker needs too — prompts, runs, handoff
  chat.py         conversations — the status brief, the prompt, the turn
                  and a plan's proposal
  roles.py        the role library, and the write scope the worker enforces
  roles/*.md      the shipped roles: spec, plan, implement, review, …
  routers/
    auth.py       login, logout, me
    repos.py      repos, tree, blobs, commits, diffs
    issues.py     issues and pull requests
    boards.py     kanban — columns, cards, dispatch, claim
    conversations.py  Ask — opening, sending, reading a conversation
    agents.py     agents, tokens, runs, audit
    roles.py      the role library (every write is human-only)
    git_http.py   git smart-HTTP so you can clone and push
frontend/src/
  pages/repo/Board.tsx    the kanban board
  guide/*.md              the in-app Guide (initials menu → Guide), one file per section
  ...
deploy/gatekeep.service      systemd user unit
```

The on-disk repos under `data/repos/` are ordinary bare repos. You can `clone`,
`fsck` or `gc` them by hand, and gatekeep will not mind.
