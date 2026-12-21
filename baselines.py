"""
baselines.py - baseline allocators + LP comparison + grid-scaling study for the
Zlatibor Airport cut-and-fill case (ASCE JCEM manuscript).

This module reuses the canonical
solve pipeline through case_zlatibor.load_solved_grid() and re-derives the SAME
transportation problem (identical supply/demand vectors, identical bilinear
distance weighting, identical dummy-cell padding for the supply/demand
imbalance) so that the LP optimum and the two heuristics are compared on a
strictly like-for-like basis.

Allocators implemented (all on the same supply/demand/cost data):

    1. lp_allocate     - the canonical scipy HiGHS transportation LP (optimal).
    2. nearest_fill    - each supply (cut) cell sends its material to the
                         nearest demand (fill) cell(s) with remaining capacity,
                         processed greedily by ascending haul distance from that
                         supply cell.
    3. greedy          - globally process all candidate (supply, demand) pairs
                         in ascending haul distance and ship as much as possible
                         on each pair until supply/demand are exhausted.

For each method we report:
    - total haul-volume   = sum(qty * distance)            [m^3 * m]
    - total weighted cost = sum(qty * bilinear(distance))  [relative weight]
    - number of transports (qty > 0 arcs, dummy excluded)
    - runtime [s]

Scaling study: the 25 m cells are aggregated into coarser 50 m and 75 m blocks
(FILL/CUT summed over each block, X/Y averaged), the LP is re-solved at each
resolution, and cell count + runtime are reported. The scaling study does not
refine below 25 m.

Run directly:
    python baselines.py
"""

import os
import sys
import time

import numpy as np
import pandas as pd

import matplotlib
matplotlib.use("Agg")  # headless
import matplotlib.pyplot as plt
from scipy.optimize import linprog

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import S3_tools as tools           # noqa: E402  (Grid, Cost)
import case_zlatibor as cz  # noqa: E402  (load_solved_grid, locked params)

# Locked case parameters (mirror case_zlatibor) -------------------------------
D_BREAK = cz.D_BREAK   # 100
C1 = cz.C1             # 0.03
C2 = cz.C2             # 0.015
C3 = cz.C3             # 5

ASSET_PATH = os.path.join(
    TOOLS_DIR, "ASCE", "assets", "baseline-comparison.png"
)


# -----------------------------------------------------------------------------
# Problem assembly: replicate calc_qtt's supply/demand/dummy bookkeeping.
# -----------------------------------------------------------------------------
def build_problem(df_gridcell, dist_matrix, d_break=D_BREAK,
                  c1=C1, c2=C2, c3=C3):
    """
    Build the transportation problem exactly as Grid.calc_qtt does:
    supply = max(SUM, 0), demand = max(-SUM, 0); if totals differ, prepend a
    single dummy cell (index 0) carrying the imbalance with zero distance to
    every real cell, so supply and demand balance.

    Returns a dict with supply, demand, dist (padded), cost (bilinear of dist),
    dummy_added flag, and the real-cell offset (1 if a dummy was added).
    """
    sum_ = df_gridcell["SUM"].to_numpy(dtype=float)
    supply = np.maximum(sum_, 0.0)
    demand = np.maximum(-sum_, 0.0)

    total_supply = supply.sum()
    total_demand = demand.sum()

    dist = np.array(dist_matrix, dtype=float)

    dummy_added = False
    if not np.isclose(total_supply, total_demand):
        supply = np.insert(supply, 0, max(0.0, total_demand - total_supply))
        demand = np.insert(demand, 0, max(0.0, total_supply - total_demand))
        dist = np.pad(dist, ((1, 0), (1, 0)), "constant", constant_values=0)
        dummy_added = True

    cost = tools.Cost().bilinear(dist, d_break=d_break, C1=c1, C2=c2, C3=c3)

    return {
        "supply": supply,
        "demand": demand,
        "dist": dist,
        "cost": cost,
        "dummy_added": dummy_added,
        "offset": 1 if dummy_added else 0,
        "df_gridcell": df_gridcell,
        "params": {"d_break": d_break, "C1": c1, "C2": c2, "C3": c3},
    }


def _metrics(qtt, prob):
    """
    Compute haul-volume, weighted cost and #transports on the REAL cells only
    (drop the dummy row/column if one was added). qtt is the full padded matrix.
    """
    dist = prob["dist"]
    cost = prob["cost"]
    off = prob["offset"]

    real_qtt = qtt[off:, off:]
    real_dist = dist[off:, off:]
    real_cost = cost[off:, off:]

    haul = float((real_qtt * real_dist).sum())
    wcost = float((real_qtt * real_cost).sum())
    n_transports = int((real_qtt > 1e-9).sum())
    moved = float(real_qtt.sum())
    return haul, wcost, n_transports, moved


# -----------------------------------------------------------------------------
# Allocator 1: LP optimum - the canonical solve, Grid.calc_qtt (bipartite,
# sparse, deterministic tie-break).
# -----------------------------------------------------------------------------
def lp_allocate(prob):
    g = tools.Grid("baseline")
    g.df_gridcell = prob["df_gridcell"].reset_index(drop=True)
    qtt = g.calc_qtt(cost_func="bilinear", **prob["params"])
    off = prob["offset"]
    prob["lp_info"] = g.lp_info
    # pad for the dummy row/column of the padded problem (flows to the dummy
    # are not needed by _metrics, which drops them)
    return np.pad(qtt, ((off, 0), (off, 0)), "constant", constant_values=0)


# -----------------------------------------------------------------------------
# Allocator 2: nearest_fill - each supply cell ships to its nearest demand
# cell(s) with remaining capacity (greedy by distance, per supply cell).
# -----------------------------------------------------------------------------
def nearest_fill_allocate(prob):
    supply = prob["supply"].copy()
    demand = prob["demand"].copy()
    dist = prob["dist"]
    n = len(supply)

    qtt = np.zeros((n, n), dtype=float)
    tol = 1e-9

    # Process supply cells from largest to smallest so big borrow sources are
    # placed before the remaining demand is fragmented (a natural greedy order).
    supply_order = np.argsort(-supply)

    for i in supply_order:
        if supply[i] <= tol:
            continue
        # candidate demand cells ranked by distance from this supply cell
        order = np.argsort(dist[i, :])
        for j in order:
            if supply[i] <= tol:
                break
            if demand[j] <= tol:
                continue
            move = min(supply[i], demand[j])
            qtt[i, j] += move
            supply[i] -= move
            demand[j] -= move

    return qtt


# -----------------------------------------------------------------------------
# Allocator 3: greedy - global ascending-distance pairing.
# -----------------------------------------------------------------------------
def greedy_allocate(prob):
    supply = prob["supply"].copy()
    demand = prob["demand"].copy()
    dist = prob["dist"]
    n = len(supply)

    qtt = np.zeros((n, n), dtype=float)
    tol = 1e-9

    # Only enumerate pairs with both real supply (i) and real demand (j); this
    # keeps the candidate list small (active supply x active demand cells).
    sup_idx = np.where(supply > tol)[0]
    dem_idx = np.where(demand > tol)[0]

    # Build (distance, i, j) candidate list, sorted ascending by distance.
    pairs = []
    for i in sup_idx:
        for j in dem_idx:
            pairs.append((dist[i, j], i, j))
    pairs.sort(key=lambda t: t[0])

    for d, i, j in pairs:
        if supply[i] <= tol or demand[j] <= tol:
            continue
        move = min(supply[i], demand[j])
        qtt[i, j] += move
        supply[i] -= move
        demand[j] -= move

    return qtt


# -----------------------------------------------------------------------------
# Run all three allocators on a single problem and time them.
# -----------------------------------------------------------------------------
def run_all(prob):
    results = {}
    for name, fn in [
        ("LP (optimal)", lp_allocate),
        ("Nearest-fill", nearest_fill_allocate),
        ("Greedy", greedy_allocate),
    ]:
        t0 = time.perf_counter()
        qtt = fn(prob)
        rt = time.perf_counter() - t0
        haul, wcost, ntr, moved = _metrics(qtt, prob)
        results[name] = {
            "haul_volume": haul,
            "weighted_cost": wcost,
            "n_transports": ntr,
            "moved_volume": moved,
            "runtime_s": rt,
        }
    return results


# -----------------------------------------------------------------------------
# Grid-scaling study: aggregate 25 m cells into coarser blocks and re-solve LP.
# -----------------------------------------------------------------------------
def aggregate_grid(df_gridcell, base=25.0, factor=2):
    """
    Aggregate the 25 m cells into (factor*base) m blocks. FILL/CUT/SUM are
    summed over each block (SUM from the 25 m SUM column, so the coarse runs
    stay on the same volume basis as the 25 m run); X/Y are averaged. Block id is derived from the cell
    centre coordinates so each coarse block covers factor x factor fine cells.
    """
    coarse = base * factor
    df = df_gridcell.copy()
    # block index from centre coords (centres are at 12.5, 37.5, ... for 25 m)
    df["bx"] = np.floor(df["X"] / coarse).astype(int)
    df["by"] = np.floor(df["Y"] / coarse).astype(int)

    agg = (
        df.groupby(["bx", "by"])
        .agg(X=("X", "mean"), Y=("Y", "mean"),
             FILL=("FILL", "sum"), CUT=("CUT", "sum"), SUM=("SUM", "sum"))
        .reset_index(drop=True)
    )
    return agg


def _dist_matrix(df):
    X = df["X"].to_numpy()
    Y = df["Y"].to_numpy()
    dx = np.abs(X[:, None] - X[None, :])
    dy = np.abs(Y[:, None] - Y[None, :])
    return np.sqrt(dx ** 2 + dy ** 2)


def scaling_study(df_gridcell_25):
    """Re-solve the LP at 25 m, 50 m and 75 m and report cells + runtime."""
    out = []
    # 25 m (native)
    configs = [("25 m", df_gridcell_25, 1),
               ("50 m", None, 2),
               ("75 m", None, 3)]
    for label, df_in, factor in configs:
        if df_in is None:
            df_in = aggregate_grid(df_gridcell_25, base=25.0, factor=factor)
        dist = _dist_matrix(df_in)
        prob = build_problem(df_in, dist)
        t0 = time.perf_counter()
        qtt = lp_allocate(prob)
        rt = time.perf_counter() - t0
        haul, wcost, ntr, moved = _metrics(qtt, prob)
        n_cells = int(len(df_in))
        n_active = int(((df_in["SUM"] != 0)).sum())
        out.append({
            "resolution": label,
            "n_cells": n_cells,
            "n_active": n_active,
            "moved_volume": moved,
            "weighted_cost": wcost,
            "runtime_s": rt,
        })
    return out


# -----------------------------------------------------------------------------
# Comparison figure.
# -----------------------------------------------------------------------------
def make_figure(results, scaling, path=ASSET_PATH):
    methods = list(results.keys())
    haul = [results[m]["haul_volume"] / 1e6 for m in methods]      # 10^6 m3*m
    wcost = [results[m]["weighted_cost"] / 1e6 for m in methods]   # 10^6 units
    colors = ["#2c7fb8", "#d95f02", "#7570b3"]

    fig, axes = plt.subplots(1, 3, figsize=(13, 4.2))

    # Panel 1: haul-volume
    ax = axes[0]
    bars = ax.bar(methods, haul, color=colors, edgecolor="black", linewidth=0.6)
    ax.set_ylabel(r"Total haul-volume  ($10^{6}\ \mathrm{m^{3}\!\cdot\! m}$)")
    ax.set_title("(a) Haul-volume")
    for b, v in zip(bars, haul):
        ax.text(b.get_x() + b.get_width() / 2, v, f"{v:.1f}",
                ha="center", va="bottom", fontsize=9)
    ax.tick_params(axis="x", rotation=12)

    # Panel 2: weighted cost
    ax = axes[1]
    bars = ax.bar(methods, wcost, color=colors, edgecolor="black", linewidth=0.6)
    ax.set_ylabel(r"Total weighted transport cost  ($10^{6}$ weight units)")
    ax.set_title("(b) Weighted cost (LP objective)")
    for b, v in zip(bars, wcost):
        ax.text(b.get_x() + b.get_width() / 2, v, f"{v:.2f}",
                ha="center", va="bottom", fontsize=9)
    ax.tick_params(axis="x", rotation=12)

    # Panel 3: scaling (cells vs runtime)
    ax = axes[2]
    res_labels = [s["resolution"] for s in scaling]
    n_cells = [s["n_cells"] for s in scaling]
    rt = [s["runtime_s"] for s in scaling]
    ax.plot(n_cells, rt, "o-", color="#1b9e77", linewidth=1.8, markersize=7)
    for x, y, lbl in zip(n_cells, rt, res_labels):
        ax.annotate(lbl, (x, y), textcoords="offset points",
                    xytext=(6, 6), fontsize=9)
    ax.set_xlabel("Number of grid cells")
    ax.set_ylabel("LP solve runtime (s)")
    ax.set_title("(c) LP scaling with resolution")
    ax.grid(True, alpha=0.3)

    fig.tight_layout()
    fig.savefig(path, dpi=200, bbox_inches="tight")
    plt.close(fig)
    return path


# -----------------------------------------------------------------------------
# Main.
# -----------------------------------------------------------------------------
def main():
    grid = cz.load_solved_grid()
    df_gridcell = grid.df_gridcell
    dist_matrix = grid._dist_df.values

    prob = build_problem(df_gridcell, dist_matrix)
    results = run_all(prob)
    scaling = scaling_study(df_gridcell)

    path = make_figure(results, scaling)

    # ---- report ----
    print("=" * 70)
    print("Baseline comparison - Zlatibor 25 m case (same LP transportation framework)")
    print("=" * 70)
    print(f"d_break={D_BREAK}  C1={C1}  C2={C2}  C3={C3}")
    print(f"Dummy (borrow/imbalance) cell added: {prob['dummy_added']}")
    lp = results["LP (optimal)"]
    print(f"Moved volume (real cells): {lp['moved_volume']:.1f} m^3")
    print("-" * 70)
    hdr = f"{'Method':<16}{'Haul-vol [m3*m]':>20}{'Wt.cost':>16}{'#tr':>7}{'rt[s]':>10}"
    print(hdr)
    print("-" * 70)
    for m, r in results.items():
        print(f"{m:<16}{r['haul_volume']:>20,.1f}{r['weighted_cost']:>16,.1f}"
              f"{r['n_transports']:>7d}{r['runtime_s']:>10.4f}")
    print("-" * 70)

    # savings of LP vs each baseline
    print("Savings of LP vs baselines:")
    for m in ["Nearest-fill", "Greedy"]:
        r = results[m]
        dh = 100.0 * (r["haul_volume"] - lp["haul_volume"]) / r["haul_volume"]
        dc = 100.0 * (r["weighted_cost"] - lp["weighted_cost"]) / r["weighted_cost"]
        print(f"  vs {m:<13}: haul-volume -{dh:6.2f}%   weighted cost -{dc:6.2f}%")
    print("=" * 70)
    print("Grid-scaling study (LP re-solved at each resolution):")
    print(f"{'Res':<8}{'#cells':>9}{'#active':>9}{'moved[m3]':>15}{'wt.cost':>16}{'rt[s]':>10}")
    for s in scaling:
        print(f"{s['resolution']:<8}{s['n_cells']:>9d}{s['n_active']:>9d}"
              f"{s['moved_volume']:>15,.1f}{s['weighted_cost']:>16,.1f}"
              f"{s['runtime_s']:>10.4f}")
    print("=" * 70)
    print(f"Figure saved to: {path}")

    return results, scaling, path


if __name__ == "__main__":
    main()
