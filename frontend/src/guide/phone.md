A run that needs you should not need you to be looking at the board. gatekeep can message your phone over Telegram when:

- **a run needs approval**: an agent queued one on a gated repository, and nothing happens until you decide;
- **work is ready for you**: a spec or a review landed on the issue, or a pull request opened;
- **a run failed**: it stopped, timed out, or the verify command rejected it.

Each message names the repository, the card, the agent, what happened and what it cost, with an **Open in gatekeep** button. An approval request also carries **Deny** and, once you have a PIN, **Approve**. A message never carries a diff, a log line, the task text or the agent's words. Those stay on the server.

### Setting it up

Two halves, and both are needed. The bot belongs to the server and an admin sets it once under **Server settings** (see that section). Your phone is yours to link.

On your account page, scroll to **Phone notifications**:

1. Press **Connect Telegram**. A button appears, **Open @yourbot in Telegram**. Open it on the phone and press **Start** in the chat. Back in gatekeep the box flips to **Telegram linked** by itself. The link is good for fifteen minutes and for one phone, and that Telegram account is now yours here; no other one can press your buttons.
2. Press **Send a test message** to prove it.
3. Tick which of the three events you want. All are on to begin with.
4. Have a PIN if you want to approve from the phone. It is the same PIN the web asks for. Deny never needs one.

**Unlink** ends it. Messages go to whoever owns the agent that ran, so link the phone on the account you dispatch cards from. A run that finished before the phone was linked stays quiet.

### What the gate tells you

With **The gate merged a pull request** ticked, every pull request the merge gate lands by itself sends one message: the repository, the pull request, its risk level, the decision number and the merge commit. It carries **Open in gatekeep** and no other button; there is nothing to decide, only something to know. The gate merges only when it is live on the server and **Auto merge** is on for the repository, so on a fresh install this never fires.

### Approving from the phone

A fourth event, **A run is waiting on a tool**, is off until you tick it: the agent asked to use a tool its mode does not cover. The message names the tool and carries **Deny** only. Allowing means reading the call, and the call is on the run page, never in a message.

**Deny** is one tap. **Approve** starts a run and the spend with it, so the bot asks you to reply with your PIN. Your reply is deleted from the chat as soon as it is read. Wrong guesses count against the same five as the web, and a lock holds on both. Either way the message is rewritten with the decision and loses its buttons on every device that saw it, and the audit log records the decision as you, noting it came from Telegram.

A button is one tap, once, for one person. It expires after a day, works a single time, and is honoured only from the Telegram account that redeemed your link. Anything else gets "Not available" and learns nothing about the run.

A link tapped in a message asks you to sign in first if you are not already, then opens the run it pointed at. For that to work an admin has to have set the server's address under **Server settings**; without it, messages carry no link.

Sending never holds a run up. A Telegram outage delays a message and nothing else.
