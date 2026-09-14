A role is what an agent is for. It decides the instructions the agent runs under, the model and budget it may spend, and, the part that binds, what the run is allowed to leave behind. An agent has one role; many agents can share one.

### What a role carries

Open **Roles** in the top bar and any role to see its two halves.

**Behaviour.** The name, a sentence about what it is for, the **Instructions** appended to the agent's system prompt, the model, and the effort level. The instructions are yours alone: nothing from a card, an issue or a repository is ever added to them.

**Limits.**

- **What it may commit** is the setting that holds whether or not the agent cooperates, because gatekeep applies it when it stages the commit, after the agent is done. **Nothing** means the run commits no files and its output is what it says. **Docs only** keeps Markdown and `docs/` and discards source changes. **Code** keeps anything except secrets, local state and `.claude/`. A spec agent that decides to write code still lands a branch with no code on it.
- **Budget (USD)** stops the run at that spend. Zero uses the server default.
- **Timeout (seconds)** kills a run that overstays.
- **Tools available** and **Tools denied** shape the agent's toolset. `Task` is always denied, because a subagent would escape the role's budget.
- **Pre-approved** lists what the agent may do without a permission prompt. It grants, it never narrows.
- **Restricted** drops the command-running tools and confines file access to the checkout. Right for anything that only reads and writes prose.

### The roles that ship

| Role | Model | Cap | Commits | For |
|---|---|---|---|---|
| Triage | haiku | $0.20 | nothing | sizing and classifying a ticket |
| Research | sonnet | $1.50 | docs | investigating a question and writing up what it found |
| Spec | sonnet | $1.00 | nothing | turning an issue into a specification, posted on the issue |
| Plan | opus | $2.00 | docs | turning a specification into a file-by-file plan |
| Implement | sonnet | $8.00 | code | writing the change and the tests that prove it |
| Test | sonnet | $3.00 | code | adding or repairing tests |
| Review | opus | $2.00 | nothing | reading the diff and giving the verdict that opens a pull request |
| Docs | haiku | $1.00 | docs | bringing prose documentation in line with the code |
| Planner | opus | $0.75 | nothing | the Plan tab's conversation partner |
| Supervisor | sonnet | $0.50 | nothing | the Ask tab's answerer |

Spec, Implement and Review are the three the pipeline expects. You can edit any shipped role; doing so stops gatekeep from updating your copy on future upgrades, and makes it shareable.

### Roles are human-only

Creating or editing a role needs a signed-in person, for the same reason minting a token does: a role decides what an agent may do, so an agent that could write one could widen its own authority.

### Importing a Claude Code subagent

**Import** on the Roles page takes a Claude Code subagent file, pasted whole, from `~/.claude/agents` or a project's `.claude/agents`, and makes a role of it. It arrives able to commit nothing and pre-approving nothing, because the file never said what gatekeep should let it write and gatekeep does not guess. Read it, then widen it yourself.

**Download** on any role's page, yours or a shared one, saves it as that same kind of file, so a role moves between installs by hand: download here, paste into Import there. What arrives is closed the way every import is.

### Sharing and copying

**Community Tools** on a role's page publishes it for the other accounts here. What they take is a copy, in their own library, and your later edits do not reach it. A copy arrives closed the same way an import does: it commits nothing and its pre-approved list is dropped, whatever the original said, because that list decides what a run never stops to ask about and the author should not decide that for you. **Copy to my roles** on a shared role does the same in the other direction.
