"""
A13: synthetic terrains and perturbed Zlatibor, through the full pipeline.

Generator (one formula for every case), on the Zlatibor grid (51 x 14 cells,
25 m, centres at (i + 0.5) * 25) and inside the Zlatibor works footprint
(the 336 cells with nonzero net volume; all other cells stay at design):

    Z_p(x, y) = z0 + g (x - L/2) - c |y - y_c|          airfield platform
    Z_e(x, y) = Z_p + a * (P(x, y) - p0)                natural terrain, whole grid
    Z_d(x, y) = Z_e - a * w(x, y) * (P(x, y) - p0)      platform inside the footprint,
                                                        tied into the terrain at its edge
    (so Z_e - Z_d = a w (P - p0); a first version held Z_e at the platform
    outside the footprint, which made every fill zone touching the edge a
    closed pit: 6 sinks on a plain slope, against 0 on real Zlatibor)

    P = sum of unit-std terms (std taken over the footprint):
        slope     s_x x + s_y y
        ridges    sin(2 pi (x cos t + y sin t) / lam)
        basin     -exp(-r^2 / 2 sb^2)   (knoll: +), r from the footprint centroid
        field     white noise smoothed by a Gaussian kernel of std ell (m),
                  generated on a padded grid, seeded
    w   taper: min(1, d / TAPER), d = distance to the nearest cell outside the
        footprint, so the existing surface meets the design at the footprint edge
    p0  makes sum(w (P - p0)) = 0, i.e. cut = fill
    a   scales the cut to Zlatibor's cut volume (344,596.8 m3)

Cell volumes: 625 * (Z_e - Z_d), cut negative, fill positive (one-signed
cells; the GCM export of Zlatibor has 11 cells with both).

Perturbed Zlatibor: the real cell-mean surfaces, Z_e + sigma * w * F with F a
unit-std field (ell = 100 m); volumes recomputed from the cell means for every
sigma including 0, so the cases compare like for like (the sigma = 0 volumes
differ slightly from the GCM prism volumes).

Sinks: counted as in dynamics.SiteModel, that is, in the cells of the works
only and not in a cell that is a sink on the design surface.

Pipeline per case: bipartite LP with tie-break and the frozen weighting;
packages by the k rule (per regime, k = argmax silhouette over 2..K_MAX,
reported with seed stability and haul-direction R); best package order under
face advance (exhaustive when <= 5 packages; otherwise 120 random orders then
pairwise-swap local search, flagged); then nearest neighbour, row-major and
random (10 seeds) on that order.

    python analyses/a13_terrain.py --check   generator checks only (seconds)
    python analyses/a13_terrain.py           full sweep -> analyses/a13_results.json
"""
import json
import os
import sys
import time
from itertools import permutations

import numpy as np
import pandas as pd
from scipy.ndimage import distance_transform_edt, gaussian_filter
from sklearn.metrics import adjusted_rand_score, silhouette_score

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import case_zlatibor as cz  # noqa: E402
import S4_dynamics as dy  # noqa: E402
import S3_tools as tools  # noqa: E402
from a7_a8_k_rule import FEATURES, coherence, kmeans_labels  # noqa: E402

STEP = 25.0
NX, NY = 51, 14
L, W = NX * STEP, NY * STEP
GRADE = 0.005        # longitudinal grade of the platform
CROSSFALL = 0.015    # crowned cross-fall
Z0 = 950.0
TAPER = 75.0         # m
CUT_TARGET = 344596.8
K_MAX = 8
N_SEEDS_ARI = 20
N_RANDOM = 10
OUT = os.path.join(HERE, "a13_results.json")

ix, iy = np.meshgrid(np.arange(NX), np.arange(NY), indexing="ij")   # (NX, NY), X-major like the export
XC, YC = (ix + 0.5) * STEP, (iy + 0.5) * STEP


# ---- generator ------------------------------------------------------------
def footprint():
    gc = pd.read_csv(cz.GRIDCELL_CSV)
    s = (gc["FILL"] + gc["CUT"]).to_numpy()
    assert np.allclose(gc["X"].to_numpy().reshape(NX, NY), XC)
    assert np.allclose(gc["Y"].to_numpy().reshape(NX, NY), YC)
    return (s != 0).reshape(NX, NY)


FOOT = footprint()
TAPER_W = np.minimum(1.0, distance_transform_edt(FOOT) * STEP / TAPER) * FOOT
CX, CY = XC[FOOT].mean(), YC[FOOT].mean()


def design_surface(grade=GRADE, crossfall=CROSSFALL, y_c=W / 2):
    return Z0 + grade * (XC - L / 2) - crossfall * np.abs(YC - y_c)


def unit(t):
    t = t - t[FOOT].mean()
    return t / t[FOOT].std()


def term_slope(sx, sy):
    return unit(sx * XC + sy * YC)


def term_ridges(lam, theta_deg):
    t = np.radians(theta_deg)
    return unit(np.sin(2 * np.pi * (XC * np.cos(t) + YC * np.sin(t)) / lam))


def term_bump(sign, sb=150.0):
    return unit(sign * np.exp(-((XC - CX) ** 2 + (YC - CY) ** 2) / (2 * sb ** 2)))


def term_field(ell, seed, pad=None):
    s = ell / STEP
    pad = int(np.ceil(4 * s)) if pad is None else pad
    z = np.random.default_rng(seed).standard_normal((NX + 2 * pad, NY + 2 * pad))
    z = gaussian_filter(z, s, mode="wrap")[pad:pad + NX, pad:pad + NY]
    return unit(z)


def synthetic(P, cut_target=CUT_TARGET):
    Zd = design_surface()
    wP = TAPER_W * P
    p0 = wP[FOOT].sum() / TAPER_W[FOOT].sum()
    D = TAPER_W * (P - p0)                      # sum(D) = 0  -> cut = fill
    a = cut_target / (STEP ** 2 * np.clip(D, 0, None).sum())
    # natural terrain everywhere (untapered); the design is the platform inside
    # the footprint and ties into the terrain at its edge, as a real design
    # does. Z_e - Z_d = a * D either way, so the volumes are unchanged.
    Ze = Zd + a * (P - p0)
    return Ze, Ze - a * D, float(a)


def volumes(Ze, Zd):
    dz = Ze - Zd
    cut = -STEP ** 2 * np.clip(dz, 0, None)
    fill = STEP ** 2 * np.clip(-dz, 0, None)
    return cut, fill


def sinks(z):
    """As dynamics.SiteModel.sinks: interior cell with no strictly lower
    orthogonal neighbour."""
    zp = np.pad(z, 1, constant_values=np.inf)
    nb = np.stack([zp[2:, 1:-1], zp[:-2, 1:-1], zp[1:-1, 2:], zp[1:-1, :-2]])
    interior = np.zeros_like(z, dtype=bool)
    interior[1:-1, 1:-1] = True
    return interior & ~(nb < z - 1e-9).any(axis=0)


def describe_terrain(Ze, Zd):
    cut, fill = volumes(Ze, Zd)
    dz = (Ze - Zd)[FOOT]
    works = (cut + fill) != 0
    # sinks_*: the geometric test on every cell of the window; *_in_works: those in
    # a cell with cut or fill. A sink of the design surface is never counted, and no
    # sink outside the works is (dynamics.SiteModel.sinks).
    return {"cut_m3": float(-cut.sum()), "fill_m3": float(fill.sum()),
            "n_active": int(works.sum()),
            "mean_abs_dz_m": float(np.abs(dz).mean()), "max_cut_m": float(dz.max()),
            "max_fill_m": float(-dz.min()),
            "sinks_existing": int(sinks(Ze).sum()), "sinks_design": int(sinks(Zd).sum()),
            "sinks_existing_in_works": int((sinks(Ze) & works).sum()),
            "sinks_design_in_works": int((sinks(Zd) & works).sum())}


# ---- cases ----------------------------------------------------------------
def synthetic_cases():
    S = {
        "slope along": term_slope(1, 0),
        "slope across": term_slope(0, 1),
        "ridges L/2, 0 deg": term_ridges(L / 2, 0),
        "ridges L/4, 0 deg": term_ridges(L / 4, 0),
        "ridges L/2, 90 deg": term_ridges(L / 2, 90),
        "ridges L/4, 90 deg": term_ridges(L / 4, 90),
        "basin": term_bump(-1),
        "knoll": term_bump(+1),
    }
    S["slope + ridges"] = S["slope along"] + S["ridges L/4, 0 deg"]
    S["slope + basin"] = S["slope along"] + S["basin"]
    S["slope + ridges + basin"] = S["slope along"] + S["ridges L/4, 0 deg"] + S["basin"]
    for ell in (100, 250):
        for seed in range(5):
            S[f"field ell {ell} m, seed {seed}"] = term_field(ell, seed)
    out = []
    for name, P in S.items():
        Ze, Zd, a = synthetic(P)
        out.append((name, "synthetic", Ze, Zd, {"amplitude_a": a}))
    return out


def zlatibor_cases():
    g = cz.load_solved_grid()
    gs = g.df_gridstep
    Ze0 = gs["Z_existing"].to_numpy().reshape(NX, NY)
    Zd = gs["Z_design"].to_numpy().reshape(NX, NY)
    assert np.isfinite(Ze0).all() and np.isfinite(Zd).all()
    out = [("Zlatibor sigma 0", "perturbed", np.where(FOOT, Ze0, Zd), Zd, {"sigma_m": 0.0})]
    for sigma in (0.1, 0.25, 0.5):
        for seed in range(5):
            Ze = np.where(FOOT, Ze0 + sigma * TAPER_W * term_field(100, 100 + seed), Zd)
            out.append((f"Zlatibor sigma {sigma:g}, seed {seed}", "perturbed", Ze, Zd,
                        {"sigma_m": sigma}))
    return out


# ---- pipeline -------------------------------------------------------------
class Model(dy.SiteModel):
    """The canonical site model; nothing is overridden here. The name is kept
    for a16_sink_causes."""


def select_k(sub, rs):
    """k rule: argmax silhouette over k = 2..K_MAX; stability and R reported."""
    F = sub[FEATURES].to_numpy()
    n = len(F)
    if n < 3:
        return min(n, 1), {"n_transports": n}
    sil = {}
    for k in range(2, min(K_MAX, n - 1) + 1):
        sil[k] = float(silhouette_score(F, kmeans_labels(F, k, rs)))
    k = max(sil, key=sil.get)
    lab = kmeans_labels(F, k, rs)
    ari = [adjusted_rand_score(lab, kmeans_labels(F, k, s)) for s in range(rs + 1, rs + 1 + N_SEEDS_ARI)]
    Rk = {}
    for kk in (k - 1, k, k + 1):
        if 1 <= kk <= n - 1:
            lb = kmeans_labels(F, kk, rs)
            vols = [sub.qtt[lb == c].sum() for c in range(kk)]
            Rk[kk] = float(np.average([coherence(sub[lb == c])[0] for c in range(kk)], weights=vols))
    return k, {"n_transports": n, "silhouette": sil, "ari_mean": float(np.mean(ari)),
               "ari_min": float(np.min(ari)), "R_k_minus_1_k_k_plus_1": Rk}


def solve_case(Ze, Zd):
    cut, fill = volumes(Ze, Zd)
    gc = pd.DataFrame({"X": XC.ravel(), "Y": YC.ravel(), "FILL": fill.ravel(),
                       "CUT": cut.ravel()})
    gc["SUM"] = gc["FILL"] + gc["CUT"]
    g = tools.Grid("a13")
    g.df_gridcell = gc
    g.calc_dist()
    g.calc_qtt(cost_func="bilinear", d_break=cz.D_BREAK, C1=cz.C1, C2=cz.C2, C3=cz.C3)
    g.build_transports()
    dt = g.df_transports.reset_index(drop=True)
    lab = np.empty(len(dt), dtype=int)
    off, kinfo = 0, {}
    for name, mask, rs in (("short", dt["distance"] <= cz.D_BREAK, cz.RANDOM_STATE),
                           ("long", dt["distance"] > cz.D_BREAK, cz.RANDOM_STATE + 1)):
        sub = dt[mask]
        k, info = select_k(sub, rs)
        info["k"] = k
        kinfo[name] = info
        if k:
            lab[mask.to_numpy()] = kmeans_labels(sub[FEATURES].to_numpy(), k, rs) + off
        off += k
    dt["cluster"] = lab
    gs = pd.DataFrame({"X": XC.ravel(), "Y": YC.ravel(), "Z_existing": Ze.ravel(),
                       "Z_design": Zd.ravel()})
    return gc, gs, dt, kinfo


def best_order(M):
    key = lambda r: (r["forced"], r["n_states"] - r["dry_states"], r["travel_m"] + r["transfer_m"], r["order"])
    pk = M.packages
    if len(pk) <= 5:
        runs = sorted((M.run(o, "face") for o in permutations(pk)), key=key)
        return runs[0], runs, "exhaustive"
    rng = np.random.default_rng(0)
    runs = [M.run(tuple(rng.permutation(pk)), "face") for _ in range(120)]
    best = min(runs, key=key)
    improved = True
    while improved:
        improved = False
        o = list(best["order"])
        for i in range(len(o)):
            for j in range(i + 1, len(o)):
                c = o.copy()
                c[i], c[j] = c[j], c[i]
                r = M.run(tuple(c), "face")
                runs.append(r)
                if key(r) < key(best):
                    best, improved = r, True
        # restart the scan from the new best
    return best, runs, "120 random orders + pairwise-swap local search"


def run_case(name, kind, Ze, Zd, extra):
    t0 = time.time()
    terr = describe_terrain(Ze, Zd)
    gc, gs, dt, kinfo = solve_case(Ze, Zd)
    q, d = dt["qtt"].to_numpy(float), dt["distance"].to_numpy(float)
    M = Model({"df_gridcell": gc, "df_gridstep": gs, "df_transports": dt})
    best, runs, method = best_order(M)
    dirty = np.array([r["n_states"] - r["dry_states"] for r in runs])
    ctrl = {rule: M.run(best["order"], rule) for rule in ("nn", "row")}
    rnd = [M.run(best["order"], "random", seed=s) for s in range(N_RANDOM)]
    seq = {
        "n_packages": len(M.packages), "order_search": method, "n_orders_tried": len(runs),
        "best_order": "-".join(str(x + 1) for x in best["order"]),
        "face": {"travel_m": best["travel_m"], "forced": best["forced"],
                 "sink_free": best["dry_states"], "n_states": best["n_states"]},
        "nn": {"travel_m": ctrl["nn"]["travel_m"], "sink_free": ctrl["nn"]["dry_states"]},
        "row": {"travel_m": ctrl["row"]["travel_m"], "sink_free": ctrl["row"]["dry_states"]},
        "random_mean": {"travel_m": float(np.mean([r["travel_m"] for r in rnd])),
                        "sink_free": float(np.mean([r["dry_states"] for r in rnd]))},
        "share_orders_sink_free": float((dirty == 0).mean()),
        "median_states_with_sink": float(np.median(dirty)),
    }
    return {"kind": kind, **extra, "terrain": terr,
            "allocation": {"moved_m3": float(q.sum()), "haul_volume_m3m": float((q * d).sum()),
                           "mean_haul_m": float((q * d).sum() / q.sum()), "n_transports": int(len(dt)),
                           "share_le_100m_pct": float(100 * q[d <= cz.D_BREAK].sum() / q.sum())},
            "k_rule": kinfo, "sequencing": seq, "runtime_s": time.time() - t0}


# ---- checks ---------------------------------------------------------------
def check():
    Zd = design_surface()
    assert sinks(Zd).sum() == 0, "design platform has sinks"
    for name, kind, Ze, Zd, extra in synthetic_cases():
        t = describe_terrain(Ze, Zd)
        assert abs(t["cut_m3"] - CUT_TARGET) < 1e-3 * CUT_TARGET, (name, t)
        assert abs(t["cut_m3"] - t["fill_m3"]) < 1e-6 * CUT_TARGET, (name, t)
        assert np.allclose(Ze[~FOOT], Zd[~FOOT]), name
        if name in ("slope along", "slope across"):
            assert t["sinks_existing"] == 0, (name, "slope-only terrain has sinks")
        print(f"{name:28s} a {extra['amplitude_a']:6.2f}  active {t['n_active']:3d}  "
              f"mean|dz| {t['mean_abs_dz_m']:5.2f}  max cut {t['max_cut_m']:5.2f}  "
              f"max fill {t['max_fill_m']:5.2f}  sinks existing {t['sinks_existing']:3d}")
    # sinks module agrees with dynamics.SiteModel.sinks
    name, kind, Ze, Zd, _ = synthetic_cases()[-1]
    gc, gs, dt, _ = solve_case(Ze, Zd)
    M = dy.SiteModel({"df_gridcell": gc, "df_gridstep": gs, "df_transports": dt})
    assert M.raw_sinks(M.z_existing).sum() == sinks(Ze).sum(), "sink count differs from dynamics"
    g = cz.load_solved_grid()
    Mz = Model({"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep, "df_transports": g.df_transports})
    r = Mz.run((2, 3, 1, 4, 0), "face")
    assert Mz.design_sinks.sum() == 0 and (round(r["travel_m"]), r["forced"], r["dry_states"]) == (6777, 14, 195),         "new-sink model does not reproduce the frozen Zlatibor run"
    print("checks passed; plain platform sinks", int(sinks(design_surface()).sum()), "of", int(FOOT.sum()), "footprint cells")


def main():
    t0 = time.time()
    res = {"scope": {"grid": f"{NX} x {NY} at {STEP:g} m",
                     "footprint_cells": int(FOOT.sum()), "grade": GRADE, "crossfall": CROSSFALL,
                     "taper_m": TAPER, "cut_target_m3": CUT_TARGET, "k_rule": "argmax silhouette per regime",
                     "C2": cz.C2}, "cases": {}}
    cases = synthetic_cases() + zlatibor_cases()
    for name, kind, Ze, Zd, extra in cases:
        r = run_case(name, kind, Ze, Zd, extra)
        res["cases"][name] = r
        s, t, k = r["sequencing"], r["terrain"], r["k_rule"]
        print(f"{name:30s} sinks ex {t['sinks_existing']:3d} | moved {r['allocation']['moved_m3']:8,.0f} "
              f"mean {r['allocation']['mean_haul_m']:5.1f} m <=100 {r['allocation']['share_le_100m_pct']:4.1f}% | "
              f"k {k['short']['k']}+{k['long']['k']} | best {s['best_order']} forced {s['face']['forced']} "
              f"sink-free {s['face']['sink_free']}/{s['face']['n_states']} travel {s['face']['travel_m']:.0f}; "
              f"nn {s['nn']['sink_free']} row {s['row']['sink_free']} rnd {s['random_mean']['sink_free']:.1f}; "
              f"orders sink-free {100 * s['share_orders_sink_free']:.0f}%  ({time.time() - t0:.0f} s)",
              flush=True)
        res["runtime_s"] = time.time() - t0
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
    print("written", OUT)


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
