An automation is a card you save instead of typing out by hand every time: a name, a task, a repository, a stage to send it to, and a trigger that decides when it fires. **Automations** in the top bar lists yours, with a form to make a new one.

### The three triggers

- **Every day at a time**: a clock, once a day, at an `HH:MM` you set in **UTC**. The list shows when it last ran and when it runs next; the next run is shown in your local time, but the field itself is UTC, so a time five hours off UTC needs the arithmetic done by hand.
- **When something happens**: one of a fixed list of events in the automation's own repository: a push lands, an issue is opened, or a pull request is opened. A burst of several matching events between sweeps still fires the automation once, not once per event. Only a person's own action counts: a push, issue or pull from an agent, including the automation's own run and the issue it just filed, never triggers it.
- **Only when I press Run now**: never fires on its own.

### Running one

A fired automation is an ordinary card: it files an issue titled with the automation's name, puts a card on the board, and sends it to the automation's stage, **spec** or **implement**, never **review**, which is gatekeep's own hop after an implement run lands. If the worker is off, the run queues in **ready** and waits exactly as a hand-dispatched card would; an automation is not a second way around the worker switch.

**Run now** on any automation fires it immediately, whatever its trigger, and needs a repository picked first. If the target repository is deleted, the automation disables itself rather than failing again on the next sweep. If dispatching could not start a run (the worker is unset, or a budget is exceeded), a comment saying so is left on the issue the automation just filed, and its schedule still moves forward.

### Sharing and adopting

**Publish** on one of yours lists it under Community Tools → **Automations** for everyone else, with the topics you give it. **Copy to my automations** on somebody else's puts a copy in your library carrying the name, task, stage and trigger across, but never their repository: it arrives with no repository, switched off, and cannot fire until you pick one of your own and turn it on.

### Setting one up is a decision, not a default

Creating, editing, enabling, deleting, publishing, adopting and **Run now** all ask you to be signed in as a person: an agent token can read your automations but never change or trigger one. That is because an automation opens runs with nobody watching, the same authority as approving a run by hand.
