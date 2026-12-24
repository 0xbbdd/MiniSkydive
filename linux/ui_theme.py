"""Linux drawing primitives & adaptive MSDesign palettes for the MiniSkydive Linux companion."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# Adaptive Dark & Light palettes aligned with MiniSkydive macOS & Windows companions.
PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "win_bg": "#F9FBFF", "sidebar_bg": "#F2F7FF", "card_bg": "#FFFFFF",
        "bar_bg": "#FCFEFF", "fg": "#293F59", "secondary": "#47607D", "muted": "#586D88",
        "border": "#D9E3F1", "line": "#E6EDF8", "control": "#EDF4FC", "selected": "#FFFFFF",
        "field": "#F4F8FE", "hover": "#E3F0FF", "switch_off": "#C6CDD7",
        "cyan_text": "#067CA6", "blue": "#007AFF", "green": "#24B954", "accent": "#4F46E5",
        "action": "#095BC6", "sky": "#06B6D4", "emerald": "#008462",
        "amber": "#B96504", "rose": "#CC2649", "caption_bg": "#FCFEFF",
    },
    "dark": {
        "win_bg": "#151820", "sidebar_bg": "#1A1E28", "card_bg": "#292E39",
        "bar_bg": "#161B24", "fg": "#FFFFFF", "secondary": "#DCE4F1", "muted": "#94A3B8",
        "border": "#3B4457", "line": "#323A4A", "control": "#171C26", "selected": "#3E485D",
        "field": "#1D232E", "hover": "#2E3749", "switch_off": "#4D5665",
        "cyan_text": "#64F0FF", "blue": "#0A84FF", "green": "#32D563", "accent": "#6366F1",
        "action": "#AEDEFF", "sky": "#22D3EE", "emerald": "#57FFB4",
        "amber": "#F59E0B", "rose": "#FF99A6", "caption_bg": "#14161B",
    },
}


def hex_to_rgba(hx: str, alpha: int = 255) -> tuple[int, int, int, int]:
    s = hx.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), max(0, min(255, int(alpha))))


def lerp_rgba(c1: tuple[int, int, int, int], c2: tuple[int, int, int, int], t: float) -> tuple[int, int, int, int]:
    t = max(0.0, min(1.0, float(t)))
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))  # type: ignore[return-value]


def blend_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    a = max(0.0, min(1.0, float(alpha)))
    f = hex_to_rgba(fg_hex)
    b = hex_to_rgba(bg_hex)
    r = int(round(f[0] * a + b[0] * (1.0 - a)))
    g = int(round(f[1] * a + b[1] * (1.0 - a)))
    bl = int(round(f[2] * a + b[2] * (1.0 - a)))
    return f"#{r:02X}{g:02X}{bl:02X}"


def detect_linux_theme() -> str:
    """Detect system dark/light preference on GNOME / GTK Linux desktops."""
    if sys.platform.startswith("linux"):
        if shutil.which("gsettings"):
            try:
                res = subprocess.run(
                    ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                )
                out = (res.stdout or "").strip().lower()
                if "prefer-dark" in out:
                    return "dark"
                if "prefer-light" in out:
                    return "light"
                if "default" in out:
                    res2 = subprocess.run(
                        ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
                        capture_output=True,
                        text=True,
                        timeout=1.5,
                    )
                    gtk_name = (res2.stdout or "").strip().lower()
                    if "dark" in gtk_name:
                        return "dark"
                    if gtk_name:
                        return "light"
            except Exception:
                pass
        gtk_env = (os.environ.get("GTK_THEME") or "").strip().lower()
        if gtk_env:
            return "dark" if "dark" in gtk_env else "light"
    return "dark"


def resolve_theme(pref: str | None) -> str:
    norm = str(pref or "dark").strip().lower()
    if norm in PALETTES:
        return norm
    if norm == "auto":
        return detect_linux_theme()
    return "dark"


def get_palette(pref: str | None) -> dict[str, str]:
    return PALETTES[resolve_theme(pref)]


def is_rich_tk(tk_mod: Any) -> bool:
    """Return True only when running with a real Tkinter backend supporting RGBA PhotoImage."""
    if tk_mod is None:
        return False
    return callable(getattr(tk_mod, "PhotoImage", None)) and getattr(tk_mod, "__name__", "") == "tkinter"


@lru_cache(maxsize=16)
def _fc_match_font(pattern: str) -> str | None:
    if not shutil.which("fc-match"):
        return None
    try:
        res = subprocess.run(
            ["fc-match", "-f", "%{file}", pattern],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        path = (res.stdout or "").strip()
        if res.returncode == 0 and path and Path(path).is_file():
            return path
    except Exception:
        pass
    return None


@lru_cache(maxsize=64)
def load_pil_font(size: int, *, bold: bool = False, mono: bool = False, latin: bool = False) -> ImageFont.ImageFont:
    candidates: list[str] = []
    if mono:
        candidates.extend([
            "/usr/share/fonts/truetype/ubuntu/UbuntuMono-B.ttf" if bold else "/usr/share/fonts/truetype/ubuntu/UbuntuMono-R.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        ])
        fc = _fc_match_font("monospace:bold" if bold else "monospace")
        if fc:
            candidates.insert(0, fc)
    elif latin:
        candidates.extend([
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf" if bold else "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ])
        fc = _fc_match_font("sans-serif:bold" if bold else "sans-serif")
        if fc:
            candidates.insert(0, fc)
    else:
        candidates.extend([
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc" if bold else "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ])
        fc = _fc_match_font("sans-serif:lang=zh-cn:bold" if bold else "sans-serif:lang=zh-cn")
        if fc:
            candidates.insert(0, fc)

    seen: set[str] = set()
    for path in candidates:
        if not path or path in seen or not Path(path).is_file():
            continue
        seen.add(path)
        try:
            return ImageFont.truetype(path, max(8, int(size)))
        except Exception:
            continue
    return ImageFont.load_default()


def _caption_lines(text: str, font: Any, limit: int) -> list[str]:
    """Wrap at the rendered width, keeping explicit breaks and ordinary words intact."""
    lines: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        while len(line) > 1:
            left, _, right, _ = font.getbbox(line)
            width = right - min(0, left)
            if width <= limit:
                break
            lo, hi = 1, len(line)
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                left, _, right, _ = font.getbbox(line[:mid])
                if right - min(0, left) <= limit:
                    lo = mid
                else:
                    hi = mid
            end = min(lo, math.ceil(len(line) * 2 / 3)) if lo >= 8 else lo
            for i in range(lo, max(1, lo * 2 // 3), -1):
                if line[i - 1] in "。！？；，、.!?;," and len(line) - i >= 4:
                    end = i
                    break
            if end < lo:
                left, _, right, _ = font.getbbox(line[end:])
                if right - min(0, left) > (math.ceil(width / limit) - 1) * limit:
                    end = lo
            while end > 0:
                before, after = line[end - 1], line[end]
                if (
                    after not in "，。！？、：；…）】》」”.,!?;:)]"
                    and before not in "（【《「“(["
                    and not (before.isascii() and before.isalnum() and after.isascii() and after.isalnum())
                ):
                    break
                end -= 1
            end = end or lo
            lines.append(line[:end].rstrip())
            line = line[end:].lstrip()
        lines.append(line)
    return lines


def typography(
    text: str,
    px: int,
    color: str,
    *,
    bold: bool = False,
    mono: bool = False,
    appearance: str = "dark",
    max_width: int | None = None,
) -> Image.Image:
    """Render supersampled antialiased text aligned by optical center."""
    _ = appearance
    ss = 3
    latin = all(ord(c) < 0x250 or c in "…—–•●×" for c in text)
    font = load_pil_font(max(8, int(px)) * ss, bold=bold, mono=mono and latin, latin=latin)
    lines = _caption_lines(text, font, max(1, max_width - 2) * ss) if max_width else [text]
    bounds = [font.getbbox(line) for line in lines]
    width = max(1, max(math.ceil((right - min(0, left)) / ss) for left, _, right, _ in bounds) + 2)
    height = max(round(px * 1.38), max(math.ceil((bottom - top) / ss) for _, top, _, bottom in bounds) + 2)
    step = height + round(px * 0.12)
    mask = Image.new("L", (width * ss, max(1, (height + (len(lines) - 1) * step) * ss)))
    reference = text if text == "●" else "H" if latin else "国"
    _, cap_top, _, cap_bottom = font.getbbox(reference)
    center = (height * ss - cap_top - cap_bottom) // 2
    draw = ImageDraw.Draw(mask)
    for i, (line, (left, top, _, bottom)) in enumerate(zip(lines, bounds)):
        y = max(ss - top, min(center, height * ss - bottom - ss))
        draw.text((ss - min(0, left), y + i * step * ss), line, font=font, fill=255)
    mask = mask.resize((width, max(1, mask.height // ss)), Image.Resampling.LANCZOS)
    image = Image.new("RGBA", mask.size, color)
    image.putalpha(mask)
    return image


def rounded(
    width: int,
    height: int,
    radius: int,
    fill: str,
    *,
    edge: str | tuple[str, str] | None = None,
    stroke: float = 1,
    gradient: str | None = None,
    background: str | None = None,
) -> Image.Image:
    """Antialias the inner edge and corners before compositing against a Tk surface."""
    ss = 3
    w, h, r = max(1, int(width)) * ss, max(1, int(height)) * ss, max(0, int(radius)) * ss
    bounds = (0, 0, w - 1, h - 1)
    img = Image.new("RGBA", (w, h), background or (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def gradient_layer(left: str, right: str) -> Image.Image:
        ramp = Image.new("RGBA", (256, 1))
        start, end = hex_to_rgba(left), hex_to_rgba(right)
        ramp.putdata([lerp_rgba(start, end, x / 255) for x in range(256)])
        return ramp.resize((w, h), Image.Resampling.BILINEAR)

    if gradient or isinstance(edge, tuple):
        mask = Image.new("L", (w, h))
        ImageDraw.Draw(mask).rounded_rectangle(bounds, r, fill=255)
        colors = (fill, gradient) if gradient else edge
        img.paste(gradient_layer(*colors), (0, 0), mask)  # type: ignore[arg-type]
    else:
        draw.rounded_rectangle(bounds, r, fill=edge or fill)
    if edge:
        inset = max(1, round(stroke * ss))
        draw.rounded_rectangle(
            (inset, inset, w - 1 - inset, h - 1 - inset),
            max(0, r - inset),
            fill=fill,
        )
    return img.resize((max(1, int(width)), max(1, int(height))), Image.Resampling.LANCZOS)


def render_switch(
    width: int,
    height: int,
    *,
    is_on: bool,
    accent_hex: str,
    off_hex: str,
    bg_hex: str,
) -> Image.Image:
    track = rounded(width, height, height // 2, accent_hex if is_on else off_hex, background=bg_hex)
    pad = max(1, round(height * 0.1))
    knob = height - pad * 2
    long = min(knob + round(height * 0.18), width - pad * 2)
    track.alpha_composite(
        rounded(long, knob, knob // 2, "#FFFFFF"),
        (width - long - pad if is_on else pad, pad),
    )
    return track


def render_icon(name: str, size: int, color_hex: str, *, bg_hex: str | None = None, scale: int = 4) -> Image.Image:
    """Draw crisp geometric vector icons matching SF Symbols without Emoji blur."""
    sz = max(10, int(size))
    ss = sz * scale
    bg = hex_to_rgba(bg_hex, 255) if bg_hex else (0, 0, 0, 0)
    img = Image.new("RGBA", (ss, ss), bg)
    d = ImageDraw.Draw(img)
    col = hex_to_rgba(color_hex, 255)
    lw = max(2, int(round(ss * 0.085)))

    def p(x: float, y: float) -> tuple[float, float]:
        return (x * ss, y * ss)

    if name == "pen":
        d.line(
            [p(0.14, 0.86), p(0.20, 0.61), p(0.68, 0.13), p(0.77, 0.13), p(0.88, 0.24),
             p(0.88, 0.32), p(0.40, 0.80), p(0.14, 0.86)],
            fill=col, width=lw, joint="curve",
        )
        d.line([p(0.57, 0.25), p(0.76, 0.44)], fill=col, width=lw)
    elif name == "key":
        d.ellipse([p(0.03, 0.26), p(0.50, 0.73)], outline=col, width=lw)
        d.line([p(0.46, 0.50), p(0.93, 0.50), p(0.93, 0.68)], fill=col, width=lw)
        d.line([p(0.74, 0.50), p(0.74, 0.66)], fill=col, width=lw)
    elif name == "list":
        d.rounded_rectangle([p(0.055, 0.13), p(0.945, 0.87)], radius=ss * 0.14, outline=col, width=lw)
        for yy in (0.39, 0.61):
            d.ellipse([p(0.21, yy - 0.05), p(0.31, yy + 0.05)], fill=col)
            d.line([p(0.40, yy), p(0.78, yy)], fill=col, width=lw)
    elif name == "gear":
        pts = []
        for i in range(8):
            for offset, radius in ((-0.5, 0.355), (-0.26, 0.355), (-0.18, 0.455), (0.18, 0.455), (0.26, 0.355)):
                a = math.pi * (i + offset) / 4
                pts.append(p(0.5 + math.cos(a) * radius, 0.5 + math.sin(a) * radius))
        d.line(pts + [pts[0]], width=lw, fill=col, joint="curve")
        d.ellipse([p(0.34, 0.34), p(0.66, 0.66)], outline=col, width=lw)
    elif name in ("history", "rerun"):
        d.arc([p(0.12, 0.12), p(0.88, 0.88)], start=-135, end=179, width=lw, fill=col)
        d.line([p(0.12, 0.24), p(0.12, 0.51), p(0.36, 0.51)], fill=col, width=lw)
        if name == "history":
            d.line([p(0.50, 0.29), p(0.50, 0.53), p(0.64, 0.63)], fill=col, width=lw)
    elif name == "lock":
        d.arc([p(0.28, 0.06), p(0.72, 0.58)], start=180, end=360, width=lw, fill=col)
        d.line([p(0.32, 0.30), p(0.32, 0.44)], fill=col, width=lw)
        d.line([p(0.68, 0.30), p(0.68, 0.44)], fill=col, width=lw)
        d.rounded_rectangle([p(0.16, 0.40), p(0.84, 0.92)], ss * 0.11, fill=col)
    elif name == "send":
        d.line([p(0.50, 0.78), p(0.50, 0.24)], fill=col, width=max(2, int(lw * 1.35)))
        d.line([p(0.26, 0.46), p(0.50, 0.22), p(0.74, 0.46)], fill=col, width=max(2, int(lw * 1.35)), joint="curve")
    elif name == "stop":
        d.rounded_rectangle([ss * 0.24, ss * 0.24, ss * 0.76, ss * 0.76], radius=int(ss * 0.10), fill=col)
    elif name == "waveform":
        for i, h in enumerate((0.26, 0.58, 0.84, 0.46, 0.24)):
            x = 0.14 + 0.18 * i
            d.rounded_rectangle([p(x - 0.05, 0.5 - h / 2), p(x + 0.05, 0.5 + h / 2)], ss * 0.05, fill=col)
    elif name == "mic_off":
        d.rounded_rectangle([ss * 0.37, ss * 0.16, ss * 0.63, ss * 0.56], radius=int(ss * 0.13), outline=col, width=lw)
        d.arc([ss * 0.24, ss * 0.32, ss * 0.76, ss * 0.70], start=0, end=180, fill=col, width=lw)
        d.line([p(0.50, 0.70), p(0.50, 0.85)], fill=col, width=lw)
        d.line([p(0.20, 0.20), p(0.82, 0.82)], fill=col, width=max(2, int(lw * 1.1)))
    elif name == "shield":
        d.polygon(
            [p(0.50, 0.14), p(0.82, 0.26), p(0.78, 0.58), p(0.50, 0.86), p(0.22, 0.58), p(0.18, 0.26)],
            outline=col, width=lw,
        )
    elif name == "keyboard":
        d.rounded_rectangle([ss * 0.10, ss * 0.26, ss * 0.90, ss * 0.74], radius=int(ss * 0.10), outline=col, width=lw)
        for xx in (0.24, 0.40, 0.56, 0.72):
            d.rectangle([ss * xx, ss * 0.40, ss * (xx + 0.08), ss * 0.48], fill=col)
        d.rectangle([ss * 0.28, ss * 0.56, ss * 0.72, ss * 0.64], fill=col)
    elif name == "close":
        d.line([p(0.28, 0.28), p(0.72, 0.72)], fill=col, width=max(2, int(lw * 1.15)))
        d.line([p(0.72, 0.28), p(0.28, 0.72)], fill=col, width=max(2, int(lw * 1.15)))
    elif name == "warning":
        d.polygon([p(0.50, 0.16), p(0.88, 0.82), p(0.12, 0.82)], outline=col, width=lw)
        d.line([p(0.50, 0.40), p(0.50, 0.62)], fill=col, width=lw)
        d.ellipse([ss * 0.46, ss * 0.68, ss * 0.54, ss * 0.76], fill=col)

    return img.resize((sz, sz), Image.Resampling.LANCZOS)


def render_status_orb(
    diameter: int,
    *,
    done: bool = False,
    monochrome: bool = False,
    dark: bool = True,
    bg_hex: str | None = None,
    scale: int = 3,
) -> Image.Image:
    """Glacier or monochrome orb matching macOS / Windows MiniSkydive."""
    d_px = max(16, int(diameter))
    ss = d_px * scale
    img = Image.new("RGBA", (ss, ss), hex_to_rgba(bg_hex, 255) if bg_hex else (0, 0, 0, 0))
    px = img.load()
    cx, cy = ss * 0.34, ss * 0.26
    r_max = ss * 0.50
    if monochrome:
        stops = (
            [(0.0, (255, 255, 255, 255)), (0.45, (205, 210, 218, 255)), (0.78, (118, 124, 134, 255)), (1.0, (54, 58, 66, 255))]
            if dark
            else [(0.0, (255, 255, 255, 255)), (0.38, (218, 222, 228, 255)), (0.74, (132, 138, 148, 255)), (1.0, (36, 40, 48, 255))]
        )
    else:
        stops = (
            [(0.0, (167, 243, 208, 255)), (0.45, (52, 211, 153, 255)), (1.0, (5, 150, 105, 255))]
            if done
            else [(0.0, (240, 253, 255, 255)), (0.38, (125, 211, 252, 255)), (0.76, (14, 165, 233, 255)), (1.0, (3, 105, 161, 255))]
        )
    center = ss * 0.5
    for y in range(ss):
        for x in range(ss):
            dist_c = math.hypot(x - center, y - center)
            if dist_c > r_max:
                continue
            t = min(1.0, math.hypot(x - cx, y - cy) / (ss * 0.85))
            col = stops[-1][1]
            for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
                if t0 <= t <= t1:
                    col = lerp_rgba(c0, c1, (t - t0) / max(1e-6, t1 - t0))
                    break
            if dist_c > r_max - 1.5:
                alpha = max(0.0, min(1.0, r_max - dist_c))
                col = (col[0], col[1], col[2], int(round(col[3] * alpha)))
            px[x, y] = col
    if done:
        dr = ImageDraw.Draw(img)
        lw = max(2, int(round(ss * 0.10)))
        dr.line([(ss * 0.28, ss * 0.52), (ss * 0.43, ss * 0.67), (ss * 0.73, ss * 0.35)], fill=(255, 255, 255, 255), width=lw, joint="curve")
    return img.resize((d_px, d_px), Image.Resampling.LANCZOS)


def load_brand_logo(size: int, *, bg_hex: str | None = None) -> Image.Image:
    sz = max(16, int(size))
    here = Path(__file__).resolve().parent
    for cand in (here.parent / "assets" / "logo.png", here.parent / "assets" / "miniskydive.png", here / "logo.png"):
        if cand.is_file():
            try:
                im = Image.open(cand).convert("RGBA").resize((sz, sz), Image.Resampling.LANCZOS)
                if bg_hex:
                    base = Image.new("RGBA", (sz, sz), hex_to_rgba(bg_hex, 255))
                    base.alpha_composite(im)
                    return base
                return im
            except Exception:
                pass
    return render_status_orb(sz, done=False, bg_hex=bg_hex)
