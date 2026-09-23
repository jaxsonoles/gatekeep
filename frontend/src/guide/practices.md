gatekeep is built so you can fill the board, walk away, and come back to work that is done and checked. These are the habits that make that true.

### Write the issue for the reader who has no context

The agent gets the issue and its comments, and nothing you did not write down. Put in the title what to do, as an instruction. Put in the description what done looks like, which files or modules matter, what must keep working, and anything you already know that would take the agent twenty minutes to rediscover. A one-line issue produces a one-line understanding.

### Set a verify command on every repository with tests

The repository's **Agents** tab, **Verify command**. Without it, Review means "the agent stopped here". With it, a card reaches Review only when the tests passed, and the phone tells you when the check rejected a run. This is the single setting that most changes what you can trust while you are away.

### Put context where a run will find it

A run reads four things and nothing else. `CLAUDE.md` in the repository, at the root and in any directory, is the rules a run must follow; Claude Code loads it on its own, so a directory's own file is how you give one part of the code its own rules. Files under `docs/` are what a plan cites and a builder reads when the plan names them. **Notes for agents** on the repository's **Agents** tab is what you want every run told, fenced as data. A role is what a kind of run must do. Skills under `.claude/skills/` never reach a run; a reusable instruction is a role, which you can publish and adopt under Community. Nothing else on the machine is read.

### Spec first when you cannot describe done

**Plan** costs under a dollar and posts a plan on the issue before any code is written, then the build starts on it. If you want to read the plan before anything is built, leave the board's implement agent unset and press **Build** yourself. For a one-liner, skip the plan and press **Build**.

### Name a review agent

Under **Pipeline** on the board. With a reviewer set, every implement run is read by a second agent before it reaches you, and only an explicit approve opens a pull request. The shipped Review role uses the strongest model with a two-dollar cap, which is cheap for what it catches.

### Name the sized builders

**Pipeline** has **small builds** and **large builds** beside implement. Put the shipped Implement (small) and Implement (large) roles on them and the plan decides: a one-route change costs a fraction of a full build, and a rebuild gets the strongest model and the time to finish, without you choosing either.

### Keep roles narrow and widen on purpose

Give an agent the role for its job and no wider. A Docs agent that can only commit docs cannot break the build even if it tries. When you import or copy a role it arrives unable to commit; read it, then widen it yourself. Leave **Allow subagents** off and the pre-approved list short.

### Read the run, not only the pull request

The run's page shows what was discarded by the write scope, what the verify command said, and what the run cost. A branch that looks fine but cost eight dollars and discarded three files is telling you the issue was unclear.

### Use the approval gate for agents you do not drive yourself

For an external loop with a token, leave the approval gate on so every run it opens waits for you. For cards you press yourself the gate does not slow you down, because you are the approval.

### Link your phone

A spec that landed, a review that asked for changes, a run that failed: each is a moment where the pipeline is waiting on you. With Telegram linked and a PIN set, you can deny or approve from wherever you are and the board keeps moving.

### Watch the spend

**Server agent** shows the plan's usage windows next to what gatekeep spent. If a week's window is filling faster than you expect, the run log's cost column and the per-role budgets are where to look.

### Ask before you guess

**Ask** on a repository answers "what is not working right now?" from the board, the runs and their verify results, with card numbers. It is faster than opening the runs one by one and it will tell you when the docs and the code disagree.

### Merge yourself, until the gate has earned it

By default gatekeep never merges. The pull request is the moment a person looks at the diff, and it is the moment that moves the default branch. Keep it for anything that is not prose. The merge gate writes down on every pull request what it would have done; when its answers match yours for a while, turn **Auto merge** on for a repository and ask an admin to turn the gate live, and the low-risk, fully checked pull requests land themselves. Everything medium or high still waits for you.
