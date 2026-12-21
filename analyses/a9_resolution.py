"""
A9: grid resolution 25 / 50 / 75 m on allocation, packages and sequencing
(by aggregation of the corrected 25 m export).

Aggregation: the 25 m cells are grouped into 2x2 (50 m) or 3x3 (75 m) blocks
by floor(centre / block); FILL, CUT and SUM are summed (so cut and fill inside
one block net out), both surface elevations are the mean of the member cells.
Unlike baselines.scaling_study, the block is placed at its REGULAR block centre
((i + 0.5) * block), not at the mean of its member cells, because the site
model needs a regular grid for its neighbour test. The window (51 x 14 cells)
is not a multiple of 2 or 3 cells, so the last block column/row is partial;
its centre is the regular centre all the same. The allocation numbers here
therefore differ slightly from the frozen resolution numbers (which use mean
centres); both are reported.

For each resolution: LP (canonical: bipartite, tie-break, frozen weighting),
transports, k = 3 short + 2 long, then the best of the 120 package orders
under face advance, and nearest neighbour / row-major on that order.

    python analyses/a9_resolution.py   -> analyses/a9_results.json
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
import case_zlatibor as cz  # noqa: E402
import S4_dynamics as dy  # noqa: E402
import S3_tools as tools  # noqa: E402

OUT = os.path.join(HERE, "a9_results.json")


def coarse_grid(gc25, gs25, factor, base=25.0):
    B = base * factor
    df = gc25[["X", "Y", "FILL", "CUT", "SUM"]].copy()
    df["Z_existing"] = gs25["Z_existing"].to_numpy()
    df["Z_design"] = gs25["Z_design"].to_numpy()
    df["bx"] = np.floor(df["X"] / B).astype(int)
    df["by"] = np.floor(df["Y"] / B).astype(int)
    a = (df.groupby(["bx", "by"])
         .agg(FILL=("FILL", "sum"), CUT=("CUT", "sum"), SUM=("SUM", "sum"),
              Z_existing=("Z_existing", "mean"), Z_design=("Z_design", "mean"),
              n_fine=("X", "size"))
         .reset_index())
    a["X"] = (a["bx"] + 0.5) * B
    a["Y"] = (a["by"] + 0.5) * B
    a = a.sort_values(["X", "Y"]).reset_index(drop=True)
    return a


def solve(a, factor):
    g = tools.Grid(f"zlat-{25 * factor}m")
    g.df_gridcell = a[["X", "Y", "FILL", "CUT", "SUM"]].copy()
    g.calc_dist()
    t0 = time.perf_counter()
    g.calc_qtt(cost_func="bilinear", d_break=cz.D_BREAK, C1=cz.C1, C2=cz.C2, C3=cz.C3)
    t_lp = time.perf_counter() - t0
    g.build_transports()
    g.cluster_transports(cz.K_CLUSTERS, cz.RANDOM_STATE, d_break=cz.D_BREAK,
                         short_clusters=3, long_clusters=2)
    g.df_gridstep = a[["X", "Y", "Z_existing", "Z_design"]].copy()
    return g, t_lp


def main():
    t0 = time.time()
    g25 = cz.load_solved_grid()
    gc25, gs25 = g25.df_gridcell, g25.df_gridstep
    res = {"scope": {"aggregation": "sum of FILL/CUT/SUM, mean elevations, regular block centres",
                     "C2": cz.C2, "k": "3 short + 2 long"}, "resolutions": {}}
    for factor in (1, 2, 3):
        B = 25.0 * factor
        a = coarse_grid(gc25, gs25, factor)
        g, t_lp = solve(a, factor)
        dt = g.df_transports
        q, d = dt["qtt"].to_numpy(float), dt["distance"].to_numpy(float)
        M = dy.SiteModel({"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep,
                          "df_transports": dt}, step=B)
        runs = M.best_package_order("face")
        best = runs[0]
        dirty = np.array([r["n_states"] - r["dry_states"] for r in runs])
        ctrl = {rule: M.run(best["order"], rule) for rule in ("nn", "row")}
        if factor == 1:
            assert (round(best["travel_m"]), best["forced"], best["dry_states"]) == (6777, 14, 195), \
                "25 m run does not reproduce the frozen sequencing"
        r = {
            "block_m": B, "n_cells": int(len(a)), "n_active": int((a["SUM"] != 0).sum()),
            "n_cut_cells": int((a["SUM"] < 0).sum()), "n_fill_cells": int((a["SUM"] > 0).sum()),
            "partial_blocks": int((a["n_fine"] < factor ** 2).sum()),
            "moved_volume_m3": float(q.sum()), "haul_volume_m3m": float((q * d).sum()),
            "mean_haul_m": float((q * d).sum() / q.sum()), "n_transports": int(len(dt)),
            "lp": {k: v for k, v in g.lp_info.items() if isinstance(v, (int, float, str))},
            "lp_time_s": t_lp,
            "packages": [{"volume_m3": float(dt.loc[dt.cluster == c, "qtt"].sum()),
                          "n_transports": int((dt.cluster == c).sum()),
                          "n_cut_cells": int(len(M.pkg[c]["cells"]))}
                         for c in sorted(dt.cluster.unique())],
            "sequencing": {
                "best_order": "-".join(str(x + 1) for x in best["order"]),
                "face": {"travel_m": best["travel_m"], "forced": best["forced"],
                         "sink_free": best["dry_states"], "n_states": best["n_states"]},
                "nn": {"travel_m": ctrl["nn"]["travel_m"], "sink_free": ctrl["nn"]["dry_states"]},
                "row": {"travel_m": ctrl["row"]["travel_m"], "sink_free": ctrl["row"]["dry_states"]},
                "n_orders_sink_free": int((dirty == 0).sum()),
                "median_states_with_sink": float(np.median(dirty)),
                "sinks_existing": best["sinks_existing"], "sinks_design": best["sinks_design"]},
        }
        res["resolutions"][f"{B:g} m"] = r
        s = r["sequencing"]
        print(f"{B:4.0f} m: {r['n_cells']} cells ({r['partial_blocks']} partial), active {r['n_active']}, "
              f"moved {r['moved_volume_m3']:,.0f} m3, {r['n_transports']} transports, mean haul {r['mean_haul_m']:.1f} m, "
              f"LP {t_lp:.2f} s | packages " + ", ".join(f"{p['volume_m3']:,.0f}" for p in r["packages"]) +
              f" | best {s['best_order']}: face {s['face']['travel_m']:.0f} m, forced {s['face']['forced']}, "
              f"sink-free {s['face']['sink_free']}/{s['face']['n_states']}; nn {s['nn']['travel_m']:.0f} m "
              f"{s['nn']['sink_free']}; row {s['row']['travel_m']:.0f} m {s['row']['sink_free']}; "
              f"orders sink-free {s['n_orders_sink_free']}/120; sinks existing/design "
              f"{s['sinks_existing']}/{s['sinks_design']}  ({time.time() - t0:.0f} s)", flush=True)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
    print("written", OUT)


if __name__ == "__main__":
    main()
