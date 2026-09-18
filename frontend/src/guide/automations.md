An automation is a prompt you save once, with a trigger that decides when it runs. **Automations** in the top bar lists yours, with a form to make a new one.

Most of them need nothing but the prompt. "Read yesterday's commits and tell me what changed" is a prompt, a time and an agent, and the answer arrives as a run you can open. A repository is something you add when the work needs one.

### The two shapes

**What it does** picks between them.

- **Run the prompt** is the plain one and the default. It fires, one run executes your prompt, and the run's own answer is what you read. No issue is filed and nothing lands on a board. Give it a repository it may change and it commits its work on a branch and opens a pull request; that is the only thing it files.
- **Put it on the board** files the prompt as an issue, adds a card, and sends the card to a stage, **spec** or **implement**, never **review**, which is gatekeep's own hop after an implement run lands. Use it for work you want to review and merge. The stage's agent runs it, from the board's **Pipeline**.

### What a prompt automation may reach

Two settings, both yours to choose, and neither of them can be widened by anything the run does.

**Agent** is who the run spends. Its role decides the model, the tools, the budget one run may cost, and which files it may leave behind.

**What it may reach** decides the repository:

| Setting | What the run gets |
|---|---|
| **Nothing** | An empty directory, thrown away when it finishes. No repository is involved. |
| **Read a repository** | A checkout of the default branch. Nothing it writes there is kept. |
| **Change a repository** | A branch of its own, from the default branch. What it commits there opens a pull request. |

**Change a repository** is a ceiling, not a permission on its own: the agent's role still decides which files may be committed, so a role that may write documentation only writes documentation. The default branch is never written, whatever the setting.

A run set to **Change a repository** also runs the repository's check, if it has one, and the result is on the run.

### The three triggers

- **Every day at a time**: a clock, once a day, at an `HH:MM` you set in **UTC**. The list shows when it last ran and when it runs next; the next run is shown in your local time, but the field itself is UTC, so a time five hours off UTC needs the arithmetic done by hand.
- **When something happens**: one of a fixed list of events in the automation's repository: a push lands, an issue is opened, or a pull request is opened. This one needs a repository. A burst of several matching events between sweeps still fires the automation once, not once per event. Only a person's own action counts: a push, issue or run from an agent, including the automation's own, never triggers it.
- **Only when I press Run now**: never fires on its own.

### Running one

Firing queues a run. If the worker is off, the run waits exactly as a hand-dispatched card would; an automation is not a second way around the worker switch.

**Run now** on any automation fires it immediately, whatever its trigger. When something is missing, the button is off and the automation says what to pick: an agent, or a repository for a setting that needs one. If the repository is deleted, the automation disables itself rather than failing again on the next sweep.

**last ran** on an automation links to the run it opened, where the answer, the log and the cost are.

### Sharing and adopting

**Publish** on one of yours lists it under Community Tools → **Automations** for everyone else, with the topics you give it. **Copy to my automations** on somebody else's puts a copy in your library. The name, prompt, shape and trigger come across. Your agent, your repository, what it may reach and when it last ran never do: the copy arrives with none of them, switched off, and cannot fire until you pick your own and turn it on.

### Setting one up is a decision, not a default

Creating, editing, enabling, deleting, publishing, adopting and **Run now** all ask you to be signed in as a person: an agent token can read your automations but never change or trigger one. That is because an automation opens runs with nobody watching, the same authority as approving a run by hand. What it may reach is set here and nowhere else.
