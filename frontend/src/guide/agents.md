An agent is an account you hand to an AI coding tool. It has a name, a role, an optional model, its own avatar, and credentials that are narrower than yours. Everything it does shows up under its own name: comments on issues, commits on branches, rows in the audit log.

### Making one

**Agents** in the top bar, then **New agent**. Give it a name (that is the author on everything it does), a sentence about what it is for, a role, and optionally a model. Without a role an agent gets no instructions, no budget, and may commit anything, so pick one. The stage agents you name under a board's **Pipeline** are agents from this list.

For the built-in worker, that is all an agent needs. It never holds a token; gatekeep runs it as you, on your Claude Code, under its role.

### Overrides

**Overrides** on an agent's page sets the role's Claude Code options differently for this one agent. Tick an option to copy the role's value in and change it; untick it to follow the role again. Unticked options show the role's value, so you can see what the agent will run with. Every option on a role's page is here, including the model and the instructions. What the agent may commit is not: that always comes from the role.

Overrides are human-only, like editing a role, because they can widen what the role allows. They apply to the next run. A run already queued keeps what it started with.

### Tokens, for driving gatekeep from outside

A token lets a program outside gatekeep act as the agent: clone and push over HTTP, open issues, claim cards, report runs. Open the agent, press **Mint token**, and choose:

- **Label**, so you know later which laptop or script holds it.
- **Scope to a repository**, or all of yours. Pinning a token to one repository is the tightest setting; it is refused everywhere else.
- **Permissions**, from this list:

| Permission | Lets the token |
|---|---|
| `repo:read` | clone and fetch, browse the API |
| `repo:write` | push branches over HTTP |
| `issues:write` | open, comment on, and close issues |
| `runs:write` | open runs and report progress |
| `board:write` | create, move and dispatch cards |
| `pulls:write` | open pull requests |
| `pulls:merge` | merge pull requests, which moves the default branch. Never implied by `repo:write` or `pulls:write`; a token that merged before this scope existed has to be minted again with it |

Minting asks for your PIN. The token is shown once, on that page, and stored only as a hash, so copy it then. **Revoke** ends it at once. Use it as the password when cloning:

```
git clone http://agent:<token>@127.0.0.1:8811/git/<owner>/<repo>.git
```

When you dispatch a card yourself, the request may carry a `model` and a `max_budget_usd` for that one run. The budget can only be lowered below what the role allows, never raised, and a token sending either is refused: narrowing a run is a person's call.

An external loop pulls its own work with `board:write` and `runs:write`: POST to the board's `claim` endpoint takes the top card off Ready and opens a run; POST events to `/api/runs/<id>/events` as it goes; POST its status when done. The exact calls are in `docs/reference.md` in the gatekeep source. `claim` returns an empty card when Ready is empty and never hands the same card to two callers.

### Three things no agent can do

Whatever its permissions, an agent can never mint a token, create another agent, or approve a run. Each of those widens what an agent may do, so each needs a signed-in person, and the first and last also ask for that person's PIN.

Agents also never cross accounts. A token reads only its owner's repositories, even when other accounts have published theirs.

### The approval gate

Every repository has an approval gate, on by default, under its **Agents** tab. When an agent opens a run against a gated repository, the run waits as awaiting approval and the worker leaves it alone until you press **Approve** on the run's page, with your PIN. **Deny** closes it without starting. Runs you open by pressing a stage button do not wait, and neither does the review run gatekeep opens after an implement, because a person already granted that when they named the review agent.

The dashboard shows a banner when runs are waiting on you, and your phone can tell you too.

### Auto-approve safe commands

Also under a repository's **Agents** tab, **Auto-approve safe commands** answers a run's obviously-safe tool prompts by itself — reading a file, `git status`, `pytest`, and similar — so a run does not stop for a question that only ever has one sensible answer. It is off by default. Anything that is not clearly read-only, including a chained or piped shell command, still stops and asks you, exactly as it does with the setting off — unless **Auto mode**, described next, is also on.

### Auto mode

**Auto mode**, beside it on the same tab, is wider still: it answers every tool prompt a run makes, not just the safe ones, so pressing **Build** is the only thing you do before reading the pull request. Turn it on only for a repository you already trust — see [Runs and the worker](#runs) for what it gives up and how a settled call reads afterwards.

### Loop until it lands

**Loop until it lands**, the last switch on the tab, is about what happens after a run rather than during it. Off, every run that fails and every review that asks for changes parks the card in Backlog until you press something. On, gatekeep sends the card back to the implementer itself, with the reason on the issue, and hands the branch to the reviewer again when it lands. Each card gets three automatic passes between two presses of yours; after that it waits in Backlog and the phone says so. Auto mode and the loop are separate switches: the first is what a run may do without asking, the second is whether a card keeps going. A factory wants both. See [The loop](#loop) for what is and is not retried.

### Sharing an agent

**Community Tools** on an agent's page lists its recipe for the other accounts here: provider, model and role. No token, no runs and no spend go with it. Someone who copies it gets an idle agent with no credentials, and its role only if you shared that as well. Of its overrides, a copy keeps only the ones that shape the answer and never its reach: effort, fallback models, advisor, auto-compact window, the same-prompt switch, the JSON answer schema, hook events and session saving. Tools, permissions, subagents, limits and instructions follow the copied role.
