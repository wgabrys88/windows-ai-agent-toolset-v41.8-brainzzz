"""Franz brain file -- the only file you edit.

Run with: python router.py

== HOW IT WORKS ==

Each turn the VLM sees a screenshot and sends back text.
That text arrives in on_vlm_response(text).
You parse it however you want, then push actions and overlays into pipes.

    def on_vlm_response(text):
        actions(click(500, 990))
        actions(type_text("hello"))
        overlays(dot(500, 500, "here"))
        return "context for next turn"

The order you call actions() is the order they execute.
The order you call overlays() is the order they paint.
Return a string that becomes the user_text sent to the VLM next turn.

== BRAIN FREEDOM ==

Inside on_vlm_response you can do ANYTHING:
  - Parse strings with regex
  - Make HTTP calls to any API
  - Call vlm_text_only(system, message) for text-only VLM reasoning
  - Import any stdlib module
  - Run any Python code

== ACTION HELPERS (push with: actions(helper(...))) ==

    click(x, y)              left click at position
    double_click(x, y)       double click at position
    right_click(x, y)        right click at position
    type_text(text)           type text on keyboard
    press_key(name)           enter, tab, escape, backspace, delete, up, down
    hotkey(combo)             ctrl+c, alt+f4, ctrl+shift+s, win
    scroll_up(x, y)          scroll up at position
    scroll_down(x, y)        scroll down at position
    drag_start(x, y)         begin drag
    drag_end(x, y)           end drag

    Coordinates: integers 0 to 1000. (0,0)=top-left, (1000,1000)=bottom-right.

== OVERLAY HELPERS (push with: overlays(helper(...))) ==

    dot(x, y, label, color)
    box(x1, y1, x2, y2, label, stroke_color, fill_color)
    line(points, label, color)

== TEXT-ONLY VLM CALL ==

    response = vlm_text_only("You are a parser.", "extract actions from: ...")

    Independent API call. No image. Own system prompt. Use for anything.

== COORDINATES ==

    Green crosshair on screenshot = cursor position with [x,y] label.
    All coordinates 0-1000 everywhere.
"""

import json
import re
import urllib.request
from collections.abc import Callable
from config import CONFIG


NORM_MIN: int = 0
NORM_MAX: int = 1000
NORM_CENTER: int = 500
POINT_RADIUS: int = 10
TEXT_VLM_TEMPERATURE: float = 0.1
TEXT_VLM_MAX_TOKENS: int = 300
HTTP_TIMEOUT: int = 60

VALID_ACTIONS: frozenset[str] = frozenset({
    "click", "double_click", "right_click",
    "type_text", "press_key", "hotkey",
    "scroll_up", "scroll_down",
    "drag_start", "drag_end",
})

COORDINATE_ACTIONS: frozenset[str] = frozenset({
    "click", "double_click", "right_click",
    "scroll_up", "scroll_down",
    "drag_start", "drag_end",
})

TOOL_PATTERN: re.Pattern[str] = re.compile(r"(\w+)$([^)]*)$")

INTERNAL_TO_WIN32: dict[str, str] = {
    "type_text": "type",
    "press_key": "key",
}


SYSTEM_PROMPT: str = f"""You are an AI assistant helping control a Windows 11 PC.
You see a screenshot. Green crosshair shows cursor at [x,y] from {NORM_MIN} to {NORM_MAX}.

Look at the screen and decide what to do.
You can give multiple tool calls.

Tools:
  click(x, y)
  double_click(x, y)
  right_click(x, y)
  type_text(text)
  press_key(name) - enter, tab, escape, backspace, delete, up, down, left, right
  hotkey(combo) - ctrl+c, alt+f4, ctrl+shift+s, win
  scroll_up(x, y)
  scroll_down(x, y)
  drag_start(x, y)
  drag_end(x, y)

Reply with what you see, what to do, then tool calls.
Example:
I see the desktop with the taskbar. I will open Start and search for Paint.
click(500, 990)
type_text(paint)
press_key(enter)"""

EXECUTOR_PROMPT: str = f"""You translate instructions into tool calls.

Tools:
  click(x, y)
  double_click(x, y)
  right_click(x, y)
  type_text(text)
  press_key(name) - enter, tab, escape, backspace, delete, up, down, left, right
  hotkey(combo) - ctrl+c, alt+f4, ctrl+shift+s, win
  scroll_up(x, y)
  scroll_down(x, y)
  drag_start(x, y)
  drag_end(x, y)

Coordinates: integers {NORM_MIN} to {NORM_MAX}.
Output tool calls, one per line. Nothing else."""


_action_pipe: list[dict[str, object]] = []
_overlay_pipe: list[dict[str, object]] = []


def actions(action: dict[str, object]) -> None:
    """Push one action into the action pipe."""
    _action_pipe.append(action)


def overlays(overlay: dict[str, object]) -> None:
    """Push one overlay into the overlay pipe."""
    _overlay_pipe.append(overlay)


# ============================================================
# YOUR FUNCTION -- edit this
# ============================================================

def on_vlm_response(text: str) -> str:
    """VLM sent text. Parse it. Push actions and overlays. Return user_text."""
    tool_calls: list[dict[str, object]] = parse_tool_calls(text)

    if not tool_calls:
        executor_reply: str = vlm_text_only(EXECUTOR_PROMPT, text)
        tool_calls = parse_tool_calls(executor_reply)

    for tool in tool_calls:
        actions(tool)

    return text


# ============================================================
# PLUMBING BELOW -- you do not need to edit anything below here
# ============================================================

def _clamp(value: int) -> int:
    return max(NORM_MIN, min(NORM_MAX, value))


def _point_to_bbox(x: int, y: int) -> list[int]:
    return [
        _clamp(x - POINT_RADIUS),
        _clamp(y - POINT_RADIUS),
        _clamp(x + POINT_RADIUS),
        _clamp(y + POINT_RADIUS),
    ]


def _center_bbox() -> list[int]:
    return _point_to_bbox(NORM_CENTER, NORM_CENTER)


def click(x: int, y: int) -> dict[str, object]:
    return {"type": "click", "bbox_2d": _point_to_bbox(x, y), "params": ""}


def double_click(x: int, y: int) -> dict[str, object]:
    return {"type": "double_click", "bbox_2d": _point_to_bbox(x, y), "params": ""}


def right_click(x: int, y: int) -> dict[str, object]:
    return {"type": "right_click", "bbox_2d": _point_to_bbox(x, y), "params": ""}


def type_text(text: str) -> dict[str, object]:
    return {"type": "type", "bbox_2d": _center_bbox(), "params": text}


def press_key(name: str) -> dict[str, object]:
    return {"type": "key", "bbox_2d": _center_bbox(), "params": name}


def hotkey(combo: str) -> dict[str, object]:
    return {"type": "hotkey", "bbox_2d": _center_bbox(), "params": combo}


def scroll_up(x: int, y: int) -> dict[str, object]:
    return {"type": "scroll_up", "bbox_2d": _point_to_bbox(x, y), "params": "3"}


def scroll_down(x: int, y: int) -> dict[str, object]:
    return {"type": "scroll_down", "bbox_2d": _point_to_bbox(x, y), "params": "3"}


def drag_start(x: int, y: int) -> dict[str, object]:
    return {"type": "drag_start", "bbox_2d": _point_to_bbox(x, y), "params": ""}


def drag_end(x: int, y: int) -> dict[str, object]:
    return {"type": "drag_end", "bbox_2d": _point_to_bbox(x, y), "params": ""}


def dot(x: int, y: int, label: str = "", color: str = "#00ff00") -> dict[str, object]:
    return {
        "points": [[x, y]],
        "closed": False,
        "stroke": color,
        "fill": "",
        "label": label,
        "label_position": [x, y],
        "label_style": {"font_size": 10, "bg": "", "color": color, "align": "left"},
    }


def box(
    x1: int, y1: int, x2: int, y2: int,
    label: str = "", stroke_color: str = "#ff6600", fill_color: str = "",
) -> dict[str, object]:
    return {
        "points": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
        "closed": True,
        "stroke": stroke_color,
        "fill": fill_color,
        "label": label,
        "label_position": [x1, y1],
        "label_style": {"font_size": 10, "bg": "", "color": stroke_color, "align": "left"},
    }


def line(
    points: list[list[int]], label: str = "", color: str = "#4488ff",
) -> dict[str, object]:
    return {
        "points": points,
        "closed": False,
        "stroke": color,
        "fill": "",
        "label": label,
        "label_position": points[0] if points else [0, 0],
        "label_style": {"font_size": 10, "bg": "", "color": color, "align": "left"},
    }


def vlm_text_only(system: str, user_text: str) -> str:
    """POST to VLM. Text only, no image, custom system prompt."""
    body: bytes = json.dumps({
        "model": CONFIG.vlm_model_name,
        "temperature": TEXT_VLM_TEMPERATURE,
        "max_tokens": TEXT_VLM_MAX_TOKENS,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_text},
        ],
    }).encode("utf-8")
    req: urllib.request.Request = urllib.request.Request(
        CONFIG.vlm_endpoint_url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            resp_obj: object = json.loads(resp.read().decode("utf-8"))
        if not isinstance(resp_obj, dict):
            return ""
        choices: object = resp_obj.get("choices", [])
        if not isinstance(choices, list) or len(choices) == 0:
            return ""
        first: object = choices[0]
        if not isinstance(first, dict):
            return ""
        msg: object = first.get("message", {})
        if not isinstance(msg, dict):
            return ""
        content: object = msg.get("content", "")
        return content if isinstance(content, str) else ""
    except Exception:
        return ""


def parse_tool_calls(raw_text: str) -> list[dict[str, object]]:
    """Parse tool calls like click(500, 300) from text into action dicts."""
    result: list[dict[str, object]] = []
    for match in TOOL_PATTERN.finditer(raw_text):
        name: str = match.group(1).strip().lower()
        args_str: str = match.group(2).strip()
        if name not in VALID_ACTIONS:
            continue
        win32_type: str = INTERNAL_TO_WIN32.get(name, name)
        if name in COORDINATE_ACTIONS:
            parts: list[str] = args_str.split(",")
            if len(parts) >= 2:
                try:
                    x: int = _clamp(int(parts[0].strip()))
                    y: int = _clamp(int(parts[1].strip()))
                    result.append({
                        "type": win32_type,
                        "bbox_2d": _point_to_bbox(x, y),
                        "params": "",
                    })
                except ValueError:
                    pass
        else:
            result.append({
                "type": win32_type,
                "bbox_2d": _center_bbox(),
                "params": args_str,
            })
    return result


def _flush_pipes() -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Drain both pipes and return their contents. Called by router."""
    flushed_actions: list[dict[str, object]] = list(_action_pipe)
    flushed_overlays: list[dict[str, object]] = list(_overlay_pipe)
    _action_pipe.clear()
    _overlay_pipe.clear()
    return flushed_actions, flushed_overlays
