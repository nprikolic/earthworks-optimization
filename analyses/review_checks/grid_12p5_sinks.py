"""
Zlatibor at 12.5 m: the plain run has a sink in every state because the
existing terrain and the design surface themselves hold sinks
at this resolution (6 and 7 cells). This script

  1. lists those cells: how far below the lowest orthogonal neighbour, whether a
     diagonal neighbour is lower, depth of the closed depression, earthwork;
  2. repeats the search over the 120 package orders with a sink counted only
     (a) where the design surface has none and
     (b) where neither the design surface nor the existing terrain has one,
     i.e. only the ponding that the order of work adds.

Writes grid_12p5_sinks_results.json and a cache of the solved case next to this
script.

    python analyses/review_checks/grid_12p5_sinks.py
"""
import itertools
import json
import os
import pickle
import sys
import time
from multiprocessing import Pool

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, ROOT)
import S4_dynamics as dy  # noqa: E402

STEP = 12.5
NAME = "zlat5-dedup-12.5m-102x28"
CACHE = os.path.join(HERE, "grid_12p5_solved.pkl")
_M = None


class Masked(dy.SiteModel):
    """Site model in which the cells of `mode` never count as sinks:
    'design' = sinks of the design surface; 'both' = also those of the existing terrain."""

    def __init__(self, P, mode, step=STEP):
        self.mask = None
        super().__init__(P, step=step)
        d, e = super().raw_sinks(self.z_design), super().raw_sinks(self.z_existing)
        self.mask = {"none": np.zeros(self.n, bool), "design": d, "both": d | e}[mode]

    def sinks(self, z):
        s = super().raw_sinks(z)
        return s if self.mask is None else s & ~self.mask


def solved():
    if os.path.exists(CACHE):
        with open(CACHE, "rb") as f:
            return pickle.load(f)
    import case_zlatibor as cz
    import S3_tools as tools
    g = tools.Grid(NAME)
    g.df_gridcell = pd.read_csv(os.path.join(HERE, NAME + "_gridcell.csv"))
    g.df_pointvol = pd.read_csv(os.path.join(HERE, NAME + "_pointvol.csv"))
    g.df_gridcell["SUM"] = g.df_gridcell["FILL"] + g.df_gridcell["CUT"]
    g.calc_dist()
    g.calc_qtt(cost_func="bilinear", d_break=cz.D_BREAK, C1=cz.C1, C2=cz.C2, C3=cz.C3)
    g.build_transports()
    g.cluster_transports(cz.K_CLUSTERS, cz.RANDOM_STATE, d_break=cz.D_BREAK, short_clusters=3, long_clusters=2)
    g.calc_gridstep()
    P = {"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep, "df_transports": g.df_transports}
    with open(CACHE, "wb") as f:
        pickle.dump(P, f)
    return P


def _init(mode):
    global _M
    _M = Masked(solved(), mode)


def _run(order):
    r = _M.run(order, "face")
    return (order, r["forced"], r["n_states"], r["dry_states"], r["travel_m"], r["transfer_m"],
            {int(p): (v["forced"], v["dry_states"], v["n_steps"]) for p, v in r["packages"].items()})


def describe(M, z, tag, other):
    s = np.flatnonzero(dy.SiteModel.raw_sinks(M, z))
    pond = M.pond_depth(z)
    X, Y = M.X, M.Y
    key = lambda x, y: (round(float(x), 3), round(float(y), 3))
    rows = []
    for i in s:
        zn = z[M.nbr[i]]
        diag = [M.row.get(key(X[i] + dx, Y[i] + dy), -1) for dx in (-STEP, STEP) for dy in (-STEP, STEP)]
        zd = np.array([z[j] for j in diag if j >= 0])
        rows.append({"X": float(X[i]), "Y": float(Y[i]), "z": float(z[i]),
                     "below_lowest_orthogonal_m": float(zn.min() - z[i]),
                     "diagonal_lower": bool((zd < z[i] - 1e-9).any()),
                     "pond_depth_m": float(pond[i]), "net_m3": float(M.net[i]),
                     "sink_on_" + other: bool(dy.SiteModel.raw_sinks(M, M.z_existing if other == "existing" else M.z_design)[i])})
    print(f"\n{tag}: {len(s)} sink cells; ponded cells (depth > 1 mm) {int((pond > 1e-3).sum())}, "
          f"deepest pond {pond.max():.3f} m, ponded volume {float(pond.sum() * STEP * STEP):.0f} m3")
    for r in rows:
        print("   X %7.2f Y %6.2f  z %8.3f  lowest orthogonal neighbour %+.3f m  diagonal lower: %-5s  pond %.3f m  net %+8.1f m3  also sink on %s: %s" % (
            r["X"], r["Y"], r["z"], r["below_lowest_orthogonal_m"], r["diagonal_lower"], r["pond_depth_m"], r["net_m3"], other,
            r["sink_on_" + other]))
    return rows


def main():
    t0 = time.time()
    P = solved()
    M = Masked(P, "none")
    res = {"existing": describe(M, M.z_existing, "existing terrain", "design"),
           "design": describe(M, M.z_design, "design surface", "existing")}
    # the same count with eight neighbours
    for tag, z in (("existing", M.z_existing), ("design", M.z_design)):
        s4 = dy.SiteModel.raw_sinks(M, z)
        n8 = sum(1 for r in res[tag] if not r["diagonal_lower"])
        print(f"   {tag}: {int(s4.sum())} sinks with four neighbours, {n8} of them with no lower diagonal neighbour either")

    key = lambda r: (r[1], r[2] - r[3], r[4] + r[5], r[0])
    for mode in ("design", "both"):
        t1 = time.time()
        Mm = Masked(P, mode)
        perms = list(itertools.permutations(Mm.packages))
        with Pool(12, initializer=_init, initargs=(mode,)) as pool:
            runs = pool.map(_run, perms, chunksize=1)
        runs.sort(key=key)
        b = runs[0]
        dirty = np.array([r[2] - r[3] for r in runs])
        ctrl = {rule: Mm.run(b[0], rule) for rule in ("nn", "row")}
        res["count_excluding_" + mode] = {
            "cells_excluded": int(Mm.mask.sum()),
            "best_order": "-".join(str(x + 1) for x in b[0]), "forced": b[1], "sink_free": b[3], "n_states": b[2],
            "travel_m": b[4], "transfer_m": b[5],
            "per_package_forced_sinkfree_steps": {str(p + 1): v for p, v in b[6].items()},
            "nn": {"sink_free": ctrl["nn"]["dry_states"], "travel_m": ctrl["nn"]["travel_m"]},
            "row": {"sink_free": ctrl["row"]["dry_states"], "travel_m": ctrl["row"]["travel_m"]},
            "n_orders_sink_free": int((dirty == 0).sum()), "median_states_with_sink": float(np.median(dirty)),
            "ten_best_orders": [{"order": "-".join(str(x + 1) for x in r[0]), "forced": r[1],
                                 "states_with_sink": r[2] - r[3]} for r in runs[:10]]}
        print(f"\nsinks of the {'design surface' if mode == 'design' else 'design surface and the existing terrain'} not counted "
              f"({int(Mm.mask.sum())} cells): best {'-'.join(str(x + 1) for x in b[0])}: forced {b[1]}, sink-free {b[3]} of {b[2]} "
              f"({100 * b[3] / b[2]:.1f}%), travel {b[4]:.0f} m + {b[5]:.0f} m; nearest neighbour {ctrl['nn']['dry_states']} "
              f"({ctrl['nn']['travel_m']:.0f} m); row-major {ctrl['row']['dry_states']} ({ctrl['row']['travel_m']:.0f} m); "
              f"orders free of sinks {int((dirty == 0).sum())}; median order {np.median(dirty):.1f} states with a sink ({time.time() - t1:.0f} s)")
        print("   per package (forced, sink-free, steps):", {str(p + 1): v for p, v in b[6].items()})
        print("   ten best orders:", "; ".join(f"{'-'.join(str(x + 1) for x in r[0])} {r[1]}/{r[2] - r[3]}" for r in runs[:10]), flush=True)
    res["runtime_s"] = time.time() - t0
    with open(os.path.join(HERE, "grid_12p5_sinks_results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print(f"\nwritten grid_12p5_sinks_results.json ({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    main()
