"""
A1, A2, A4: sequencing rules, ablation and a travel reference, on the frozen
canonical solution.

Scope:
  - frozen solution (C2 = 0.015), all five packages, one staged whole-site run
    from existing to design, fill as hauled, adopted package order 3-4-2-5-1;
  - A1: serpentine and Hilbert as fixed orders inside each package (the
    submitted functions, lifts banded on the existing surface, default lift
    count), beside face advance, nearest neighbour, row-major, random;
  - A2: (iii) drainage test with a random choice among the passing cells,
    (iv) face advance from a random first cell, 50 seeds each;
  - A4: shortest open path per package by multi-start 2-opt + Or-opt, ignoring
    drainage; travel gap of face advance and nearest neighbour; the path
    replayed through the site model to count sink states.

    python analyses/a1_a2_a4_sequencing.py   -> analyses/a1_a2_a4_results.json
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

ADOPTED = (2, 3, 1, 4, 0)  # 3-4-2-5-1, 0-based
N_SEEDS = 50


class Model(dy.SiteModel):
    """SiteModel with the extra rules of this analysis. Existing rules are
    delegated unchanged to dynamics.SiteModel.order_package."""

    fixed_orders = {}  # rule -> {package: local order}

    def order_package(self, st, p, rule, rng=None):
        if rule in self.fixed_orders:
            fixed = list(self.fixed_orders[rule][p])
            sink_counts = []
            for k in fixed:
                z = self.after(st, p, k)
                self.commit(st, p, k, z)
                sink_counts.append(int(self.sinks(z).sum()))
            return np.array(fixed, dtype=int), 0, sink_counts
        if rule not in ("face_randchoice", "face_randseed"):
            return super().order_package(st, p, rule, rng=rng)

        cells = self.pkg[p]["cells"]
        X, Y = self.X[cells], self.Y[cells]
        remaining = set(range(len(cells)))
        seq, sink_counts, n_forced, cur = [], [], 0, None
        while remaining:
            cands = sorted(remaining)
            trial = {k: self.after(st, p, k) for k in cands}
            ns = {k: int(self.sinks(trial[k]).sum()) for k in cands}
            best_n = min(ns.values())
            if best_n > 0:
                n_forced += 1
            cands = [k for k in cands if ns[k] == best_n]
            if rule == "face_randchoice" or cur is None:
                # (iii) any passing cell at random; (iv) random first cell
                nxt = int(rng.choice(cands))
            else:
                nxt = min(cands, key=lambda k: (round(np.hypot(X[k] - X[cur], Y[k] - Y[cur]), 6),
                                                self.z_after_cut(st, p, k), X[k], Y[k]))
            self.commit(st, p, nxt, trial[nxt])
            sink_counts.append(int(self.sinks(trial[nxt]).sum()))
            seq.append(nxt)
            remaining.discard(nxt)
            cur = nxt
        return np.array(seq, dtype=int), n_forced, sink_counts


# ---- shortest open path (A4) --------------------------------------------------
def path_len(D, tour):
    return float(D[tour[:-1], tour[1:]].sum())


def two_opt_or_opt(D, tour):
    """Local search on an open path: 2-opt (segment reversal, including the
    ends) and Or-opt (move a segment of 1-3 cells, either direction)."""
    tour = list(tour)
    n = len(tour)
    improved = True
    while improved:
        improved = False
        # 2-opt on an open path: reverse tour[i:j+1]
        for i in range(0, n - 1):
            for j in range(i + 1, n):
                a = tour[i - 1] if i > 0 else None
                b, c = tour[i], tour[j]
                d = tour[j + 1] if j < n - 1 else None
                old = (D[a, b] if a is not None else 0) + (D[c, d] if d is not None else 0)
                new = (D[a, c] if a is not None else 0) + (D[b, d] if d is not None else 0)
                if new < old - 1e-9:
                    tour[i:j + 1] = tour[i:j + 1][::-1]
                    improved = True
        # Or-opt
        for L in (1, 2, 3):
            i = 0
            while i + L <= n:
                seg = tour[i:i + L]
                rest = tour[:i] + tour[i + L:]
                base = path_len(D, tour)
                best = (base - 1e-9, None)
                for pos in range(len(rest) + 1):
                    for s in (seg, seg[::-1]):
                        cand = rest[:pos] + s + rest[pos:]
                        v = path_len(D, cand)
                        if v < best[0]:
                            best = (v, cand)
                if best[1] is not None and best[1] != tour:
                    tour = best[1]
                    improved = True
                i += 1
    return tour


def shortest_open_path(xy):
    n = len(xy)
    D = np.hypot(xy[:, None, 0] - xy[None, :, 0], xy[:, None, 1] - xy[None, :, 1])
    best = None
    for s in range(n):  # nearest-neighbour start from every cell
        tour, left = [s], set(range(n)) - {s}
        while left:
            nx = min(left, key=lambda k: (D[tour[-1], k], k))
            tour.append(nx)
            left.discard(nx)
        tour = two_opt_or_opt(D, tour)
        v = path_len(D, tour)
        if best is None or v < best[0] - 1e-9:
            best = (v, tour)
    return best


def summary(r):
    return {"travel_m": r["travel_m"], "transfer_m": r["transfer_m"],
            "forced": r["forced"], "sink_free_states": r["dry_states"],
            "n_states": r["n_states"],
            "per_package": {str(p + 1): {"travel_m": v["travel_m"], "forced": v["forced"],
                                         "sink_free": v["dry_states"], "n_steps": v["n_steps"]}
                            for p, v in r["packages"].items()}}


def spread(rs):
    out = {}
    for key in ("travel_m", "transfer_m", "forced", "dry_states"):
        v = np.array([r[key] for r in rs], dtype=float)
        out[key] = {"mean": float(v.mean()), "min": float(v.min()), "max": float(v.max())}
    return out


def main():
    t0 = time.time()
    g = cz.load_solved_grid()
    M = Model({"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep,
               "df_transports": g.df_transports})
    res = {"scope": {"package_order": "3-4-2-5-1", "fill_rule": dy.FILL_RULE,
                     "C2": cz.C2, "n_seeds": N_SEEDS}}

    # fixed orders: serpentine, Hilbert (existing-surface lifts), 2-opt path
    fixed = {"serpentine": {}, "hilbert": {}, "shortest_path": {}}
    sp_info = {}
    for p in M.packages:
        cells = M.pkg[p]["cells"]
        df = pd.DataFrame({"X": M.X[cells], "Y": M.Y[cells], "Z": M.z_existing[cells]})
        fixed["serpentine"][p] = dy.serpentine_order_3d(df)[0]
        fixed["hilbert"][p] = dy.hilbert_order_3d(df)[0]
        for r in ("serpentine", "hilbert"):
            assert sorted(fixed[r][p]) == list(range(len(cells))), (r, p)
        L, tour = shortest_open_path(np.c_[M.X[cells], M.Y[cells]])
        # traverse from the end that is lower on the design surface (daylight end)
        if M.z_design[cells[tour[-1]]] < M.z_design[cells[tour[0]]]:
            tour = tour[::-1]
        fixed["shortest_path"][p] = np.array(tour)
        sp_info[str(p + 1)] = {"travel_m": L, "n_cells": len(cells)}
        print(f"package {p + 1}: {len(cells)} cells, shortest open path {L:.1f} m")
    Model.fixed_orders = fixed

    runs = {}
    for rule in ("face", "nn", "row", "serpentine", "hilbert", "shortest_path"):
        r = M.run(ADOPTED, rule)
        assert r["cut_complete"], rule
        runs[rule] = summary(r)
        runs[rule].update(max_gap_to_design_m=r["max_gap_to_design_m"], borrow_m3=r["borrow_m3"])
        if rule == "face":  # must reproduce the frozen adopted run
            assert (round(r["travel_m"]), r["forced"], r["dry_states"]) == (6777, 14, 195),                 (r["travel_m"], r["forced"], r["dry_states"])
        print(f"{rule:15s} travel {r['travel_m']:8.1f}  transfer {r['transfer_m']:7.1f}  "
              f"forced {r['forced']:2d}  sink-free {r['dry_states']}/{r['n_states']}")

    seeded = {}
    for rule in ("random", "face_randchoice", "face_randseed"):
        rs = [M.run(ADOPTED, rule, seed=s) for s in range(N_SEEDS)]
        seeded[rule] = spread(rs)
        sp = seeded[rule]
        print(f"{rule:15s} travel {sp['travel_m']['mean']:8.1f} [{sp['travel_m']['min']:.0f}-{sp['travel_m']['max']:.0f}]  "
              f"forced {sp['forced']['mean']:.1f} [{sp['forced']['min']:.0f}-{sp['forced']['max']:.0f}]  "
              f"sink-free {sp['dry_states']['mean']:.1f} [{sp['dry_states']['min']:.0f}-{sp['dry_states']['max']:.0f}]"
              f"  ({time.time() - t0:.0f} s)")

    # A4 gaps, per package and total (within-package travel only)
    sp_tot = sum(v["travel_m"] for v in sp_info.values())
    gaps = {}
    for rule in ("face", "nn", "row", "serpentine", "hilbert"):
        per = {k: 100 * (runs[rule]["per_package"][k]["travel_m"] / sp_info[k]["travel_m"] - 1)
               for k in sp_info}
        gaps[rule] = {"total_pct": 100 * (runs[rule]["travel_m"] / sp_tot - 1), "per_package_pct": per}
        print(f"gap {rule:11s} {gaps[rule]['total_pct']:6.1f}%  " +
              "  ".join(f"p{k} {v:5.1f}%" for k, v in per.items()))

    res.update(fixed_rules=runs, seeded_rules=seeded,
               shortest_path={"per_package": sp_info, "total_m": sp_tot,
                              "method": "multi-start nearest neighbour + 2-opt + Or-opt, open path, ignores drainage; replay from the end lower on the design surface"},
               travel_gap_vs_shortest=gaps, runtime_s=time.time() - t0)
    out = os.path.join(HERE, "a1_a2_a4_results.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print("written", out, f"({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    main()
