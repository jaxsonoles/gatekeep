"""Runtime configuration. Everything is overridable by environment variable so
the same code runs from a checkout, a systemd unit, or a container."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = Path(os.environ.get("GATEKEEP_DATA_DIR", ROOT / "data")).resolve()
REPOS_DIR = DATA_DIR / "repos"
DB_PATH = Path(os.environ.get("GATEKEEP_DB_PATH", DATA_DIR / "gatekeep.db"))

HOST = os.environ.get("GATEKEEP_HOST", "127.0.0.1")
PORT = int(os.environ.get("GATEKEEP_PORT", "8811"))

# The single local account created on first boot.
# DEFAULT_PASSWORD is the shipped one, and is public knowledge; main.py refuses
# to serve a reachable address while any account still uses it.
DEFAULT_PASSWORD = "gatekeep"
BOOTSTRAP_USER = os.environ.get("GATEKEEP_USER", "local")
BOOTSTRAP_PASSWORD = os.environ.get("GATEKEEP_PASSWORD", DEFAULT_PASSWORD)
BOOTSTRAP_EMAIL = os.environ.get("GATEKEEP_EMAIL", "local@gatekeep.local")

SESSION_TTL_DAYS = int(os.environ.get("GATEKEEP_SESSION_TTL_DAYS", "30"))

# How you sign in, and therefore whose Claude Code a run spends.
#   system   — with an account on this server, checked by PAM. A gatekeep account
#              *is* that account, and its runs drive that account's own login.
#   password — gatekeep keeps its own passwords, and every run uses whichever
#              Claude Code login the gatekeep process has.
AUTH_MODE = os.environ.get("GATEKEEP_AUTH", "system")
PAM_SERVICE = os.environ.get("GATEKEEP_PAM_SERVICE", "login")
# Below this uid is a system account: a daemon, not a person.
MIN_UID = int(os.environ.get("GATEKEEP_MIN_UID", "1000"))
# When set, only members may sign in. It is also the group the sudoers drop-in
# in deploy/ names, so the two lists cannot quietly disagree.
ALLOWED_GROUP = os.environ.get("GATEKEEP_ALLOWED_GROUP", "")
# Membership of any of these makes an account a gatekeep admin, re-read at every
# sign-in: the server's notion of who administers it is the one that counts.
ADMIN_GROUPS = tuple(g.strip() for g in os.environ.get(
    "GATEKEEP_ADMIN_GROUPS", "sudo,wheel,admin").split(",") if g.strip())
LOGIN_MAX_FAILURES = int(os.environ.get("GATEKEEP_LOGIN_MAX_FAILURES", "5"))
LOGIN_WINDOW_SECONDS = int(os.environ.get("GATEKEEP_LOGIN_WINDOW", "300"))

# Acting as an account other than the one gatekeep runs as goes through
# `sudo -n -u <account>`, allowed by deploy/sudoers.gatekeep and nothing broader.
SUDO_BIN = os.environ.get("GATEKEEP_SUDO", "sudo")
# The interpreter the account-side helper runs under. The system one, because
# the account it runs as cannot read gatekeep's virtualenv.
HOST_PYTHON = os.environ.get("GATEKEEP_HOST_PYTHON", "/usr/bin/python3")

# Anthropic's own installer. A constant: nothing about an account or a repo is
# ever composed into the command that fetches and runs it.
CLAUDE_INSTALL_URL = "https://claude.ai/install.sh"
CLAUDE_LOGIN_SECONDS = int(os.environ.get("GATEKEEP_CLAUDE_LOGIN_SECONDS", "600"))
CLAUDE_INSTALL_SECONDS = int(os.environ.get("GATEKEEP_CLAUDE_INSTALL_SECONDS", "600"))
# Where an account's Claude Code usage and plan are read from, with the login
# that account already holds. Tests point it at a port nothing listens on.
CLAUDE_OAUTH_API = os.environ.get("GATEKEEP_CLAUDE_OAUTH_API", "https://api.anthropic.com")
# Microsoft's sign-in for a personal Outlook mailbox (connectors). Tests point
# it at a dead port, and at a fake for the one flow they walk.
MS_OAUTH_API = os.environ.get("GATEKEEP_MS_OAUTH_API",
                              "https://login.microsoftonline.com/consumers")
# How far back the Server agent page reads an account's own session transcripts.
CLAUDE_SESSION_DAYS = int(os.environ.get("GATEKEEP_CLAUDE_SESSION_DAYS", "30"))


def system_auth() -> bool:
    return AUTH_MODE == "system"

# Whether a request with no session or token gets anything at all. On by
# default: a repo that is not private is *internal* — readable by every account
# on this instance — not public to whoever reaches the port. Turning this off
# restores anonymous reads of non-private repos, and guard_exposure() refuses to
# combine that with a non-loopback bind.
REQUIRE_LOGIN = os.environ.get("GATEKEEP_REQUIRE_LOGIN", "1") not in ("0", "false", "no")


# Blobs larger than this are never sent to the browser as text.
MAX_BLOB_BYTES = int(os.environ.get("GATEKEEP_MAX_BLOB_BYTES", str(2 * 1024 * 1024)))

CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "GATEKEEP_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if o.strip()
]


# --------------------------------------------------------------------------- #
# worker — executes approved agent runs with a local coding-agent CLI
# --------------------------------------------------------------------------- #

# Off by default. A fresh checkout should never start driving an AI agent over
# your repos because you ran `./dev.sh serve`; you turn this on deliberately.
WORKER_ENABLED = os.environ.get("GATEKEEP_WORKER", "") not in ("", "0", "false", "no")
WORKER_POLL_SECONDS = float(os.environ.get("GATEKEEP_WORKER_POLL", "3"))
# How many runs execute at once, across every repository.
WORKER_SLOTS = max(1, int(os.environ.get("GATEKEEP_WORKER_SLOTS", "3")))
# How many of those may belong to one repository. The branch is the thing
# that cannot be shared — each run gets its own worktree and branch — so a
# repository cap exists only to bound spend and load, not to prevent a race.
REPO_SLOTS = max(1, int(os.environ.get("GATEKEEP_REPO_SLOTS", "3")))

# Where run worktrees are built. Disposable — removed after every run.
WORK_DIR = Path(os.environ.get("GATEKEEP_WORK_DIR", DATA_DIR / "work")).resolve()

# Where each run's raw stream-json is kept, gzipped, one file per run. The run
# log is a reduction of this; this is what a person debugs a run with. Capped
# per run so a tool that prints a filesystem cannot fill the disk.
TRANSCRIPT_DIR = Path(os.environ.get("GATEKEEP_TRANSCRIPT_DIR",
                                     DATA_DIR / "transcripts")).resolve()
TRANSCRIPT_MAX_BYTES = int(os.environ.get("GATEKEEP_TRANSCRIPT_MAX_BYTES",
                                          str(32 * 1024 * 1024)))

AGENT_CLI = os.environ.get("GATEKEEP_AGENT_CLI", "claude")
RUN_TIMEOUT_SECONDS = int(os.environ.get("GATEKEEP_RUN_TIMEOUT", "1800"))

# The longest one shell command in a run may take, and a run with no shells in
# the background. Runs that timed out spent their clock starting the whole
# suite in the background and polling it; the check gatekeep runs afterwards
# is the full suite, so a run needs neither.
RUN_BASH_SECONDS = int(os.environ.get("GATEKEEP_RUN_BASH_SECONDS", "300"))

# A run that has printed nothing for this long is stuck, not working. Never
# shorter than a permission prompt's wait, which is silent by design.
RUN_STALL_SECONDS = int(os.environ.get("GATEKEEP_RUN_STALL_SECONDS", "600"))

# How long a repo's own verify command gets before it is killed. Shorter than the
# run timeout: a check that has not answered in ten minutes is not going to.
VERIFY_TIMEOUT_SECONDS = int(os.environ.get("GATEKEEP_VERIFY_TIMEOUT", "600"))

# acceptEdits lets the agent write files without a prompt but still refuses the
# genuinely dangerous tools. The worktree is disposable, so this is the floor,
# not a reason to reach for bypassPermissions.
PERMISSION_MODE = os.environ.get("GATEKEEP_PERMISSION_MODE", "acceptEdits")

# Run the CLI of a same-account run inside bubblewrap. Inside: the system's
# toolchains read-only, this account's ~/.claude and the worktree writable,
# the CLI itself and the run's own repository readable, and nothing else — no
# home, no repo store, no database, no other run. Off by default because a
# toolchain that lives under $HOME (uv, nvm, cargo) is invisible inside until
# it is named in GATEKEEP_PREVIEW_SANDBOX_RO_BINDS, and a run that cannot
# find its tools fails loudly. On, and a host without a working bwrap refuses
# the run rather than running it open. Another account's run is not affected:
# it already runs as that account, in that account's own home.
RUN_SANDBOX = os.environ.get("GATEKEEP_RUN_SANDBOX", "") not in ("", "0", "false", "no", "off")

# The permission relay: a tool the permission mode does not cover asks the
# run's owner instead of being denied on the spot. Off restores the old
# answer, which is no. How long a question waits counts against the run's
# own timeout; nobody answering is a deny, as it always was.
PROMPT_RELAY = os.environ.get("GATEKEEP_PROMPT_RELAY", "1") not in ("0", "false", "no")
PROMPT_SECONDS = int(os.environ.get("GATEKEEP_PROMPT_SECONDS", "600"))

# Ceiling on what one run may spend, when its role does not set its own. The CLI
# enforces this itself via --max-budget-usd, which is why it is a real bound and
# not just a number on a report.
RUN_MAX_BUDGET_USD = float(os.environ.get("GATEKEEP_RUN_MAX_BUDGET", "5.0"))

# How many runs gatekeep may open for one card by itself, between two presses
# by a person, on a repository whose loop is on: a retry of a failed stage,
# or the implement pass after a review asked for changes. The review that
# follows every implement run is not counted; it was always gatekeep's. This
# is what stops a card that cannot converge from spending all month.
LOOP_PASSES = max(1, int(os.environ.get("GATEKEEP_LOOP_PASSES", "3")))

# How many pulls the merge gate may land in one sweep, when it is live. It
# bounds the spend of nothing, so it is an environment variable and no PIN.
MERGE_GATE_MAX = max(1, int(os.environ.get("GATEKEEP_MERGE_GATE_MAX", "3")))

# How much of an issue's comment thread a run is shown. A card that has been
# through several stages carries every spec, review and failure report, and
# replaying all of it forever is a bill that grows with the card's age. The
# newest spec and the newest review always fit; older comments fall off first.
TASK_TICKET_BYTES = int(os.environ.get("GATEKEEP_TASK_TICKET_BYTES", "32000"))

# Identity stamped on commits the worker makes on an agent's behalf.
AGENT_GIT_NAME = os.environ.get("GATEKEEP_AGENT_GIT_NAME", "gatekeep agent")
AGENT_GIT_EMAIL = os.environ.get("GATEKEEP_AGENT_GIT_EMAIL", "agent@gatekeep.local")


# --------------------------------------------------------------------------- #
# chat — asking about a repository, rather than handing it work
# --------------------------------------------------------------------------- #

# Where a conversation's checkout is built. One per turn and removed after: the
# reply is the product, so there is nothing to keep, and a directory that does
# not persist cannot carry state from one question into the next.
CHAT_DIR = Path(os.environ.get("GATEKEEP_CHAT_DIR", DATA_DIR / "chat")).resolve()

# What one whole conversation may spend, across every turn. The role's own
# budget bounds a single answer; this is what bounds an afternoon of follow-ups,
# and it is the reason a chat window is not an open tap.
CHAT_MAX_BUDGET_USD = float(os.environ.get("GATEKEEP_CHAT_MAX_BUDGET", "3.0"))

# How much of the conversation is replayed to the model each turn. gatekeep carries
# the history in the prompt rather than resuming the CLI's own session, because
# a resumable session lives in a directory keyed to the checkout — and the
# checkout is thrown away. Older turns fall off the front.
CHAT_HISTORY_MESSAGES = int(os.environ.get("GATEKEEP_CHAT_HISTORY", "20"))

# How long one answer gets before it is killed, when its role sets no timeout
# of its own. Shorter than a run's: somebody is sitting there waiting for this.
CHAT_TIMEOUT_SECONDS = int(os.environ.get("GATEKEEP_CHAT_TIMEOUT", "300"))


# --------------------------------------------------------------------------- #
# preview — runs a branch's own start command so you can look at the app
# --------------------------------------------------------------------------- #

# Disposable detached worktrees, one per preview. Never committed to.
PREVIEW_DIR = Path(os.environ.get("GATEKEEP_PREVIEW_DIR", DATA_DIR / "previews")).resolve()

# Loopback by default even when gatekeep itself is bound wider. The previewed app
# has no authentication of its own; the only way in is meant to be gatekeep's
# proxy, which checks who you are first.
PREVIEW_HOST = os.environ.get("GATEKEEP_PREVIEW_HOST", "127.0.0.1")

# Ports handed to previewed apps. A range rather than port 0 so a firewall rule
# or a `ss -ltn` has something predictable to talk about.
PREVIEW_PORT_MIN = int(os.environ.get("GATEKEEP_PREVIEW_PORT_MIN", "8900"))
PREVIEW_PORT_MAX = int(os.environ.get("GATEKEEP_PREVIEW_PORT_MAX", "8949"))

# Concurrency cap. Each preview is a checkout plus a live server process, and
# the common mistake is starting one per branch and forgetting.
PREVIEW_MAX = int(os.environ.get("GATEKEEP_PREVIEW_MAX", "3"))

# How long to wait for the app to accept a connection before calling it failed.
PREVIEW_BOOT_SECONDS = int(os.environ.get("GATEKEEP_PREVIEW_BOOT", "90"))

# Reaped after this long with no request through the proxy. A preview is a
# thing you looked at, not a thing you deployed — that is deploy.py's job.
PREVIEW_IDLE_SECONDS = int(os.environ.get("GATEKEEP_PREVIEW_IDLE", "1800"))

# Hard ceiling regardless of traffic, so a page left open all night still stops.
PREVIEW_MAX_SECONDS = int(os.environ.get("GATEKEEP_PREVIEW_MAX_SECONDS", "14400"))

PREVIEW_REAP_SECONDS = float(os.environ.get("GATEKEEP_PREVIEW_REAP", "5"))

# Previews of other people's repositories run in a bubblewrap sandbox that
# cannot see the repo store, this account's home, or other previews.
#   auto   — your own repo runs as today; anyone else's is sandboxed
#   always — everything is sandboxed, yours included (the setting for a team)
#   off    — nobody previews anyone else's repo at all
# There is no setting that runs a stranger's command unsandboxed.
PREVIEW_SANDBOX = os.environ.get("GATEKEEP_PREVIEW_SANDBOX", "auto")
BWRAP_BIN = os.environ.get("GATEKEEP_BWRAP", "bwrap")
# Extra read-only paths inside the sandbox, `src:dst` pairs separated by commas —
# a toolchain that lives under $HOME (uv, bun) is invisible otherwise.
PREVIEW_SANDBOX_RO_BINDS = [
    tuple(p.split(":", 1)) for p in
    os.environ.get("GATEKEEP_PREVIEW_SANDBOX_RO_BINDS", "").split(",") if ":" in p
]
# PREVIEW_MAX is per account once there is more than one; this is the ceiling
# for the whole instance, so N accounts cannot exhaust the port range together.
PREVIEW_MAX_TOTAL = int(os.environ.get("GATEKEEP_PREVIEW_MAX_TOTAL",
                                       str(max(PREVIEW_MAX * 4, 12))))


# Response bodies larger than this are refused rather than buffered. The proxy
# reads whole responses; a preview serving a DVD image should not take the
# forge down with it.
PREVIEW_MAX_BODY_BYTES = int(
    os.environ.get("GATEKEEP_PREVIEW_MAX_BODY", str(32 * 1024 * 1024)))


# --------------------------------------------------------------------------- #
# automations — a standing instruction, fired on a schedule
# --------------------------------------------------------------------------- #

# Off, and nothing fires: the thread still runs (it has to sweep the same way
# the reaper does) but every tick is a no-op. Firing only ever dispatches a
# card the same way a person's own click would, and a queued run still waits
# on the worker switch — this is not a second door around it.
AUTOMATIONS_ENABLED = os.environ.get("GATEKEEP_AUTOMATIONS", "1") not in ("0", "false", "no")
AUTOMATIONS_POLL_SECONDS = float(os.environ.get("GATEKEEP_AUTOMATIONS_POLL", "30"))


# --------------------------------------------------------------------------- #
# deploy — the default branch, running, reachable by every device on the tailnet
# --------------------------------------------------------------------------- #

# Off, and no repository can be deployed: the switch on every repo page is
# disabled with the reason. Like GATEKEEP_WORKER this is only the default for a
# database whose Server switch has never been touched.
DEPLOY_ENABLED = os.environ.get("GATEKEEP_DEPLOY", "") not in ("", "0", "false", "no")

# Long-lived detached checkouts, one per deployment generation. Not under
# PREVIEW_DIR, which the preview reaper sweeps for leftovers at every boot.
DEPLOY_DIR = Path(os.environ.get("GATEKEEP_DEPLOY_DIR", DATA_DIR / "deploys")).resolve()

# Where an app keeps what must outlive a redeploy, one folder per repository,
# handed to it as APP_DATA_DIR. Never removed by gatekeep.
APP_DATA_DIR = Path(os.environ.get("GATEKEEP_APP_DATA_DIR", DATA_DIR / "appdata")).resolve()

# The app's own port, loopback only (PREVIEW_HOST). Disjoint from the preview
# range so a `ss -ltn` still says which is which. Two per deployment during a
# redeploy, while the new copy boots beside the old one.
DEPLOY_PORT_MIN = int(os.environ.get("GATEKEEP_DEPLOY_PORT_MIN", "8950"))
DEPLOY_PORT_MAX = int(os.environ.get("GATEKEEP_DEPLOY_PORT_MAX", "8999"))

# The HTTPS port `tailscale serve` answers on for each deployment, fixed for as
# long as the switch stays on so the address people saved keeps working.
DEPLOY_TSPORT_MIN = int(os.environ.get("GATEKEEP_DEPLOY_TSPORT_MIN", "8443"))
DEPLOY_TSPORT_MAX = int(os.environ.get("GATEKEEP_DEPLOY_TSPORT_MAX", "8499"))

# Deployments the whole instance may keep running.
DEPLOY_MAX = int(os.environ.get("GATEKEEP_DEPLOY_MAX", "5"))

# How long a setup command may take, and how long the start command has to
# open its port. Longer than a preview's: a deployment installs and builds.
DEPLOY_SETUP_SECONDS = int(os.environ.get("GATEKEEP_DEPLOY_SETUP", str(VERIFY_TIMEOUT_SECONDS)))
DEPLOY_BOOT_SECONDS = int(os.environ.get("GATEKEEP_DEPLOY_BOOT", "180"))

# How often the deployer checks every enabled deployment against its branch
# and its process. A push wakes it early; this is the ceiling.
DEPLOY_POLL_SECONDS = float(os.environ.get("GATEKEEP_DEPLOY_POLL", "5"))

# Times one commit is started before the deployer stops trying and waits for
# the branch to move. The brake on a crash loop running a setup command forever.
DEPLOY_RESTARTS = int(os.environ.get("GATEKEEP_DEPLOY_RESTARTS", "3"))

# The one binary that puts a deployment on the tailnet. Tests point it at a stub.
TAILSCALE_BIN = os.environ.get("GATEKEEP_TAILSCALE_BIN", "tailscale")


# --------------------------------------------------------------------------- #
# notify — a message to your phone when a run needs you
# --------------------------------------------------------------------------- #

# The bot token itself is not here: an admin pastes it into Server settings and
# it lives in the database, so one instance serves everyone who links a phone.
# This is only where the Bot API is; tests point it at a fake on loopback.
TELEGRAM_API_BASE = os.environ.get("GATEKEEP_TELEGRAM_API", "https://api.telegram.org")

# Off, and nothing leaves the box: no messages are sent and the bot is never
# polled. The outbox still fills, so turning it back on delivers what is due.
NOTIFY_ENABLED = os.environ.get("GATEKEEP_NOTIFY", "1") not in ("0", "false", "no")
NOTIFY_POLL_SECONDS = float(os.environ.get("GATEKEEP_NOTIFY_POLL", "3"))

# How long a message keeps being retried before it is given up on. An approval
# request is only worth delivering while somebody could still act on it.
NOTIFY_RETRY_SECONDS = int(os.environ.get("GATEKEEP_NOTIFY_RETRY", "3600"))

# A button on a phone message works once, and only this long.
NOTIFY_ACTION_SECONDS = int(os.environ.get("GATEKEEP_NOTIFY_ACTION_TTL", str(24 * 3600)))
# How long a tapped Approve waits for its PIN.
NOTIFY_PIN_SECONDS = int(os.environ.get("GATEKEEP_NOTIFY_PIN_TTL", "300"))

# --------------------------------------------------------------------------- #
# the PIN
# --------------------------------------------------------------------------- #
# Wrong PINs, on the web and the phone together, before the PIN locks and only
# the account password can set a new one. The old name is still read: it was
# the phone's setting before the PIN became the account's.
PIN_MAX_FAILURES = int(os.environ.get(
    "GATEKEEP_PIN_MAX_FAILURES", os.environ.get("GATEKEEP_NOTIFY_PIN_FAILURES", "5")))


def host_is_loopback(host: str | None = None) -> bool:
    """0.0.0.0 is not loopback. It is every interface — the LAN, the tailnet,
    and anything the router forwards — which is the case the guard exists for."""
    h = HOST if host is None else host
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def ensure_dirs() -> None:
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    DEPLOY_DIR.mkdir(parents=True, exist_ok=True)
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
