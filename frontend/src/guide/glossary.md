| Word | What it means here |
|---|---|
| **Issue** | A unit of work, filed on a repository. The front door: everything else hangs off it. |
| **Card** | The issue's shadow on the board. It carries the stage it was last sent to, its branch, and its position in a column. |
| **Board** | One per repository. Columns with roles; cards move between them as runs happen. |
| **Column role** | backlog, ready, doing, review, done or plain. The role is what gatekeep moves cards by; the name is a label. |
| **Stage** | One of spec, implement, review or endpoints. You send a card to the first three; endpoints is gatekeep's own hop. |
| **Endpoint check** | gatekeep starts the branch's app with no secrets and an agent calls its routes with the **fetch** tool. Pass opens the pull request; fail sends the card back like a review asking for changes. |
| **Size** | The plan's one-word estimate of a build: small, medium or large. Kept on the card, and it picks which implement agent builds it. |
| **Done when** | The plan's acceptance criteria, one per line. The reviewer checks the branch against them. A plan without the list is not built until you press **Build**. |
| **Pipeline** | The fixed order spec, implement, review, pull request, and the setting that names an agent for each stage. |
| **Run** | One execution: one agent, one task, one checkout, one branch, one log. |
| **Worker** | The loop inside gatekeep that executes queued runs, several at once. Off until an admin turns it on. |
| **Worktree** | The disposable checkout a run works in. Deleted when the run ends. |
| **Verify command** | A command run in the checkout after the agent commits. A card reaches Review only if it exits zero. |
| **Checks file** | `.gatekeep/checks.toml` on the default branch: named check commands that replace the verify command. Read from the default branch, never from the branch being checked. |
| **Check** | One run of a check command, recorded as a row bound to the commit it judged. A pull request reads the checks on its current tip; a commit with none is not checked, and one the branch moved past is stale. |
| **Evidence** | A run's bundle: its checks, the size of its change, the card's spend and passes, and the plan's Done-when and Checks lists. On the run's page, linked from the pull request. |
| **Card budget** | What one card's runs may cost together. Set on the card; once spent, nothing is dispatched for it until raised. |
| **Verdict** | The first line of a review, `Verdict: approve` or `Verdict: request changes`. Only an explicit approve opens a pull request. |
| **Finding** | One line of a review under the verdict: a lens, block or note, a file and line, and what is wrong. Kept against the commit the review judged. |
| **Risk** | How much a change could break, from the paths it touches: low, medium, high or unclassified. Decided once per commit under `.gatekeep/risk.toml` on the default branch. |
| **Readiness** | Whether the evidence is in and green: checks passed on the tip, a review approved the tip, no blocking finding, up to date, mergeable. Read off the rows each time. Not risk. |
| **Pull request** | A request to land a branch on the default branch, opened by gatekeep on an approved review and merged by you as a merge commit, a squash or a rebase. |
| **Agent** | An account you hand to an AI coding tool. Has a name, a role, an optional model and, if you mint one, a token. |
| **Role** | What an agent is for: instructions, model, effort, budget, timeout, tools, and what it may commit. |
| **Write scope** | The part of a role that binds: nothing, docs only, or code. Applied by gatekeep when it stages the commit. |
| **Token** | An agent's credential for reaching gatekeep from outside. Minted by a person, shown once, scoped by permission and optionally to one repository. |
| **Scope** | A permission on a token: `repo:read`, `repo:write`, `issues:write`, `runs:write`, `board:write`, `pulls:write`, `pulls:merge`. |
| **Merge gate** | gatekeep's answer on every open pull request: merge, hold or human, from risk, readiness and the two switches. Dry run until an admin turns it live; in dry run it only writes its answer down. |
| **Approval gate** | A repository setting, on by default, that makes runs opened by agents wait for a person. |
| **Awaiting approval** | The status of a run stopped at the gate. |
| **Actor** | Whoever a write is attributed to: a person or an agent. Every row in the audit log has one. |
| **Tool prompt** | A running agent asking whether one tool call may go ahead. Answered on the run's page, or denied from the phone. One call, never the policy. |
| **Audit log** | Every write on a repository, with its actor and time. Under the repository's Audit tab, and only its owner can read it. |
| **PIN** | A 4-to-8-digit code asked for on top of your session when you spend money or hand out authority. |
| **Preview** | A branch checked out and run by its start command, reached through gatekeep. Also called Quick start. |
| **Start command** | The one line that runs a repository, set by the owner, with `$PORT` and `$HOST` provided. |
| **Sandbox** | The confinement a visitor's Quick start runs in: one writable directory, empty home, own process namespace, shared network. |
| **Ask** | A repository's supervisor conversation. Reads the code and a status brief; changes nothing. |
| **Plan** | The conversation that sets up an empty repository, ending in a proposal you approve. |
| **Proposal** | The planner's suggested README, decisions doc and first issues. Applied whole or refused whole. |
| **Internal** | A repository that is not private. Readable by every account on this gatekeep, and by nobody without one. |
| **Published** | An internal repository, role or agent its owner listed in Community. |
| **Server account** | Your login on the machine gatekeep runs on. It is your gatekeep account, and your runs run as it. |
| **Connector** | A credential you lend gatekeep: a mailbox, a URL with a token, or one of your repositories. Sealed on the server, read only at the moment gatekeep makes a call for you. |
| **Server agent** | The page that reads out your account's Claude Code: plan usage, sessions, connectors, settings. |
