"""Streaming line-by-line parser for computer-use commands (0..1000 normalized grid)."""
from __future__ import annotations

import json
import re
import shlex

from ..types import ActionCommand

_STRING_VERBS = {"say", "reply", "answer", "popup", "speak", "type", "open_app", "open_url", "done", "escalate", "plan"}
_PREFIX_RE = re.compile(r"^(?:[-*•>]+\s*|\d+[.)]\s+|`+)")


def _clamp(raw: str) -> int:
    cleaned = raw.strip().strip("(),[]")
    return max(0, min(10_000, int(round(float(cleaned)))))


def _parse_xy(raw_x: str, raw_y: str) -> tuple[int, int]:
    sx = raw_x.strip().strip("(),[]")
    sy = raw_y.strip().strip("(),[]")
    fx, fy = float(sx), float(sy)
    # Handle 0..1 fractional coordinates if a model emits decimals like `0.52 0.38`
    if "." in sx and "." in sy and 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0:
        fx *= 1000.0
        fy *= 1000.0
    return max(0, min(10_000, int(round(fx)))), max(0, min(10_000, int(round(fy))))


def _clean_line(raw: str) -> str:
    s = raw.strip()
    for a, b in (("“", '"'), ("”", '"'), ("„", '"'), ("‘", "'"), ("’", "'")):
        s = s.replace(a, b)
    s = _PREFIX_RE.sub("", s).strip()
    while s.endswith("`"):
        s = s[:-1].strip()
    return s


def _unquote(s: str) -> str:
    t = s.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'"):
        inner = t[1:-1]
        return (
            inner.replace('\\"', '"')
            .replace("\\'", "'")
            .replace("\\n", "\n")
            .replace("\\t", "\t")
            .replace("\\\\", "\\")
        )
    return t


def parse_action_line(raw_line: str) -> ActionCommand | None:
    line = _clean_line(raw_line)
    if not line or line.startswith("#") or line.startswith("```"):
        return None
    if line.startswith("{") and line.endswith("}"):
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and isinstance(obj.get("verb"), str):
                verb = obj["verb"].strip().lower()
                return ActionCommand(verb=verb, args={k: v for k, v in obj.items() if k != "verb"}, raw=line)
        except json.JSONDecodeError:
            pass

    # Handle string-argument verbs BEFORE shlex.split so contractions (It's) or unclosed quotes never drop replies!
    parts = line.split(None, 1)
    first_verb = parts[0].lower()
    if first_verb in _STRING_VERBS and len(parts) == 2:
        text = _unquote(parts[1])
        if text:
            if first_verb in ("say", "reply", "answer", "popup", "speak"):
                norm_verb = "say"
            elif first_verb in ("escalate", "plan"):
                norm_verb = "escalate"
            else:
                norm_verb = first_verb
            return ActionCommand(verb=norm_verb, args={"text": text}, raw=line)
        return None

    try:
        tokens = shlex.split(line)
    except ValueError:
        return None
    if not tokens:
        return None
    verb, rest = tokens[0].lower(), tokens[1:]
    try:
        if verb in ("move", "click", "double_click", "right_click") and len(rest) >= 2:
            x, y = _parse_xy(rest[0], rest[1])
            args = {"x": x, "y": y}
            if verb == "click" and len(rest) >= 3:
                args["button"] = rest[2].lower()
            return ActionCommand(verb=verb, args=args, raw=line)
        if verb == "drag" and len(rest) >= 4:
            x1, y1 = _parse_xy(rest[0], rest[1])
            x2, y2 = _parse_xy(rest[2], rest[3])
            return ActionCommand(
                verb="drag",
                args={"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                raw=line,
            )
        if verb in ("stroke", "polyline", "path", "draw_path") and len(rest) >= 2:
            # Support `stroke x1 y1 x2 y2 ...` AND `stroke (x1,y1) (x2,y2) ...`
            nums: list[str] = []
            for tok in rest:
                for piece in re.split(r"[,;]+", tok):
                    p = piece.strip().strip("()[]")
                    if p:
                        nums.append(p)
            if len(nums) >= 4:
                pts: list[list[int]] = []
                for i in range(0, len(nums) - 1, 2):
                    px, py = _parse_xy(nums[i], nums[i + 1])
                    pts.append([px, py])
                if len(pts) >= 2:
                    return ActionCommand(verb="stroke", args={"points": pts}, raw=line)
        if verb == "circle" and len(rest) >= 1:
            nums = [p for tok in rest for p in re.split(r"[,;]+", tok) if p.strip().strip("()[]")]
            if len(nums) >= 3:
                cx, cy = _parse_xy(nums[0], nums[1])
                r = max(2, min(2000, int(round(float(nums[2].strip("()[]"))))))
                segs = max(12, min(72, int(round(float(nums[3].strip("()[]")))))) if len(nums) >= 4 else 36
                return ActionCommand(verb="circle", args={"cx": cx, "cy": cy, "r": r, "segments": segs}, raw=line)
        if verb == "ellipse" and len(rest) >= 1:
            nums = [p for tok in rest for p in re.split(r"[,;]+", tok) if p.strip().strip("()[]")]
            if len(nums) >= 4:
                cx, cy = _parse_xy(nums[0], nums[1])
                rx = max(2, min(2000, int(round(float(nums[2].strip("()[]"))))))
                ry = max(2, min(2000, int(round(float(nums[3].strip("()[]"))))))
                angle = float(nums[4].strip("()[]")) if len(nums) >= 5 else 0.0
                segs = max(12, min(72, int(round(float(nums[5].strip("()[]")))))) if len(nums) >= 6 else 36
                return ActionCommand(
                    verb="ellipse",
                    args={"cx": cx, "cy": cy, "rx": rx, "ry": ry, "angle": angle, "segments": segs},
                    raw=line,
                )
        if verb in ("mouse_down", "mouse_up") and len(rest) >= 2:
            x, y = _parse_xy(rest[0], rest[1])
            return ActionCommand(verb=verb, args={"x": x, "y": y}, raw=line)
        if verb == "scroll" and len(rest) >= 4:
            x, y = _parse_xy(rest[0], rest[1])
            return ActionCommand(
                verb="scroll",
                args={
                    "x": x,
                    "y": y,
                    "dx": int(round(float(rest[2].strip("(),[]")))),
                    "dy": int(round(float(rest[3].strip("(),[]")))),
                },
                raw=line,
            )
        if verb in ("press", "hotkey") and len(rest) >= 1:
            keys = [k.strip().lower() for k in rest[0].split("+") if k.strip()]
            return ActionCommand(verb=verb, args={"keys": keys}, raw=line)
        if verb == "wait" and len(rest) >= 1:
            return ActionCommand(verb="wait", args={"ms": max(0, min(10_000, int(round(float(rest[0])))))}, raw=line)
        if verb == "noop":
            return ActionCommand(verb="noop", args={}, raw=line)
        if verb in ("escalate", "plan"):
            return ActionCommand(verb="escalate", args={"text": " ".join(rest).strip() or "hand off to slow planner"}, raw=line)
    except (ValueError, TypeError):
        return None
    return None


class LineActionParser:
    def __init__(self) -> None:
        self._buf = ""

    def feed(self, chunk: str) -> list[ActionCommand]:
        self._buf += chunk
        out: list[ActionCommand] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if (cmd := parse_action_line(line)) is not None:
                out.append(cmd)
        return out

    def flush(self) -> list[ActionCommand]:
        if not self._buf.strip():
            self._buf = ""
            return []
        cmd = parse_action_line(self._buf)
        self._buf = ""
        return [cmd] if cmd is not None else []


_DESTRUCTIVE_PARTIAL_RE = re.compile(
    r"(?:删|清空|卸载|发送|发出|提交|付款|支付|关闭|退出|重启|关机|"
    r"\b(?:delete|remove|rm|send|submit|pay|purchase|close|quit|exit|kill|shutdown)\b)",
    re.IGNORECASE,
)
_OPEN_VERB_RE = re.compile(
    r"(?:打开|启动|切到|切换|进入|回到|进一下|开一下|\b(?:open|launch|start|go to|visit|switch to)\b)",
    re.IGNORECASE,
)
_INSTANT_SITES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:bilibili|b站|哔哩哔哩|beli\s*beli)", re.IGNORECASE), "https://www.bilibili.com"),
    (re.compile(r"\bgithub\b", re.IGNORECASE), "https://github.com"),
    (re.compile(r"\barxiv\b", re.IGNORECASE), "https://arxiv.org"),
    (re.compile(r"(?:\byoutube\b|油管)", re.IGNORECASE), "https://www.youtube.com"),
    (re.compile(r"(?:\bgoogle\b|谷歌搜索)", re.IGNORECASE), "https://www.google.com"),
    (re.compile(r"(?:百度|\bbaidu\b)", re.IGNORECASE), "https://www.baidu.com"),
)
_INSTANT_APPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:vs\s*code|visual\s*studio\s*code)", re.IGNORECASE), "Visual Studio Code"),
    (re.compile(r"(?:谷歌浏览器|浏览器|\bchrome\b)", re.IGNORECASE), "Google Chrome"),
    (re.compile(r"\bsafari\b", re.IGNORECASE), "Safari"),
    (re.compile(r"(?:终端|\bterminal\b)", re.IGNORECASE), "Terminal"),
    (re.compile(r"(?:备忘录|\bnotes\b)", re.IGNORECASE), "Notes"),
    (re.compile(r"(?:计算器|\bcalculator\b)", re.IGNORECASE), "Calculator"),
    (re.compile(r"(?:微信|\bwechat\b)", re.IGNORECASE), "WeChat"),
    (re.compile(r"(?:飞书|\blark\b|\bfeishu\b)", re.IGNORECASE), "Lark"),
    (re.compile(r"(?:无边记|画板|白板|\bfreeform\b)", re.IGNORECASE), "Freeform"),
    (re.compile(r"(?:访达|\bfinder\b)", re.IGNORECASE), "Finder"),
    (re.compile(r"(?:系统设置|\bsettings\b)", re.IGNORECASE), "System Settings"),
    (re.compile(r"(?:邮件|\bmail\b)", re.IGNORECASE), "Mail"),
    (re.compile(r"(?:日历|\bcalendar\b)", re.IGNORECASE), "Calendar"),
)


def match_instant_partial_prep(partial_text: str) -> ActionCommand | None:
    """Zero-LLM (<5ms) speculative pre-launcher for unambiguous, reversible app/site opens mid-sentence."""
    text = (partial_text or "").strip()
    if not text or _DESTRUCTIVE_PARTIAL_RE.search(text):
        return None
    if not _OPEN_VERB_RE.search(text):
        return None
    for pat, url in _INSTANT_SITES:
        if pat.search(text):
            return ActionCommand(verb="open_url", args={"text": url}, raw=f'open_url "{url}"')
    for pat, app in _INSTANT_APPS:
        if pat.search(text):
            return ActionCommand(verb="open_app", args={"text": app}, raw=f'open_app "{app}"')
    return None
