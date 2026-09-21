"""gatekeep's boot check for an app, run as the last half of its verify
command: start `python3 -m app` the way a deploy will, with no secrets, and
require the page to answer.

Shipped as source and stdlib-only, like hostside.py, so the command can name
it by path. It is gatekeep's file, not the branch's, which is the point: a
check the app could edit is a check the builder could talk its way past.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

BOOT_SECONDS = 15


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    port = free_port()
    env = dict(os.environ, HOST="127.0.0.1", PORT=str(port))
    proc = subprocess.Popen([sys.executable, "-m", "app"], env=env,
                            start_new_session=True)
    url = f"http://127.0.0.1:{port}/"
    try:
        deadline = time.monotonic() + BOOT_SECONDS
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                print(f"smoke: the app exited with {proc.returncode} before it answered")
                return 1
            try:
                with urllib.request.urlopen(url, timeout=2) as res:
                    if res.status == 200:
                        print(f"smoke: {url} answered 200")
                        return 0
            except OSError:
                pass
            time.sleep(0.3)
        print(f"smoke: {url} did not answer 200 within {BOOT_SECONDS}s")
        return 1
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)


if __name__ == "__main__":
    sys.exit(main())
