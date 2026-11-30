"""A public link to the remote, through a Cloudflare quick tunnel.

`cloudflared` connects out to Cloudflare, which then relays visits to a random
https://….trycloudflare.com address back to this server. No account is needed.
The address lasts as long as the process does and is different every time.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

# Cloudflare names quick tunnels with a few random words; "api." is its own service.
ADDRESS = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
CONNECTED = "Registered tunnel connection"

# Cloudflare adds these to everything it relays, and a visitor cannot remove them.
RELAYED = ("cf-connecting-ip", "cf-ray")


class ShareError(Exception):
    pass


def relayed(headers) -> bool:
    """Did this request come in through the public link rather than the local network?"""
    return any(name in headers for name in RELAYED)


class Tunnel:
    def __init__(self, process: subprocess.Popen, url: str) -> None:
        self.process = process
        self.url = url

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()


def open_tunnel(host: str, port: int, log: Path, timeout: float = 45) -> Tunnel:
    tool = shutil.which("cloudflared")
    if not tool:
        raise ShareError("Sharing needs cloudflared, which was not found. Install it with: brew install cloudflared")
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out:
        process = subprocess.Popen(
            [tool, "tunnel", "--no-autoupdate", "--url", f"http://{host}:{port}"],
            stdin=subprocess.DEVNULL, stdout=out, stderr=out,
        )

    deadline = time.monotonic() + timeout
    url = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ShareError(f"cloudflared stopped before giving a link. Its output is in {log}")
        said = log.read_text("utf-8", "replace")
        found = ADDRESS.search(said)
        url = found.group(0) if found else None
        if url and CONNECTED in said:
            return Tunnel(process, url)
        time.sleep(0.25)
    if url:  # named but slow to connect; it may still come up
        return Tunnel(process, url)
    process.terminate()
    raise ShareError(f"Cloudflare gave no link within {timeout:.0f} seconds. cloudflared's output is in {log}")
