"""The half of gatekeep that runs as an account on this server.

Everything gatekeep does *as* somebody — checking their password, asking their
Claude Code whether it is signed in, running an agent in their home — is one of
the ops below, started as

    sudo -n -u <account> -- env -i ... python3 -I -c <this file> <op> <args>

or, for the account gatekeep already runs as, the same line without sudo. It is
passed as source rather than imported because that account cannot read gatekeep's
checkout, and it is stdlib-only for the same reason. Nothing here trusts its
caller more than the account it runs as already would: every path it touches is
checked to be under that account's own ~/.cache/gatekeep.

Exit codes are the protocol. 0 is success, a child's code is passed through by
`run`, and the rest are listed below so gatekeep can tell "wrong password" from
"sudo refused" from "the op itself broke".
"""
import ctypes
import ctypes.util
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

EXIT_BAD_PASSWORD = 10
EXIT_WRONG_ACCOUNT = 11
EXIT_BAD_PATH = 12
EXIT_USAGE = 13
EXIT_TIMEOUT = 124
EXIT_STOPPED = 130

# The only names an op may create or remove under ~/.cache/gatekeep. The
# .mcp.json is the run's permission relay config (worker.relay_config).
_NAME = re.compile(r"^(run-[0-9]+|convo-[0-9]+-[0-9]+)"
                   r"(\.system-prompt|\.bundle|\.mcp\.json)?$")


# --------------------------------------------------------------------------- #
# pam
# --------------------------------------------------------------------------- #

PAM_SUCCESS = 0
PAM_BUF_ERR = 5
PAM_PROMPT_ECHO_OFF = 1
PAM_DISALLOW_NULL_AUTHTOK = 0x0001


class _PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class _PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_void_p), ("resp_retcode", ctypes.c_int)]


class _PamHandle(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_void_p)]


_CONV = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int,
                         ctypes.POINTER(ctypes.POINTER(_PamMessage)),
                         ctypes.POINTER(ctypes.POINTER(_PamResponse)),
                         ctypes.c_void_p)


class _PamConv(ctypes.Structure):
    _fields_ = [("conv", _CONV), ("appdata_ptr", ctypes.c_void_p)]


def _libc():
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
    libc.calloc.restype = ctypes.c_void_p
    libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
    libc.strdup.restype = ctypes.c_void_p
    libc.strdup.argtypes = [ctypes.c_char_p]
    return libc


def _conversation(secret, libc):
    """The callback PAM asks its questions through.

    Its own function so it can be exercised without PAM: this is the part that
    decides what PAM actually receives, and a test that replaces PAM whole never
    runs it.
    """
    @_CONV
    def conv(count, messages, responses, _data):
        # PAM frees what we hand back, so it has to come from libc's allocator.
        addr = libc.calloc(count, ctypes.sizeof(_PamResponse))
        if not addr:
            return PAM_BUF_ERR
        # `responses` is where the array goes, not the array: the i-th answer is
        # reply[i]. Writing through responses[i] fills nothing PAM ever reads,
        # and every password is then refused as wrong.
        reply = ctypes.cast(addr, ctypes.POINTER(_PamResponse))
        responses[0] = reply
        for i in range(count):
            if messages[i].contents.msg_style == PAM_PROMPT_ECHO_OFF:
                reply[i].resp = libc.strdup(secret)
                reply[i].resp_retcode = 0
        return PAM_SUCCESS
    return conv


def pam_authenticate(username, password, service):
    """True when PAM accepts the password *and* the account is usable today.

    pam_acct_mgmt is the second half and it matters: an expired or locked
    account has a correct password and must still be refused. Only a password
    prompt is ever answered; a second factor or any other question gets no
    answer, so the module fails rather than being fed the password twice.
    """
    libpam = ctypes.CDLL(ctypes.util.find_library("pam") or "libpam.so.0")
    libc = _libc()
    libpam.pam_start.restype = ctypes.c_int
    libpam.pam_start.argtypes = [ctypes.c_char_p, ctypes.c_char_p,
                                 ctypes.POINTER(_PamConv),
                                 ctypes.POINTER(_PamHandle)]
    for name in ("pam_authenticate", "pam_acct_mgmt", "pam_end"):
        fn = getattr(libpam, name)
        fn.restype = ctypes.c_int
        fn.argtypes = [_PamHandle, ctypes.c_int]

    conv = _conversation(password.encode("utf-8"), libc)

    handle = _PamHandle()
    conversation = _PamConv(conv, 0)
    rv = libpam.pam_start(service.encode(), username.encode(),
                          ctypes.byref(conversation), ctypes.byref(handle))
    if rv != PAM_SUCCESS:
        return False
    try:
        rv = libpam.pam_authenticate(handle, PAM_DISALLOW_NULL_AUTHTOK)
        if rv == PAM_SUCCESS:
            rv = libpam.pam_acct_mgmt(handle, PAM_DISALLOW_NULL_AUTHTOK)
        return rv == PAM_SUCCESS
    finally:
        libpam.pam_end(handle, rv)


def op_pam(service, username):
    """Check this account's own password, read from stdin.

    Run as the account itself, which is what lets an unprivileged gatekeep check
    anyone's password at all: pam_unix will verify the *caller's* password
    through its setgid helper without the caller being able to read shadow.
    Refusing a name that is not the caller keeps it that narrow.
    """
    if pwd.getpwuid(os.getuid()).pw_name != username:
        return EXIT_WRONG_ACCOUNT
    password = sys.stdin.buffer.read().decode("utf-8", "replace")
    return 0 if pam_authenticate(username, password, service) else EXIT_BAD_PASSWORD


# --------------------------------------------------------------------------- #
# paths
# --------------------------------------------------------------------------- #

def base_dir():
    return os.path.join(os.path.realpath(os.path.expanduser("~")), ".cache", "gatekeep")


def checked(path):
    """`path` if it is one of ours directly under ~/.cache/gatekeep, else None.

    Resolved before it is compared, so a symlink planted at the name cannot
    point a removal somewhere else.
    """
    base = base_dir()
    parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    name = os.path.basename(path)
    if parent != base or not _NAME.match(name):
        return None
    return os.path.join(base, name)


# --------------------------------------------------------------------------- #
# ops on a copy
# --------------------------------------------------------------------------- #

def _git(*args, cwd=None, stdin=None):
    return subprocess.run(["git", *args], cwd=cwd, input=stdin,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def op_prepare(dest, ref, sha, branch):
    """Build a checkout from a bundle on stdin.

    A bundle, not a path to the repository: the account cannot read gatekeep's
    repo store and should not be able to. `branch` empty means detached.
    """
    dest = checked(dest)
    if dest is None:
        return EXIT_BAD_PATH
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    shutil.rmtree(dest, ignore_errors=True)
    bundle = dest + ".bundle"
    try:
        with open(bundle, "wb") as out:
            shutil.copyfileobj(sys.stdin.buffer, out)
        steps = [
            ("init", "-q", dest),
            ("-C", dest, "fetch", "-q", bundle, f"{ref}:refs/gatekeep/base"),
            ("-C", dest, "checkout", "-q", *(("-B", branch) if branch else ("--detach",)), sha),
        ]
        for step in steps:
            proc = _git(*step)
            if proc.returncode != 0:
                sys.stderr.buffer.write(proc.stderr)
                return proc.returncode
        return 0
    finally:
        if os.path.exists(bundle):
            os.unlink(bundle)


def op_mkdir(dest):
    dest = checked(dest)
    if dest is None:
        return EXIT_BAD_PATH
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(dest, mode=0o700)
    return 0


def op_write(path):
    path = checked(path)
    if path is None:
        return EXIT_BAD_PATH
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        shutil.copyfileobj(sys.stdin.buffer, out)
    return 0


def op_export(dest, base_sha):
    """Everything the copy now holds that `base_sha` did not, as a binary patch.

    Staged first so new files are in it, and diffed against the base rather
    than HEAD so an agent that committed on its own loses nothing. Every flag
    here overrides a setting the account's own git config could otherwise use
    to produce a patch gatekeep cannot apply.
    """
    dest = checked(dest)
    if dest is None:
        return EXIT_BAD_PATH
    add = _git("-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
               "add", "-A", cwd=dest)
    if add.returncode != 0:
        sys.stderr.buffer.write(add.stderr)
        return add.returncode
    diff = subprocess.run(
        ["git", "-c", "core.quotepath=off", "diff", "--cached", "--binary",
         "--full-index", "--no-color", "--no-ext-diff", "--no-textconv",
         "--no-renames", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/",
         base_sha, "--"],
        cwd=dest, stdout=sys.stdout.buffer, stderr=subprocess.PIPE)
    if diff.returncode != 0:
        sys.stderr.buffer.write(diff.stderr)
    return diff.returncode


def op_cleanup(*paths):
    for raw in paths:
        path = checked(raw)
        if path is None:
            return EXIT_BAD_PATH
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.lexists(path):
            os.unlink(path)
    return 0


# --------------------------------------------------------------------------- #
# supervising a process
# --------------------------------------------------------------------------- #

def _kill(child):
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except OSError:
        return
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        child.wait()


def op_run(cwd, timeout, stdin_mode, *argv):
    """Run `argv` until it exits, the deadline passes, or stdin closes.

    stdin is the stop button. gatekeep holds the pipe open for as long as it wants
    the process to live, and closing it — deliberately, or because gatekeep died —
    ends the whole process group. That works identically through sudo, which is
    the point: gatekeep is not allowed to signal a process that belongs to another
    account, but it can always close its own end of a pipe.

    `relay` hands the first line of stdin to the child (a login code) before
    watching for the close; `null` gives the child nothing, because `claude -p`
    with a pipe on stdin waits to read a prompt from it.
    """
    if stdin_mode not in ("null", "relay") or not argv:
        return EXIT_USAGE
    os.chdir(os.path.expanduser(cwd) if cwd else os.path.expanduser("~"))
    try:
        child = subprocess.Popen(
            list(argv), start_new_session=True,
            stdin=subprocess.PIPE if stdin_mode == "relay" else subprocess.DEVNULL)
    except OSError as exc:
        sys.stderr.write(f"could not start {argv[0]}: {exc}\n")
        return 127

    closed = threading.Event()

    def watch():
        # os.read on the raw descriptor, never sys.stdin: a daemon thread
        # blocked inside a buffered reader holds its lock, and the interpreter
        # aborts on the way out when the child exits first.
        pending = b""
        if stdin_mode == "relay":
            while b"\n" not in pending:
                chunk = os.read(0, 4096)
                if not chunk:
                    closed.set()
                    return
                pending += chunk
            try:
                child.stdin.write(pending.split(b"\n", 1)[0] + b"\n")
                child.stdin.flush()
                child.stdin.close()
            except OSError:
                pass
        while os.read(0, 4096):
            pass
        closed.set()

    threading.Thread(target=watch, daemon=True).start()
    deadline = time.monotonic() + float(timeout)
    while True:
        try:
            code = child.wait(timeout=0.25)
            return code if code >= 0 else 128 - code
        except subprocess.TimeoutExpired:
            pass
        if closed.is_set():
            _kill(child)
            return EXIT_STOPPED
        if time.monotonic() > deadline:
            _kill(child)
            return EXIT_TIMEOUT


def op_claude_status(cli):
    """What this account's Claude Code is: installed, which version, signed in.

    One op rather than three invocations, because each one through sudo costs a
    process start and this is asked every time a page wants to know.
    """
    found = shutil.which(cli)
    out = {"installed": bool(found), "path": found or "", "version": "",
           "auth": None}
    if found:
        try:
            ver = subprocess.run([found, "--version"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                 timeout=30, text=True)
            out["version"] = ver.stdout.strip().split(" ")[0]
            st = subprocess.run([found, "auth", "status", "--json"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, timeout=30, text=True)
            out["auth"] = json.loads(st.stdout or "null")
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    sys.stdout.write(json.dumps(out))
    return 0


# --------------------------------------------------------------------------- #
# claude inspect: everything about this account's Claude Code, as numbers and names
# --------------------------------------------------------------------------- #

def _claude_dir():
    return os.path.join(os.path.expanduser("~"), ".claude")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _oauth_get(base, path, token):
    import urllib.request
    req = urllib.request.Request(base + path, headers={
        "Authorization": "Bearer " + token, "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "gatekeep"})
    with urllib.request.urlopen(req, timeout=15) as res:
        return json.loads(res.read().decode("utf-8"))


def _window(w):
    if not isinstance(w, dict):
        return None
    return {"utilization": w.get("utilization"), "resets_at": w.get("resets_at"),
            "locked_reason": w.get("locked_reason")}


def _claude_usage(base):
    """The plan's own windows, read with the login this account holds.

    The token is read here and used here. What leaves is percentages, reset
    times and plan names — never the credential, never an id.
    """
    creds = _read_json(os.path.join(_claude_dir(), ".credentials.json")) or {}
    oauth = creds.get("claudeAiOauth") if isinstance(creds, dict) else None
    token = (oauth or {}).get("accessToken") if isinstance(oauth, dict) else None
    out = {"available": False, "error": "", "windows": {}, "models": {}, "limits": [],
           "extra": None, "plan": None}
    if not token:
        out["error"] = "no Claude subscription login stored on this account"
        return out
    try:
        usage = _oauth_get(base, "/api/oauth/usage", token)
        profile = _oauth_get(base, "/api/oauth/profile", token)
    except Exception as e:                       # noqa: BLE001 - reported, not raised
        out["error"] = "could not read usage: " + type(e).__name__
        return out
    if isinstance(usage, dict):
        out["windows"] = {k: _window(usage.get(k)) for k in ("five_hour", "seven_day")}
        out["models"] = {k[len("seven_day_"):]: _window(usage.get(k))
                         for k in ("seven_day_opus", "seven_day_sonnet")
                         if isinstance(usage.get(k), dict)}
        out["limits"] = [{k: lim.get(k) for k in ("kind", "group", "percent", "severity",
                                                   "resets_at", "is_active")}
                         for lim in usage.get("limits") or [] if isinstance(lim, dict)]
        extra = usage.get("extra_usage")
        if isinstance(extra, dict):
            out["extra"] = {k: extra.get(k) for k in (
                "is_enabled", "monthly_limit", "used_credits", "utilization", "currency",
                "decimal_places", "spend_limit_reached")}
    if isinstance(profile, dict):
        acct = profile.get("account") or {}
        org = profile.get("organization") or {}
        out["plan"] = {
            "display_name": acct.get("display_name") or "",
            "has_max": bool(acct.get("has_claude_max")),
            "has_pro": bool(acct.get("has_claude_pro")),
            "organization": org.get("name") or "",
            "organization_type": org.get("organization_type") or "",
            "rate_limit_tier": org.get("rate_limit_tier") or "",
            "subscription_status": org.get("subscription_status") or "",
            "billing_type": org.get("billing_type") or "",
            "extra_usage_enabled": bool(org.get("has_extra_usage_enabled")),
            "subscribed_at": org.get("subscription_created_at") or "",
        }
        out["available"] = True
    return out


_MCP_LINE = re.compile(r"^(?P<name>.+?): (?P<target>.+?) - (?P<status>[^\s].*)$")


def _claude_mcp(cli):
    """`claude mcp list`, parsed. The CLI checks each server's health as it
    lists, which is the only reason this op takes longer than a file read."""
    try:
        proc = subprocess.run([cli, "mcp", "list"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              timeout=60, text=True)
    except (OSError, subprocess.SubprocessError):
        return {"servers": [], "error": "could not list MCP servers"}
    servers = []
    for raw in proc.stdout.splitlines():
        m = _MCP_LINE.match(raw.strip())
        if not m:
            continue
        status = m.group("status")
        state = ("connected" if "✔" in status or "Connected" in status
                 else "needs_auth" if "auth" in status.lower()
                 else "failed")
        target = m.group("target")
        transport = ""
        tm = re.search(r"\((SSE|HTTP|stdio)\)\s*$", target, re.I)
        if tm:
            transport = tm.group(1).lower()
            target = target[:tm.start()].rstrip()
        elif target.startswith("http"):
            transport = "http"
        else:
            transport = "stdio"
        servers.append({"name": m.group("name"), "target": target,
                        "transport": transport, "state": state,
                        "detail": status.lstrip("✔✘! ").strip()})
    return {"servers": servers, "error": ""}


def _claude_plugins(settings):
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    enabled = enabled if isinstance(enabled, dict) else {}
    reg = _read_json(os.path.join(_claude_dir(), "plugins", "installed_plugins.json")) or {}
    plugins = []
    entries = reg.get("plugins") if isinstance(reg, dict) else None
    for key, installs in (entries or {}).items():
        inst = (installs or [{}])[0] if isinstance(installs, list) else (installs or {})
        name, _, marketplace = key.partition("@")
        plugins.append({"name": name, "marketplace": marketplace, "key": key,
                        "version": inst.get("version") or "", "scope": inst.get("scope") or "",
                        "enabled": bool(enabled.get(key, False)),
                        "installed_at": inst.get("installedAt") or "",
                        "updated_at": inst.get("lastUpdated") or ""})
    for key, on in enabled.items():
        if on and not any(p["key"] == key for p in plugins):
            name, _, marketplace = key.partition("@")
            plugins.append({"name": name, "marketplace": marketplace, "key": key,
                            "version": "", "scope": "", "enabled": True,
                            "installed_at": "", "updated_at": ""})
    plugins.sort(key=lambda p: p["key"])
    known = _read_json(os.path.join(_claude_dir(), "plugins", "known_marketplaces.json")) or {}
    marketplaces = []
    for name, entry in (known.items() if isinstance(known, dict) else []):
        src = (entry or {}).get("source") or {}
        marketplaces.append({"name": name, "source": src.get("repo") or src.get("url") or
                             src.get("source") or "", "updated_at": (entry or {}).get("lastUpdated") or ""})
    return {"plugins": plugins, "marketplaces": marketplaces}


def _claude_settings(settings, global_conf):
    """Global settings, minus anything that could be a secret: env is names
    only, and the OAuth account block is never read."""
    settings = settings if isinstance(settings, dict) else {}
    perms = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
    hooks = []
    for event, groups in (settings.get("hooks") or {}).items():
        for group in groups if isinstance(groups, list) else []:
            for hook in (group or {}).get("hooks") or []:
                if isinstance(hook, dict):
                    hooks.append({"event": event, "matcher": (group or {}).get("matcher") or "",
                                  "type": hook.get("type") or "command",
                                  "command": hook.get("command") or hook.get("prompt") or "",
                                  "timeout": hook.get("timeout")})
    known = {"model", "theme", "permissions", "hooks", "env", "enabledPlugins",
             "extraKnownMarketplaces", "statusLine", "autoMode"}
    out = {
        "model": settings.get("model") or "",
        "theme": settings.get("theme") or "",
        "permissions": {"allow": [str(x) for x in perms.get("allow") or []],
                        "deny": [str(x) for x in perms.get("deny") or []],
                        "ask": [str(x) for x in perms.get("ask") or []],
                        "default_mode": perms.get("defaultMode") or ""},
        "hooks": hooks,
        "env_names": sorted(str(k) for k in (settings.get("env") or {}).keys()),
        "status_line": bool(settings.get("statusLine")),
        "auto_mode": bool(settings.get("autoMode")),
        "other_keys": sorted(k for k in settings if k not in known),
    }
    conf = global_conf if isinstance(global_conf, dict) else {}
    out["install"] = {
        "method": conf.get("installMethod") or "",
        "auto_updates": conf.get("autoUpdates"),
        "startups": conf.get("numStartups"),
        "first_start": conf.get("firstStartTime") or "",
        "projects": len(conf.get("projects") or {}),
        "user_mcp_servers": sorted((conf.get("mcpServers") or {}).keys()),
    }
    return out


def _names_with(dirname, marker):
    root = os.path.join(_claude_dir(), dirname)
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    found = []
    for name in entries:
        path = os.path.join(root, name)
        if marker is None:
            if name.endswith(".md"):
                found.append(name[:-3])
        elif os.path.isfile(os.path.join(path, marker)):
            found.append(name)
    return found


def _claude_files():
    memo = os.path.join(_claude_dir(), "CLAUDE.md")
    try:
        st = os.stat(memo)
        memo_out = {"exists": True, "bytes": st.st_size,
                    "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))}
    except OSError:
        memo_out = {"exists": False, "bytes": 0, "modified_at": ""}
    return {"config_dir": _claude_dir(), "memory": memo_out,
            "skills": _names_with("skills", "SKILL.md"),
            "agents": _names_with("agents", None),
            "commands": _names_with("commands", None)}


def _claude_sessions(days):
    """Token totals from this account's own transcripts, deduplicated on the
    message id because one reply is written once per content block. Bounded by
    age and by bytes, so a long-lived account never turns a page load into a
    full-disk read."""
    root = os.path.join(_claude_dir(), "projects")
    cutoff = time.time() - days * 86400
    budget = 400 * 1024 * 1024
    scanned = 0
    truncated = False
    sessions = []
    projects = {}
    by_day = {}
    by_model = {}
    kinds = ("input", "cache_create", "cache_read", "output")

    def zero():
        return {"input": 0, "cache_create": 0, "cache_read": 0, "output": 0}

    def add(into, u):
        into["input"] += u.get("input_tokens") or 0
        into["cache_create"] += u.get("cache_creation_input_tokens") or 0
        into["cache_read"] += u.get("cache_read_input_tokens") or 0
        into["output"] += u.get("output_tokens") or 0

    files = []
    try:
        for proj in os.listdir(root):
            pdir = os.path.join(root, proj)
            try:
                for name in os.listdir(pdir):
                    if not name.endswith(".jsonl"):
                        continue
                    path = os.path.join(pdir, name)
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    if st.st_mtime >= cutoff:
                        files.append((st.st_mtime, st.st_size, path, name[:-6]))
            except OSError:
                continue
    except OSError:
        pass
    files.sort(reverse=True)

    for mtime, size, path, sid in files:
        if scanned + size > budget:
            truncated = True
            break
        scanned += size
        sess = {"id": sid, "title": "", "cwd": "", "branch": "", "model": "",
                "first_at": "", "last_at": "", "messages": 0, "tokens": zero(),
                "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))}
        seen = set()
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for raw in f:
                    if '"aiTitle"' in raw and not sess["title"]:
                        try:
                            sess["title"] = str(json.loads(raw).get("aiTitle") or "")
                        except ValueError:
                            pass
                        continue
                    if '"usage"' not in raw:
                        if not sess["cwd"] and '"cwd"' in raw:
                            try:
                                sess["cwd"] = str(json.loads(raw).get("cwd") or "")
                            except ValueError:
                                pass
                        continue
                    try:
                        rec = json.loads(raw)
                    except ValueError:
                        continue
                    if rec.get("type") != "assistant":
                        continue
                    msg = rec.get("message")
                    if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                        continue
                    mid = msg.get("id") or rec.get("uuid") or ""
                    if mid in seen:
                        continue
                    seen.add(mid)
                    u = msg["usage"]
                    ts = str(rec.get("timestamp") or "")
                    if not sess["cwd"]:
                        sess["cwd"] = str(rec.get("cwd") or "")
                    if not sess["branch"]:
                        sess["branch"] = str(rec.get("gitBranch") or "")
                    model = str(msg.get("model") or "")
                    if model:
                        sess["model"] = model
                    if not sess["first_at"]:
                        sess["first_at"] = ts
                    sess["last_at"] = ts
                    sess["messages"] += 1
                    add(sess["tokens"], u)
                    day = ts[:10]
                    if day:
                        d = by_day.setdefault(day, {"date": day, "messages": 0,
                                                    "sessions": set(), "tokens": zero()})
                        d["messages"] += 1
                        d["sessions"].add(sid)
                        add(d["tokens"], u)
                    if model:
                        add(by_model.setdefault(model, zero()), u)
        except OSError:
            continue
        if sess["messages"] == 0:
            continue
        sessions.append(sess)
        p = projects.setdefault(sess["cwd"] or os.path.basename(os.path.dirname(path)),
                                {"cwd": sess["cwd"], "sessions": 0, "messages": 0,
                                 "last_at": "", "tokens": zero()})
        p["sessions"] += 1
        p["messages"] += sess["messages"]
        p["last_at"] = max(p["last_at"], sess["last_at"])
        for k in kinds:
            p["tokens"][k] += sess["tokens"][k]

    days_out = []
    for day in sorted(by_day, reverse=True):
        d = by_day[day]
        days_out.append({"date": day, "messages": d["messages"],
                         "sessions": len(d["sessions"]), "tokens": d["tokens"]})
    total = zero()
    for s in sessions:
        for k in kinds:
            total[k] += s["tokens"][k]
    sessions.sort(key=lambda s: s["last_at"], reverse=True)
    return {"days_back": days, "scanned_bytes": scanned, "truncated": truncated,
            "count": len(sessions), "total": total,
            "sessions": sessions[:60],
            "projects": sorted(projects.values(), key=lambda p: p["last_at"], reverse=True),
            "days": days_out, "models": by_model}


def op_claude_inspect(cli, oauth_base, days="30"):
    """Everything the Server agent page shows about this account's Claude Code.

    Files are read as this account, the plan is asked with this account's
    login, and the answer is numbers and names. One op, because each one
    through sudo is a process start and the page wants all of it at once.
    """
    settings = _read_json(os.path.join(_claude_dir(), "settings.json"))
    global_conf = _read_json(os.path.join(os.path.expanduser("~"), ".claude.json"))
    found = shutil.which(cli)
    out = {"installed": bool(found), "path": found or "", "version": "", "auth": None}
    if found:
        try:
            ver = subprocess.run([found, "--version"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                 timeout=30, text=True)
            out["version"] = ver.stdout.strip().split(" ")[0]
            st = subprocess.run([found, "auth", "status", "--json"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, timeout=30, text=True)
            out["auth"] = json.loads(st.stdout or "null")
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    out["usage"] = _claude_usage(oauth_base)
    out["mcp"] = _claude_mcp(found) if found else {"servers": [], "error": "not installed"}
    out["plugins"] = _claude_plugins(settings)
    out["settings"] = _claude_settings(settings, global_conf)
    out["files"] = _claude_files()
    try:
        out["sessions"] = _claude_sessions(max(1, min(int(days), 365)))
    except ValueError:
        out["sessions"] = _claude_sessions(30)
    sys.stdout.write(json.dumps(out))
    return 0


OPS = {
    "pam": op_pam,
    "prepare": op_prepare,
    "mkdir": op_mkdir,
    "write": op_write,
    "export": op_export,
    "cleanup": op_cleanup,
    "run": op_run,
    "claude-status": op_claude_status,
    "claude-inspect": op_claude_inspect,
}


def main(argv):
    if not argv or argv[0] not in OPS:
        return EXIT_USAGE
    try:
        return OPS[argv[0]](*argv[1:])
    except TypeError:
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
