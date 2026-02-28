import base64
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


HERE: Path = Path(__file__).resolve().parent
PANEL_PATH: Path = HERE / "panel.html"
WIN32_PATH: Path = HERE / "win32.py"


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")


@dataclass
class SessionLog:
    session_dir: Path
    turns_file: Path

    @staticmethod
    def create() -> "SessionLog":
        logs_root: Path = HERE / "logs"
        logs_root.mkdir(exist_ok=True)
        session_dir: Path = logs_root / _utc_stamp()
        session_dir.mkdir(exist_ok=True)
        return SessionLog(session_dir=session_dir, turns_file=session_dir / "turns.txt")

    def write_turn(self, turn: int, label: str, text: str) -> None:
        with self.turns_file.open("a", encoding="utf-8") as f:
            f.write(f"--- TURN {turn} | {_utc_stamp()} | {label} ---\n{text}\n")

    def save_png(self, data_b64: str) -> None:
        (self.session_dir / f"{_utc_stamp()}.png").write_bytes(base64.b64decode(data_b64))


@dataclass
class ServerState:
    phase: str = "init"
    turn: int = 0
    raw_b64: str = ""
    raw_seq: int = 0
    overlays: list[dict[str, object]] = field(default_factory=list)
    pending_seq: int = 0
    annotated_seq: int = -1
    annotated_b64: str = ""
    annotated_ready: threading.Event = field(default_factory=threading.Event)
    display_text: str = ""
    display_actions: list[dict[str, object]] = field(default_factory=list)
    error_text: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)


STATE: ServerState = ServerState()


def _load_module(name: str, filename: str) -> object:
    import importlib.util
    filepath: Path = HERE / filename
    if not filepath.exists():
        print(f"ERROR: {filename} not found")
        raise SystemExit(1)
    spec: object = importlib.util.spec_from_file_location(name, str(filepath))
    loader: object = getattr(spec, "loader", None)
    module: object = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _subprocess_capture(config: object) -> str:
    cmd: list[str] = [sys.executable, str(WIN32_PATH), "capture"]
    region: str = getattr(config, "capture_region", "")
    if region:
        cmd.extend(["--region", region])
    cmd.extend(["--width", str(getattr(config, "capture_width", 640))])
    cmd.extend(["--height", str(getattr(config, "capture_height", 640))])
    proc: subprocess.CompletedProcess[bytes] = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return ""
    return base64.b64encode(proc.stdout).decode("ascii")


def _subprocess_cursor_pos(config: object) -> tuple[int, int]:
    cmd: list[str] = [sys.executable, str(WIN32_PATH), "cursor_pos"]
    region: str = getattr(config, "capture_region", "")
    if region:
        cmd.extend(["--region", region])
    proc: subprocess.CompletedProcess[bytes] = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return 500, 500
    parts: list[str] = proc.stdout.decode("ascii").strip().split(",")
    if len(parts) != 2:
        return 500, 500
    return int(parts[0]), int(parts[1])


def _subprocess_execute_one(action: dict[str, object], config: object) -> None:
    action_type: str = str(action.get("type", ""))
    bbox_val: object = action.get("bbox_2d", [500, 500, 500, 500])
    bbox_list: list[int] = [int(v) for v in bbox_val] if isinstance(bbox_val, list) else [500, 500, 500, 500]
    params_str: str = str(action.get("params", ""))
    bbox_str: str = f"{bbox_list[0]},{bbox_list[1]},{bbox_list[2]},{bbox_list[3]}"
    region: str = getattr(config, "capture_region", "")
    cmd: list[str] = [sys.executable, str(WIN32_PATH)]

    match action_type:
        case "click":
            cmd.extend(["click", "--bbox", bbox_str])
        case "double_click":
            cmd.extend(["double_click", "--bbox", bbox_str])
        case "right_click":
            cmd.extend(["right_click", "--bbox", bbox_str])
        case "type":
            cmd.extend(["type_text", "--text", params_str])
        case "key":
            cmd.extend(["press_key", "--key", params_str])
        case "hotkey":
            cmd.extend(["hotkey", "--keys", params_str])
        case "scroll_up":
            clicks: str = params_str if params_str.isdigit() else "3"
            cmd.extend(["scroll_up", "--bbox", bbox_str, "--clicks", clicks])
        case "scroll_down":
            clicks = params_str if params_str.isdigit() else "3"
            cmd.extend(["scroll_down", "--bbox", bbox_str, "--clicks", clicks])
        case _:
            return

    if region:
        cmd.extend(["--region", region])
    subprocess.run(cmd, capture_output=True)


def _subprocess_execute_drag(
    from_action: dict[str, object], to_action: dict[str, object], config: object,
) -> None:
    from_bbox: list[int] = [int(v) for v in from_action.get("bbox_2d", [500, 500, 500, 500])]
    to_bbox: list[int] = [int(v) for v in to_action.get("bbox_2d", [500, 500, 500, 500])]
    from_str: str = f"{from_bbox[0]},{from_bbox[1]},{from_bbox[2]},{from_bbox[3]}"
    to_str: str = f"{to_bbox[0]},{to_bbox[1]},{to_bbox[2]},{to_bbox[3]}"
    cmd: list[str] = [sys.executable, str(WIN32_PATH), "drag", "--from", from_str, "--to", to_str]
    region: str = getattr(config, "capture_region", "")
    if region:
        cmd.extend(["--region", region])
    subprocess.run(cmd, capture_output=True)


def _subprocess_compare(png_a: bytes, png_b: bytes) -> float:
    tmp_dir: str = tempfile.mkdtemp()
    path_a: Path = Path(tmp_dir) / "a.png"
    path_b: Path = Path(tmp_dir) / "b.png"
    path_a.write_bytes(png_a)
    path_b.write_bytes(png_b)
    proc: subprocess.CompletedProcess[bytes] = subprocess.run(
        [sys.executable, str(WIN32_PATH), "compare",
         "--file_a", str(path_a), "--file_b", str(path_b)],
        capture_output=True,
    )
    try:
        path_a.unlink(missing_ok=True)
        path_b.unlink(missing_ok=True)
        Path(tmp_dir).rmdir()
    except OSError:
        pass
    if proc.returncode != 0 or not proc.stdout:
        return -1.0
    try:
        return float(proc.stdout.decode("ascii").strip())
    except ValueError:
        return -1.0


def _call_vlm(image_b64: str, user_text: str, system_prompt: str, config: object) -> str:
    user_content: list[dict[str, object]] = []
    if user_text:
        user_content.append({"type": "text", "text": user_text})
    user_content.append({
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{image_b64}"},
    })
    body: bytes = json.dumps({
        "model": getattr(config, "vlm_model_name", ""),
        "temperature": getattr(config, "vlm_temperature", 0.6),
        "top_p": getattr(config, "vlm_top_p", 0.85),
        "max_tokens": getattr(config, "vlm_max_tokens", 800),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }).encode("utf-8")
    req: urllib.request.Request = urllib.request.Request(
        getattr(config, "vlm_endpoint_url", ""),
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            resp_obj: object = json.loads(resp.read().decode("utf-8"))
        if isinstance(resp_obj, dict):
            choices: object = resp_obj.get("choices", [])
            if isinstance(choices, list) and len(choices) > 0:
                first: object = choices[0]
                if isinstance(first, dict):
                    msg: object = first.get("message", {})
                    if isinstance(msg, dict):
                        content: object = msg.get("content", "")
                        if isinstance(content, str):
                            return content
    except Exception as exc:
        print(f"VLM error: {exc}", file=sys.stderr)
    return ""


def _make_cursor_overlay(cx: int, cy: int) -> dict[str, object]:
    arm: int = 12
    return {
        "points": [
            [cx - arm, cy], [cx + arm, cy],
            [cx, cy], [cx, cy - arm], [cx, cy + arm],
        ],
        "closed": False,
        "stroke": "#00ff00",
        "fill": "",
        "label": f"[{cx},{cy}]",
        "label_position": [min(cx + 18, 980), min(cy + 18, 980)],
        "label_style": {
            "font_size": 11,
            "bg": "#000000",
            "color": "#00ff00",
            "align": "left",
        },
    }


def _engine_loop(brain: object, config: object, session: SessionLog) -> None:
    system_prompt: str = getattr(brain, "SYSTEM_PROMPT", "")
    on_vlm_response_fn: object = getattr(brain, "on_vlm_response")
    flush_pipes_fn: object = getattr(brain, "_flush_pipes")
    change_threshold: float = getattr(config, "change_threshold", 0.01)
    capture_delay: float = getattr(config, "capture_delay_seconds", 3.0)
    action_delay: float = getattr(config, "action_delay_seconds", 0.3)
    show_cursor: bool = getattr(config, "show_cursor", True)

    previous_user_text: str = ""
    previous_png_bytes: bytes = b""
    last_cursor_pos: tuple[int, int] = (500, 500)

    while True:
        with STATE.lock:
            STATE.turn += 1
            STATE.phase = "capturing"

        if capture_delay > 0:
            time.sleep(capture_delay)
        raw_b64: str = _subprocess_capture(config)
        if not raw_b64:
            time.sleep(1.0)
            continue

        with STATE.lock:
            STATE.raw_b64 = raw_b64
            STATE.raw_seq += 1
            STATE.phase = "calling_vlm"

        current_turn: int = STATE.turn
        user_text_for_vlm: str = (
            f"Previous: {previous_user_text}"
            if previous_user_text
            else "What do you see? What should you do?"
        )
        session.write_turn(current_turn, "INPUT", user_text_for_vlm)

        vlm_response: str = _call_vlm(raw_b64, user_text_for_vlm, system_prompt, config)
        session.write_turn(current_turn, "OUTPUT", vlm_response)

        if not vlm_response:
            with STATE.lock:
                STATE.phase = "error"
                STATE.error_text = "VLM returned empty"
            time.sleep(2.0)
            continue

        with STATE.lock:
            STATE.phase = "parsing"

        try:
            user_text_out: str = on_vlm_response_fn(vlm_response)
        except Exception as exc:
            print(f"on_vlm_response error: {exc}", file=sys.stderr)
            user_text_out = vlm_response

        pipe_actions: list[dict[str, object]]
        pipe_overlays: list[dict[str, object]]
        pipe_actions, pipe_overlays = flush_pipes_fn()

        with STATE.lock:
            STATE.display_text = vlm_response
            STATE.display_actions = list(pipe_actions)
            STATE.phase = "executing"

        executed_count: int = 0
        pending_drag: dict[str, object] | None = None
        for action in pipe_actions:
            action_type: str = str(action.get("type", ""))
            if action_type == "drag_start":
                pending_drag = action
                continue
            if action_type == "drag_end" and pending_drag is not None:
                _subprocess_execute_drag(pending_drag, action, config)
                pending_drag = None
                last_cursor_pos = _subprocess_cursor_pos(config)
                continue
            if executed_count > 0:
                time.sleep(action_delay)
            _subprocess_execute_one(action, config)
            executed_count += 1
            last_cursor_pos = _subprocess_cursor_pos(config)

        with STATE.lock:
            STATE.phase = "annotating"

        if capture_delay > 0:
            time.sleep(capture_delay)
        post_b64: str = _subprocess_capture(config)
        if post_b64:
            current_png: bytes = base64.b64decode(post_b64)
            if previous_png_bytes:
                change_ratio: float = _subprocess_compare(previous_png_bytes, current_png)
                screen_changed: bool = change_ratio >= change_threshold if change_ratio >= 0 else True
            else:
                screen_changed = True
            previous_png_bytes = current_png
            raw_b64 = post_b64
            with STATE.lock:
                STATE.raw_b64 = raw_b64
                STATE.raw_seq += 1

        final_overlays: list[dict[str, object]] = list(pipe_overlays)
        if show_cursor:
            final_overlays.append(_make_cursor_overlay(last_cursor_pos[0], last_cursor_pos[1]))

        with STATE.lock:
            STATE.overlays = final_overlays
            STATE.pending_seq = current_turn
            STATE.annotated_seq = -1
            STATE.annotated_b64 = ""
            STATE.annotated_ready.clear()
            STATE.phase = "waiting_annotated"

        STATE.annotated_ready.wait()

        with STATE.lock:
            annotated_result: str = STATE.annotated_b64

        session.save_png(annotated_result)
        previous_user_text = user_text_out if isinstance(user_text_out, str) else vlm_response

        with STATE.lock:
            STATE.phase = "idle"


class FranzHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format_str: str, *args: object) -> None:
        pass

    def _send_json(self, code: int, data: dict[str, object]) -> None:
        body: bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code: int, html_bytes: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(html_bytes)

    def do_GET(self) -> None:
        path: str = self.path.split("?", 1)[0]
        match path:
            case "/" | "/index.html":
                self._send_html(200, PANEL_PATH.read_bytes())
            case "/state":
                with STATE.lock:
                    self._send_json(200, {
                        "phase": STATE.phase,
                        "turn": STATE.turn,
                        "pending_seq": STATE.pending_seq,
                        "annotated_seq": STATE.annotated_seq,
                        "raw_seq": STATE.raw_seq,
                        "error": STATE.error_text,
                        "text": STATE.display_text,
                        "display": {
                            "text": STATE.display_text,
                            "actions": STATE.display_actions,
                        },
                        "msg_id": STATE.turn,
                    })
            case "/frame":
                with STATE.lock:
                    self._send_json(200, {
                        "seq": STATE.raw_seq,
                        "raw_b64": STATE.raw_b64,
                        "overlays": STATE.overlays,
                    })
            case _:
                self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path: str = self.path.split("?", 1)[0]
        content_length: int = int(self.headers.get("Content-Length", "0"))
        body: bytes = self.rfile.read(content_length) if content_length > 0 else b""
        match path:
            case "/annotated":
                try:
                    parsed: object = json.loads(body.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._send_json(400, {"ok": False, "err": "bad json"})
                    return
                if not isinstance(parsed, dict):
                    self._send_json(400, {"ok": False, "err": "bad json"})
                    return
                seq_val: object = parsed.get("seq")
                img_val: object = parsed.get("image_b64", "")
                with STATE.lock:
                    expected: int = STATE.pending_seq
                if seq_val != expected:
                    self._send_json(409, {"ok": False, "err": "seq mismatch"})
                    return
                if not isinstance(img_val, str) or len(img_val) < 100:
                    self._send_json(400, {"ok": False, "err": "image too short"})
                    return
                with STATE.lock:
                    STATE.annotated_b64 = img_val
                    STATE.annotated_seq = expected
                STATE.annotated_ready.set()
                self._send_json(200, {"ok": True, "seq": expected})
            case _:
                self._send_json(404, {"error": "not found"})

    def do_OPTIONS(self) -> None:
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()


def _run_select_region() -> str:
    proc: subprocess.CompletedProcess[bytes] = subprocess.run(
        [sys.executable, str(WIN32_PATH), "select_region"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return ""
    return proc.stdout.decode("ascii").strip()


def main() -> None:
    if "--select-region" in sys.argv:
        print("Draw a rectangle on screen...")
        coords: str = _run_select_region()
        if coords:
            print(f"capture_region = \"{coords}\"")
        else:
            print("Cancelled.")
        raise SystemExit(0)

    config_mod: object = _load_module("config", "config.py")
    config: object = getattr(config_mod, "CONFIG")
    brain: object = _load_module("brain", "brain.py")

    for name in ("SYSTEM_PROMPT", "on_vlm_response", "_flush_pipes"):
        if not hasattr(brain, name):
            print(f"ERROR: brain.py missing: {name}")
            raise SystemExit(1)

    session: SessionLog = SessionLog.create()
    host: str = getattr(config, "server_host", "127.0.0.1")
    port: int = getattr(config, "server_port", 1234)

    print(f"Franz starting on http://{host}:{port}")
    print(f"VLM: {getattr(config, 'vlm_endpoint_url', '?')}")
    print(f"Region: {getattr(config, 'capture_region', '') or 'full screen'}")
    print(f"Session: {session.session_dir}")

    engine: threading.Thread = threading.Thread(
        target=_engine_loop, args=(brain, config, session), daemon=True,
    )
    engine.start()

    server: http.server.HTTPServer = http.server.HTTPServer((host, port), FranzHandler)
    print(f"Running at http://{host}:{port}")
    webbrowser.open(f"http://{host}:{port}")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
        server.shutdown()


if __name__ == "__main__":
    main()
