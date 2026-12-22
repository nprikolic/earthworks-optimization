"""
regression.py - regenerate every number of the Zlatibor case and compare it
with the stored reference (regression_reference.json, next to this file).

    python regression.py            full run (one to three minutes: tries all 120 package orders)
    python regression.py --quick    skip the package-order search (about 30 s);
                                    the stored adopted order is reused
    python regression.py --update   write the current numbers as the new reference

Exit code 0 = physical checks pass and nothing differs from the reference.
Run times are printed but never compared (they depend on the machine).
Writes no figure and changes no project file except the reference on --update.
"""

import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = HERE
sys.path.insert(0, REPO)
REFERENCE = os.path.join(HERE, "regression_reference.json")
REL_TOL = 1e-7      # floats: relative
ABS_TOL = 1e-6      # floats: absolute

import case_zlatibor as cz   # noqa: E402
import baselines as bl       # noqa: E402
import S4_dynamics as dy        # noqa: E402
import S3_tools as tools                 # noqa: E402


def r(x, nd=4):
    return round(float(x), nd)


def pkg_name(order):
    return "-".join(str(p + 1) for p in order)


def collect(quick, stored):
    out, times = {}, {}
    t0 = time.perf_counter()
    grid = cz.load_solved_grid()
    times["solve_pipeline_s"] = time.perf_counter() - t0
    gc, gs, dt = grid.df_gridcell, grid.df_gridstep, grid.df_transports
    net = gc["SUM"].to_numpy(float)
    d = (gs["Z_design"] - gs["Z_existing"]).to_numpy(float)

    # ---- input and surfaces --------------------------------------------------
    cut_only = ((gc.CUT != 0) & (gc.FILL == 0)).to_numpy()
    fill_only = ((gc.FILL != 0) & (gc.CUT == 0)).to_numpy()
    out["input"] = {
        "grid_name": cz.GRID_NAME, "n_cells": int(len(gc)),
        "n_points": int(len(grid.df_pointvol)),
        "cut_m3": r(-gc.CUT.sum(), 1), "fill_m3": r(gc.FILL.sum(), 1),
        "net_cut_m3": r(-net[net < 0].sum(), 1), "net_fill_m3": r(net[net > 0].sum(), 1),
        "n_net_cut_cells": int((net < 0).sum()), "n_net_fill_cells": int((net > 0).sum()),
        "n_cut_only": int(cut_only.sum()), "n_fill_only": int(fill_only.sum()),
        "n_mixed": int(((gc.CUT != 0) & (gc.FILL != 0)).sum()),
        "n_net_sign_against_mean": int(((net < 0) & (d > 0)).sum() + ((net > 0) & (d < 0)).sum()),
        "bulking": "none" if not _bulked(grid) else "applied",
    }
    out["surfaces"] = {
        "existing_min_m": r(gs.Z_existing.min(), 2), "existing_max_m": r(gs.Z_existing.max(), 2),
        "design_min_m": r(gs.Z_design.min(), 2), "design_max_m": r(gs.Z_design.max(), 2),
        "max_cut_depth_cell_mean_m": r(-d.min(), 2), "max_fill_depth_cell_mean_m": r(d.max(), 2),
        "corner_based_cut_m3": r(-(d[d < 0] * 625).sum(), 0),
        "corner_based_fill_m3": r((d[d > 0] * 625).sum(), 0),
        "design_max_adjacent_dh_m": r(dy.adjacent_dh_guard(gs, 12.5)[2], 2),
        "existing_max_adjacent_dh_m": r(dy.adjacent_dh_guard(gs, 12.5, z_col="Z_existing")[2], 2),
    }

    # ---- physical facts (not compared with the reference: must always hold) --
    X = gc.X.to_numpy(float)
    L = X.max() - X.min()
    mid = (X > X.min() + 0.4 * L) & (X < X.min() + 0.6 * L)
    facts = {
        "design below existing in every cut-only cell": bool((d[cut_only] < 0).all()),
        "design above existing in >= 99% of fill-only cells": bool((d[fill_only] > 0).mean() >= 0.99),
        "most cut volume in the middle fifth (> 50%)": bool(gc.CUT[mid].sum() / gc.CUT.sum() > 0.5),
        "most fill volume outside the middle fifth (> 70%)": bool(1 - gc.FILL[mid].sum() / gc.FILL.sum() > 0.7),
        "existing crest 979-980 m, higher than design max": bool(979 < gs.Z_existing.max() < 980 and gs.Z_design.max() < gs.Z_existing.max()),
        "cut and fill within 2% of each other": bool(abs(gc.CUT.sum() + gc.FILL.sum()) / gc.FILL.sum() < 0.02),
        "every cell has both surfaces": bool(gs[["Z_existing", "Z_design"]].notna().all().all()),
        "AREACUT + AREAFILL never exceeds the cell area": bool(((gc.AREACUT + gc.AREAFILL) <= 625 * 1.002).all()),
    }

    # ---- LP ------------------------------------------------------------------
    info = grid.lp_info
    q, dist = dt["qtt"].to_numpy(float), dt["distance"].to_numpy(float)
    full_dist = grid._dist_df.values
    cost = tools.Cost().bilinear(full_dist, d_break=cz.D_BREAK, C1=cz.C1, C2=cz.C2, C3=cz.C3)
    out["lp"] = {
        "d_break": cz.D_BREAK, "C1": cz.C1, "C2": cz.C2, "C3": cz.C3,
        "n_fill_nodes": info["n_fill"], "n_cut_nodes": info["n_cut"], "dummy": info["dummy"],
        "imbalance_m3": r(info["imbalance_m3"], 1),
        "n_variables": info["n_variables"], "n_constraints": info["n_constraints"],
        "n_pairs_on_optimal_face": info["n_optimal_face"],
        "objective": r(info["objective"], 2),
        "objective_from_transports": r((grid.qtt * cost).sum(), 2),
        "haul_volume_m3m": r((q * dist).sum(), 1),
        "moved_volume_m3": r(q.sum(), 1), "n_transports": int(len(dt)),
        "mean_haul_m": r((q * dist).sum() / q.sum(), 2),
        "max_haul_m": r(dist.max(), 1),
        "share_volume_within_d_break": r(q[dist <= cz.D_BREAK].sum() / q.sum(), 4),
        "n_transports_within_d_break": int((dist <= cz.D_BREAK).sum()),
    }
    times["lp_s"] = info["time_lp_s"]
    times["lp_tiebreak_s"] = info["time_tiebreak_s"]
    # same optimum from a second algorithm (interior point)
    g2 = tools.Grid("check")
    g2.df_gridcell = gc.copy()
    q2 = g2.calc_qtt(cost_func="bilinear", solver="highs-ipm",
                     d_break=cz.D_BREAK, C1=cz.C1, C2=cz.C2, C3=cz.C3)
    facts["transports identical between simplex and interior point"] = bool(
        np.abs(q2 - grid.qtt).max() < 1e-4)
    facts["LP objective equals sum over transports"] = bool(
        abs(out["lp"]["objective"] - out["lp"]["objective_from_transports"]) < 0.01)

    # ---- work packages -------------------------------------------------------
    key = lambda x, y: (round(float(x), 3), round(float(y), 3))
    pk = {}
    for c in sorted(int(c) for c in dt["cluster"].unique()):
        sub = dt[dt["cluster"] == c]
        qq, dd = sub["qtt"].to_numpy(float), sub["distance"].to_numpy(float)
        ang = np.arctan2(sub.start_y - sub.end_y, sub.start_x - sub.end_x)   # cut -> fill
        pk[str(c + 1)] = {
            "volume_m3": r(qq.sum(), 1), "n_transports": int(len(sub)),
            "n_cut_cells": int(len({key(a, b) for a, b in zip(sub.end_x, sub.end_y)})),
            "n_fill_cells": int(len({key(a, b) for a, b in zip(sub.start_x, sub.start_y)})),
            "mean_haul_m": r((qq * dd).sum() / qq.sum(), 2),
            "min_haul_m": r(dd.min(), 1), "max_haul_m": r(dd.max(), 1),
            "haul_volume_m3m": r((qq * dd).sum(), 1),
            "regime": "short" if dd.max() <= cz.D_BREAK else "long",
            "mean_direction_deg": r(np.degrees(np.arctan2((qq * np.sin(ang)).sum(),
                                                          (qq * np.cos(ang)).sum())), 1),
        }
    out["packages"] = pk
    facts["five packages"] = len(pk) == cz.K_CLUSTERS
    facts["package volumes add up to the moved volume"] = bool(
        abs(sum(p["volume_m3"] for p in pk.values()) - out["lp"]["moved_volume_m3"]) < 1.0)

    # ---- allocation baselines and resolution ---------------------------------
    prob = bl.build_problem(gc, full_dist)
    res = bl.run_all(prob)
    out["baselines"] = {m: {"haul_volume_m3m": r(v["haul_volume"], 1),
                            "weighted_cost": r(v["weighted_cost"], 1),
                            "n_transports": v["n_transports"],
                            "moved_volume_m3": r(v["moved_volume"], 1)}
                        for m, v in res.items()}
    lp = res["LP (optimal)"]
    for m in ("Nearest-fill", "Greedy"):
        out["baselines"][m]["lp_saving_cost_pct"] = r(
            100 * (res[m]["weighted_cost"] - lp["weighted_cost"]) / res[m]["weighted_cost"], 2)
        out["baselines"][m]["lp_saving_haul_pct"] = r(
            100 * (res[m]["haul_volume"] - lp["haul_volume"]) / res[m]["haul_volume"], 2)
        times["baseline_%s_s" % m] = res[m]["runtime_s"]
    out["resolution"] = {}
    for s in bl.scaling_study(gc):
        out["resolution"][s["resolution"]] = {
            "n_cells": s["n_cells"], "n_active": s["n_active"],
            "moved_volume_m3": r(s["moved_volume"], 1), "weighted_cost": r(s["weighted_cost"], 1)}
        times["lp_%s_s" % s["resolution"].replace(" ", "")] = s["runtime_s"]

    # ---- sequencing ----------------------------------------------------------
    P = {"df_gridcell": gc, "df_gridstep": gs, "df_transports": dt}
    M = dy.SiteModel(P)
    seq = {
        "sinks_existing": int(M.raw_sinks(M.z_existing).sum()),
        "sinks_design": int(M.raw_sinks(M.z_design).sum()),
        "n_cut_cells": int((M.cut_total > 0).sum()),
        "n_cut_cells_shared": int(sum(1 for c in np.flatnonzero(M.cut_total > 0)
                                      if sum(c in M.pkg[p]["hauls"] for p in M.packages) > 1)),
    }
    down = tot = 0
    for t in dt.itertuples():
        tot += 1
        down += M.z_existing[M.row[key(t.end_x, t.end_y)]] >= M.z_design[M.row[key(t.start_x, t.start_y)]] - 1e-9
    seq["loaded_hauls_downhill"] = "%d/%d" % (down, tot)

    t0 = time.perf_counter()
    if quick:
        if not stored or "order_search" not in stored.get("sequencing", {}):
            raise SystemExit("--quick needs a reference written by a full run")
        seq["order_search"] = stored["sequencing"]["order_search"]
        order = tuple(int(x) - 1 for x in seq["order_search"]["adopted"].split("-"))
        best = M.run(order, "face")
    else:
        runs = M.best_package_order("face")
        best = runs[0]
        order = best["order"]
        forced = np.array([x["forced"] for x in runs])
        wet = np.array([x["n_states"] - x["dry_states"] for x in runs])
        natural = [x for x in runs if x["order"] == tuple(M.packages)][0]
        seq["order_search"] = {
            "n_orders": len(runs), "adopted": pkg_name(order),
            "n_orders_sink_free": int(((forced == 0) & (wet == 0)).sum()),
            "sink_free_orders": [pkg_name(x["order"]) for x in runs
                                 if x["forced"] == 0 and x["n_states"] == x["dry_states"]],
            "states_with_sink_median": r(np.median(wet), 1), "states_with_sink_max": int(wet.max()),
            "forced_median": r(np.median(forced), 1), "forced_max": int(forced.max()),
            "order_1-2-3-4-5": {"forced": natural["forced"],
                                "states_with_sink": natural["n_states"] - natural["dry_states"],
                                "travel_plus_transfer_m": r(natural["travel_m"] + natural["transfer_m"], 1)},
        }
    times["order_search_s"] = time.perf_counter() - t0

    def row(x):
        return {"travel_m": r(x["travel_m"], 1), "transfer_m": r(x["transfer_m"], 1),
                "forced": x["forced"], "sink_free_states": x["dry_states"], "n_states": x["n_states"],
                "per_package": {str(p + 1): {"n_cells": q_["n_steps"], "travel_m": r(q_["travel_m"], 1),
                                             "forced": q_["forced"], "sink_free_states": q_["dry_states"]}
                                for p, q_ in x["packages"].items()}}

    # Adopted fill rule: fill as hauled (dynamics.FILL_RULE).
    # Fill in layers is kept as a comparison.
    assert dy.FILL_RULE == "transport" and best["fill_rule"] == "transport"
    rules = {"face_advance": best, "nearest_neighbour_no_test": M.run(order, "nn"),
             "row_major": M.run(order, "row"),
             "face_advance_fill_in_layers": M.run(order, "face", "layers"),
             "nearest_neighbour_fill_in_layers": M.run(order, "nn", "layers")}
    seq["rules_on_adopted_order"] = {k: row(v) for k, v in rules.items()}

    # hauls implied by the sequence, under either fill rule
    def weight(d):
        return np.where(d <= cz.D_BREAK + 1e-9, cz.C1 * d,
                        cz.C3 + cz.C1 * cz.D_BREAK + cz.C2 * (d - cz.D_BREAK))

    q_lp, d_lp = dt["qtt"].to_numpy(float), dt["distance"].to_numpy(float)
    lp_hv, lp_cost = float((q_lp * d_lp).sum()), float((q_lp * weight(d_lp)).sum())
    seq["realised_hauls"] = {}
    for name_, run_ in (("fill_as_hauled", best), ("fill_in_layers", rules["face_advance_fill_in_layers"])):
        d_, q_, pk_ = M.realised_hauls(run_)
        short_pk = [p_ for p_ in M.packages
                    if dt.loc[dt["cluster"] == p_, "distance"].max() <= cz.D_BREAK + 1e-9]
        in_short = np.isin(pk_, short_pk)
        seq["realised_hauls"][name_] = {
            "placed_m3": r(q_.sum(), 1),
            "haul_volume_vs_lp_pct": r(100 * ((q_ * d_).sum() / lp_hv - 1), 2),
            "weighted_cost_vs_lp_pct": r(100 * ((q_ * weight(d_)).sum() / lp_cost - 1), 2),
            "share_of_volume_within_100m_pct": r(100 * q_[d_ <= cz.D_BREAK + 1e-9].sum() / q_.sum(), 2),
            "short_packages_volume_beyond_100m_m3": r(q_[in_short & (d_ > cz.D_BREAK + 1e-9)].sum(), 0),
            "short_packages_volume_m3": r(q_[in_short].sum(), 0),
            "short_packages_longest_haul_m": r(d_[in_short].max(), 1),
            "weighted_cost_vs_lp_by_package": {
                str(p_ + 1): r((q_[pk_ == p_] * weight(d_[pk_ == p_])).sum()
                               / (q_lp[dt["cluster"] == p_] * weight(d_lp[dt["cluster"] == p_])).sum(), 3)
                for p_ in M.packages}}

    # where and how deep the site ponds on the sequence
    def ponds(run_):
        states, cells, deepest, largest = [], {}, 0.0, 0.0
        for i_, (_, _, z_, _, _) in enumerate(M.replay(run_), 1):
            sk = np.flatnonzero(M.sinks(z_))
            if len(sk) == 0:
                continue
            dpt = M.pond_depth(z_)
            states.append(i_)
            deepest, largest = max(deepest, float(dpt.max())), max(largest, float(dpt.sum() * M.step ** 2))
            for c_ in sk:
                cells[int(c_)] = cells.get(int(c_), 0) + 1
        return {"states_with_sink": states, "n_distinct_sink_cells": len(cells),
                "most_states_one_cell_is_a_sink": max(cells.values()) if cells else 0,
                "deepest_pond_m": r(deepest, 3), "largest_pond_m3": r(largest, 0),
                "sink_cells_xy": sorted([float(M.X[c_]), float(M.Y[c_])] for c_ in cells)}

    seq["ponds"] = {"face_advance": ponds(best),
                    "nearest_neighbour_no_test": ponds(rules["nearest_neighbour_no_test"]),
                    "face_advance_fill_in_layers": ponds(rules["face_advance_fill_in_layers"])}
    rnd = [M.run(order, "random", seed=s) for s in range(50)]
    seq["rules_on_adopted_order"]["random_mean_of_50"] = {
        "travel_m": r(np.mean([x["travel_m"] for x in rnd]), 1),
        "travel_std_m": r(np.std([x["travel_m"] for x in rnd]), 1),
        "transfer_m": r(np.mean([x["transfer_m"] for x in rnd]), 1),
        "sink_free_states": r(np.mean([x["dry_states"] for x in rnd]), 1)}
    fa, rm = best["travel_m"], rules["row_major"]["travel_m"]
    seq["face_vs_row_major_travel_pct"] = r(100 * (rm - fa) / rm, 1)
    seq["face_vs_random_travel_pct"] = r(
        100 * (seq["rules_on_adopted_order"]["random_mean_of_50"]["travel_m"] - fa)
        / seq["rules_on_adopted_order"]["random_mean_of_50"]["travel_m"], 1)
    seq["end_of_last_package"] = {"cut_complete": best["cut_complete"],
                                  "borrow_m3": r(best["borrow_m3"], 1),
                                  "max_gap_to_design_m": r(best["max_gap_to_design_m"], 2)}
    out["sequencing"] = seq
    facts["existing and design surfaces have no sink"] = seq["sinks_existing"] == 0 and seq["sinks_design"] == 0
    # The adopted order need not be sink-free (14 forced steps under fill as
    # hauled); its figures are compared with the reference like any other number.
    facts["face advance has at least as many sink-free states as the control rules"] = bool(
        best["dry_states"] >= max(rules["nearest_neighbour_no_test"]["dry_states"],
                                  rules["row_major"]["dry_states"]))
    facts["fill as hauled carries out the allocation (same haul-volume and weighted cost)"] = bool(
        abs(seq["realised_hauls"]["fill_as_hauled"]["haul_volume_vs_lp_pct"]) < 0.01
        and abs(seq["realised_hauls"]["fill_as_hauled"]["weighted_cost_vs_lp_pct"]) < 0.01)
    facts["all cut placed at the end; only the borrow volume is missing"] = bool(
        best["cut_complete"] and abs(best["borrow_m3"] - info["imbalance_m3"]) < 1.0)

    import scipy, pandas, sklearn
    out["versions"] = {"python": sys.version.split()[0], "numpy": np.__version__,
                       "scipy": scipy.__version__, "pandas": pandas.__version__,
                       "scikit-learn": sklearn.__version__}
    return out, facts, times


def _bulked(grid):
    gc = grid.df_gridcell
    return not np.allclose(gc["SUM"], gc["FILL"] + gc["CUT"])


def diff(new, old, path=""):
    """List of (path, old, new) for every leaf that differs."""
    out = []
    if isinstance(new, dict) and isinstance(old, dict):
        for k in sorted(set(new) | set(old)):
            if k not in old:
                out.append((path + k, "<absent>", new[k]))
            elif k not in new:
                out.append((path + k, old[k], "<absent>"))
            else:
                out += diff(new[k], old[k], path + k + ".")
    elif isinstance(new, float) or isinstance(old, float):
        try:
            if abs(new - old) > max(ABS_TOL, REL_TOL * abs(old)):
                out.append((path[:-1], old, new))
        except TypeError:
            out.append((path[:-1], old, new))
    elif new != old:
        out.append((path[:-1], old, new))
    return out


def main():
    quick, update = "--quick" in sys.argv, "--update" in sys.argv
    stored = None
    if os.path.exists(REFERENCE):
        with open(REFERENCE, encoding="utf-8") as f:
            stored = json.load(f)
    t0 = time.perf_counter()
    new, facts, times = collect(quick, stored)
    new = json.loads(json.dumps(new))      # same types as a stored file

    print("=" * 72)
    print("Physical and consistency checks")
    for k, v in facts.items():
        print("  [%s] %s" % ("ok" if v else "FAIL", k))
    print("Run times (not compared): " + ", ".join("%s %.2f" % kv for kv in times.items()))
    print("Total %.0f s" % (time.perf_counter() - t0))
    ok = all(facts.values())

    if update:
        if not ok:
            print("NOT writing the reference: a check failed.")
            return 1
        if quick:
            print("NOT writing the reference from a --quick run.")
            return 1
        with open(REFERENCE, "w", encoding="utf-8") as f:
            json.dump(new, f, indent=1, ensure_ascii=False)
        print("Reference written:", REFERENCE)
        return 0
    if stored is None:
        print("No reference yet. Run with --update to create it.")
        return 1
    ignore = ("versions.",)
    d = [x for x in diff(new, stored) if not x[0].startswith(ignore)]
    v = [x for x in diff(new, stored) if x[0].startswith(ignore)]
    for path, old, cur in v:
        print("  note: %s was %s, now %s" % (path, old, cur))
    print("=" * 72)
    if d:
        print("%d number(s) differ from the reference:" % len(d))
        for path, old, cur in d:
            print("  %s: reference %s, now %s" % (path, old, cur))
    else:
        print("All numbers match the reference (%s)." % ("quick run" if quick else "full run"))
    return 0 if (ok and not d) else 1


if __name__ == "__main__":
    sys.exit(main())
