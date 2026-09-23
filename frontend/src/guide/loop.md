This is the whole process, from an idea to merged code, as you will experience it.

### 1. Open an issue

Press **New issue** on the Issues tab. The title is the ask, written as an instruction. The description is what "done" looks like: which files matter, what must keep working, what would make you reject it. Markdown works. The issue lands in Backlog on the board as a card.

Everything you write in an issue reaches the agent as data, inside a fence, labelled as the task. It is never composed into the agent's instructions. That is why a card cannot talk an agent into ignoring its role.

### 2. Send it to a stage

On the issue's page there is a pipeline panel with the stage buttons.

- **Plan** runs the spec stage: an agent reads the code and posts a plan on the issue. Nothing is committed. When the plan lands, the implement stage starts on it by itself. Use it for anything bigger than a one-liner.
- **Build** runs the implement stage: an agent writes the change and its tests on a branch, then hands the branch to the reviewer. Press it directly to skip the plan.
- **Review again** re-reviews the branch a card already has and posts a fresh verdict.

Pressing a button moves the card to Ready. Ready means queued. When the worker claims it, the card moves to In progress and a run opens. You can follow the run live from the card, the issue, or the Runs tab.

If the board has no agent set for that stage, the button asks you to pick one for this run. Set them once under **Pipeline** on the board and it stops asking.

### 3. A plan comes back, and is built

The spec agent posts its plan as a comment on the issue, under **## Spec**. If the board names an implement agent, gatekeep starts the build straight away, once, and the plan is its brief. This is the same step as approving a plan in Claude Code and letting it carry on.

Every plan carries three lists: **Done when**, the acceptance criteria, one statement per line that the reviewer marks true or false; **Checks**, the tests or commands the builder should write or run to prove it; and **Out of scope**, what the change leaves alone. The reviewer goes through the Done-when list line by line, so it is the part to read when you want to know what a plan promises. Checks are read as evidence; the only command gatekeep runs is the repository's own **verify command**.

The plan ends with **Open questions**. If anything is listed there, the card waits in Backlog instead of being built. Answer in a comment or edit the issue, then press **Build**, or press **Plan** again for a new plan. A plan with no **Done when** list waits the same way, and the issue page says which of the two held it. Pressing **Build** on such a card builds it anyway; the button warns you first. The card also waits when the board has no implement agent set.

The plan also ends with **Size**: small, medium or large, the agent's estimate of how much building there is. That one word is how the builder is chosen. A small plan goes to the agent named under **small builds** on the board's **Pipeline**, a large one to **large builds**, and medium or no size to the implement agent, as does any size whose slot is empty. The size stays on the card, so a **Build** you press later and a pass the loop opens go to the same builder, until the next plan says otherwise. Nothing but a plan sets it.

### 4. An implement run lands, and gets reviewed

When the implement agent finishes, gatekeep commits what the role allows onto the card's branch and runs the repository's checks against it: the checks file on the default branch, or the verify command when there is no file, and an app's boot check last. A card only moves forward if every one of them passes. Each check is recorded against the exact commit it ran on, which is what the pull request page reads later.

Then gatekeep opens a review run on its own. This is the one run nobody presses a button for. The review agent reads the diff and posts a verdict on the issue. Its report starts with a line that says `Verdict: approve` or `Verdict: request changes`, and under it one line per finding in a fixed shape: a lens in brackets (correctness, security, data, infra or performance), a severity (**block** or **note**), the file and line, and what is wrong. gatekeep keeps those lines against the commit the review judged, shows them on the pull request, and treats a **block** on the current tip as unresolved until a later review of a newer tip does not repeat it.

- An explicit approve opens a **pull request**. The card moves to Review, which on the board means "a pull request is waiting for you". On a repository with a start command and an **endpoints** agent named under **Pipeline**, one more hop comes first; see below.
- Anything else, a request for changes, a hedge like "fine with fixes", or no verdict line at all, sends the card back to the implementer with the findings on the issue: to Backlog for you, or, with **Loop until it lands** on, straight into the next implement run.

An approval that only says so twice still approves: "approve, no change needed" and "approve, nothing to fix" open the pull request. A condition attached to the approval does not. "Approve once the test lands" is a condition, and the card goes back.

A review that runs out of budget after it has written its verdict still delivers it. The run is recorded as failed, because it was, but the verdict is posted on the issue as a review rather than as an exit code, so the next implement pass reads the findings. That review is not run again, because its answer is already on the issue, and the card waits in Backlog for you to send it on.

If no review agent is set, the pull request opens as soon as the implement run lands. An implement run that changed nothing is not reviewed; the card goes to Backlog with the agent's summary on the run.

A branch is also never reviewed twice unchanged. If an implement run leaves the branch exactly as the last review found it, the card stops in Backlog and says "the branch has not changed since the last review". That is the two agents disagreeing about a tree neither is editing, and it is yours to settle: read the findings on the issue and either make the change yourself or edit the issue to say what you want instead.

The reviewer is told what the repository's check said about the branch and is asked not to run the suite itself. The implementer is asked to run only the tests for what it changed. gatekeep runs the whole check after every implement run, so neither has to.

### 4b. The endpoint check

For a web app, a green suite and a clean diff still leave one question open: does it run? When the repository has a start command and the board names an **endpoints** agent, gatekeep answers it before the pull request opens. It starts the branch's app on this machine, on loopback, with no secrets and an empty data directory, and opens a run for the agent with a **fetch** tool that reaches that app and nothing else. The agent reads the code to find the routes, calls each one it can reach, checks them against the plan's **Done when** list, and posts a report on the issue under **## Endpoints** ending in `Verdict: pass` or `Verdict: fail`.

A pass opens the pull request. A fail, a report with no verdict line, or an app that never came up sends the card back exactly as a review that asked for changes: to Backlog with the report, or straight into the next implement run with **Loop until it lands** on. The verdict is recorded as a check on the commit, so the same tree is never booted and probed twice, and the pull request's checks box shows it beside the others. This hop is gatekeep's alone: there is no button for it, and a repository without a start command skips it. **New app** names an **App checker** for you.

### 5. Changes were requested

Read the reviewer's findings on the issue. Press **Build** again and the next run reads them and works on the same branch. Or fix it yourself: clone the branch, push, and press **Review again**.

With **Loop until it lands** on under the repository's **Agents** tab, you do not press anything: gatekeep opens the next implement run itself, the run reads the findings, and the branch goes back to the reviewer when it lands. The same happens when a run fails: a run that timed out, ran out of budget, exited badly or failed the repository's check runs again, starting from the reason on the issue. The card's run log says which automatic pass it is on.

The loop is capped. Each card gets three automatic passes between two presses of yours (the server setting `GATEKEEP_LOOP_PASSES`). The review that follows every implement run does not count. After the third pass the card waits in Backlog and the phone says so. Pressing any stage button starts the count over. A run you stopped, a spec, a setup command that failed and a check that timed out are never retried.

Nor is a run that stopped because Claude Code could not answer, such as a session or usage limit reached, or a sign-in that expired. That is not the card's failure, and running it again straight away would only reach the same limit and spend the card's passes getting there. The card waits in Backlog, the run says which limit it hit, and the reason is kept off the issue so the next agent does not read your quota notice as part of the task. Send the card on again once the limit resets.

### 6. Merge

Open the pull request. It is titled after the card, authored by the agent that wrote the branch, and carries the agent's own summary and the reviewer's report, with a link to the run's **Evidence**. Above the diff, a readiness box answers two separate questions. **Ready** or **Not ready** is whether the evidence is in and green, five facts read off the rows and the refs every time you look: the checks passed on this exact tip, a review approved this exact tip, the review left no blocking finding, the branch is up to date with the base, and git can merge it cleanly. Each one that is false says why. Beside it, **risk** is how much the change could break if the evidence were wrong: **low** for a small change to prose alone, **high** when it touches anything on the always-high list (the rules an agent runs under, the checks and policy files, secrets, auth, migrations and schemas, dependency files, deploy files, anything executable), **medium** for everything else, and **unclassified** for an empty diff, a binary or a policy file that could not be read. Risk is decided once per commit from the paths it touches and kept; it never changes readiness and readiness never changes it.

Under those two, the **merge gate** says what it makes of them: **The gate would merge this** when the risk is low, every readiness check is true, every changed path is one the policy lets it land (prose, unless `.gatekeep/risk.toml` says otherwise) and the repository's **Auto merge** is on; **The gate leaves this to you** when the evidence is in and the change is medium or high risk; **The gate is holding this** whenever anything is missing, stale, failed or unclassified, and while the server's gate is in dry run. Each answer is numbered and kept, so the run log, the pull request and the Server page all name the same decision. The gate looks the moment a pull request opens and again every half minute. Until an admin turns it live under **Server settings**, it merges nothing, whatever it says. Merging or closing yourself over its answer is always allowed and is written in the audit log with the decision it overrode. Under it, a checks box says what the branch's current tip has been checked with, read off the check rows rather than copied into the description: **passed** means every check ran green on this exact commit; **stale** means the branch, or the default branch under it, moved after the last check, so the verdict is about an older tree; **not checked** means nothing has run against this tip. Only the owner sees what a check printed. Under it, a status line says whether the branch merges cleanly.

You rarely see stale for long. A push to the pull request's branch, and any push or merge that moves the default branch under it, queues the checks again on the new pair of commits, once per pair. The worker runs them exactly as it does after an implement run, in a throwaway checkout, with no agent involved and nothing committed, after any run that is already waiting. The box shows **queued**, then **running**, then the verdict. A queued check takes a worker slot, so it waits while the worker is off. Look at the diff, then press the merge button. It confirms first: for a merge commit or a squash you can edit the commit title and message; a rebase writes no commit of its own. Merging moves the default branch, moves the card to Done, and closes the issue. **Close pull request** instead sends the card back to Backlog with its branch kept.

The default branch does not have to be where the branch started. If other work landed first, the merge brings both together. The arrow next to the merge button picks how, and the choice is remembered:

| Method | What lands on the default branch |
|---|---|
| **Create a merge commit** | Every commit on the branch, joined by one merge commit. The default. |
| **Squash and merge** | One commit holding all the branch's changes. Its title is the pull request's title and number; its message lists the commits it squashed. |
| **Rebase and merge** | The branch's commits, replayed on the default branch one by one with their messages and authors kept. |

The status line turns red when the branch touches the same lines as something that already landed. It names the conflicting files, and the merge button is disabled until they are resolved: bring the branch up to date with the default branch in a clone, fix the files, push, and the page will show green. A branch with no commits the default branch lacks cannot be merged either; there is nothing to land.

### What happens when something goes wrong

Every non-success goes to Backlog for a person: a failed run, a run you stopped, a verify command that failed, a denied run, a closed pull. The branch is kept. Nothing retries by itself unless **Loop until it lands** is on for the repository, and then only a failed implement or review, a capped number of times. The reason is on the issue as a comment and on the run, as one sentence of what went wrong and one of what to try. The phone gets the same two sentences.

### One card, one branch

A card has one branch for its whole life. A second implement run, a fix after review, and a re-review all work on it, and the card has one pull request that a second pass updates rather than duplicating.
