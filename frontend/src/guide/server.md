**Server settings**, in the initials menu for admins, holds the few things set once for everyone on this gatekeep. What each person does with them is on their own account page.

### Worker

The switch that executes runs. On means dispatched cards are picked up within a few seconds and executed with each owner's own Claude Code. Off means dispatched cards queue and wait, and so do the checks a push queued for an open pull request. The panel shows how many runs and how many checks are queued, which runs are going, how many may go at once overall (`GATEKEEP_WORKER_SLOTS`, three unless the server sets it) and per repository (`GATEKEEP_REPO_SLOTS`, also three by default), and whether the run sandbox is on (`GATEKEEP_RUN_SANDBOX`, described under Runs and the worker).

**Turn the worker on** and **Turn the worker off** both ask for your PIN, because this is the switch that starts spending for every account on the server. Turning it off never interrupts a run already going. Once flipped here the setting holds across restarts and wins over anything set in the environment.

A fresh install ships with the worker off, so starting the server never begins executing AI runs on its own. Turn it on when you are ready for the first run.

### Deploy to tailnet

The switch that lets a repository owner put their default branch on the tailnet at all. Off, and the **Deploy to tailnet** switch on every repository page is disabled. On, and an owner can flip it with their PIN. **Turn deployments on** and **Turn deployments off** ask for yours. Turning it off starts nothing new and stops nothing already running; that stays with each owner's switch.

The panel says how many deployments are on, the node name they are served under, and whether this server may change its Tailscale serve configuration. When it may not, the panel shows the command that fixes it, run once on the server as root: `sudo tailscale set --operator=<the user gatekeep runs as>`. A fresh install ships with deployments off.

### Merge gate

The panel shows the gate's mode and its newest decisions across every repository, each linking to its pull request with the risk level, the mode it was decided in and the first reason. A fresh install is in **Dry run**: the gate decides on every open pull request and writes the answer down, and merges nothing. Watch the list until the answers match what you would have done.

**Turn the gate live** and **Back to dry run** ask for your PIN. Live, a pull request whose newest decision says merge is merged on the next sweep that says merge again from freshly read branches, so a push in between holds it; at most `GATEKEEP_MERGE_GATE_MAX` (three) land per sweep. It still takes the repository's own **Auto merge** switch, so an admin turning the gate live merges nothing on a repository whose owner has not opted in. The merge is a merge commit, authored as the repository owner, with the audit row naming the gate and the decision, and the owner's phone hears each one. There is no environment variable that turns the gate live.

### Telegram bot

One bot serves every account on the server: each person links their own phone to it and gets their own messages. Make a bot in Telegram with **@BotFather** (`/newbot`), paste its token under **Telegram bot** and press **Connect bot**. gatekeep checks it with Telegram before keeping it, and the token is never shown again. The badge turns into the bot's name.

Give it a bot of its own. Telegram lets one program poll a token, so a bot shared with anything else goes deaf here. **Replace bot** switches to a different one and unlinks every phone. **Remove** takes it away and drops queued messages.

### Address for links

Where a message's **Open in gatekeep** button points. Enter the address phones can reach; over Tailscale that is the `tailscale serve` name, such as `https://host.your-tailnet.ts.net`. Leave it empty and messages carry no link.

### Everything else

Every other setting is an environment variable read when gatekeep starts: bind address and port, the data directory, run timeout and budget defaults, preview limits and lifetimes, chat limits, and the notification switch. The Configuration table in `docs/reference.md` lists them all with their defaults. gatekeep binds loopback only and refuses to start on any other address under server accounts, so reach it over Tailscale or an SSH tunnel.
