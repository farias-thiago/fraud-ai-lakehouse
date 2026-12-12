"""Charts logged by the training job (and used in the README).

One visual system for every chart: white surface, text in text inks (never the data color), hairline
recessive grid, thin marks. Palette slots validated for colour-vision deficiency:
  blue   #257de0  default series
  orange #f47230  balance-derived features (contrast below 3:1 on white, so every bar carries its value)
"""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

BLUE = "#257de0"
ORANGE = "#f47230"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"
SURFACE = "#ffffff"

LABELS = {
    "is_transfer": "Is a transfer",
    "log_amount": "Amount (log)",
    "hour_of_day": "Hour of day",
    "old_balance_orig": "Origin balance before",
    "old_balance_dest": "Destination balance before",
    "amount_to_orig_balance": "Amount / origin balance",
    "orig_drained": "Origin account emptied",
    "orig_balance_error": "Origin balance error",
    "dest_balance_error": "Destination balance error",
    "dest_is_merchant": "Destination is a merchant",
    "dest_in_count_24h": "Destination transfers in, 24h",
    "dest_in_amount_24h": "Destination amount in, 24h",
    "dest_in_count_prior": "Destination transfers in, all prior",
    "dest_is_new": "Destination never seen",
    "amount_vs_dest_avg": "Amount vs destination average",
    "orig_tx_count_prior": "Origin prior transactions",
    "kyc_risk_tier_level": "KYC risk tier",
}

plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["Inter", "Helvetica Neue", "Arial", "DejaVu Sans"],
        "font.size": 10,
        "text.color": TEXT,
        "axes.labelcolor": TEXT_2,
        "xtick.color": TEXT_2,
        "ytick.color": TEXT,
        "axes.edgecolor": GRID,
        "figure.facecolor": SURFACE,
        "axes.facecolor": SURFACE,
        "savefig.facecolor": SURFACE,
    }
)


def _clean(ax, grid_axis="x"):
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.grid(axis=grid_axis, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    ax.tick_params(length=0)


def _title(fig, title, subtitle=None):
    fig.text(0.02, 0.97, title, fontsize=13, fontweight="bold", color=TEXT, va="top")
    if subtitle:
        fig.text(0.02, 0.915, subtitle, fontsize=10, color=TEXT_2, va="top")


def _rounded_hbar(ax, y, width, height, color, radius_px=4):
    """Bar square at the baseline with a 4px rounded data end (call after the axis limits are set)."""
    if width <= 0:
        return
    fig_dpi = ax.figure.dpi
    px_x = ax.bbox.width / (ax.get_xlim()[1] - ax.get_xlim()[0])
    px_y = ax.bbox.height / (ax.get_ylim()[1] - ax.get_ylim()[0])
    rx = radius_px * fig_dpi / 72 / px_x * 0.75
    ry = radius_px * fig_dpi / 72 / px_y * 0.75
    rx = min(rx, width / 2)
    bottom = y - height / 2
    ax.add_patch(plt.Rectangle((0, bottom), max(width - rx, 0), height, facecolor=color, edgecolor="none"))
    ax.add_patch(
        FancyBboxPatch(
            (0, bottom),
            width,
            height,
            boxstyle=f"round,pad=0,rounding_size={rx}",
            mutation_aspect=ry / rx if rx else 1,
            facecolor=color,
            edgecolor="none",
        )
    )


def feature_importance(
    gain: dict[str, float], path: str, title: str, highlight: set[str] | None = None, top: int = 10
) -> None:
    """Horizontal bars of the share of total gain, largest on top; `highlight` features in orange."""
    total = sum(gain.values()) or 1.0
    items = sorted(((k, v / total) for k, v in gain.items()), key=lambda kv: kv[1])[-top:]
    names = [LABELS.get(k, k) for k, _ in items]
    shares = [v for _, v in items]
    colors = [ORANGE if highlight and k in highlight else BLUE for k, _ in items]

    fig, ax = plt.subplots(figsize=(6.4, 0.34 * len(items) + 1.25))
    fig.subplots_adjust(left=0.42, right=0.93, top=0.80 if highlight else 0.83, bottom=0.03)
    xmax = max(shares) * 1.18
    ax.set_yticks(range(len(items)), names)
    ax.set_ylim(-0.6, len(items) - 0.4)
    ax.set_xlim(0, xmax)
    for i, (share, color) in enumerate(zip(shares, colors, strict=True)):
        _rounded_hbar(ax, i, share, 0.56, color)
        label = f"{share:.0%}" if share >= 0.01 else "<1%"
        ax.text(share + xmax * 0.012, i, label, va="center", fontsize=9, color=TEXT_2)
    # every bar carries its value, so no x axis
    ax.set_xticks([])
    for side in ("top", "right", "left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.tick_params(length=0)
    _title(fig, title, "share of the model's total gain, top features")
    if highlight:
        y = 0.855
        for x, color, text in (
            (0.02, ORANGE, "derived from account balances"),
            (0.40, BLUE, "other features"),
        ):
            fig.patches.append(
                plt.Rectangle(
                    (x, y - 0.012), 0.018, 0.026, transform=fig.transFigure, facecolor=color, edgecolor="none"
                )
            )
            fig.text(x + 0.028, y, text, color=TEXT_2, fontsize=9.5, va="center")
    fig.savefig(path, dpi=200)
    plt.close(fig)


def cost_curve(
    thresholds,
    costs_m,
    chosen_threshold: float,
    chosen_cost_m: float,
    path: str,
    max_alert_rate: float = 0.03,
) -> None:
    """Expected cost (millions) by decision threshold, with the chosen threshold as a reference line."""
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    fig.subplots_adjust(left=0.12, right=0.95, top=0.82, bottom=0.14)
    ax.plot(thresholds, costs_m, color=BLUE, linewidth=2, solid_capstyle="round", solid_joinstyle="round")
    ax.axvline(chosen_threshold, color=TEXT_2, linewidth=1.5, linestyle=(0, (6, 4)))
    ax.annotate(
        f"chosen threshold {chosen_threshold:.2f} · cost {chosen_cost_m:,.0f} M",
        xy=(chosen_threshold, ax.get_ylim()[1]),
        xytext=(8, -14),
        textcoords="offset points",
        fontsize=9,
        color=TEXT_2,
    )
    ax.plot(
        [chosen_threshold],
        [chosen_cost_m],
        "o",
        markersize=8,
        color=BLUE,
        markeredgecolor=SURFACE,
        markeredgewidth=2,
    )
    ax.set_xlabel("Decision threshold")
    ax.set_ylabel("Expected cost (millions)")
    ax.set_xlim(0, 1)
    ax.set_ylim(bottom=0)
    _clean(ax, grid_axis="y")
    ax.spines["left"].set_visible(False)
    _title(
        fig,
        "Expected cost by threshold (validation)",
        f"missed fraud amount + review cost per alert; chosen within a {max_alert_rate:.0%} alert budget",
    )
    fig.savefig(path, dpi=200)
    plt.close(fig)


def pr_curve(recall, precision, path: str, ap: float, op_recall: float, op_precision: float) -> None:
    """Precision-recall curve with the operating point of the chosen threshold."""
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    fig.subplots_adjust(left=0.12, right=0.95, top=0.82, bottom=0.14)
    ax.plot(recall, precision, color=BLUE, linewidth=2, solid_capstyle="round", solid_joinstyle="round")
    ax.plot(
        [op_recall], [op_precision], "o", markersize=8, color=BLUE, markeredgecolor=SURFACE, markeredgewidth=2
    )
    ax.annotate(
        f"operating point · recall {op_recall:.0%}, precision {op_precision:.0%}",
        xy=(op_recall, op_precision),
        xytext=(-12, 12),
        textcoords="offset points",
        ha="right",
        fontsize=9,
        color=TEXT_2,
    )
    ax.set_xlabel("Recall")
    ax.set_ylabel("Precision")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1.02)
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:.0%}"))
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:.0%}"))
    _clean(ax, grid_axis="both")
    ax.spines["left"].set_visible(False)
    _title(fig, "Precision-recall on the test window", f"average precision (PR-AUC) {ap:.2f}")
    fig.savefig(path, dpi=200)
    plt.close(fig)


def as_arrays(curve):
    return np.array([c.threshold for c in curve]), np.array([c.total_cost / 1e6 for c in curve])
