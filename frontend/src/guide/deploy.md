**Deploy to tailnet** keeps a repository's default branch running on this server and reachable from every device on your tailnet. Turn it on and the tool is at an address of its own, with real TLS, without signing in to gatekeep. Push or merge to the default branch and it redeploys. Turn it off and it is gone.

A preview is for looking at a branch and is reaped when you stop looking. A deployment is for using a tool, stays up through restarts and reboots, and is the one thing gatekeep runs that anyone on the tailnet can reach.

### A new repository

**Create a repository** on the New page has **Deploy to tailnet** ticked. Creating it asks for your PIN once, and the template's page is at an address of its own within a minute; every merge after that redeploys it. When something stops it, such as deployments being off on the server, the repository is still created, the switch stays off, and its page says why. Untick the box to make the repository without a deployment. The box waits when you have no PIN yet, when **Plan it with an agent first** is ticked, because there is nothing to run until the plan lands, and when the template is unticked, because there is no start command.

### Turning it on

Three things have to be true first. An admin has turned deployments on under **Server settings**. The repository has a start command, set on its **Preview** tab. And this server's account may change its Tailscale serve configuration, which needs one command run once on the server as root: `sudo tailscale set --operator=<the user gatekeep runs as>`. Until all three hold, the switch is disabled and its tooltip says which one is missing.

Then, on the repository page, tick **Deploy to tailnet**. It asks for your PIN, because it runs a command on this server and opens a port every device on the tailnet can reach. The head shows *deploying* while the app boots, and then an **Open** button, which everyone who can read the repository sees. The address is `https://<node>.<tailnet>.ts.net:<port>`, the same node name gatekeep itself is served on, with a port of the deployment's own that stays fixed for as long as the switch is on.

### What runs

A fresh detached checkout of the default branch, in a directory of its own. The setup command runs first, if one is set under **Agents**, then the start command, with `$PORT` and `$HOST` set exactly as Quick start sets them. The app must bind `$HOST`. One that ignores it and binds every interface is stopped, not served, and the reason says so, because such an app would be reachable on the LAN at its raw port with no TLS in front of it.

The environment also carries `GATEKEEP_DEPLOY=1` and `GATEKEEP_DEPLOY_URL`, so an app that wants to know it is deployed, or where, can read them, and `APP_DATA_DIR`, a folder that outlasts every redeploy. The start command, and not the setup command, also gets the keys saved on the repository's **App** tab.

### When the branch moves

Every push to the default branch, and every merged pull request, redeploys. The new commit is checked out and started beside the running copy, on a new port. Once it answers, the address is pointed at it and the old copy is stopped and its checkout removed. Nobody opening the tool sees a gap longer than the switch-over.

A commit that does not build or boot changes nothing. The last good commit keeps serving, and the **Preview** tab's Deployment panel shows what went wrong, with the command's output. gatekeep tries a commit three times, then waits for the branch to move. **Redeploy** on that panel builds and starts the current head again on the same address, whatever happened last time.

Because the checkout is replaced at every push, anything the app writes inside it is gone after a redeploy. Keep state in the folder `APP_DATA_DIR` names: one per repository, kept across every redeploy, and never deleted by gatekeep, not even when the deployment is turned off.

An app made with **New app** has a **Deploy** button on its **App** tab that merges the waiting pull request and turns this switch on in one step, with one PIN. See **Apps**.

### If it stops on its own

A process that exits is restarted at the same commit. A process that keeps dying stops being restarted after three tries and the deployment reads **failed** until the branch moves or you press **Redeploy**.

Restarting gatekeep does not touch a deployment: the app keeps running and gatekeep picks it back up. After a reboot the first thing gatekeep does is start every deployment that was on.

### Turning it off

Untick **Deploy to tailnet**, or press **Turn off** on the Deployment panel. No PIN. The process stops, the port comes off the tailnet, and the checkout is removed. The switch remembers nothing; turning it on again is a fresh deployment, usually on the same port.

Deleting the repository turns its deployment off first.

### Preview or deployment

| | Quick start | Deploy to tailnet |
|---|---|---|
| Who can open it | you, through gatekeep | every device on the tailnet, no sign-in |
| Which commit | any ref you pick | the default branch, always its head |
| How long | until you stop looking, at most 4 hours | until you turn it off |
| Survives a restart | no | yes |
| Who can start it | the owner, or a visitor of a published repository | the owner, with the PIN |
| Sandboxed | a visitor's is | no; it is your own command on your own server |

### Limits

Five deployments per server by default. Two copies of an app overlap for a few seconds during a redeploy, so a tool that holds something it cannot share, such as a second hardcoded port or a lock file in the home directory, fails to start the new copy. The old copy keeps serving and the panel says so.

The address is one HTTPS port per deployment on the node's own name, not a name per tool. A saved link keeps working across redeploys and across turning the switch off and on, unless another repository took the port in between.

Turning deployments off under **Server settings** stops nothing that is already running. It stops anything new from starting, including redeploys, until it is turned back on. An owner's own switch still turns their deployment off at any time.
