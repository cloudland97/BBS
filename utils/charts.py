"""Chart rendering helper for market price charts."""

from __future__ import annotations

from config import DISCORD_BLURPLE

import io
import math
from collections.abc import Callable

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import matplotlib.font_manager as fm


def _render_line_chart(
    title: str,
    xs: list[int],
    ys: list[float],
    ticks: list[tuple[float, str]],
    y_fmt_fn: Callable[[float], str] | None = None,
    label_low: str = "Low",
    label_high: str = "High",
    label_cur: str = "Current",
) -> io.BytesIO | None:
    """Discord-themed line chart as a PNG BytesIO, None if ys is empty; ticks are (x, label)."""
    if not ys:
        return None

    if y_fmt_fn is None:

        def y_fmt_fn(v):
            return f"{int(v):,}"

    for candidate in ("Malgun Gothic", "AppleGothic", "NanumGothic", "DejaVu Sans"):
        if any(candidate.lower() in f.name.lower() for f in fm.fontManager.ttflist):
            plt.rcParams["font.family"] = candidate
            break
    plt.rcParams["axes.unicode_minus"] = False

    BG = "#313338"
    FG = "#dbdee1"
    GRID = "#3e4147"
    LINE = f"#{DISCORD_BLURPLE:06X}"
    FILL = LINE
    C_MIN = "#4ea8ff"
    C_MAX = "#ed4245"
    C_CUR = "#fee75c"

    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    try:
        fig.patch.set_facecolor(BG)
        ax.set_facecolor(BG)

        min_val, max_val = min(ys), max(ys)
        # Range-based headroom keeps the one-line value labels inside the axes.
        pad = 0.22 * ((max_val - min_val) or abs(max_val) * 0.01 or 1.0)
        y_lo, y_hi = min_val - pad, max_val + pad
        ax.plot(xs, ys, color=LINE, linewidth=2, zorder=3)
        ax.fill_between(xs, ys, y_lo, alpha=0.18, color=FILL, zorder=2)

        min_i = ys.index(min_val)
        max_i = ys.index(max_val)
        cur_i = len(ys) - 1

        ax.scatter([min_i], [min_val], color=C_MIN, s=60, zorder=5)
        ax.scatter([max_i], [max_val], color=C_MAX, s=60, zorder=5)
        ax.scatter([cur_i], [ys[cur_i]], color=C_CUR, s=60, zorder=5)

        last_i = max(len(ys) - 1, 1)

        def _annotate(idx: int, val: float, color: str, label: str, va: str = "bottom") -> None:
            offset = 8 if va == "bottom" else -8
            # Near an edge, grow the label inward so it never crosses the spine or tick labels.
            pos = idx / last_i
            ha = "left" if pos < 0.15 else "right" if pos > 0.85 else "center"
            ax.annotate(
                f"{label} {y_fmt_fn(val)}",
                xy=(idx, val),
                xytext=(0, offset),
                textcoords="offset points",
                ha=ha,
                va=va,
                fontsize=10,
                color=color,
                bbox=dict(boxstyle="round,pad=0.2", fc=BG, ec=color, alpha=0.7),
            )

        _annotate(min_i, min_val, C_MIN, label_low, va="top")
        _annotate(max_i, max_val, C_MAX, label_high)
        if cur_i not in (min_i, max_i):
            _annotate(cur_i, ys[cur_i], C_CUR, label_cur)

        ax.set_title(title, color=FG, fontsize=13, pad=8)
        ax.set_xticks([x for x, _ in ticks])
        ax.set_xticklabels([label for _, label in ticks], color=FG, fontsize=10)
        # No 2.5 steps, so the step's magnitude alone fixes the decimals below.
        ax.yaxis.set_major_locator(mticker.MaxNLocator(6, steps=[1, 2, 5, 10]))
        ax.tick_params(colors=FG, labelsize=10)
        for spine in ax.spines.values():
            spine.set_color(GRID)
        ax.grid(axis="y", color=GRID, linewidth=0.6, linestyle="--", zorder=1)
        ax.set_ylim(y_lo, y_hi)
        y_ticks = ax.get_yticks()
        y_step = abs(y_ticks[1] - y_ticks[0]) if len(y_ticks) > 1 else 1.0
        decimals = 0 if y_step >= 1 else min(4, max(1, -math.floor(math.log10(y_step))))
        ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v:,.{decimals}f}"))

        plt.tight_layout(pad=1.2)
        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=160, bbox_inches="tight", facecolor=BG)
        buf.seek(0)
        return buf
    finally:
        # pyplot keeps every unclosed Figure in a module-level registry, so an exception
        # before close() would leak it for the life of a weeks-long process.
        plt.close(fig)
