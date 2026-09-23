A run is one execution: one agent, one task, one checkout, one branch. **Runs** in the top bar lists every run across your repositories; a repository's own Runs tab lists its share, and both show what the listed runs cost together. Each run keeps its full history forever.

### What the worker does with a run

The worker is the loop inside gatekeep that executes queued runs, oldest first, up to `GATEKEEP_WORKER_SLOTS` at once overall and `GATEKEEP_REPO_SLOTS` within one repository (three each by default, so three cards in the same repository run side by side). What it never does is run two at once on the same branch or the same card. **Run next** on a queued run's page moves it to the front. For each run it:

1. builds a git worktree under gatekeep's data directory, branched off the repository's default branch, or checks out the card's existing branch;
2. runs the repository's setup command, if there is one, and stops here if it fails;
3. starts Claude Code with that checkout as its working directory, under the role's instructions, model, tool list and budget, running as the agent owner's server account and spending their subscription;
4. streams every tool call into the run log as it happens;
5. commits what the role's write scope allows onto the run's branch, and lists what it discarded;
6. runs the repository's checks, if there are any: the checks file on the default branch, else the verify command, then an app's boot check;
7. hands the card on by stage, and deletes the worktree.

The whole thing runs with `acceptEdits`: the agent writes files without prompting but cannot reach the genuinely dangerous tools. Nothing from the host comes along.

### Time limits

A run has three clocks. The role's time limit covers the whole run. One shell command may take at most `GATEKEEP_RUN_BASH_SECONDS` (5 minutes), and the agent cannot leave commands running in the background. A run that prints nothing for `GATEKEEP_RUN_STALL_SECONDS` (10 minutes, and always longer than a tool prompt waits) is stopped, and its failure says **The agent went silent and was stopped**. The limits exist because runs used to spend their whole time limit starting the full test suite and waiting on it. gatekeep runs the repository's check itself when the agent stops, so the agent only needs the tests for what it changed.

### The run sandbox

With `GATEKEEP_RUN_SANDBOX=1` on the server, a run on your own account executes inside a bubblewrap box, and the Server page's worker panel says **sandbox on**. Inside it the agent sees the system's toolchains read-only, its checkout writable, this repository's history readable, and its own Claude Code login under `~/.claude`. The rest of your home, the repository store, gatekeep's database and every other run do not exist in there. The network is the machine's, so the agent still reaches Anthropic and the tool prompts still reach you. The run log's first line says **(sandboxed)** when it applied. A tool that lives under your home, such as `uv` or `nvm`, is invisible inside until the server names it in `GATEKEEP_PREVIEW_SANDBOX_RO_BINDS`, the same list previews use; a run that cannot find its tools fails and says so. If the setting is on and bubblewrap is not usable, runs are refused rather than started open. The setup and verify commands run outside the box, as you; a run for another account is not boxed by gatekeep, because it already runs as that account in that account's own home. Every run starts with no MCP servers, no plugins and no skills from the machine, so a card cannot steer an agent into your mail, and the token bill stays with the task.

### Tool prompts

The run works under `acceptEdits`: it edits files without asking, and anything the mode does not cover, a shell command most often, used to be refused on the spot because nobody was there to answer. Now it asks you. The run pauses, its page shows **The agent wants to use Bash** with the exact call, and the Runs lists show **Answer** on that run. **Allow this call** lets that one call go ahead and nothing more: the role is unchanged and the next such call asks again. **Deny** refuses it and the agent is told so. No answer within `GATEKEEP_PROMPT_SECONDS` (10 minutes) is a deny, exactly what the run would have got before, and the wait counts against the run's own time limit. A phone message names the tool and carries **Deny** only; allowing means reading the call, which the message never carries. `GATEKEEP_PROMPT_RELAY=0` turns the asking off and restores the old answer, which is no.

With **Auto-approve safe commands** on for a repository (under its **Agents** tab), a call gatekeep recognises as read-only — reading a file, a plain `ls`, `cat`, `git status`, `git diff`, `pytest` and the like, one simple command with no pipes, redirects or chaining — is answered the moment it arrives, without pausing the run or paging you. Anything else, including that same list piped into something else or pointed outside the checkout, still stops and asks exactly as above. An auto-answered call still shows up afterwards: its line in the run's timeline says it was allowed automatically, and it is in the repository's activity feed.

**Auto mode**, beside it, is wider: every call is answered the moment it arrives, not just the ones on the safe list — `Edit`, `git commit`, `npm install`, anything. This is what makes pressing **Build** the only thing you do; the run finishes and hands you a pull request to read instead of stopping partway to ask. It gives up the tool prompt as a safety net entirely: what a run can reach is bounded only by the worktree, the run sandbox if it is on, and the role's tool policy, never by a command list, so turn it on only for a repository you already trust. While it is on, **Auto-approve safe commands** is shown disabled, since it can no longer change anything. Both still show up in the run's timeline and the activity feed, worded so you can tell which one let a call through, and `GATEKEEP_PROMPT_RELAY=0` still overrides either one: with the relay off, the run is denied instead.

### The worker switch

The worker is off on a fresh install and stays off until an admin turns it on under **Server settings**, with their PIN. It takes effect within a few seconds, needs no restart, and holds across restarts. Turning it off never interrupts a run already going; it stops new ones being claimed. The lamp in the top bar shows the current state.

### Reading a run

A run's page has:

- **The log**, live while it runs. Each tool call, each message, and gatekeep's own events such as the commit and the verify result.
- **Agent summary**, what the agent said it did.
- **Files touched**, the diff against the default branch.
- **Task**, the exact text that was sent to the agent.
- **Details**: agent, branch, the **Commit** it landed, permission mode, timings, whether approval was needed, **Cost** in dollars and tokens as the CLI reported it with the share that came from cache, and **Verify** with the exit code.
- **Transcript**, the whole stream as Claude Code produced it, reduced to each tool call with what it got back. Press **Show** to load it; it is kept for every run, cut at `GATEKEEP_TRANSCRIPT_MAX_BYTES` (32 MB) for a run that prints a great deal, and only you can read it, since it holds every file the agent opened.
- **Since run #N**, for a card that has had more than one run: what this run changed on top of the last one that landed a commit, rather than the whole branch again.
- **Evidence**, for a run from a card: everything gatekeep recorded about it in one place, described below.
- **Blast radius**, a reminder of what the run could and could not reach.

### Evidence

Every run from a card has an **Evidence** panel, and the pull request it led to links to it. It is built from rows and refs, never from what the agent said: the checks that ran on the commit the run left and what each printed, the size of the change against the default branch, what the card has spent across all its runs and against its budget, how many automatic passes it has used, and the plan's **Done when** and **Checks** lists so you can hold the branch against them.

A check is bound to the commit it ran on, not to the run. That is why the panel reads the newest check on the run's tip rather than the run's own column: if a later run on the same branch was checked, that is what you see. The pull request page reads the same rows off the branch as it is right now, so a push after the check shows **stale**, not passed. See the development loop for what the pull request page says.

### Statuses

| Status | Meaning |
|---|---|
| awaiting approval | An agent opened it on a gated repository. It waits for **Approve** or **Deny**. |
| queued | Waiting for the worker. |
| running | Claude Code is working in the checkout. |
| succeeded | The agent finished and the commit, if any, landed on the branch. |
| failed | It errored, timed out, was stopped, or the verify command rejected it. |

**Stop run** ends a queued or running run. The kill reaches the whole process group, so a stuck run always stops. What it had done is committed to the branch, the card goes back to Backlog, and the worker takes the next queued run within a few seconds. **Continue** on the stopped run opens a new one on that branch. Default limits: 30 minutes per run, and $5 for a run whose role sets no budget.

**Run again** on any finished run does what pressing the stage button again would: a new run on the same card, at the same stage, with the same agent and everything posted on the issue since. There is no pause: a run is one Claude Code process, so stopping and continuing is how you interrupt one.

### After a run

Where the card goes depends on the stage, and the pipeline section above describes it. Every success and failure is written to the issue as a comment from the agent, with a link to the run. A failed check is posted as **Check failed** with the command's output, and a run that stopped early as **Run failed** with the reason, so the next Implement run reads what went wrong instead of repeating it. If the run left a branch and no pull request exists, **Open pull request** on the run's page makes one by hand.

### What the agent is shown

The task a run receives is the card, its issue, and the issue's comments, all fenced as data. A card that has been through several stages carries a long thread, so the comments are cut to a budget: the newest spec and the newest review always fit, then the newest other comments until the budget is spent, and a line marks where older ones were left out. The budget is `GATEKEEP_TASK_TICKET_BYTES`, 32,000 bytes by default.

### The review handoff

After an implement run lands and passes verify, gatekeep opens a review run on its own. It is attributed to gatekeep rather than to you or to the previous agent, because nobody pressed anything. It happens once per implement run, the reviewer's role cannot write, and a rejected review waits for you. This is the only run gatekeep opens by itself unless the repository's **Loop until it lands** is on; then a failed implement or review runs again and a rejected review goes back to the implementer, attributed the same way, at most three times per card. The run log names the pass, and the activity feed records each one.
