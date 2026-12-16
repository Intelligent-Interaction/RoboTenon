"""Standalone entrypoint: use this package without RoboTenon.

    python -m galbot_g1 status --fake          # one-shot observation
    python -m galbot_g1 smoke --fake           # bounded motion self-check
    python -m galbot_g1 serve --fake           # HTTP control service on 127.0.0.1:8090

The framework is not imported here, so the same commands work on the robot's
Python 3.8 with the vendor SDK and on a laptop in ``--fake`` mode.

``serve`` is a thin JSON layer over the driver: it exposes the bounded actions
the Body would send, plus a stop, and nothing about policies.  Bind it to
127.0.0.1 unless you really want the LAN to reach it.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import smoke
from .actions import ActionError
from .driver import make_driver

MAX_BODY = 64 * 1024


def _driver(args):
    kwargs = {"endpoint": args.endpoint, "period_s": args.period, "cameras": not args.no_cameras}
    if args.urdf:
        kwargs["urdf_path"] = args.urdf
    return make_driver(fake=args.fake, **kwargs)


def cmd_status(args):
    driver = _driver(args)
    try:
        driver.connect()
        payload = {"mode": driver.read_mode(), "health": driver.health(), "snapshot": driver.snapshot()}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    finally:
        driver.close()


def cmd_smoke(args):
    argv = ["--fake"] if args.fake else []
    if args.endpoint:
        argv += ["--endpoint", args.endpoint]
    if args.urdf:
        argv += ["--urdf", args.urdf]
    argv += ["--period", str(args.period)]
    return smoke.main(argv)


def make_handler(driver, lock):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *values):
            print("%s %s" % (self.address_string(), fmt % values), flush=True)

        def _send(self, payload, code=200):
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0].rstrip("/") or "/"
            if path == "/health":
                return self._send(driver.health())
            if path == "/state":
                return self._send(
                    {
                        "mode": driver.read_mode(),
                        "health": driver.health(),
                        "snapshot": driver.snapshot(),
                    }
                )
            return self._send({"error": "not found"}, 404)

        def do_POST(self):
            path = self.path.split("?")[0].rstrip("/")
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY:
                return self._send({"error": "payload too large"}, 413)
            raw = self.rfile.read(size) if size else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except ValueError:
                return self._send({"error": "invalid json"}, 400)
            if path == "/stop":
                return self._send(driver.stop("http_stop"))
            if path != "/action":
                return self._send({"error": "not found"}, 404)
            if not lock.acquire(blocking=False):
                return self._send({"error": "another action is running"}, 409)
            try:
                started = time.monotonic()
                result = driver.execute(payload)
                result["elapsed_s"] = round(time.monotonic() - started, 3)
                return self._send(result)
            except ActionError as exc:
                return self._send({"error": str(exc)}, 400)
            except Exception as exc:  # SDK failures surface verbatim
                return self._send({"error": "%s: %s" % (type(exc).__name__, exc)}, 502)
            finally:
                lock.release()

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def cmd_serve(args):
    driver = _driver(args)
    driver.connect()
    target = "fake" if args.fake else (args.endpoint or "local SDK")
    lock = threading.Lock()
    server = Server((args.host, args.port), make_handler(driver, lock))
    print(
        "galbot-g1 serve  %s  http://%s:%d/  (GET /state /health, POST /action /stop)"
        % (target, args.host, server.server_address[1]),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopping", flush=True)
    finally:
        server.server_close()
        driver.close()
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="galbot-g1",
        description="Galbot G1 control without the framework (status / smoke / serve)",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--fake", action="store_true", help="kinematic stand-in instead of the SDK")
    common.add_argument("--endpoint", default="", help="robot address, passed to the SDK")
    common.add_argument("--urdf", default="", help="override the URDF path")
    common.add_argument("--period", type=float, default=1.0, help="segment length in seconds")
    common.add_argument("--no-cameras", action="store_true", help="skip the camera frame cache")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", parents=[common], help="print one observation as JSON")
    sub.add_parser("smoke", parents=[common], help="bounded motion self-check")
    serve = sub.add_parser("serve", parents=[common], help="HTTP control service")
    serve.add_argument("--host", default="127.0.0.1", help="bind address (default localhost only)")
    serve.add_argument("--port", type=int, default=8090, help="bind port (default 8090)")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    return {"status": cmd_status, "smoke": cmd_smoke, "serve": cmd_serve}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
