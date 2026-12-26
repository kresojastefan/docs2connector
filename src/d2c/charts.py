"""Static SVG charts for the report's README, where GitHub runs no scripts.

Each chart comes in a light and a dark version. They show the same numbers as the HTML page.
"""

from __future__ import annotations

import math
from html import escape
from typing import Any

FONT = "system-ui,-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
WIDTH = 760
LIGHT = {
    "bg": "#ffffff", "ink": "#121212", "soft": "#55626a", "rule": "#d5dde1", "hi": "#2e6f8e",
    "other": "#8f9da5", "ok": "#3b3b3b", "bad": "#d5110a", "on_bad": "#ffffff",
}  # fmt: skip
DARK = {
    "bg": "#0d1117", "ink": "#eef3f5", "soft": "#a3b1b9", "rule": "#2b3a42", "hi": "#62b2d6",
    "other": "#6b7b84", "ok": "#c6cdd0", "bad": "#ff5a4f", "on_bad": "#10191e",
}  # fmt: skip
Theme = dict[str, str]


def text(x: float, y: float, s: str, fill: str, *, bold: bool = False, anchor: str = "") -> str:
    extra = ' font-weight="600"' if bold else ""
    if anchor:
        extra += f' text-anchor="{anchor}"'
    return f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}"{extra}>{escape(s)}</text>'


def svg(width: float, height: float, title: str, parts: list[str]) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" '
        f'width="{width:.0f}" height="{height:.0f}" role="img" font-size="15" '
        f'font-family="{FONT}">\n<title>{escape(title)}</title>\n' + "\n".join(parts) + "\n</svg>\n"
    )


def cut(name: str, width: float) -> str:
    most = int(width / 8)
    return name if len(name) <= most else name[: most - 1] + "…"


def name_width(models: list[dict[str, Any]]) -> float:
    return min(150, max(78, *(len(m["name"]) * 8 for m in models)))


def bar(x: float, y: float, width: float, fill: str) -> str:
    w, r = max(width, 2), min(4, max(width, 2) / 2)
    return (
        f'<path fill="{fill}" d="M{x:.1f} {y}h{w - r:.1f}q{r} 0 {r} {r}v{18 - 2 * r}'
        f'q0 {r} -{r} {r}h-{w - r:.1f}z"/>'
    )


def scoreboard(data: dict[str, Any], c: Theme) -> str:
    models, panel, row = data["models"], (WIDTH - 40) / 2, 30
    label = name_width(models) + 10
    height = 40 + row * len(models)
    parts = []
    for k, title in enumerate(data["panels"]):
        x, y = (k % 2) * (panel + 40), (k // 2) * (height + 24) + 2
        top = 1 if k < 2 else max(m["bars"][k][0] for m in models) or 1
        parts.append(f'<path d="M{x:.0f} {y}h{panel:.0f}" stroke="{c["ink"]}" stroke-width="2"/>')
        parts.append(text(x, y + 25, title, c["ink"], bold=True))
        for i, m in enumerate(models):
            value, shown = m["bars"][k]
            at, first = y + 38 + i * row, i == 0 and len(models) > 1
            size = (panel - label - 72) * value / top
            parts.append(text(x, at + 14, cut(m["name"], label - 10), c["ink"], bold=first))
            parts.append(bar(x + label, at, size, c["hi"] if first else c["other"]))
            parts.append(text(x + label + max(size, 2) + 8, at + 14, shown, c["ink"], bold=first))
    return svg(WIDTH, 2 * height + 30, "Pass rate, cost and time per model", parts)


def square(
    x: float, y: float, build: dict[str, Any] | None, c: Theme, mark: str = "", size: float = 18
) -> str:
    ok = build is None or build["ok"]
    if ok and not mark:
        return f'<rect x="{x:.1f}" y="{y}" width="{size}" height="{size}" rx="3" fill="{c["ok"]}"/>'
    if ok:
        shape = (
            f'<rect x="{x + 0.75:.2f}" y="{y + 0.75}" width="{size - 1.5}" height="{size - 1.5}" '
            f'rx="2.5" fill="none" stroke="{c["ink"]}" stroke-width="1.5"/>'
        )
    else:
        shape = (
            f'<rect x="{x:.1f}" y="{y}" width="{size}" height="{size}" rx="3" fill="{c["bad"]}"/>'
        )
    fill = c["ink"] if ok else c["on_bad"]
    return (
        shape + f'<text x="{x + size / 2:.1f}" y="{y + size / 2 + 4.3:.1f}" font-size="12" '
        f'font-weight="600" text-anchor="middle" fill="{fill}">{mark}</text>'
    )


def legend(c: Theme) -> list[str]:
    return [
        square(0, 4, None, c), text(26, 18, "passed first try", c["soft"]),
        square(150, 4, None, c, "2"), text(176, 18, "passed after 2 fixes", c["soft"]),
        square(334, 4, {"ok": False}, c, "×"), text(360, 18, "failed", c["soft"]),
    ]  # fmt: skip


def mark_of(build: dict[str, Any]) -> str:
    return "×" if not build["ok"] else str(build["fixes"] or "")


def models(data: dict[str, Any], c: Theme) -> str:
    """Every connector of each model, the good ones first, with the model's averages."""
    parts, y, step = legend(c), 44, 18
    per_line = WIDTH // step
    for m in data["models"]:
        mine = [b for b in data["builds"] if b["model"] == m["id"]]
        mine.sort(key=lambda b: (not b["ok"], b["fixes"]))
        passed = f"{sum(b['ok'] for b in mine)} of {len(mine)} passed"
        each = f"{m['bars'][2][1]} and {m['bars'][3][1]} each"
        parts.append(f'<path d="M0 {y}h{WIDTH}" stroke="{c["rule"]}"/>')
        parts.append(text(0, y + 25, cut(m["name"], 190), c["ink"], bold=True))
        parts.append(text(200, y + 25, passed, c["ink"]))
        parts.append(text(WIDTH, y + 25, each, c["soft"], anchor="end"))
        for i, b in enumerate(mine):
            at = y + 38 + (i // per_line) * step
            parts.append(square((i % per_line) * step, at, b, c, mark_of(b), 15))
        y += 38 + math.ceil(len(mine) / per_line) * step + 14
    return svg(WIDTH, y, "Every connector of each model", parts)


def builds(data: dict[str, Any], c: Theme) -> str:
    cells: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for b in data["builds"]:
        cells.setdefault((b["api"], b["model"]), []).append(b)
    most = max(len(v) for v in cells.values())
    names = min(230, max(110, *(len(a["name"]) * 8.2 for a in data["apis"]))) + 16
    starts, x = [], float(names)
    for m in data["models"]:
        starts.append(x)
        x += max(most * 21 + 22, len(cut(m["short"], 150)) * 8.6 + 22)
    width = max(x, 520)
    parts = legend(c)
    y = 62
    parts.append(text(0, y, "API", c["ink"], bold=True))
    for at, m in zip(starts, data["models"], strict=True):
        parts.append(text(at, y, cut(m["short"], 150), c["ink"], bold=True))
    y += 11
    groups = [(False, ""), (True, "Held out while tuning the prompts")]
    for held, heading in groups:
        apis = [a for a in data["apis"] if a["held"] == held]
        if apis and heading:
            y += 34
            parts.append(text(0, y - 9, heading, c["soft"]))
        for a in apis:
            parts.append(f'<path d="M0 {y}h{width:.0f}" stroke="{c["rule"]}"/>')
            parts.append(text(0, y + 21, cut(a["name"], 246), c["ink"]))
            for at, m in zip(starts, data["models"], strict=True):
                for i, b in enumerate(cells.get((a["id"], m["id"]), [])):
                    parts.append(square(at + i * 21, y + 7, b, c, mark_of(b)))
            y += 32
    return svg(width, y + 2, "Every connector, by API and model", parts)


def swarm(xs: list[float], gap: float = 9) -> list[float]:
    """Vertical offsets that keep dots from covering each other. `xs` must be sorted."""
    placed: list[tuple[float, float]] = []
    for x in xs:
        n, offset = 0, 0.0
        while any(math.hypot(px - x, po - offset) < gap for px, po in placed):
            n += 1
            offset = (1 if n % 2 else -1) * math.ceil(n / 2) * 4.6
        placed.append((x, offset))
    return [o for _, o in placed]


def dots(data: dict[str, Any], c: Theme, key: str) -> str:
    log, ticks = key == "usd", data["ticks"][key]
    left = name_width(data["models"]) + 14
    scale = math.log if log else float
    low, high = scale(ticks[0]), scale(ticks[-1])

    def place(v: float) -> float:
        return left + (scale(max(v, ticks[0])) - low) / (high - low) * (WIDTH - left - 24)

    parts, y = [], 8.0
    for i, m in enumerate(data["models"]):
        xs = sorted(place(b[key]) for b in data["builds"] if b["model"] == m["id"])
        offsets = swarm(xs)
        half = max(16, *(abs(o) + 9 for o in offsets))
        fill = c["hi"] if i == 0 and len(data["models"]) > 1 else c["other"]
        parts.append(text(0, y + half + 5, cut(m["name"], left - 14), c["ink"]))
        parts += [
            f'<circle cx="{x:.1f}" cy="{y + half + o:.1f}" r="4.5" fill="{fill}" '
            f'stroke="{c["bg"]}"/>'
            for x, o in zip(xs, offsets, strict=True)
        ]
        y += 2 * half + 8
    grid = []
    for t in ticks:
        shown = f"${t:.5f}".rstrip("0").rstrip(".") if log else f"{t / 60:g} min"
        grid.append(f'<path d="M{place(t):.1f} 0V{y:.0f}" stroke="{c["rule"]}"/>')
        grid.append(text(place(t), y + 20, shown, c["soft"], anchor="middle"))
    title = "Cost of every connector, log scale" if log else "Time of every connector"
    return svg(WIDTH, y + 28, title, grid + parts)


def all_charts(data: dict[str, Any]) -> dict[str, str]:
    """File name -> SVG."""
    out = {}
    for mode, c in (("light", LIGHT), ("dark", DARK)):
        out[f"scoreboard-{mode}.svg"] = scoreboard(data, c)
        out[f"models-{mode}.svg"] = models(data, c)
        out[f"builds-{mode}.svg"] = builds(data, c)
        out[f"cost-{mode}.svg"] = dots(data, c, "usd")
        out[f"time-{mode}.svg"] = dots(data, c, "seconds")
    return out
