"""Local preview server for the console page.

Serves index.html / app.js with synthetic state and camera frames so the layout
can be reviewed (and screenshotted) without the robot:

    python3 docs/mock_server.py --port 8123
    open http://127.0.0.1:8123/

It is a development aid only.  It never talks to the SDK, and the numbers it
reports are generated, not measured.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
STARTED = time.monotonic()
HOLDS = {}

CAMERAS = [
    ("头部相机 · 左目", (36, 58, 74)),
    ("左腕相机", (40, 66, 58)),
    ("右腕相机", (70, 52, 44)),
    ("头部相机 · 右目", (32, 54, 80)),
]


def frame(index: int) -> bytes:
    """One synthetic camera frame: grid, table, gripper, moving marker."""
    label, tint = CAMERAS[index]
    image = Image.new("RGB", (960, 540), tint)
    draw = ImageDraw.Draw(image)
    for y in range(0, 540, 36):
        shade = tuple(min(255, c + int(26 * (y / 540))) for c in tint)
        draw.line([(0, y), (960, y)], fill=shade, width=1)
    for x in range(0, 960, 60):
        draw.line([(x, 0), (x, 540)], fill=tuple(int(c * 0.8) for c in tint), width=1)
    draw.rectangle([150, 330, 810, 470], fill=(58, 62, 70), outline=(120, 128, 138))
    phase = (time.monotonic() - STARTED) % 4.0
    grip = int(300 + 120 * math.sin(phase))
    draw.rectangle([grip, 120, grip + 40, 300], fill=(196, 202, 210))
    draw.rectangle([grip - 90, 120, grip - 50, 300], fill=(170, 178, 188))
    draw.ellipse([grip + 210, 180, grip + 270, 240], fill=(212, 168, 96))
    draw.text((18, 16), label, fill=(226, 233, 240))
    draw.text((18, 36), time.strftime("%H:%M:%S"), fill=(150, 162, 176))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=82)
    return buffer.getvalue()


def state() -> dict:
    t = time.monotonic() - STARTED
    sway = math.sin(t * 0.6)

    def arm(base, phase):
        return [round(v + 0.04 * math.sin(t * 0.7 + phase), 4) for v in base]

    left = arm([0.21, -1.02, 0.35, -1.78, -0.12, 0.44, 0.08], 0.0)
    right = arm([-0.21, -1.04, -0.33, -1.80, 0.10, -0.42, -0.06], 1.3)
    return {
        "q": {
            "left_arm": left,
            "right_arm": right,
            "head": [round(0.06 * sway, 4), round(-0.04 + 0.02 * sway, 4)],
            "leg": [round(0.01 * sway, 4), 0.0, 0.0, round(-0.02 * sway, 4), 0.0],
        },
        "velocity": {"left_arm": [0.0] * 7, "right_arm": [0.0] * 7, "head": [0.0] * 2, "leg": [0.0] * 5},
        "effort": {"left_arm": [0.0] * 7, "right_arm": [0.0] * 7, "head": [0.0] * 2, "leg": [0.0] * 5},
        "poses": {
            "left_arm": [round(0.312 + 0.002 * sway, 4), 0.184, round(0.726, 4), 0.0, 0.0, 0.0, 1.0],
            "right_arm": [round(-0.318 - 0.002 * sway, 4), 0.181, round(0.722, 4), 0.0, 0.0, 0.0, 1.0],
        },
        "widths": {"left_arm": 42.0, "right_arm": 68.5},
        "gripping": {"left_arm": False, "right_arm": False},
        "battery": {"battery_level": 92.0, "charging_status": False},
        "odom": {"position": [0.0, 0.0, 0.0]},
        "limits": {},
        "armed": True,
        "last_result": "",
        "mode_record": {"label": "WORKING_MODE", "time": time.strftime("%Y%m%d %H:%M:%S")},
        "stamp": time.time(),
        "motion_disabled": False,
        "fault_text": "",
        "moving": bool(HOLDS),
    }


def action(payload: dict) -> dict:
    op = payload.get("op")
    if op == "begin":
        hold_id = secrets.token_hex(8)
        HOLDS[hold_id] = {"mm": 0.0, "stamp": time.time()}
        return {"id": hold_id, "stamp": time.time(), "msg": "等待按压信号"}
    if op == "pulse":
        hold = HOLDS.get(payload.get("id"))
        if hold is None:
            raise ValueError("按压已结束")
        hold["mm"] += 1.2
        hold["stamp"] = time.time()
        unit = "°" if payload.get("kind") == "tool" and payload.get("axis", 0) > 2 else "mm"
        return {"stamp": hold["stamp"], "mm": round(hold["mm"], 2), "unit": unit}
    if op == "release":
        HOLDS.pop(payload.get("id"), None)
        return {"msg": "按压已结束"}
    if op == "stop":
        HOLDS.clear()
        return {"msg": "已请求停止轨迹"}
    if op == "gripper":
        width = (payload.get("width") or 0) * 1000
        return {"msg": "夹爪 → %.0f mm" % width}
    return {"msg": "预览模式，未发送指令"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, body: bytes, mime: str, code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self.reply((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/app.js":
            return self.reply((ROOT / "app.js").read_bytes(), "text/javascript; charset=utf-8")
        if path == "/state":
            return self.reply(json.dumps(state()).encode(), "application/json")
        if path.startswith("/cam/"):
            try:
                index = int(path.split("/")[-1])
            except ValueError:
                index = 0
            return self.reply(frame(index % len(CAMERAS)), "image/jpeg")
        return self.reply(b"{}", "application/json", 404)

    def do_POST(self):
        if self.path != "/action":
            return self.reply(b"{}", "application/json", 404)
        size = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(size) or b"{}")
        try:
            return self.reply(json.dumps(action(payload)).encode(), "application/json")
        except ValueError as exc:
            return self.reply(json.dumps({"error": str(exc)}).encode(), "application/json", 400)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description="Console preview server (no robot)")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    print("预览地址 http://%s:%d/" % (args.host, args.port))
    Server((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
