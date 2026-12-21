"""
case_zlatibor.py — the Zlatibor Airport cut-and-fill case (25 m grid) of the
ASCE JCEM manuscript
"Earthworks Planning on Planar Sites: Clustered Work Packages and Drainage-Tested Sequencing".

It loads the two Zlatibor CSVs, assigns them to the Grid DataFrames, sets the
SUM column, and runs the pipeline:

    calc_dist -> calc_qtt(bilinear) -> build_transports
    -> cluster_transports(k) -> calc_gridstep

Public entry point:

    load_solved_grid(...) -> tools.Grid   (fully solved, ready to use)

Run directly to print a verification summary:

    python case_zlatibor.py

Case facts: input is the de-duplicated GCM export (cut 344,597 m^3, fill
348,635 m^3, balanced to 1.2% on raw volumes), so no bulking factor is applied.
k=5 clusters; d_break=100 m; C1=0.03, C2=0.015 (submitted: 0.05), C3=5. The
submitted run used an export with double-counted volumes and
SUM = FILL + CUT/1.25; those numbers are superseded.
The C-coefficients are relative LP weights, not dollar amounts.
"""

import os
import sys

import pandas as pd

# --- Make S3_tools.py importable ----------------------------------------------
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import S3_tools as tools  # noqa: E402  (classes Grid, Cost)

# --- Absolute paths to the Zlatibor case data --------------------------------
GRID_NAME = "zlat5-dedup-25m-51x14"
CASE_DIR = TOOLS_DIR
GRIDCELL_CSV = os.path.join(CASE_DIR, "S2_gridcell.csv")
POINTVOL_CSV = os.path.join(CASE_DIR, "S1_pointvol.csv")

# --- Locked cost-function / solver parameters --------------------------------
D_BREAK = 100
C1 = 0.03
C2 = 0.015                # submitted: 0.05; lower rate beyond d0
C3 = 5
K_CLUSTERS = 5
RANDOM_STATE = 0          # KMeans determinism for reproducible clusters
BULKING_FACTOR = 1.25     # submitted basis; used only if apply_bulking=True


def load_solved_grid(
    n_clusters=K_CLUSTERS,
    d_break=D_BREAK,
    c1=C1,
    c2=C2,
    c3=C3,
    apply_bulking=False,
    bulking_factor=BULKING_FACTOR,
    random_state=RANDOM_STATE,
    allocation_metric="count",
):
    """
    Load the Zlatibor case by absolute path and run the full solve pipeline.

    Parameters
    ----------
    n_clusters : int
        Total number of KMeans clusters for cluster_transports (case uses 5).
    d_break, c1, c2, c3 : float
        Bilinear cost-function parameters (relative LP weights). Case defaults
        d_break=100, C1=0.03, C2=0.015, C3=5.
    apply_bulking : bool
        If True, SUM = FILL + CUT / bulking_factor (the submitted basis).
        Default False: SUM = FILL + CUT. The corrected GCM volumes balance
        without a factor; dividing cut by 1.25 would leave ~73,000 m^3 of fill
        to the dummy node.
    bulking_factor : float
        Cut-side divisor when apply_bulking is True (default 1.25).
    random_state : int
        KMeans random_state for reproducibility.
    allocation_metric : {'count', 'qtt'}
        Passed to cluster_transports.

    Returns
    -------
    tools.Grid
        A solved Grid with df_gridcell, df_pointvol, _dist_df, qtt,
        df_transports, df_transports_sorted, df_clusters (returned separately
        below as grid._df_clusters), and df_gridstep all populated.
    """
    grid = tools.Grid(GRID_NAME)

    # Do not rely on load_from_csv() relative paths. Read by absolute
    # path with pandas and assign directly to the Grid DataFrames.
    grid.df_gridcell = pd.read_csv(GRIDCELL_CSV)
    grid.df_pointvol = pd.read_csv(POINTVOL_CSV)

    # Volume basis. GCM stores CUT negative and FILL positive, both as geometric
    # volumes between the two surfaces. SUM > 0 => net fill cell (supply row in
    # calc_qtt's bookkeeping), SUM < 0 => net cut cell.
    if apply_bulking:
        grid.df_gridcell["SUM"] = (
            grid.df_gridcell["FILL"] + grid.df_gridcell["CUT"] / bulking_factor
        )
    else:
        grid.df_gridcell["SUM"] = grid.df_gridcell["FILL"] + grid.df_gridcell["CUT"]

    # --- Canonical solve pipeline -------------------------------------------
    grid.calc_dist()
    grid.calc_qtt(cost_func="bilinear", d_break=d_break, C1=c1, C2=c2, C3=c3)
    grid.build_transports()

    # cluster_transports has an advanced signature
    # (n_clusters, state, d_break=None, short_clusters=None,
    #  long_clusters=None, allocation_metric='count'). `state` is the KMeans
    # random_state and is REQUIRED (positional). Pass d_break so the
    # short/long split matches the bilinear break point.
    df_clusters = grid.cluster_transports(
        n_clusters,
        random_state,
        d_break=d_break,
        short_clusters=3,
        long_clusters=2,
        allocation_metric=allocation_metric,
    )
    grid._df_clusters = df_clusters  # convenience handle for callers

    grid.calc_gridstep()

    return grid


def summarize(grid):
    """Return a dict of the key verification numbers for the solved grid."""
    gc = grid.df_gridcell
    n_nonzero = int((gc["SUM"] != 0).sum())
    moved_volume = float(grid.df_transports["qtt"].sum())
    n_transports = int(len(grid.df_transports))
    n_clusters = int(grid.df_transports["cluster"].nunique())
    gridstep_valid = int(
        grid.df_gridstep[["Z_existing", "Z_design"]].notna().all(axis=1).sum()
    )
    return {
        "n_cells_total": int(len(gc)),
        "n_nonzero_cells": n_nonzero,
        "total_moved_volume_m3": moved_volume,
        "n_transports": n_transports,
        "n_clusters": n_clusters,
        "gridstep_cells_with_Z": gridstep_valid,
        "gridstep_total_cells": int(len(grid.df_gridstep)),
    }


if __name__ == "__main__":
    grid = load_solved_grid()
    s = summarize(grid)
    print("=" * 60)
    print("Zlatibor Airport case — solved grid summary")
    print("=" * 60)
    print(f"Grid name              : {grid.name}")
    print(f"Total grid cells       : {s['n_cells_total']}")
    print(f"Non-zero (SUM!=0) cells: {s['n_nonzero_cells']}")
    print(f"Total moved volume     : {s['total_moved_volume_m3']:.1f} m^3")
    print(f"Number of transports   : {s['n_transports']}")
    print(f"Number of clusters     : {s['n_clusters']}")
    print(f"d_break / C1 / C2 / C3 : {D_BREAK} / {C1} / {C2} / {C3}")
    print(
        f"Gridstep cells, both Z : {s['gridstep_cells_with_Z']} / "
        f"{s['gridstep_total_cells']}"
    )
    print("=" * 60)
    # Cluster-level breakdown
    df_clusters = grid._df_clusters
    print("Per-cluster summed qtt (m^3):")
    for i, row in df_clusters.iterrows():
        print(f"  cluster {i}: qtt={row['qtt']:.1f}")
    print("=" * 60)
    gc = grid.df_gridcell
    print(f"Input cut / fill       : {-gc['CUT'].sum():,.1f} / {gc['FILL'].sum():,.1f} m^3")
    # No moved-volume assertion yet: the manuscript number is fixed in P0.6-P0.7.
    assert s["n_clusters"] == K_CLUSTERS, "cluster count != 5"
    assert s["gridstep_cells_with_Z"] == s["gridstep_total_cells"], "missing corner elevations"
    print("OK: 5 clusters, both surfaces present in every cell.")
