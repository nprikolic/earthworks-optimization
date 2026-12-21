"""
A15: the two-step method of Li and Lu (2019, Computer-Aided Civil and
Infrastructure Engineering 34:299-315) implemented on the Zlatibor case, as a
comparison with an existing allocation-and-sequencing method for planar sites.

Their method, as described in their Sections 4 and 5
  Step 1, optimizer: a minimum-cost flow on a graph whose vertices are the
    cells and whose edges join ADJACENT cells (their Eqs. 1-3). The result
    fixes the flow on every edge, not the cut-fill pairs.
  Step 2, planner: haul jobs (cut cell, fill cell, path, volume) are produced
    one after another by rules, so that no haul passes over a cell that is
    not yet graded:
      - a job follows the remaining flows of step 1, and every cell between
        its cut cell and its fill cell must be graded;
      - the volume of a job is the largest that the cut cell, the fill cell
        and the flows along the path allow;
      - fill cell: among those that can be reached, the one with the largest
        remaining demand ("Maximum Demand Rule");
      - next cut cell: the cut cell with the largest remaining flow into the
        current one ("Maximum Incoming Flow Rule"); if there is none, the
        closest cut cell ("Closest Cut Cell Rule");
      - the first cut cell is chosen by hand.

Our reading, where the paper leaves a choice (the rules are given in words and
by one worked example; the details are in an earlier paper we could not read)
  - grid of 25 m, all 714 cells are vertices, edges between orthogonal
    neighbours, cost = length of the edge (so the haul is measured along the
    grid and no two-regime weighting can enter: edge costs add up along a path);
  - cells without earthwork are graded from the start;
  - the fill that exceeds the cut comes from a borrow vertex joined to every
    fill cell at zero cost, as in our LP; a fill cell is graded when the fill
    from the site has arrived;
  - ties between optimal flows are settled by a fixed relative perturbation of
    the edge costs of 1e-7;
  - a cut cell that still has material but no reachable fill is left and
    taken up again later; a candidate for the next cut cell must have a job;
  - "closest" is the straight-line distance between cell centres;
  - one crew works the whole site (they split the flow into connected parts
    that can be given to several crews);
  - the first cut cell: every admissible cell is tried and the spread reported.

Check: the worked example of their Figs. 5 to 7 (first job, state after it,
next cut cell and its reachable fill) is reproduced before the case is run.

Comparison with our plan, both replayed on the same site model with fill
raised as it is hauled: haul measures, states with a sink, machine travel,
and their own criterion applied to our plan (transports that have no route
over graded cells when they are made).

    python analyses/a15_li_lu.py   -> analyses/a15_results.json
"""
import json
import os
import sys
import time
from collections import deque

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import coo_matrix

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)

EPS = 1e-6
ADOPTED = (2, 3, 1, 4, 0)      # 3-4-2-5-1, 0-based
D0, C1, C2, C3 = 100.0, 0.03, 0.015, 5.0


def weight(d):
    d = np.asarray(d, dtype=float)
    return np.where(d <= D0, C1 * d, C3 + C1 * D0 + C2 * (d - D0))


# ----------------------------------------------------------------------------
# Step 2: the planner (generic graph, so that their example can be run)
# ----------------------------------------------------------------------------
class Planner:
    def __init__(self, n, edges, flow, supply, demand, xy):
        """edges: list of (u, v); flow: remaining flow per edge (G_op);
        supply/demand: remaining cut and fill per vertex; xy: coordinates."""
        self.n = n
        self.edges = list(edges)
        self.fl = np.array(flow, dtype=float)
        self.supply = np.array(supply, dtype=float)
        self.demand = np.array(demand, dtype=float)
        self.xy = np.asarray(xy, dtype=float)
        self.out = [[] for _ in range(n)]
        self.inc = [[] for _ in range(n)]
        for e, (u, v) in enumerate(self.edges):
            self.out[u].append((v, e))
            self.inc[v].append((u, e))
        self.jobs = []          # (cut, fill, volume, path of cells in between)

    def graded(self, v):
        return self.supply[v] <= EPS and self.demand[v] <= EPS

    def reachable_fills(self, c, first_only=False):
        """Fill cells with remaining demand that cut cell c can haul to now:
        along edges with remaining flow, every cell in between graded.
        Returns {fill: list of edge ids of the path}."""
        found = {}
        if self.supply[c] <= EPS:
            return found
        prev = {c: None}
        q = deque([c])
        while q:
            u = q.popleft()
            for v, e in self.out[u]:
                if self.fl[e] <= EPS or v in prev:
                    continue
                prev[v] = (u, e)
                if self.demand[v] > EPS:                 # a fill cell: destination
                    path, w = [], v
                    while prev[w] is not None:
                        path.append(prev[w][1])
                        w = prev[w][0]
                    found[v] = path[::-1]
                    if first_only:
                        return found
                elif self.supply[v] <= EPS:              # graded: may be passed
                    q.append(v)
        return found

    def do_job(self, c, f, path):
        V = min(self.supply[c], self.demand[f], min(self.fl[e] for e in path))
        self.supply[c] -= V
        self.demand[f] -= V
        for e in path:
            self.fl[e] -= V
        self.jobs.append((int(c), int(f), float(V), [int(self.edges[e][1]) for e in path[:-1]]))
        return V

    def next_cut(self, cur):
        # Maximum Incoming Flow Rule
        best = None
        for u, e in self.inc[cur]:
            if self.fl[e] > EPS and self.supply[u] > EPS and self.reachable_fills(u, True):
                if best is None or self.fl[e] > best[0] + EPS:
                    best = (self.fl[e], u)
        if best is not None:
            return best[1], "incoming"
        # Closest Cut Cell Rule
        left = np.flatnonzero(self.supply > EPS)
        if len(left) == 0:
            return None, "done"
        d = np.hypot(self.xy[left, 0] - self.xy[cur, 0], self.xy[left, 1] - self.xy[cur, 1])
        for k in np.lexsort((left, np.round(d, 6))):
            u = int(left[k])
            if u != cur and self.reachable_fills(u, True):
                return u, "closest"
        return None, "stuck"

    def run(self, start):
        cur = start
        n_incoming = n_closest = 0
        while True:
            av = self.reachable_fills(cur)
            if av:
                # Maximum Demand Rule
                f = max(av, key=lambda v: (round(self.demand[v], 6), -v))
                self.do_job(cur, f, av[f])
                continue
            cur, how = self.next_cut(cur)
            if cur is None:
                return {"status": how, "changes_by_incoming_flow": n_incoming,
                        "changes_by_closest": n_closest}
            if how == "incoming":
                n_incoming += 1
            else:
                n_closest += 1


def test_paper_example():
    """Figs. 5 to 7 of Li and Lu (2019): nine cells in a 3 x 3 block, numbered
    down the columns, a fill area 11-A beside cell 8 and 'other cells' beside
    cell 9. Cut: 1-7; fill: 8, 9, 11-A, other."""
    name = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "11A", "other"]
    ix = {s: i for i, s in enumerate(name)}
    xy = [(0, 2), (0, 1), (0, 0), (1, 2), (1, 1), (1, 0), (2, 2), (2, 1), (2, 0), (3, 1), (3, 0)]
    supply = [37133, 24797, 21111, 14846, 4497, 3339, 5013, 0, 0, 0, 0]
    demand = [0, 0, 0, 0, 0, 0, 0, 17920, 4915, 25788, 62113]
    flows = {("1", "2"): 37133, ("2", "5"): 19352, ("2", "3"): 42578, ("4", "5"): 14846,
             ("5", "8"): 38695, ("7", "8"): 5013, ("8", "11A"): 25788, ("3", "6"): 63689,
             ("6", "9"): 67028, ("9", "other"): 62113}
    edges = [(ix[a], ix[b]) for a, b in flows]
    P = Planner(len(name), edges, list(flows.values()), supply, demand, xy)
    # balance of their figure
    for v in range(P.n):
        fin = sum(P.fl[e] for _, e in P.inc[v])
        fout = sum(P.fl[e] for _, e in P.out[v])
        assert abs(fin - fout - (demand[v] - supply[v])) < 1e-6, name[v]
    # first job from cut cell 5: (5, 8), no cell in between, V = 4497
    av = P.reachable_fills(ix["5"])
    assert list(av) == [ix["8"]]
    V = P.do_job(ix["5"], ix["8"], av[ix["8"]])
    assert abs(V - 4497) < 1e-6 and P.jobs[0][3] == []
    # state S1 of Fig. 6: cell 5 graded, cell 8 needs 13423, flow 5->8 is 34198
    assert P.graded(ix["5"]) and abs(P.demand[ix["8"]] - 13423) < 1e-6
    assert abs(P.fl[edges.index((ix["5"], ix["8"]))] - 34198) < 1e-6
    # Fig. 7: next cut cell is 2 (Maximum Incoming Flow), its only fill is 8
    nxt, how = P.next_cut(ix["5"])
    assert name[nxt] == "2" and how == "incoming"
    av = P.reachable_fills(nxt)
    assert list(av) == [ix["8"]]
    P.do_job(nxt, ix["8"], av[ix["8"]])
    assert P.jobs[1][:3] == (ix["2"], ix["8"], 13423.0) and P.jobs[1][3] == [ix["5"]]
    # the whole example runs to the end
    P2 = Planner(len(name), edges, list(flows.values()), supply, demand, xy)
    st = P2.run(ix["5"])
    assert st["status"] == "done" and P2.supply.max() <= EPS and P2.demand.max() <= EPS
    return {"jobs_in_example": len(P2.jobs),
            "first_jobs": [(name[c], name[f], V, [name[k] for k in p]) for c, f, V, p in P2.jobs[:3]]}


# ----------------------------------------------------------------------------
# Step 1: the optimizer on the grid
# ----------------------------------------------------------------------------
def optimizer(M, net):
    """Minimum-cost flow between orthogonal neighbours. Returns edges, flows,
    borrow per cell, the objective at the true edge lengths, and the time."""
    n, step = M.n, M.step
    edges = [(u, int(v)) for u in range(n) for v in M.nbr[u] if v >= 0]
    fill = np.flatnonzero(net > EPS)
    borrow_total = float(net.sum())
    assert borrow_total > 0          # fill exceeds cut on this case
    ne = len(edges)
    rng = np.random.default_rng(12345)
    cost = np.concatenate([step * (1.0 + 1e-7 * rng.random(ne)), np.zeros(len(fill))])
    rows, cols, vals = [], [], []
    for e, (u, v) in enumerate(edges):       # inflow - outflow = demand
        rows += [v, u]
        cols += [e, e]
        vals += [1.0, -1.0]
    for k, f in enumerate(fill):             # borrow -> fill cell
        rows.append(int(f))
        cols.append(ne + k)
        vals.append(1.0)
    rows += [n] * len(fill)                  # borrow vertex: all of it is used
    cols += list(range(ne, ne + len(fill)))
    vals += [1.0] * len(fill)
    A = coo_matrix((vals, (rows, cols)), shape=(n + 1, ne + len(fill))).tocsr()
    b = np.concatenate([net, [borrow_total]])
    t = time.perf_counter()
    res = linprog(cost, A_eq=A, b_eq=b, bounds=(0, None), method="highs")
    el = time.perf_counter() - t
    assert res.status == 0, res.message
    x = res.x
    borrow = np.zeros(n)
    borrow[fill] = x[ne:]
    return {"edges": edges, "flow": x[:ne], "borrow": borrow,
            "objective_m3_m": float(step * x[:ne].sum()), "seconds": el,
            "n_variables": int(ne + len(fill)), "n_constraints": int(n + 1)}


# ----------------------------------------------------------------------------
# Evaluation of a plan on the site model
# ----------------------------------------------------------------------------
def haul_measures(M, pairs):
    """pairs: iterable of (cut, fill, volume)."""
    agg = {}
    for c, f, V in pairs:
        agg[(c, f)] = agg.get((c, f), 0.0) + V
    c = np.array([k[0] for k in agg])
    f = np.array([k[1] for k in agg])
    q = np.array(list(agg.values()))
    de = np.hypot(M.X[c] - M.X[f], M.Y[c] - M.Y[f])
    dm = np.abs(M.X[c] - M.X[f]) + np.abs(M.Y[c] - M.Y[f])
    return {"cut_fill_pairs": int(len(q)), "volume_m3": float(q.sum()),
            "haul_volume_straight_1e6_m3m": float((q * de).sum() / 1e6),
            "haul_volume_along_grid_1e6_m3m": float((q * dm).sum() / 1e6),
            "weighted_cost_1e6": float((q * weight(de)).sum() / 1e6),
            "mean_haul_straight_m": float((q * de).sum() / q.sum()),
            "longest_haul_straight_m": float(de.max()),
            "share_of_volume_within_100m": float(q[de <= D0 + 1e-9].sum() / q.sum())}


def replay(M, cut_total, fill_from_site, steps):
    """steps: list of visits; a visit = (cut cell, [(fill, volume), ...]).
    The cut cell is lowered and the fill cells raised by the volumes of the
    visit. Returns the sink count after every visit and the machine travel."""
    z = M.z_existing.copy()
    span = M.z_design - M.z_existing
    sc = []
    for c, hs in steps:
        for f, V in hs:
            z[c] += span[c] * V / cut_total[c]
            z[f] += span[f] * V / M.fill_need[f]
        sc.append(int(M.sinks(z).sum()))
    cells = np.array([c for c, _ in steps])
    travel = float(np.hypot(np.diff(M.X[cells]), np.diff(M.Y[cells])).sum())
    sc = np.array(sc)
    return {"visits_to_cut_cells": int(len(steps)), "states_with_sink": int((sc > 0).sum()),
            "sink_free_states": int((sc == 0).sum()), "max_sinks_in_a_state": int(sc.max()),
            "machine_travel_whole_path_m": travel}


def conflicts(M, cut_total, fill_from_site, steps, active):
    """Their criterion applied to a plan: a transport is in conflict if there
    is no route of orthogonally adjacent cells from its cut cell to its fill
    cell on which every cell in between is graded. A cell is graded when all
    its cut has been removed and all its fill from the site has been placed
    (cells without earthwork are graded from the start).
    Inside a visit the transports are taken in the most favourable order: any
    transport that has a route is made, the grading is updated, and this is
    repeated; a transport is in conflict only if it never gets a route during
    the visit. A plan made by their planner has no conflict by construction."""
    cut_done = np.zeros(M.n)
    recv = np.zeros(M.n)
    n_conf = n_tr = 0
    v_conf = v_tr = 0.0

    def reach_from(c):
        graded = (cut_done >= cut_total - 1e-3) & (recv >= fill_from_site - 1e-3)
        seen = np.zeros(M.n, dtype=bool)
        seen[c] = True
        q = deque([c])
        reach = set()
        while q:
            u = q.popleft()
            for v in M.nbr[u]:
                if v < 0 or seen[v]:
                    continue
                seen[v] = True
                reach.add(int(v))                 # may be a destination
                if graded[v]:
                    q.append(int(v))
        return reach

    for c, hs in steps:
        left = list(hs)
        n_tr += len(left)
        v_tr += sum(V for _, V in left)
        progress = True
        while left and progress:
            progress = False
            reach = reach_from(c)
            for f, V in [h for h in left if h[0] in reach]:
                cut_done[c] += V
                recv[f] += V
                left.remove((f, V))
                progress = True
        for f, V in left:                         # made all the same, over ungraded cells
            n_conf += 1
            v_conf += V
            cut_done[c] += V
            recv[f] += V
    return {"transports": int(n_tr), "in_conflict": int(n_conf),
            "share_of_transports_in_conflict": n_conf / n_tr,
            "share_of_volume_in_conflict": v_conf / v_tr}


def visits_from_jobs(jobs):
    """Consecutive jobs from the same cut cell form one visit."""
    steps = []
    for c, f, V, _ in jobs:
        if steps and steps[-1][0] == c:
            steps[-1][1].append((f, V))
        else:
            steps.append((c, [(f, V)]))
    return steps


# ----------------------------------------------------------------------------
def main():
    import case_zlatibor as cz
    import S4_dynamics as dy

    out = {"scope": {"date": time.strftime("%Y-%m-%d"),
                     "method": "Li and Lu (2019), CACAIE 34:299-315, Sections 4 and 5, as read by us",
                     "note": "see the docstring of a15_li_lu.py for the choices made"}}
    out["check_on_their_example"] = test_paper_example()
    print("their worked example (Figs. 5-7) is reproduced:", out["check_on_their_example"]["first_jobs"])

    g = cz.load_solved_grid()
    M = dy.SiteModel({"df_gridcell": g.df_gridcell, "df_gridstep": g.df_gridstep,
                      "df_transports": g.df_transports})
    net = M.net.copy()
    net[np.abs(net) <= EPS] = 0.0
    active = net != 0
    xy = np.c_[M.X, M.Y]

    # ---- our plan ------------------------------------------------------------
    ours_pairs = [(c, f, q) for p in M.packages for c, hs in M.pkg[p]["hauls"].items() for f, q in hs]
    ours = {"allocation": haul_measures(M, ours_pairs)}
    cut_total_ours = M.cut_total
    fill_site_ours = np.zeros(M.n)
    for c, f, q in ours_pairs:
        fill_site_ours[f] += q
    for fill_rule, key in (("transport", "sequence_fill_as_hauled"), ("layers", "sequence_fill_in_layers")):
        r = M.run(ADOPTED, "face", fill_rule)
        steps = []
        for p in ADOPTED:
            pos = {int(c): k for k, c in enumerate(M.pkg[p]["cells"])}
            for c in r["packages"][p]["sequence"]:
                steps.append((int(c), list(M.pkg[p]["hauls"][int(c)])))
        d = {"visits_to_cut_cells": r["n_states"], "states_with_sink": r["n_states"] - r["dry_states"],
             "machine_travel_whole_path_m": r["travel_m"] + r["transfer_m"]}
        if fill_rule == "transport":
            chk = replay(M, cut_total_ours, fill_site_ours, steps)
            assert chk["states_with_sink"] == d["states_with_sink"], (chk, d)
            assert abs(chk["machine_travel_whole_path_m"] - d["machine_travel_whole_path_m"]) < 1e-6
        d["their_criterion"] = conflicts(M, cut_total_ours, fill_site_ours, steps, active)
        ours[key] = d
    out["ours"] = ours
    print("replay agrees with dynamics.SiteModel on our plan (fill as hauled)")

    # ---- Li and Lu, step 1 -----------------------------------------------------
    op = optimizer(M, net)
    supply0 = np.where(net < 0, -net, 0.0)
    demand0 = np.where(net > 0, net, 0.0) - op["borrow"]      # fill that comes from the site
    demand0[demand0 < EPS] = 0.0
    used = int((op["flow"] > EPS).sum())
    out["li_lu"] = {"optimizer": {k: op[k] for k in ("objective_m3_m", "seconds", "n_variables", "n_constraints")}}
    out["li_lu"]["optimizer"].update(edges_with_flow=used, borrow_m3=float(op["borrow"].sum()),
                                     fill_cells_with_borrow=int((op["borrow"] > EPS).sum()))
    print("optimizer: %d variables, %d constraints, %.2f s; %d edges carry flow; objective %.1f x 10^6 m3 m" % (
        op["n_variables"], op["n_constraints"], op["seconds"], used, op["objective_m3_m"] / 1e6))

    # ---- Li and Lu, step 2, from every admissible first cut cell ---------------
    def plan(start):
        P = Planner(M.n, op["edges"], op["flow"], supply0, demand0, xy)
        st = P.run(start)
        return P, st

    probe = Planner(M.n, op["edges"], op["flow"], supply0, demand0, xy)
    starts = [int(c) for c in np.flatnonzero(supply0 > EPS) if probe.reachable_fills(int(c), True)]
    print("first cut cell: %d admissible cells (cut cells with a fill they can reach at the start)" % len(starts))
    runs = []
    t = time.perf_counter()
    for s in starts:
        P, st = plan(s)
        done = st["status"] == "done" and P.supply.max() <= 1e-3
        steps = visits_from_jobs(P.jobs)
        r = replay(M, supply0, demand0, steps)
        r.update(start_cell=s, start_xy=[float(M.X[s]), float(M.Y[s])], complete=bool(done),
                 jobs=len(P.jobs), status=st["status"],
                 changes_by_incoming_flow=st["changes_by_incoming_flow"],
                 changes_by_closest=st["changes_by_closest"])
        runs.append((r, P.jobs))
    el = time.perf_counter() - t
    assert all(r["complete"] for r, _ in runs), [r["status"] for r, _ in runs if not r["complete"]]
    print("planner: %d runs in %.1f s, all complete" % (len(runs), el))

    # the allocation that the jobs realize is the same for every start? (it need not be)
    hm = [haul_measures(M, [(c, f, V) for c, f, V, _ in jobs]) for _, jobs in runs]
    key = lambda r: (r[0]["states_with_sink"], r[0]["machine_travel_whole_path_m"])
    order = sorted(range(len(runs)), key=lambda i: key(runs[i]))
    best_i, med_i = order[0], order[len(order) // 2]

    def spread(vals):
        v = np.array(vals, dtype=float)
        return [float(v.min()), float(np.median(v)), float(v.max())]

    L = out["li_lu"]
    L["planner"] = {
        "first_cells_tried": len(runs), "seconds_all_runs": el,
        "jobs_min_median_max": spread([r["jobs"] for r, _ in runs]),
        "visits_min_median_max": spread([r["visits_to_cut_cells"] for r, _ in runs]),
        "states_with_sink_min_median_max": spread([r["states_with_sink"] for r, _ in runs]),
        "share_of_states_with_sink_min_median_max": spread(
            [r["states_with_sink"] / r["visits_to_cut_cells"] for r, _ in runs]),
        "machine_travel_m_min_median_max": spread([r["machine_travel_whole_path_m"] for r, _ in runs]),
        "pairs_min_median_max": spread([h["cut_fill_pairs"] for h in hm]),
        "weighted_cost_1e6_min_median_max": spread([h["weighted_cost_1e6"] for h in hm]),
        "haul_volume_straight_min_median_max": spread([h["haul_volume_straight_1e6_m3m"] for h in hm]),
        "haul_volume_along_grid_min_median_max": spread([h["haul_volume_along_grid_1e6_m3m"] for h in hm]),
        "share_within_100m_min_median_max": spread([h["share_of_volume_within_100m"] for h in hm]),
    }
    for name, i in (("best_start", best_i), ("median_start", med_i)):
        r, jobs = runs[i]
        d = dict(r)
        d["allocation"] = hm[i]
        d["their_criterion"] = conflicts(M, supply0, demand0, visits_from_jobs(jobs), active)
        assert d["their_criterion"]["in_conflict"] == 0      # by construction
        if name == "best_start":
            d["jobs_list"] = [[c, f, round(V, 3), p] for c, f, V, p in jobs]
        L[name] = d
    # our allocation measured along the grid, for their objective
    out["ours"]["allocation"]["their_objective_along_grid_1e6_m3m"] = \
        out["ours"]["allocation"]["haul_volume_along_grid_1e6_m3m"]

    def show(label, a, s):
        print("%-34s pairs %4d  haul-vol straight %6.1f  along grid %6.1f  weighted %5.2f  within 100 m %4.1f%%  |"
              "  visits %3d  with sink %3d  travel %6.0f m  conflicts %s" % (
                  label, a["cut_fill_pairs"], a["haul_volume_straight_1e6_m3m"],
                  a["haul_volume_along_grid_1e6_m3m"], a["weighted_cost_1e6"],
                  100 * a["share_of_volume_within_100m"], s["visits_to_cut_cells"], s["states_with_sink"],
                  s["machine_travel_whole_path_m"],
                  "%d of %d (%.0f%% of volume)" % (s["their_criterion"]["in_conflict"], s["their_criterion"]["transports"],
                                                   100 * s["their_criterion"]["share_of_volume_in_conflict"])))

    show("ours, fill as hauled", ours["allocation"], ours["sequence_fill_as_hauled"])
    show("ours, fill in layers", ours["allocation"], ours["sequence_fill_in_layers"])
    show("Li and Lu, best first cell", L["best_start"]["allocation"], L["best_start"])
    show("Li and Lu, median first cell", L["median_start"]["allocation"], L["median_start"])
    for k, v in L["planner"].items():
        print("   %-46s %s" % (k, v))

    with open(os.path.join(HERE, "a15_results.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print("written a15_results.json")


if __name__ == "__main__":
    main()
