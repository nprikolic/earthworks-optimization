"""
A7, A8: choice of k and package descriptors, on the frozen canonical solution
(C2 = 0.015, LP with tie-break).

The canonical clustering (tools.Grid.cluster_transports) splits the transports
at d0 = 100 m and runs KMeans separately on each regime, on the features
(fill x, fill y, cut x, cut y, haul distance), unscaled, one point per
transport (not volume-weighted), random_state 0 for short and 1 for long.
Because the two regimes are clustered independently, the (k_short, k_long)
sweep separates into one sweep per regime. This script reproduces that
clustering exactly (asserted for k = 3 + 2) and, for k = 1..K_MAX per regime:

  - connectivity: number of connected regions of each package's cut cells and
    of its fill cells on the 25 m grid, with 8-neighbour (queen) and
    4-neighbour (rook) adjacency;
  - coherence: volume-weighted haul-direction concentration R (mean resultant
    length of the unit cut->fill vectors; 1 = all hauls parallel) and the
    volume-weighted coefficient of variation of haul length;
  - silhouette of the KMeans partition in feature space (k >= 2);
  - stability: adjusted Rand index of seeds 1..N_SEEDS against seed 0;
  - A8 descriptors of the canonical packages.

    python analyses/a7_a8_k_rule.py   -> analyses/a7_a8_results.json
"""
import json
import os
import sys
import time

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from sklearn.cluster import KMeans
from sklearn.metrics import adjusted_rand_score, silhouette_score

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
import case_zlatibor as cz  # noqa: E402

FEATURES = ["start_x", "start_y", "end_x", "end_y", "distance"]
K_MAX = 8
N_SEEDS = 20
STEP = 25.0


def kmeans_labels(F, k, rs):
    if k == 1 or len(F) <= k:
        return np.zeros(len(F), dtype=int)
    return KMeans(n_clusters=k, random_state=rs, n_init="auto").fit_predict(F)


def n_regions(xy, queen=True):
    """Connected regions of a set of grid cells (unique cell centres)."""
    ij = np.unique(np.floor(np.asarray(xy) / STEP).astype(int), axis=0)  # centres sit at (i + 0.5) * STEP
    n = len(ij)
    if n <= 1:
        return n
    di = np.abs(ij[:, None, 0] - ij[None, :, 0])
    dj = np.abs(ij[:, None, 1] - ij[None, :, 1])
    adj = (np.maximum(di, dj) == 1) if queen else ((di + dj) == 1)
    r, c = np.nonzero(adj)
    return int(connected_components(coo_matrix((np.ones(len(r)), (r, c)), shape=(n, n)))[0])


def coherence(sub):
    w = sub["qtt"].to_numpy()
    v = np.c_[sub["start_x"] - sub["end_x"], sub["start_y"] - sub["end_y"]].astype(float)
    L = np.hypot(v[:, 0], v[:, 1])
    u = v / np.where(L > 0, L, 1)[:, None]
    R = float(np.hypot(*(w[:, None] * u).sum(0)) / w.sum())
    m = np.average(L, weights=w)
    cv = float(np.sqrt(np.average((L - m) ** 2, weights=w)) / m)
    return R, cv


def describe(sub):
    cut = sub[["end_x", "end_y"]].to_numpy()
    fill = sub[["start_x", "start_y"]].to_numpy()
    R, cv = coherence(sub)
    return {
        "n_transports": int(len(sub)),
        "volume_m3": float(sub["qtt"].sum()),
        "n_cut_cells": int(len(np.unique(cut, axis=0))),
        "n_fill_cells": int(len(np.unique(fill, axis=0))),
        "cut_regions_queen": n_regions(cut, True), "fill_regions_queen": n_regions(fill, True),
        "cut_regions_rook": n_regions(cut, False), "fill_regions_rook": n_regions(fill, False),
        "direction_R": R, "haul_cv": cv,
        "mean_haul_m": float(np.average(sub["distance"], weights=sub["qtt"])),
    }


def main():
    t0 = time.time()
    g = cz.load_solved_grid()
    T = g.df_transports.copy()
    d0 = cz.D_BREAK
    regimes = {"short": (T["distance"] <= d0, cz.RANDOM_STATE),
               "long": (T["distance"] > d0, cz.RANDOM_STATE + 1)}

    # reproduce the canonical 3 + 2 partition
    canon = T["cluster"].to_numpy()
    mine = np.empty(len(T), dtype=int)
    off = 0
    for name, k in (("short", 3), ("long", 2)):
        mask, rs = regimes[name]
        mine[mask.to_numpy()] = kmeans_labels(T.loc[mask, FEATURES].to_numpy(), k, rs) + off
        off += k
    assert adjusted_rand_score(canon, mine) == 1.0, "canonical clustering not reproduced"

    res = {"scope": {"C2": cz.C2, "d0": d0, "features": FEATURES, "k_max": K_MAX,
                     "n_seeds": N_SEEDS, "n_transports": int(len(T))},
           "sweep": {}}
    for name, (mask, rs) in regimes.items():
        sub_all = T.loc[mask].reset_index(drop=True)
        F = sub_all[FEATURES].to_numpy()
        rows = []
        for k in range(1, K_MAX + 1):
            lab = kmeans_labels(F, k, rs)
            pk = [describe(sub_all[lab == c]) for c in range(k)]
            ari = [adjusted_rand_score(lab, kmeans_labels(F, k, s))
                   for s in range(rs + 1, rs + 1 + N_SEEDS)] if k > 1 else [1.0]
            vol = np.array([p["volume_m3"] for p in pk])
            row = {
                "k": k,
                "disconnected_packages_queen": int(sum(p["cut_regions_queen"] > 1 or p["fill_regions_queen"] > 1 for p in pk)),
                "disconnected_packages_rook": int(sum(p["cut_regions_rook"] > 1 or p["fill_regions_rook"] > 1 for p in pk)),
                "extra_regions_queen": int(sum(p["cut_regions_queen"] + p["fill_regions_queen"] - 2 for p in pk)),
                "R_weighted": float(np.average([p["direction_R"] for p in pk], weights=vol)),
                "R_min": float(min(p["direction_R"] for p in pk)),
                "haul_cv_weighted": float(np.average([p["haul_cv"] for p in pk], weights=vol)),
                "silhouette": float(silhouette_score(F, lab)) if k > 1 else None,
                "ari_mean": float(np.mean(ari)), "ari_min": float(np.min(ari)),
                "smallest_package_m3": float(vol.min()),
                "packages": pk,
            }
            rows.append(row)
            print(f"{name:5s} k={k}  disconnected q/r {row['disconnected_packages_queen']}/{row['disconnected_packages_rook']}"
                  f"  extra regions {row['extra_regions_queen']:2d}  R {row['R_weighted']:.3f} (min {row['R_min']:.3f})"
                  f"  CV {row['haul_cv_weighted']:.3f}  sil {row['silhouette'] if row['silhouette'] is None else round(row['silhouette'], 3)}"
                  f"  ARI {row['ari_mean']:.3f} (min {row['ari_min']:.3f})  smallest {row['smallest_package_m3']:,.0f} m3")
        res["sweep"][name] = rows

    # A8: canonical packages
    canon_pk = {str(c + 1): describe(T[T["cluster"] == c]) for c in sorted(T["cluster"].unique())}
    res["canonical_packages"] = canon_pk
    for c, p in canon_pk.items():
        print(f"package {c}: {p['n_transports']} transports, {p['volume_m3']:,.0f} m3, "
              f"cut regions q/r {p['cut_regions_queen']}/{p['cut_regions_rook']}, "
              f"fill regions q/r {p['fill_regions_queen']}/{p['fill_regions_rook']}, "
              f"R {p['direction_R']:.3f}, CV {p['haul_cv']:.3f}")
    res["runtime_s"] = time.time() - t0
    out = os.path.join(HERE, "a7_a8_results.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print("written", out, f"({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    main()
