"""
A5, A6: allocation ablation and haul-weighting sensitivity, on the corrected
volumes (no bulking, bipartite LP with tie-break, k = 3 short + 2 long,
random_state 0).

A5  (i) pure-distance weighting (cost = d) against the two-regime weighting;
    (ii) clustering with and without the d0 split, on the canonical allocation
         (without the split: one KMeans, k = 5, over all 331 transports).
A6  one-at-a-time sweeps around the frozen parameters (d0 = 100, C1 = 0.03,
    C2 = 0.015, C3 = 5): d0, C2, C3. C1 stays fixed because only the ratios
    matter for the allocation. For every variant: haul-volume, mean haul,
    share of volume within 100 m, volume on the same cut-fill pairs as the
    canonical allocation, and package stability (adjusted Rand index of the
    cut-cell and fill-cell package labels against the canonical packages;
    a cell takes the package that moves most of its volume).
    With --sequencing, also the best of the 120 package orders under face
    advance for every variant (about 7 min each, run in the background).

    python analyses/a5_a6_weighting.py [--sequencing]  -> analyses/a5_a6_results.json
"""
import json
import os
import sys
import time

import numpy as np
from sklearn.cluster import KMeans
from sklearn.metrics import adjusted_rand_score

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import case_zlatibor as cz  # noqa: E402
import S4_dynamics as dy  # noqa: E402
from a7_a8_k_rule import FEATURES, coherence, n_regions  # noqa: E402

BASE = dict(d_break=cz.D_BREAK, c1=cz.C1, c2=cz.C2, c3=cz.C3)
VARIANTS = [("canonical", {})]
VARIANTS += [("pure distance (cost = d)", dict(c1=1.0, c2=1.0, c3=0.0))]
VARIANTS += [(f"d0 = {v:g}", dict(d_break=v)) for v in (50, 75, 125, 150, 200)]
VARIANTS += [(f"C2 = {v:g}", dict(c2=v)) for v in (0.005, 0.01, 0.02, 0.03, 0.05)]
VARIANTS += [(f"C3 = {v:g}", dict(c3=v)) for v in (0, 1, 2.5, 10, 20)]
OUT = os.path.join(HERE, "a5_a6_results.json")


def cell_labels(dt, xcol, ycol):
    """cell (x, y) -> package moving most of its volume."""
    v = dt.groupby([xcol, ycol, "cluster"])["qtt"].sum().reset_index()
    v = v.sort_values("qtt", ascending=False).drop_duplicates([xcol, ycol])
    return {(round(a, 3), round(b, 3)): int(c) for a, b, c in zip(v[xcol], v[ycol], v["cluster"])}


def ari_cells(base, var):
    keys = sorted(set(base) & set(var))
    return float(adjusted_rand_score([base[k] for k in keys], [var[k] for k in keys])), len(keys)


def allocation_metrics(g, base=None):
    dt = g.df_transports
    q, d = dt["qtt"].to_numpy(float), dt["distance"].to_numpy(float)
    m = {"haul_volume_m3m": float((q * d).sum()), "mean_haul_m": float((q * d).sum() / q.sum()),
         "max_haul_m": float(d.max()), "n_transports": int(len(dt)),
         "share_le_100m_pct": float(100 * q[d <= 100].sum() / q.sum()),
         "packages_m3": [float(dt.loc[dt.cluster == c, "qtt"].sum()) for c in sorted(dt.cluster.unique())]}
    if base is not None:
        m["same_pairs_pct"] = float(100 * np.minimum(g.qtt, base["qtt"]).sum() / base["qtt"].sum())
        m["haul_volume_vs_canonical_pct"] = float(100 * (m["haul_volume_m3m"] / base["hv"] - 1))
        m["ari_cut_cells"], _ = ari_cells(base["cut"], cell_labels(dt, "end_x", "end_y"))
        m["ari_fill_cells"], _ = ari_cells(base["fill"], cell_labels(dt, "start_x", "start_y"))
    return m


def package_quality(dt, labels, d0):
    out = []
    for c in sorted(set(labels)):
        s = dt[labels == c]
        R, cv = coherence(s)
        out.append({"n_transports": int(len(s)), "volume_m3": float(s.qtt.sum()),
                    "mixed_regimes": bool((s.distance <= d0).any() and (s.distance > d0).any()),
                    "haul_range_m": [float(s.distance.min()), float(s.distance.max())],
                    "direction_R": R, "haul_cv": cv,
                    "cut_regions_queen": n_regions(s[["end_x", "end_y"]].to_numpy()),
                    "fill_regions_queen": n_regions(s[["start_x", "start_y"]].to_numpy())})
    return out


def main(sequencing):
    t0 = time.time()
    res = {"scope": {"base": BASE, "k": "3 short + 2 long", "sequencing": sequencing},
           "variants": {}}
    base = None
    for name, kw in VARIANTS:
        p = dict(BASE, **kw)
        g = cz.load_solved_grid(**p)
        m = allocation_metrics(g, base)
        if base is None:
            assert abs(m["haul_volume_m3m"] - 111145521.8) < 1, "canonical allocation not reproduced"
            base = {"qtt": g.qtt.copy(), "hv": m["haul_volume_m3m"],
                    "cut": cell_labels(g.df_transports, "end_x", "end_y"),
                    "fill": cell_labels(g.df_transports, "start_x", "start_y")}
            # A5 (ii): clustering with and without the d0 split
            dt = g.df_transports
            split = package_quality(dt, dt["cluster"].to_numpy(), p["d_break"])
            lab = KMeans(n_clusters=5, random_state=cz.RANDOM_STATE, n_init="auto").fit_predict(
                dt[FEATURES].to_numpy())
            nosplit = package_quality(dt, lab, p["d_break"])
            res["clustering_split"] = {
                "with_split": split, "without_split": nosplit,
                "ari_transports": float(adjusted_rand_score(dt["cluster"], lab))}
            for tag, pk in (("with split", split), ("without split", nosplit)):
                vol = np.array([x["volume_m3"] for x in pk])
                print(f"  clustering {tag:13s}: mixed {sum(x['mixed_regimes'] for x in pk)}, "
                      f"R {np.average([x['direction_R'] for x in pk], weights=vol):.3f}, "
                      f"CV {np.average([x['haul_cv'] for x in pk], weights=vol):.3f}, "
                      f"ranges " + ", ".join(f"{x['haul_range_m'][0]:.0f}-{x['haul_range_m'][1]:.0f}" for x in pk))
        m["params"] = p
        if sequencing:
            M = dy.SiteModel({"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep,
                              "df_transports": g.df_transports})
            runs = M.best_package_order("face")
            b = runs[0]
            dirty = np.array([r["n_states"] - r["dry_states"] for r in runs])
            m["sequencing"] = {"best_order": "-".join(str(x + 1) for x in b["order"]),
                               "forced": b["forced"], "sink_free": b["dry_states"],
                               "n_states": b["n_states"], "travel_m": b["travel_m"],
                               "n_orders_sink_free": int((dirty == 0).sum()),
                               "median_states_with_sink": float(np.median(dirty))}
        res["variants"][name] = m
        line = (f"{name:26s} HV {m['haul_volume_m3m'] / 1e6:7.2f}e6"
                f" ({m.get('haul_volume_vs_canonical_pct', 0):+5.2f}%)  mean {m['mean_haul_m']:5.1f}"
                f"  <=100 m {m['share_le_100m_pct']:4.1f}%  same pairs {m.get('same_pairs_pct', 100):5.1f}%"
                f"  ARI cut/fill {m.get('ari_cut_cells', 1):.2f}/{m.get('ari_fill_cells', 1):.2f}")
        if sequencing:
            s = m["sequencing"]
            line += f"  best {s['best_order']} forced {s['forced']} sink-free {s['sink_free']}/{s['n_states']}"
        print(line + f"  ({time.time() - t0:.0f} s)", flush=True)
        res["runtime_s"] = time.time() - t0
        with open(OUT, "w", encoding="utf-8") as f:  # written after every variant
            json.dump(res, f, indent=2)
    print("written", OUT)


if __name__ == "__main__":
    main("--sequencing" in sys.argv)
