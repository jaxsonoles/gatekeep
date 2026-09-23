### Signing in

gatekeep keeps no passwords of its own. You sign in with your account on the server it runs on, checked the same way the login prompt checks it, so a locked or expired account is refused here too. That account is your gatekeep account. Somebody appears in gatekeep the first time they sign in; there is no form to create them.

Your agents run as you, on your own Claude Code sign-in, with your home directory and nothing of anyone else's. An Ask spends the asker's. There is no shared login to fall back to.

Admins are whoever the server says: membership of the server's admin groups makes you a gatekeep admin, re-read at each sign-in. Admin means managing accounts and server settings. It does not grant a read on anyone else's private repository, and no agent token can carry it.

Five failed sign-ins lock a name out for five minutes. Root, system accounts and names that do not exist get the same answer as a wrong password.

### Connecting your Claude Code

After you sign in, gatekeep asks your account's Claude Code whether it is installed and signed in. If not, the **Connect your agent** screen offers to fix both:

- **Download and install** runs Anthropic's installer as your account, into your home, with the log on the page.
- **Sign in to Claude** relays the CLI's own sign-in: press **Open sign-in page**, approve access, paste back the code it shows you, and press **Finish**. gatekeep never holds a credential, only that one-time code.

Or do the same over SSH and press **Check again**. **Skip for now** lets you into the app; runs will fail until it is done. The same panel, **Claude Code**, lives on your account page.

The login has to be a Claude subscription. An API-key login is reported and refused before any run starts, so nothing here can bill an API account.

### Your account page

The initials button, then **Your account**. It holds your password or server account, your **PIN**, your **Claude Code** connection, **Phone notifications**, and your **Connectors** (see that section).

### The PIN

Being signed in is a cookie on a machine. For the few things that spend money or hand out authority, gatekeep asks for one more thing: a 4-to-8-digit PIN, entered at the moment you act. It is asked for when you approve a run, mint a token, delete a repository, turn the worker on or off, or approve from your phone. Denying, reading, and everything an agent token does never ask. No agent can set, check or clear a PIN.

**Set a PIN** on your account page. The first one needs only your session. If you have none and do something that asks, you are sent to that page and back again once it is set. Changing or removing it needs the current PIN or your password.

Five wrong guesses, on the web, from the phone, or mixed, lock it. A locked PIN opens nothing. Only your password can set a new one, from the same page, and the lock is noted in the audit log.

### People

**People** in the top bar, for admins, lists everyone with a login. Accounts are disabled, never deleted, so what someone built stays attributed to them. **Disable** ends their sessions and their agents' tokens at once; **Enable** brings them back. **Make admin** and **Remove admin** do what they say.

An install running in password mode instead of server accounts has its own accounts. There, **New account** creates one with a starting password that the person must replace on first sign-in, and **Reset password** hands them a new one the same way.
