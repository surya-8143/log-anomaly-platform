"""Report figures, drawn without pyplot (no global state), in a light and a dark theme.

Colours are a fixed, colour-blind-checked categorical order. Each curve names its
slot, so a model keeps its colour in every figure. Text stays in the ink colours.

Sizes are in display pixels (96 per inch); files are rendered at 2x for sharp
text on high-density screens.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

import numpy as np
import numpy.typing as npt
from matplotlib import font_manager
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

ThemeName = Literal["light", "dark"]

DISPLAY_DPI = 96
PX = 72 / DISPLAY_DPI  # one display pixel, in points

# The system sans where it is installed; DejaVu Sans ships with matplotlib (CI, Linux).
# Only installed names are listed: matplotlib warns once per text for each missing one.
_INSTALLED = {f.name for f in font_manager.fontManager.ttflist}
FONT = [f for f in ("Segoe UI", "Helvetica Neue", "DejaVu Sans") if f in _INSTALLED]


@dataclass(frozen=True)
class Theme:
    surface: str
    ink: str
    ink_secondary: str
    grid: str
    axis: str
    series: tuple[str, ...]


THEMES: dict[ThemeName, Theme] = {
    "light": Theme(
        surface="#ffffff",
        ink="#191919",
        ink_secondary="#666666",
        grid="#e7e7e7",
        axis="#c2c2c2",
        series=(
            "#257de0", "#f47230", "#00b894", "#f2a600",
            "#ee7fac", "#008a17", "#6a4ce2", "#ec4647",
        ),
    ),
    "dark": Theme(
        surface="#191919",
        ink="#efefef",
        ink_secondary="#9c9c9c",
        grid="#303030",
        axis="#474747",
        series=(
            "#338ced", "#e76624", "#00a888", "#d28e05",
            "#e24d8b", "#0aac23", "#9887ef", "#eb6263",
        ),
    ),
}  # fmt: skip


@dataclass(frozen=True)
class PRCurve:
    label: str
    recall: npt.NDArray[np.float64]
    precision: npt.NDArray[np.float64]
    point: tuple[float, float]  # (recall, precision) at the chosen threshold
    slot: int  # colour slot: the same model gets the same slot in every figure


@dataclass(frozen=True)
class PRPanel:
    title: str
    base_rate: float  # precision of random scores = the share of anomalies
    curves: list[PRCurve]


def plot_pr_curves(panels: list[PRPanel], path: Path, theme: ThemeName = "light") -> Path:
    """Precision-recall curves, one panel per split, side by side on the same 0-1 axes."""
    t = THEMES[theme]
    highest = max((c.slot for p in panels for c in p.curves), default=0)
    if highest >= len(t.series):
        raise ValueError(f"colour slots run 0-{len(t.series) - 1}, got {highest}")

    fig = Figure(figsize=(960 / DISPLAY_DPI, 440 / DISPLAY_DPI), facecolor=t.surface)
    axes: list[Axes] = list(fig.subplots(1, len(panels), sharey=True, squeeze=False)[0])
    for ax, panel in zip(axes, panels, strict=True):
        _style_axes(ax, t)
        ax.set_title(panel.title, loc="left", color=t.ink, fontsize=11, fontfamily=FONT, pad=8)
        ax.set_xlabel(
            "Recall: share of anomalies caught", color=t.ink_secondary, fontsize=9, fontfamily=FONT
        )
        ax.axhline(panel.base_rate, color=t.ink_secondary, linewidth=1.5 * PX, dashes=(6, 4))
        ax.text(
            0.015,
            panel.base_rate + 0.02,
            f"random scores {panel.base_rate:.3f}",
            color=t.ink_secondary,
            fontsize=8,
            fontfamily=FONT,
        )
        for curve in panel.curves:
            colour = t.series[curve.slot]
            ax.plot(
                curve.recall,
                curve.precision,
                drawstyle="steps-post",
                color=colour,
                linewidth=2 * PX,
                solid_joinstyle="round",
                solid_capstyle="round",
                zorder=3,
            )
            # Not clipped: a dot at recall 1.0 sits on the panel's edge.
            ax.plot(*curve.point, **_dot(colour, t), zorder=4, clip_on=False)
    axes[0].set_ylabel(
        "Precision: share of alerts that are real",
        color=t.ink_secondary,
        fontsize=9,
        fontfamily=FONT,
    )

    handles = [
        Line2D([], [], color=t.series[c.slot], linewidth=2 * PX, label=c.label)
        for c in panels[0].curves
    ]
    handles.append(
        Line2D([], [], linestyle="none", label="chosen threshold", **_dot(t.ink_secondary, t))
    )
    # One row while it fits (up to 4 entries), else rows of 3 (5 models from task 2.7 on).
    columns = len(handles) if len(handles) <= 4 else 3
    rows = -(-len(handles) // columns)
    fig.legend(
        handles=_row_major(handles, columns),
        loc="upper left",
        bbox_to_anchor=(0.06, 1.0),
        ncol=columns,
        frameon=False,
        labelcolor=t.ink,
        prop={"family": FONT, "size": 9},
        handlelength=1.4,
        columnspacing=1.4,
    )
    top = 0.84 - 0.05 * (rows - 1)  # each extra legend row takes room from the panels
    fig.subplots_adjust(left=0.075, right=0.985, bottom=0.12, top=top, wspace=0.06)

    path.parent.mkdir(parents=True, exist_ok=True)
    # No "Software" stamp, so the file only changes when the figure does.
    fig.savefig(path, dpi=2 * DISPLAY_DPI, facecolor=t.surface, metadata={"Software": None})
    return path


def _row_major[T](items: list[T], columns: int) -> list[T]:
    """Reorder so a legend, which matplotlib fills column by column, reads row by row."""
    rows = -(-len(items) // columns)
    return [
        items[r * columns + c]
        for c in range(columns)
        for r in range(rows)
        if r * columns + c < len(items)
    ]


class _DotStyle(TypedDict):
    marker: str
    markersize: float
    markerfacecolor: str
    markeredgecolor: str
    markeredgewidth: float


def _dot(colour: str, t: Theme) -> _DotStyle:
    """An end-dot: >= 8 px, with a 2 px ring in the surface colour so it reads over lines."""
    return {
        "marker": "o",
        "markersize": 10 * PX,
        "markerfacecolor": colour,
        "markeredgecolor": t.surface,
        "markeredgewidth": 2 * PX,
    }


def _style_axes(ax: Axes, t: Theme) -> None:
    ax.set_xlim(0, 1.0)
    ax.set_ylim(0, 1.04)
    style_axes(ax, t)


def style_axes(ax: Axes, t: Theme, *, grid_axis: Literal["both", "x", "y"] = "both") -> None:
    """Recessive axes: surface background, light grid behind the data, no top/right frame."""
    ax.set_facecolor(t.surface)
    ax.grid(True, axis=grid_axis, color=t.grid, linewidth=1 * PX, linestyle="-")
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(t.axis)
        ax.spines[side].set_linewidth(1 * PX)
    ax.tick_params(colors=t.ink_secondary, labelsize=8, length=0, pad=4)
    for label in (*ax.get_xticklabels(), *ax.get_yticklabels()):
        label.set_fontfamily(FONT)
