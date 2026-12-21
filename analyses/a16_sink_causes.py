"""
A16: why a state has a sink, with fill placed as it is hauled.

Every sink of every state of a face-advance run is put in one class:

  cut cell or finished cell
    (ii)  a neighbour that is lower on the design surface still stands above
          it and is cut by a LATER package (the cell waits at a package boundary)
    (cur) such a neighbour is cut later in the CURRENT package
    (iv)  the cell itself is shared by two packages and is between its levels
  fill cell that has not received all its fill
    (ii)  the missing fill comes only from a LATER package
    (iii) missing fill comes from the CURRENT package: the cell is enclosed
          by neighbours raised before it (fill cells rise one at a time)
  other   anything else (printed in full)

    python analyses/a16_sink_causes.py            Zlatibor and all synthetic terrains
                                                   -> analyses/a16_results.json
"""
import collections
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import a13_terrain as T  # noqa: E402
import case_zlatibor as cz  # noqa: E402  (path set by a13_terrain)
import S4_dynamics as dy  # noqa: E402

EPS = 1e-6


class Tracer(T.Model):
    """Records the class of every sink after every committed step."""

    def start(self, order):
        self.pos = {p: i for i, p in enumerate(order)}
        self.worked = set()                     # (package, cut cell) already worked
        self.cut_owner = collections.defaultdict(list)
        for q in self.packages:
            for c in self.pkg[q]["cells"]:
                self.cut_owner[int(c)].append(q)
        self.cells = collections.Counter()      # class -> sink cell-states
        self.states = collections.Counter()     # class -> states that hold it
        self.n_sink_states = 0
        self.other = []

    def classify(self, st, p, c, z):
        if self.net[c] > 0 and z[c] < self.z_design[c] - EPS:
            owes = [q for q in st["plan"] if c in st["plan"][q]["pos"]
                    and st["recv"][q][st["plan"][q]["pos"][c]] < st["plan"][q]["v"][st["plan"][q]["pos"][c]] - 1e-6]
            if p in owes:
                return "fill (iii): waits for fill of the current package"
            if any(self.pos[q] > self.pos[p] for q in owes):
                return "fill (ii): waits for fill of a later package"
            return "other"
        # cut cell, finished fill cell or inactive ground: who holds its drain up?
        low = [int(j) for j in self.nbr[c] if j >= 0 and self.z_design[j] < self.z_design[c] - 1e-9
               and z[j] >= z[c] - 1e-9]
        later = cur = False
        for j in low:
            for q in self.cut_owner.get(j, []):
                if (q, j) not in self.worked:
                    later |= self.pos[q] > self.pos[p]
                    cur |= q == p
        shared_mid = (len(self.cut_owner.get(int(c), [])) > 1
                      and abs(z[c] - self.z_design[c]) > EPS and abs(z[c] - self.z_existing[c]) > EPS)
        if later:
            return "cut (ii): lower neighbour is cut by a later package"
        if shared_mid:
            return "cut (iv): shared cell between its two visits"
        if cur:
            return "cut (cur): lower neighbour is cut later in the same package"
        return "other"

    def commit(self, st, p, k, z):
        super().commit(st, p, k, z)
        if not hasattr(self, "pos"):
            return
        self.worked.add((p, int(self.pkg[p]["cells"][k])))
        S = np.flatnonzero(self.sinks(z))
        if len(S) == 0:
            return
        self.n_sink_states += 1
        seen = set()
        for c in S:
            lab = self.classify(st, p, int(c), z)
            self.cells[lab] += 1
            seen.add(lab)
            if lab == "other":
                self.other.append((p + 1, float(self.X[c]), float(self.Y[c]), float(self.net[c]),
                                   float(z[c] - self.z_existing[c]), float(z[c] - self.z_design[c])))
        for lab in seen:
            self.states[lab] += 1


def trace(name, gc, gs, dt, order, model=Tracer):
    M = model({"df_gridcell": gc, "df_gridstep": gs, "df_transports": dt})
    M.start(order)
    r = M.run(order, "face")
    out = {"order": "-".join(str(x + 1) for x in order), "forced": r["forced"],
           "sink_free": r["dry_states"], "n_states": r["n_states"],
           "states_with_sink": M.n_sink_states,
           "sink_cell_states": dict(M.cells), "states_holding_class": dict(M.states)}
    print(f"\n{name}: order {out['order']}, forced {r['forced']}, sink-free {r['dry_states']}/{r['n_states']}")
    for k, v in M.cells.most_common():
        print(f"  {v:4d} sink cell-states in {M.states[k]:3d} states  {k}")
    for o in M.other[:6]:
        print("   other:", o)
    return out


def main():
    res = {}
    g = cz.load_solved_grid()
    res["Zlatibor"] = trace("Zlatibor", g.df_gridcell, g.df_gridstep, g.df_transports, (2, 3, 1, 4, 0))
    assert (res["Zlatibor"]["forced"], res["Zlatibor"]["sink_free"]) == (14, 195)
    with open(os.path.join(HERE, "a13_results.json"), encoding="utf-8") as f:
        A13 = json.load(f)
    for name, kind, Ze, Zd, _ in T.synthetic_cases():
        if name not in A13["cases"]:
            continue
        s = A13["cases"][name]["sequencing"]
        gc, gs, dt, _ = T.solve_case(Ze, Zd)
        order = tuple(int(x) - 1 for x in s["best_order"].split("-"))
        res[name] = trace(name, gc, gs, dt, order)
        assert (res[name]["forced"], res[name]["sink_free"]) == (s["face"]["forced"], s["face"]["sink_free"]), name
    tot = collections.Counter()
    hold = collections.Counter()
    for name, r in res.items():
        if name == "Zlatibor":
            continue
        tot.update(r["sink_cell_states"])
        for k in r["states_holding_class"]:
            hold[k] += 1
    print("\nAll synthetic terrains, sink cell-states by class:")
    n = sum(tot.values())
    for k, v in tot.most_common():
        print(f"  {v:5d} ({100 * v / n:4.1f}%)  on {hold[k]:2d} terrains  {k}")
    res["synthetic_total"] = {"sink_cell_states": dict(tot), "terrains_with_class": dict(hold)}
    with open(os.path.join(HERE, "a16_results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print("written a16_results.json")


if __name__ == "__main__":
    if "--zlatibor" in sys.argv:
        g = cz.load_solved_grid()
        trace("Zlatibor", g.df_gridcell, g.df_gridstep, g.df_transports, (2, 3, 1, 4, 0))
    else:
        main()
