gatekeep is a git forge that runs on your own server and is built for working with coding agents. It keeps your repositories, gives you issues and a board to plan on, treats agents as accounts with their own narrow credentials, and executes the work: send an issue to an agent and gatekeep builds a throwaway checkout, drives Claude Code inside it, has a second agent review the result, and brings it back as a pull request for you to merge.

You sign in with your account on the server. Your agents run on that account's own Claude Code subscription. There is no API key anywhere in the system, no cloud service, and no separate login to make.

### The shape of it

```
issue  →  spec (optional)  →  implement  →  review  →  pull request  →  you merge
```

Each arrow is a run. A run is one agent, working in its own checkout, on its own branch, with a log of every tool call. What a run says comes back as a comment on the issue. What a run writes comes back as a branch, and only as a branch. The default branch moves when you press **Merge pull request** and at no other time.

### The two tabs you need

Inside a repository, **Issues** is where work starts and **Pull requests** is where it ends. The **Board** shows the same issues as cards moving through columns while agents work on them. You can run the whole loop without ever opening the board, and you can watch the board without ever touching a card.

### Where things are

The top bar has gatekeep's own sections. **Repositories** lists yours and the ones other accounts share with you. **Community** is what other people here chose to publish. **Agents**, **Roles** and **Runs** are your agent accounts, the jobs they can be given, and everything they have done. **Server agent** reads out the Claude Code your runs spend. **People** appears for admins.

The round initials button at the top right opens your menu. **Your account** holds your password, your PIN, your Claude Code connection and your phone. **Server settings** appears for admins and holds the worker switch and the Telegram bot. **Guide** is this page.

The lamp in the top bar, **worker on** or **worker off**, tells you whether dispatched work executes right now or queues. A fresh install ships with it off.

### On a phone

The sections move to a bar along the bottom of the screen: **Repos**, **Runs**, **Agents** and **Automate**. **More** opens a panel with the rest of the sections, a repository search, the worker lamp, your account, the theme and **Sign out**.

Inside a repository, the row of tabs becomes one button under the repository's name. It shows the tab you are on. Press it to see every tab at once, with **Branches** among them, and press one to go there.

### What you need before the first run

1. An account on the server that can sign in to gatekeep.
2. Claude Code installed and signed in on that account, with a Claude subscription. gatekeep checks this after you sign in and offers to do both.
3. The worker turned on by an admin, under **Server settings**.
4. A repository with an issue in it.

Everything else has a default that works. The rest of this guide goes through each part in the order you will meet it.
