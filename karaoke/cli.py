"""Start the karaoke server: `python -m karaoke`."""

from __future__ import annotations

import argparse
import shutil
import socket
import sys
from pathlib import Path

import uvicorn

from .server import create_app
from .share import ShareError, open_tunnel


def lan_address() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def free_port(host: str, wanted: int) -> int:
    for port in range(wanted, wanted + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((host, port))
                return port
            except OSError:
                continue
    sys.exit(f"No free port between {wanted} and {wanted + 19}.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="karaoke", description="Self-hosted karaoke.")
    parser.add_argument("--port", type=int, default=8686)
    parser.add_argument("--host", default="0.0.0.0", help="use 127.0.0.1 to keep it on this machine only")
    parser.add_argument("--data", type=Path, default=Path("data"), help="where songs and the queue are kept")
    parser.add_argument("--max-height", type=int, default=1080, metavar="PIXELS", help="largest video to fetch")
    parser.add_argument("--cookies-from-browser", metavar="BROWSER",
                        help="use this browser's logins (e.g. chrome, safari) for higher quality")
    parser.add_argument("--no-stems", action="store_true", help="skip vocal separation")
    parser.add_argument("--share", action="store_true",
                        help="give the remote a public link through a Cloudflare tunnel")
    args = parser.parse_args()

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} is required but was not found. Install it with: brew install ffmpeg")

    port = free_port(args.host, args.port)
    local_only = args.host in ("127.0.0.1", "localhost")
    remote = f"http://{'localhost' if local_only else lan_address()}:{port}/"
    data = args.data.resolve()

    tunnel = None
    if args.share:
        print("\n  Asking Cloudflare for a link…", flush=True)
        try:
            tunnel = open_tunnel("127.0.0.1" if args.host == "0.0.0.0" else args.host, port, data / "cloudflared.log")
        except ShareError as error:
            sys.exit(f"  {error}")
    shared = f"{tunnel.url}/" if tunnel else None

    # The QR code on the display leads to the shared link when there is one.
    app = create_app(
        data, shared or remote, max_height=args.max_height,
        cookies_from_browser=args.cookies_from_browser, stems=not args.no_stems,
    )

    lines = [f"Remote    {remote}", f"Display   http://localhost:{port}/display"]
    if shared:
        lines.insert(1, f"Shared    {shared}")
    print("\n  Karaoke\n\n" + "".join(f"  {line}\n" for line in lines), flush=True)
    try:
        uvicorn.run(app, host=args.host, port=port, log_level="warning")
    finally:
        if tunnel:
            tunnel.close()


if __name__ == "__main__":
    main()
