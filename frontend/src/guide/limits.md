These are the lines gatekeep holds regardless of settings, roles or who is asking. Each one has a test behind it. Knowing them tells you what you never have to check.

**An agent's blast radius is one branch.** A run works in a disposable checkout and can only ever write its own branch. With the run sandbox on, the checkout, its own login and the system's toolchains are all it can see. Nothing touches a default branch, nothing is force-pushed, and the checkout is deleted when the run ends. The default branch moves when you press **Merge pull request**, when you approve a plan for an empty repository, and, only with the merge gate live on the server and **Auto merge** on for the repository, when the gate lands a low-risk pull request whose every readiness check is true, under a numbered decision. At no other time, and never by the worker.

**Only a person widens what an agent can do.** Minting a token, creating an agent, creating or editing a role, naming a stage agent, approving a run, publishing to Community, setting a start command or a verify command, deploying to the tailnet, turning auto merge on, linking a phone and setting the bot are all human-only. No token scope reaches any of them. Merging a pull request by token needs `pulls:merge`, a scope of its own that no other scope implies.

**The PIN stands in front of money and authority.** Approving a run, minting a token, deleting a repository, flipping the worker and turning a deployment on ask for it on top of your session. One PIN, one guess count, one lock, shared by the web and the phone. No agent can set, check or clear one.

**Subscription only, never an API key.** Every API-key variable is stripped from the environment before Claude Code starts, and a login that is not a subscription is refused before a run begins.

**The write scope is applied by gatekeep, not obeyed by the agent.** A role that may commit nothing lands nothing, however the run went. Discarded paths are listed on the run.

**Anything adopted arrives closed.** An imported subagent file, a copied role and a copied agent all arrive unable to commit, pre-approving nothing and with subagents off. Widening is your edit.

**A check is chosen by the default branch and bound to one commit.** The checks file is read from the default branch, never from the branch under test, so a branch cannot pick the command that judges it. A check's verdict is recorded against the commit it ran on; a pull request whose branch or base moved since reads stale, never passed.

**Repository text is data.** Issues, comments, card titles, commit subjects, READMEs and an agent's own earlier replies reach a model inside a fence, labelled as data. Instructions come from the role and from nothing else.

**Nothing loops unless you turn it on, and then it is capped.** By default gatekeep opens a run by itself only to carry a card forward: the build after a plan, the review after a build, and the endpoint check where one is set up, once each per run they follow. Automations you switch on are the other exception. Every other run has a person's press behind it, and a rejected review, a failed run, a failed check and a closed pull all wait in Backlog for you. **Loop until it lands** is a per-repository setting only you can flip. With it on, a failed implement or review runs again and a rejected review goes back to the implementer, at most three times per card between two presses of yours. A closed pull, a stopped run and a spec still wait for you.

**A private repository does not exist to anyone else.** Not a forbidden page, a not-found one, over the API and over git alike.

**A preview reads and a conversation answers.** A preview's checkout has no branch to move, and neither has a deployment's: it is replaced at every push, never committed to. An Ask or Plan conversation has no commit step, whatever its role says.

**Phone messages are titles.** Repository, card, agent, outcome and cost. Never a diff, a log line, the task or the agent's words. A button works once, for one person, for one day.

**Your runs are yours.** They run as your server account, on your Claude Code, and never as anyone else. Another account's work crosses into gatekeep only as a patch.

**Nothing starts on its own.** The worker is off until an admin turns it on with their PIN. Starting the server never begins a run. Deployments are off until an admin turns them on, and a repository is not on the tailnet until its owner turns it on with their PIN; a deployment that was on comes back after a reboot because it was, and for no other reason.
