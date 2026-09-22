Two tabs on a repository are conversations rather than work. Both are owner-only, both spend your Claude Code, and neither can change the repository.

### Ask

**Ask** is a supervisor that reads the project and answers questions about it. The board is where you hand work out; this is where you find out how it is going.

It answers from two things at once. One is a checkout of the default branch, so it can read the docs and the code. The other is a status brief gatekeep builds from its own database before every question: the board by column, the last runs and whether each passed verify, what is open, recent commits, and how the last previews ended. That is why "what is not working right now?" gets a verdict with card numbers in it rather than an impression, and why it will tell you when the docs and the code disagree.

Type in the composer and press **Send**, or start from one of the suggested questions. **New conversation** starts a fresh thread; old ones stay in the side panel. The hint under the composer shows what the conversation has spent and what is left. One answer is capped by the Supervisor role's budget, and a whole conversation by a server-wide ceiling, $3 by default. When it is spent, the composer refuses to send and you start a new conversation.

The supervisor is an ordinary role, **Supervisor** in your role library, so its instructions and model are yours to edit. Whatever the role says, a conversation commits nothing: its checkout is thrown away when the turn ends and there is no commit step to reach. Everything the repository says about itself, including the agent's own earlier replies, reaches the model as data.

### Plan

**Plan** exists for a repository with no commits yet. Tick **Plan it with an agent first** when you create one and you land here instead of on an empty page. If the web dashboard template was ticked too, it lands with the plan: the first commit is the template with the plan's README and docs over it.

It behaves like a colleague who has watched projects go wrong the same few ways. It asks one or two questions at a time and follows your answers. It says when the scope is three projects wearing one coat, when the thing already exists, and when the hard part is not the part you are excited about. It gives a recommendation with the reason and takes your disagreement.

When more questions would not change what it writes, it proposes the setup: a README, one `docs/` file recording the decisions you made and why, and five to eight issues for your board, ordered so the first is the smallest slice that runs. No CONTRIBUTING, no CHANGELOG, no placeholder headings.

The proposal appears as a card in the conversation with every file expandable and every issue listed. Press **Approve and set up** and gatekeep makes the commit and opens the issues. Ask for changes instead and you get a new proposal; only the newest one can be approved. A proposal that names a source file, an absolute path, anything above the repository, or `.claude/` is refused whole, with a sentence saying why.

The planner has no tools that write. gatekeep makes the commit, as a person pressing Approve, and for a repository with history it goes to a branch and a pull request rather than the default branch. The planner is the **Planner** role and is editable like any other.
