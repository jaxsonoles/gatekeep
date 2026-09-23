Every repository has one board, made the first time you open the tab. Every issue is a card on it, and the card is how gatekeep tracks work: which stage it was last sent to, which branch it owns, which run is going.

### Columns and what they mean

Columns have a name and a role. The name is a label you can change. The role is what gatekeep moves cards by, and it is fixed to one of five meanings:

| Role | Meaning |
|---|---|
| backlog | Issues land here, and a card comes back here when its review asked for changes. Send one to spec or straight to implement. |
| ready | Queued. The worker picks these up in order. |
| doing | An agent is working. |
| review | A pull request is waiting for you. |
| done | Merged. |

A sixth role, plain, is for columns you use by hand, for example a Blocked column. gatekeep never moves a card into or out of a plain column.

You can rename a column, change its role, set a WIP limit, add columns with **Column**, or delete an empty one from **Column settings**. The five roles above should each exist once; a board with no review column has nowhere to put a pull request.

### Cards

Click a card's title to open it. From there you can send it to a stage with the same buttons the issue page has, open the issue or the current run, or **Remove from the board**. A card whose review asked for changes wears a **changes requested** badge in Backlog, in place of the run's green one; the findings are on the issue, and **Build** sends them to the implementer on the same branch. Removing a card does not close the issue. A card with a run queued or running cannot be removed: open the run from its **Run #** button and press **Stop run** first. Otherwise the run would keep going with no card to reach it from, and the worker would stay busy with it while everything behind it waited.

Cards can be dragged between columns, and dropping one between two others keeps that order. Dragging is bookkeeping: only a stage button starts a run for the built-in worker. A card sitting in Ready with no run is what an external agent polling the claim endpoint takes next (see Agents and tokens).

**Blocked by.** A card can wait for another card on the same board: open it and set **Blocked by #**. A blocked card shows a **blocked by #N** badge, its stage buttons answer with the reason, and the claim endpoint skips it, until the blocker's column has the done role. Once it does, the badge reads **after #N** and the card can be sent.

**Budget.** Beside it, a card can carry a budget of its own: what all its runs may cost together, in dollars as Claude Code reports them. Once spent, no run is dispatched for that card, by you or by the loop, until you raise it. The repository's monthly budget bounds the month; this bounds one card that keeps not converging. 0 is no cap. Only a person sets it, and the run's **Evidence** panel shows the spend against it.

**New issue** at the bottom of Backlog opens an issue and adds its card in one step. Any issue that is not on the board yet shows **Add to board** on its page.

### The Pipeline button

**Pipeline**, top right of the board and owner-only, is where you name the agent for each stage: spec, implement, review and endpoints, and the two sized builders. These are the board's only settings.

- Leaving spec or implement empty makes the button ask you to pick an agent each time.
- Leaving review empty means the pull request opens as soon as an implement run lands, with no review.
- Leaving endpoints empty skips the endpoint check. Name one on a repository with a start command and gatekeep boots the branch and calls its routes after the review approves, before the pull request opens; see [the development loop](#loop).

**Small builds** and **large builds** are two more slots under implement. Every plan ends with a **Size** line, small, medium or large, and that word picks the builder: a card whose plan said small goes to the agent in **small builds**, large to **large builds**, and medium, no size, or an empty slot to the implement agent. Only a plan sets a card's size; the badge on the card shows it. Pressing **Build** honours it, and the next plan rewrites it. Picking an agent by hand when the button asks overrides it for that run. The shipped Implement (small) and Implement (large) roles are made for these slots, and **New app** fills the large one for you.

Naming a review agent is what lets gatekeep hand every finished implement run on without asking. Only a signed-in person can set these; an agent token cannot, so an agent can never make itself the reviewer of its own work.

### The repository's agent policy

The repository's **Agents** tab holds seven settings that shape every run against it. All seven are yours alone to change: no agent token can reach them, whatever its scopes, because they are what bounds a token in the first place.

**Agents may push.** When off, every agent token is refused at push time and on write APIs, whatever scopes it holds. Your own pushes are unaffected.

**Approval gate.** On by default. A run an agent opens against this repository starts as awaiting approval and cannot advance until you approve it from the Runs page. A run you open by pressing a stage button does not wait, because you are the approval.

**Auto merge.** Lets the merge gate land a pull request on this repository by itself: only one whose risk is low and whose every readiness check is true, and only once an admin has turned the gate live under **Server settings**. Both switches are required. Off, and the gate still writes down what it would have done on every pull request, so you can watch it before you trust it. See the development loop for what the gate decides and how.

**Verify command.** One line, run inside the run's checkout after the agent commits, as you, on this machine, with your environment but without the agent's git identity, so a test suite that makes commits names their author itself. A card only reaches Review if it exits zero. Leave it empty and Review means only that the agent stopped there, and the repository's header shows a **no check** badge until you set one. This is the setting that makes the Review column trustworthy while you are away, so set it on any repository with tests.

**The checks file.** A repository that wants more than one check declares them in `.gatekeep/checks.toml` on its default branch, one `[[check]]` table each with a `name`, a `run` command and an optional `timeout` in seconds:

```toml
[[check]]
name = "tests"
run = "cd backend && .venv/bin/python -m pytest -q"

[[check]]
name = "types"
run = "cd frontend && npx tsc -b"
timeout = 300
```

A second file beside it, `.gatekeep/risk.toml`, tunes how the pull request page rates risk. It can only add: `[high]` and `[low]` tables with a `globs` list each, and a `size_cap` under `[low]` for how many changed lines a prose-only change may have and still be low. The always-high list cannot be shortened, and a glob in both is high. It too is read from the default branch, never from the branch under review.

```toml
[high]
globs = ["app/payments/**"]

[low]
globs = ["assets/**"]
size_cap = 200
```

When the checks file exists it replaces the verify command. It is always read from the default branch, never from the branch being checked, so a branch cannot change the command that judges it; land the file through a pull request like any other change. Every check runs even after one fails, so a failed run's issue comment names all of them. A file that cannot be read counts as one failed check named `checks.toml`, and the run waits for you rather than trying again, because the branch cannot fix a file on the default branch. An app's boot check still runs last, whatever the file says. A timeout above the server's `GATEKEEP_VERIFY_TIMEOUT` is cut to it.

**Setup command.** One line, run inside the run's checkout before the agent starts, as you, on this machine: install what the verify command needs. If it does not exit zero the agent never starts, the run fails with its verify marked as an error rather than a verdict, and the output is posted on the issue.

**Monthly budget.** What this repository's runs may cost in a calendar month, in dollars as Claude Code reports them. Once it is spent, no card is dispatched here, the claim endpoint answers with a conflict, and an implement run that lands when the budget is gone goes to Backlog instead of to review, so a pull request is never opened without the review it was owed. 0 means no cap. The tab shows what has been spent so far this month.

**Notes for agents.** Free text sent with every run against this repository, after the ticket and fenced as data the same way: how to run the tests, what not to touch, where the docs live. It is not instructions and the agent is told so; the role's instructions still come only from the role. Keep secrets out of it. Every run reads it, which is why only you can write it.

### Branches and the pull request

Each card gets a branch named after it the first time it runs, off the repository's default branch. A pull request lands that branch on the default branch, and the default branch may have moved on in the meantime: gatekeep merges the two the way GitHub does, and only a conflict stops it. See [Merge](#loop) for the three ways to land a branch.
