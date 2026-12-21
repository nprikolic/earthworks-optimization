"""
A10: LP size and solve time against problem size.

Problems:
  - Zlatibor at 75, 50 and 25 m (aggregation as in a9_resolution.py);
  - synthetic enlargements of the 25 m grid: the corrected 51 x 14 window
    copied side by side (nx x ny tiles, translated by the window size), so
    the cell volumes are the real ones and only the problem size grows.
    Tiles: 2x1, 2x2, 3x2, 4x2.
Solver: canonical Grid.calc_qtt (bipartite fill x cut, sparse, HiGHS through
scipy.optimize.linprog, with the tie-break re-solve), frozen weighting.
Each problem is solved N_REP times; the median times are reported. The dense
submitted formulation (all cells x all cells) is timed at 75 and 50 m only;
at 25 m its dense constraint array would take about 5.8 GB.

Run alone (no other heavy process), so the times mean something:

    python analyses/a10_scalability.py   -> analyses/a10_results.json
"""
import json
import os
import platform
import sys
import time

import numpy as np
import pandas as pd
import scipy
import sklearn

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import case_zlatibor as cz  # noqa: E402
import S3_tools as tools  # noqa: E402
from a9_resolution import coarse_grid  # noqa: E402

N_REP = 3
TILES = [(2, 1), (2, 2), (3, 2), (4, 2)]
OUT = os.path.join(HERE, "a10_results.json")


def tiled(gc, nx, ny, wx, wy):
    parts = []
    for i in range(nx):
        for j in range(ny):
            t = gc[["X", "Y", "FILL", "CUT", "SUM"]].copy()
            t["X"] += i * wx
            t["Y"] += j * wy
            parts.append(t)
    return pd.concat(parts, ignore_index=True)


def time_lp(df, method="bipartite"):
    rows = []
    for _ in range(N_REP):
        g = tools.Grid("scal")
        g.df_gridcell = df.reset_index(drop=True)
        t0 = time.perf_counter()
        g.calc_dist()
        t1 = time.perf_counter()
        g.calc_qtt(cost_func="bilinear", method=method, d_break=cz.D_BREAK,
                   C1=cz.C1, C2=cz.C2, C3=cz.C3)
        t2 = time.perf_counter()
        info = dict(getattr(g, "lp_info", {}) or {})
        info.update(time_dist_s=t1 - t0, time_total_s=t2 - t0)
        rows.append(info)
    med = {k: float(np.median([r[k] for r in rows])) for k in rows[0]
           if isinstance(rows[0][k], (int, float)) and k.startswith("time")}
    out = {k: v for k, v in rows[0].items() if not k.startswith("time")}
    out.update(med)
    out["n_cells"] = int(len(df))
    out["n_active"] = int((df["SUM"] != 0).sum())
    return out


def main():
    t0 = time.time()
    g25 = cz.load_solved_grid()
    gc25, gs25 = g25.df_gridcell, g25.df_gridstep
    wx = 25.0 * gc25["X"].nunique()
    wy = 25.0 * gc25["Y"].nunique()
    res = {"hardware": {"cpu": platform.processor(), "os": platform.platform(),
                        "logical_cpus": os.cpu_count()},
           "versions": {"python": platform.python_version(), "numpy": np.__version__,
                        "scipy": scipy.__version__, "pandas": pd.__version__,
                        "sklearn": sklearn.__version__},
           "n_rep": N_REP, "runs": []}
    problems = []
    for f in (3, 2):
        a = coarse_grid(gc25, gs25, f)
        problems.append((f"Zlatibor {25 * f} m", a[["X", "Y", "FILL", "CUT", "SUM"]], True))
    # dense at 25 m is not run: its constraint matrix is built as a dense array of
    # 2n x n^2 = 1,430 x 511,225 floats (about 5.8 GB)
    problems.append(("Zlatibor 25 m", gc25[["X", "Y", "FILL", "CUT", "SUM"]], False))
    for nx, ny in TILES:
        problems.append((f"25 m, {nx}x{ny} tiles", tiled(gc25, nx, ny, wx, wy), False))

    for name, df, dense in problems:
        r = time_lp(df)
        r["problem"] = name
        line = (f"{name:22s} cells {r['n_cells']:5d} active {r['n_active']:5d} fill x cut "
                f"{r['n_fill']} x {r['n_cut']}  vars {r['n_variables']:8,d}  cons {r['n_constraints']:5d}  "
                f"LP {r['time_lp_s']:7.2f} s  tie-break {r['time_tiebreak_s']:7.2f} s  "
                f"total {r['time_total_s']:7.2f} s")
        if dense:
            rd = time_lp(df, method="dense")
            r["dense"] = {k: v for k, v in rd.items() if k.startswith("time") or k.startswith("n_")}
            line += f"  | dense total {rd['time_total_s']:7.2f} s"
        res["runs"].append(r)
        print(line + f"  ({time.time() - t0:.0f} s)", flush=True)
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=2)
    print("written", OUT)


if __name__ == "__main__":
    main()
