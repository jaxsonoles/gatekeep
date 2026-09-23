A role is what an agent is for. It decides the instructions the agent runs under, the model and budget it may spend, and, the part that binds, what the run is allowed to leave behind. An agent has one role; many agents can share one.

### What a role carries

Open **Roles** in the top bar and any role. The top of the page is what the role is; the panels below it are how its runs call Claude Code. Each option shows the `claude -p` flag it becomes, and every one of them is saved with **Save** at the top of the page.

**Behaviour.** The name, a sentence about what it is for, and the **Instructions**. The instructions are yours alone: nothing from a card, an issue or a repository is ever added to them. **Instructions are** decides whether they are added to Claude Code's own system prompt or replace it. Keep **Added** unless you mean it: replacing drops Claude Code's own guidance on using its tools. **Same prompt on every machine** moves the machine details out of the system prompt so repeated runs hit the prompt cache.

**What it may commit** is the setting that holds whether or not the agent cooperates, because gatekeep applies it when it stages the commit, after the agent is done. **Nothing** means the run commits no files and its output is what it says. **Docs only** keeps Markdown and `docs/` and discards source changes. **Code** keeps anything except secrets, local state and `.claude/`. A spec agent that decides to write code still lands a branch with no code on it.

**Model.**

- **Model** and **Effort**. Effort runs from low to max. **Ultracode** runs subagents of its own, so it needs **Allow subagents** turned on.
- **Fallback models** are tried in order when the main model is overloaded.
- **Advisor** turns on the server-side advisor tool with the model you name.
- **Auto-compact window** is when a long run's conversation is compacted, `auto` or a token count such as `500k`.

**Tools and permissions.**

- **Tools available** and **Tools denied** shape the agent's toolset. A bare name removes a tool; a rule such as `Bash(rm *)` keeps the tool and refuses the calls that match.
- **Pre-approved** lists what the agent may do without a permission prompt. It grants, it never narrows.
- **Permission mode** can only narrow what the server allows. **plan** reads and edits nothing, **dontAsk** refuses anything not pre-approved, **default** asks before edits too, **acceptEdits** edits without asking. A run gets whichever is narrower, this or the server's setting. Nothing wider than acceptEdits is offered.
- **When a tool needs permission** is **Ask me through gatekeep**, which sends the prompt to the run's page and your phone, or **Deny it without asking**, for runs nobody will be around to answer.
- **Restricted** drops the command-running tools and confines file access to the checkout. Right for anything that only reads and writes prose.

**Subagents.** Off unless you turn on **Allow subagents**. With it off, `Task` is always denied. With it on, `Task` is taken off the denied list, and you can give the run **Subagent definitions** as a JSON object, text **Added to every subagent's prompt**, and **Keep subagent text in the transcript**. A subagent spends from the same budget, but its turns do not count toward the turn limit, so set a budget you are happy with before you turn this on.

**Limits.** **Budget (USD)** stops the run at that spend, subagents included; zero uses the server default. **Turn limit** stops the run after that many of its own turns; zero means none, and the budget is the better limit. **Timeout (seconds)** kills a run that overstays.

**Output and session.** **Answer as JSON** takes a JSON Schema: the run works as usual, then ends with an object matching it, shown in the run summary. **Keep hook events** records the repository's own hooks in the transcript. **Do not save the session** stops Claude Code keeping a session file; gatekeep's transcript is unaffected.

**Set by gatekeep** lists the flags a role cannot set and why: skipping permissions, API-key modes, plugins and skills, extra MCP servers and directories, the output format gatekeep reads, and resuming earlier sessions.

An agent can set any of these differently from its role, apart from what the role may commit. See [Agents](#agents).

### The roles that ship

| Role | Model | Cap | Commits | For |
|---|---|---|---|---|
| Triage | haiku | $0.20 | nothing | sizing and classifying a ticket |
| Research | sonnet | $1.50 | docs | investigating a question and writing up what it found |
| Spec | sonnet | $1.00 | nothing | turning an issue into a specification, posted on the issue |
| Plan | opus | $2.00 | docs | turning a specification into a file-by-file plan |
| Implement (small) | sonnet, low effort | $2.00 | code | a build the plan sized small: one or two files, nothing new to store or call |
| Implement | sonnet | $8.00 | code | writing the change and the tests that prove it; every build the plan sized medium or did not size |
| Implement (large) | opus | $15.00 | code | a build the plan sized large: several files, new state or a new service |
| Test | sonnet | $3.00 | code | adding or repairing tests |
| App | sonnet | $2.00 | code | building a small web app from gatekeep's template, for **New app** |
| Review | opus | $2.00 | nothing | reading the diff and giving the verdict that opens a pull request |
| Endpoint checker | sonnet | $2.00 | nothing | calling every route of the booted branch and saying pass or fail, the last check before a pull request opens |
| Docs | haiku | $1.00 | docs | bringing prose documentation in line with the code |
| Planner | opus | $0.75 | nothing | the Plan tab's conversation partner |
| Supervisor | sonnet | $0.50 | nothing | the Ask tab's answerer |

Spec, Implement and Review are the three the pipeline expects. Implement (small) and Implement (large) are for the two **small builds** and **large builds** slots under **Pipeline**, which a plan's size picks between; see [Issues and the board](#board). Endpoint checker is for the **endpoints** slot: it gets one extra tool, **fetch**, which reaches the app gatekeep started for it and nothing else, and it has no shell. You can edit any shipped role; doing so stops gatekeep from updating your copy on future upgrades, and makes it shareable.

### Roles are human-only

Creating or editing a role needs a signed-in person, for the same reason minting a token does: a role decides what an agent may do, so an agent that could write one could widen its own authority.

### Importing a Claude Code subagent

**Import** on the Roles page takes a Claude Code subagent file, pasted whole, from `~/.claude/agents` or a project's `.claude/agents`, and makes a role of it. It arrives able to commit nothing, pre-approving nothing and with subagents off, because the file never said what gatekeep should let it do and gatekeep does not guess. Instructions that replaced the system prompt are added to it instead. Read it, then widen it yourself.

**Download** on any role's page, yours or a shared one, saves it as that same kind of file, so a role moves between installs by hand: download here, paste into Import there. What arrives is closed the way every import is.

### Sharing and copying

**Community Tools** on a role's page publishes it for the other accounts here. What they take is a copy, in their own library, and your later edits do not reach it. A copy arrives closed the same way an import does: it commits nothing, its pre-approved list is dropped and its subagents are turned off, whatever the original said, because that list decides what a run never stops to ask about and the author should not decide that for you. **Copy to my roles** on a shared role does the same in the other direction.
