"""
Zlatibor at 12.5 m: where the sinks are. Source of the sentences on the
12.5 m grid in the caption of Table S5.4 (make_tables_s5.py reads the results
file).

Counting rule of the site model (dynamics.SiteModel.sinks: a sink is counted in
the cells of the works, the low points of the design surface are left out),
fill placed as hauled. For the 25 m case and the 12.5 m case:

  1. the adopted package order 3-4-2-5-1 under face advance, nearest neighbour
     without the test and row-major raster: states, sink-free states;
  2. every state with a sink is put in one of two groups:
       'fill'   every sink of the state is a fill cell below its design level,
                that is, a cell that still waits for its fill;
       'other'  at least one sink is not such a cell;
     and, within 'fill', the states in which every sink is also a sink of the
     existing ground (a natural hollow that waits for its fill);
  3. the sinks of the existing ground in the works: place, depth of the pond, fill;
  4. the packages of the two grids: distance between the centroids of their cut
     and of their fill;
  5. at 12.5 m, all 120 package orders under face advance: the best order and
     the number of orders free of sinks (skipped with --no-search).

Writes grid_12p5_causes_output.txt and grid_12p5_causes_results.json next to
this script.

    python analyses/review_checks/grid_12p5_causes.py [--no-search]
"""
import itertools
import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import case_zlatibor as cz  # noqa: E402
import S4_dynamics as dy  # noqa: E402
import grid_12p5_sinks as g12  # noqa: E402  (the solved 12.5 m case and its cache)

ORDER = (2, 3, 1, 4, 0)          # packages 3-4-2-5-1
EPS = 1e-6
FROZEN_25 = {"face": (195, 14), "nn": (127, None), "row": (163, None)}   # sink-free states, forced steps
RULES = (("face", "face advance"), ("nn", "nearest neighbour"), ("row", "row-major raster"))
_M = None
_lines = []


def say(text=""):
    print(text, flush=True)
    _lines.append(text)


def case(step):
    if step == 25.0:
        g = cz.load_solved_grid()
        return {"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep, "df_transports": g.df_transports}
    return g12.solved()


class Rec(dy.SiteModel):
    """Keeps, for every committed state, the counted sinks and which of them wait for their fill."""
    rec = None

    def commit(self, st, p, k, z):
        super().commit(st, p, k, z)
        if self.rec is not None:
            s = self.sinks(z)
            self.rec.append((s, s & (self.net > 0) & (z < self.z_design - EPS)))


def groups(M, rule):
    M.rec = []
    r = M.run(ORDER, rule)
    nat = M.raw_sinks(M.z_existing) & M.counted
    out = {"states": len(M.rec), "forced": int(r["forced"]) if rule == "face" else None,
           "with_sink": 0, "fill": 0, "other": 0, "fill_only_existing_hollow": 0,
           "other_sink_cell_states": 0, "other_sink_cell_states_in_net_cut_cells": 0}
    for s, waits in M.rec:
        if not s.any():
            continue
        out["with_sink"] += 1
        o = s & ~waits
        if o.any():
            out["other"] += 1
            out["other_sink_cell_states"] += int(o.sum())
            out["other_sink_cell_states_in_net_cut_cells"] += int((o & (M.net < 0)).sum())
        else:
            out["fill"] += 1
            out["fill_only_existing_hollow"] += int(not (s & ~nat).any())
    out["sink_free"] = out["states"] - out["with_sink"]
    assert out["states"] == r["n_states"] and out["sink_free"] == r["dry_states"]
    assert out["fill"] + out["other"] == out["with_sink"]
    M.rec = None
    return out


def centroids(dt):
    """Per package: volume-weighted centroid of the cut ends and of the fill ends of its hauls."""
    out = {}
    for p, sub in dt.groupby("cluster"):
        q = sub["qtt"].to_numpy(float)
        out[int(p)] = {"cut": (float((sub["end_x"] * q).sum() / q.sum()), float((sub["end_y"] * q).sum() / q.sum())),
                       "fill": (float((sub["start_x"] * q).sum() / q.sum()), float((sub["start_y"] * q).sum() / q.sum())),
                       "volume_m3": float(q.sum())}
    return out


def _init():
    global _M
    _M = dy.SiteModel(g12.solved(), step=12.5)


def _run(order):
    r = _M.run(order, "face")
    return {"order": [int(x) for x in order], "forced": int(r["forced"]), "states": int(r["n_states"]),
            "with_sink": int(r["n_states"] - r["dry_states"]), "travel_m": float(r["travel_m"] + r["transfer_m"])}


def main():
    t00 = time.time()
    res = {"date": "2026-12-15", "order": "-".join(str(p + 1) for p in ORDER),
           "counting_rule": "dynamics.SiteModel.sinks (cells of the works, design low points left out)", "grids": {}}
    cases = {}
    for step in (25.0, 12.5):
        P = case(step)
        cases[step] = P
        M = Rec(P, step=step)
        name = "%g" % step
        nat = np.flatnonzero(M.raw_sinks(M.z_existing) & M.counted)
        pond = M.pond_depth(M.z_existing)
        g = {"cells_in_works": int(M.works.sum()), "design_sinks_in_works": int((M.design_sinks & M.works).sum()),
             "existing_hollows_in_works": [{"X": float(M.X[c]), "Y": float(M.Y[c]), "pond_depth_m": float(pond[c]),
                                            "net_fill_m3": float(M.net[c])} for c in nat],
             "rules": {}}
        say("=== %s m: %d cells in the works; sinks of the existing ground in the works: %d %s" % (
            name, g["cells_in_works"], len(nat),
            "; ".join("X %.2f, Y %.2f, pond %.1f cm, net fill %.0f m3" % (h["X"], h["Y"], 100 * h["pond_depth_m"], h["net_fill_m3"])
                      for h in g["existing_hollows_in_works"])))
        for rule, label in RULES:
            o = groups(M, rule)
            g["rules"][rule] = o
            say("   %-17s sink-free %3d of %3d (%.1f%%)%s; with a sink %3d = %3d in which every sink is a fill cell that waits for its fill "
                "(%d of them: only a hollow of the existing ground) + %3d with another sink (%d of its %d sink cell-states in cells of net cut)" % (
                    label, o["sink_free"], o["states"], 100.0 * o["sink_free"] / o["states"],
                    "" if o["forced"] is None else ", forced %d" % o["forced"], o["with_sink"], o["fill"],
                    o["fill_only_existing_hollow"], o["other"], o["other_sink_cell_states_in_net_cut_cells"], o["other_sink_cell_states"]))
        if step == 25.0:
            for rule, (free, forced) in FROZEN_25.items():
                assert g["rules"][rule]["sink_free"] == free, (rule, g["rules"][rule]["sink_free"])
                assert forced is None or g["rules"][rule]["forced"] == forced
            say("   the 25 m runs reproduce the frozen numbers (195, 127 and 163 of 209; 14 forced)")
        res["grids"][name] = g

    c25, c12 = centroids(cases[25.0]["df_transports"]), centroids(cases[12.5]["df_transports"])
    res["packages"] = {}
    say("\npackages, 12.5 m against 25 m (same label): distance between the centroids of the cut / of the fill")
    for p in sorted(c25):
        d = {k: float(np.hypot(c25[p][k][0] - c12[p][k][0], c25[p][k][1] - c12[p][k][1])) for k in ("cut", "fill")}
        res["packages"][str(p + 1)] = {"cut_centroid_shift_m": d["cut"], "fill_centroid_shift_m": d["fill"],
                                       "volume_25_m3": c25[p]["volume_m3"], "volume_12p5_m3": c12[p]["volume_m3"]}
        say("   package %d: %.1f m / %.1f m; volume %.0f against %.0f m3" % (p + 1, d["cut"], d["fill"], c12[p]["volume_m3"], c25[p]["volume_m3"]))
    res["largest_centroid_shift_m"] = max(max(v["cut_centroid_shift_m"], v["fill_centroid_shift_m"]) for v in res["packages"].values())
    say("   largest shift %.1f m" % res["largest_centroid_shift_m"])

    if "--no-search" not in sys.argv:
        t0 = time.time()
        with Pool(min(12, os.cpu_count() or 1), initializer=_init) as pool:
            runs = pool.map(_run, list(itertools.permutations(range(5))))
        runs.sort(key=lambda r: (r["forced"], r["with_sink"], r["travel_m"], r["order"]))   # as SiteModel.best_package_order
        b = runs[0]
        res["search_12p5"] = {"best_order": "-".join(str(p + 1) for p in b["order"]), "forced": b["forced"],
                              "sink_free": b["states"] - b["with_sink"], "states": b["states"],
                              "orders_free_of_sinks": sum(1 for r in runs if r["with_sink"] == 0),
                              "with_sink_min_median_max": [min(r["with_sink"] for r in runs), float(np.median([r["with_sink"] for r in runs])),
                                                           max(r["with_sink"] for r in runs)],
                              "runtime_s": time.time() - t0}
        s = res["search_12p5"]
        say("\n12.5 m, all 120 package orders under face advance: best %s (forced %d, sink-free %d of %d); orders free of sinks %d; "
            "states with a sink over the orders: least %d, median %g, most %d (%.0f s)" % (
                s["best_order"], s["forced"], s["sink_free"], s["states"], s["orders_free_of_sinks"], *s["with_sink_min_median_max"], s["runtime_s"]))
        f = res["grids"]["12.5"]["rules"]["face"]
        assert s["best_order"] == res["order"] and s["sink_free"] == f["sink_free"] and s["forced"] == f["forced"]
        say("   the best order is the adopted one, and the search gives the same counts as the run above")

    res["runtime_s"] = time.time() - t00
    with open(os.path.join(HERE, "grid_12p5_causes_results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    say("\nwritten grid_12p5_causes_results.json (%.0f s)" % res["runtime_s"])
    with open(os.path.join(HERE, "grid_12p5_causes_output.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(_lines) + "\n")


if __name__ == "__main__":
    main()
