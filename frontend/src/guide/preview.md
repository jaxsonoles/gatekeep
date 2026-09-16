**Quick start** runs a branch so you can look at the application the way a person would instead of reading the diff and guessing. The button is on the branches list, on the code view, and on the repository's **Preview** tab.

### Setting the start command

The command is set once per repository, on the Preview tab, and gatekeep proposes it. Pick a ref and it reads that ref and offers what it found, with the reason: a `package.json` script, a package with `__main__.py`, a `manage.py`, a FastAPI or Flask module, a plain `index.html`. Click a suggestion to fill the field, then **Save**. If nothing on the ref gives it away, write the command you would type yourself.

The command runs from the root of a throwaway checkout with `$PORT` and `$HOST` set. Bind those and nothing else. A server on a hardcoded port is one gatekeep cannot reach, and it is the only way to get this wrong.

A suggestion is always built from gatekeep's own templates. Nothing is copied out of the repository into a command, not a script body and not the README's own "how to run" block, because a command line one click from Save must not be something a branch author wrote. Setting the command and pressing Quick start are both owner-only; no agent token can reach either.

### Running it

Press **Quick start**. If the repository has no command yet and gatekeep found one, the first press saves and starts in one go. Then it watches what the command does:

| What the command does | What you get |
|---|---|
| opens the port | the app, embedded in the page, with **Open in a new tab** and **Reload** |
| exits first | its output, full height, and its exit code as the verdict |
| keeps printing without opening a port | its output, live |
| silent and no port | failed |

A build or a test run that exits 0 shows as **finished**. That is a success, not a broken server.

A web preview is served at `/preview/<id>/` on gatekeep's own address. Absolute paths inside the app, such as `/style.css` or `/api/items`, are routed back to the app by referrer, so a framework that assumes it owns the root works without being told otherwise.

### When it stops

A preview stops when its process exits, after 30 minutes with no traffic, at 4 hours regardless, when you press **Stop**, and when gatekeep restarts. Its checkout goes with it. You can run three at a time by default; the Previews panel lists what is live.

### What a preview cannot do

Its checkout is detached, so it cannot move the branch it is showing. It binds loopback and is reached only through gatekeep, which asks for the signed-in owner, so publishing a repository never publishes a running server. gatekeep's session cookie is stripped on the way through, so the app's own pages cannot call gatekeep's API as you.

A preview is never on the tailnet. To keep the default branch running for every device on it, use **Deploy to tailnet** on the repository page. That is a separate switch with its own rules, described in the next section. It runs the same start command.

### Someone else's tool

A repository published to Community shows **Quick start** to other accounts too. For a visitor the owner's saved command runs inside a sandbox: it sees the system's toolchains read-only and one writable directory, its own checkout. It gets an empty home on a temporary filesystem, an allowlisted environment, and its own process namespace, so stopping it stops everything it started. It does share the machine's network, so read before you run. If the sandbox cannot be set up, the button is refused rather than run unsandboxed. A visitor's preview belongs to them: only they and the owner can see or stop it, and it closes the moment the repository is unpublished or made private.
