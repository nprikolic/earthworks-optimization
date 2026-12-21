"""
S4_dynamics.py - sequencing layer for the Zlatibor cut-and-fill case.

The submitted version took the EXISTING terrain for the
design surface and modelled one package with the rest of the site finished.
This version works the whole site from the existing terrain to the design
surface, package after package (class SiteModel):

    drainage_check / adjacent_dh_guard   surface checks (design by default)
    SiteModel                            site state, steps, drainage per state
    SiteModel.order_package              face advance and the control rules
    SiteModel.best_package_order         package order chosen for drainage
    hilbert_order_3d, serpentine_order_3d, top_down_passes, face_advance_order
                                         orderings of the submitted version,
                                         kept for comparison; not used by main()

Run:  python S4_dynamics.py     (prints the numbers)
"""

import os
import sys
import pickle

import numpy as np

# Headless plotting: Agg + savefig only.
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from mpl_toolkits.mplot3d import Axes3D  # noqa: F401  (registers 3d projection)

# --- Make the modules of this folder importable ------------------------------
PROJ_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJ_DIR not in sys.path:
    sys.path.insert(0, PROJ_DIR)

CACHE_PKL = os.path.join(PROJ_DIR, "_zlatibor_solved_cache.pkl")
FIG_PATH = os.path.join(PROJ_DIR, "dynamics-fig5-contact.png")

GRID_STEP = 25.0  # m, the Zlatibor grid spacing (uniform in X and Y)


# =============================================================================
# Grid bookkeeping helpers (pure numpy)
# =============================================================================
def _cell_index(gridstep_df, step=GRID_STEP):
    """
    Map (X, Y) cell centres onto integer (col, row) lattice indices.

    Returns
    -------
    ix, iy : int arrays
        Integer column / row indices (origin at the min X / min Y cell).
    nx, ny : int
        Lattice extent.
    """
    X = gridstep_df["X"].to_numpy(dtype=float)
    Y = gridstep_df["Y"].to_numpy(dtype=float)
    ix = np.rint((X - X.min()) / step).astype(int)
    iy = np.rint((Y - Y.min()) / step).astype(int)
    return ix, iy, int(ix.max()) + 1, int(iy.max()) + 1


def _build_grid_lookup(gridstep_df, step=GRID_STEP, z_col="Z_design"):
    """Return (ix, iy, Z, occupied2d, z2d) where the 2-D arrays are nx*ny."""
    ix, iy, nx, ny = _cell_index(gridstep_df, step)
    Z = gridstep_df[z_col].to_numpy(dtype=float)
    occupied = np.zeros((nx, ny), dtype=bool)
    z2d = np.full((nx, ny), np.nan, dtype=float)
    occupied[ix, iy] = True
    z2d[ix, iy] = Z
    return ix, iy, Z, occupied, z2d


# =============================================================================
# (a) Drainage check
# =============================================================================
def drainage_check(gridstep_df, step=GRID_STEP, z_override=None,
                   z_col="Z_design"):
    """
    For every grid cell, verify at least one of its four orthogonal (N/S/E/W)
    neighbours is STRICTLY lower than the cell, i.e. surface water has a path
    off the cell and no ponding occurs.

    A cell with no in-grid neighbour at all (isolated) trivially drains to the
    boundary and is treated as passing. The lowest cell(s) on the boundary also
    drain off the site boundary; only an INTERIOR cell whose four neighbours are
    all present and all >= its elevation is flagged as a sink (ponding).

    Parameters
    ----------
    gridstep_df : calc_gridstep output (X, Y, Z_existing, Z_design).
    z_col : which surface to check when z_override is not given.
    step : float
        Grid spacing.
    z_override : 1-D array, optional
        Use these Z values instead of gridstep_df['Z'] (row-aligned). Lets the
        caller re-check drainage on an updated surface during sequencing.

    Returns
    -------
    per_cell_pass : bool array (row-aligned to gridstep_df)
        True if the cell drains.
    global_pass : bool
        True iff every cell drains (no ponding anywhere).
    """
    ix, iy, _, occupied, _ = _build_grid_lookup(gridstep_df, step, z_col)
    nx, ny = occupied.shape
    Z = (gridstep_df[z_col].to_numpy(dtype=float)
         if z_override is None else np.asarray(z_override, dtype=float))

    z2d = np.full((nx, ny), np.nan, dtype=float)
    z2d[ix, iy] = Z

    per_cell_pass = np.ones(len(Z), dtype=bool)
    for k in range(len(Z)):
        cx, cy, cz = ix[k], iy[k], Z[k]
        if not np.isfinite(cz):
            continue  # undefined elevation: skip (no surface to drain)
        neigh_present = False
        drains = False
        boundary = False
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            mx, my = cx + dx, cy + dy
            if not (0 <= mx < nx and 0 <= my < ny) or not occupied[mx, my]:
                boundary = True  # neighbour off-grid => an edge of the site
                continue
            nz = z2d[mx, my]
            if not np.isfinite(nz):
                boundary = True
                continue
            neigh_present = True
            if nz < cz - 1e-9:  # strictly lower neighbour
                drains = True
                break
        # Boundary cells drain off the site; isolated cells trivially drain.
        per_cell_pass[k] = drains or boundary or (not neigh_present)
    return per_cell_pass, bool(per_cell_pass.all())


# =============================================================================
# (b) Adjacent elevation-difference guard
# =============================================================================
def adjacent_dh_guard(gridstep_df, max_dh, step=GRID_STEP, rock_mask=None,
                      z_override=None, z_col="Z_design"):
    """
    Flag adjacent-cell elevation differences (between orthogonal neighbours)
    that exceed `max_dh`. Such steps would be unsafe / untrafficable batters
    for earthmoving plant unless they are in rock (where a steeper face is
    allowed). A pair where either cell is flagged as rock is exempt.

    Parameters
    ----------
    gridstep_df : DataFrame with X, Y, Z.
    max_dh : float
        Maximum permissible elevation difference between adjacent cell centres
        (m). With 25 m spacing, e.g. max_dh = 12.5 m == a 1:2 (50%) working face.
    rock_mask : bool array, optional
        Row-aligned; True where the cell is rock (exempt from the guard).
    z_override : 1-D array, optional
        Use these Z values instead of gridstep_df['Z'].

    Returns
    -------
    flagged_pairs : list of ((i, j), dh)
        Row-index pairs (i < j are adjacent cells) and the offending dH.
    per_cell_flag : bool array (row-aligned)
        True if the cell takes part in at least one non-exempt violation.
    max_observed_dh : float
        Largest adjacent dH found anywhere (diagnostic).
    """
    ix, iy, _, occupied, _ = _build_grid_lookup(gridstep_df, step, z_col)
    nx, ny = occupied.shape
    Z = (gridstep_df[z_col].to_numpy(dtype=float)
         if z_override is None else np.asarray(z_override, dtype=float))
    if rock_mask is None:
        rock_mask = np.zeros(len(Z), dtype=bool)
    rock_mask = np.asarray(rock_mask, dtype=bool)

    # index of each lattice position back to a DataFrame row
    pos_to_row = -np.ones((nx, ny), dtype=int)
    pos_to_row[ix, iy] = np.arange(len(Z))

    flagged_pairs = []
    per_cell_flag = np.zeros(len(Z), dtype=bool)
    max_observed = 0.0
    for k in range(len(Z)):
        cx, cy, cz = ix[k], iy[k], Z[k]
        if not np.isfinite(cz):
            continue
        for dx, dy in ((1, 0), (0, 1)):  # +x and +y only -> each pair once
            mx, my = cx + dx, cy + dy
            if not (0 <= mx < nx and 0 <= my < ny) or not occupied[mx, my]:
                continue
            nrow = pos_to_row[mx, my]
            nz = Z[nrow]
            if not np.isfinite(nz):
                continue
            dh = abs(cz - nz)
            max_observed = max(max_observed, dh)
            if dh > max_dh + 1e-9 and not (rock_mask[k] or rock_mask[nrow]):
                flagged_pairs.append(((k, nrow), float(dh)))
                per_cell_flag[k] = True
                per_cell_flag[nrow] = True
    return flagged_pairs, per_cell_flag, float(max_observed)


# =============================================================================
# (c) 2-D Hilbert curve mapping (implemented from scratch) + 3-D ordering
# =============================================================================
def hilbert_d2xy(order, d):
    """
    Map a 1-D Hilbert distance `d` to (x, y) on a 2**order x 2**order grid.

    Reference algorithm (Wikipedia "Hilbert curve", iterative form). Pure
    integer bit-twiddling; no external dependency.
    """
    n = 1 << order
    x = y = 0
    t = int(d)
    s = 1
    while s < n:
        rx = 1 & (t // 2)
        ry = 1 & (t ^ rx)
        # rotate quadrant
        if ry == 0:
            if rx == 1:
                x = s - 1 - x
                y = s - 1 - y
            x, y = y, x
        x += s * rx
        y += s * ry
        t //= 4
        s <<= 1
    return x, y


def hilbert_xy2d(order, x, y):
    """Inverse of hilbert_d2xy: (x, y) -> Hilbert distance d."""
    n = 1 << order
    rx = ry = 0
    d = 0
    s = n >> 1
    x = int(x)
    y = int(y)
    while s > 0:
        rx = 1 if (x & s) > 0 else 0
        ry = 1 if (y & s) > 0 else 0
        d += s * s * ((3 * rx) ^ ry)
        # rotate
        if ry == 0:
            if rx == 1:
                x = s - 1 - x
                y = s - 1 - y
            x, y = y, x
        s >>= 1
    return d


def _hilbert_curve_points(order):
    """Return the full ordered list of (x, y) lattice points of the curve."""
    n = 1 << order
    return [hilbert_d2xy(order, d) for d in range(n * n)]


def hilbert_order_3d(cells, step=GRID_STEP, z_descending=True,
                     lift_thickness=None):
    """
    Order a set of cut cells along a 3-D Hilbert-like space-filling curve.

    The vertical (z) axis is processed top-down in horizontal LIFTS (the loaded
    machine works the top of the cut first and descends). Within each lift the
    cells are ordered by a 2-D Hilbert curve over the (x, y) lattice; the lift
    is traversed in whichever Hilbert direction CONTINUES from the end point of
    the previous lift (forward on even lifts, reversed on odd lifts -- a
    boustrophedon over the curve) so the 3-D path is continuous and the machine
    does not jump across the cut between lifts.

    Parameters
    ----------
    cells : DataFrame / structured input with columns X, Y, Z.
    step : float
        Grid spacing (for lattice indexing).
    z_descending : bool
        If True (default) lifts go from the highest elevation band down.
    lift_thickness : float, optional
        Vertical band thickness (m). Defaults to a partition into ~ sqrt(n)
        lifts so the demo shows several top-down passes; pass a number to fix
        the lift height physically (e.g. 0.3 m compacted lift).

    Returns
    -------
    order_idx : int array
        Row indices into `cells` giving the visiting order.
    lift_id : int array (row-aligned to order_idx's cells)
        Which lift each cell belongs to (0 = top lift).
    """
    X = np.asarray(cells["X"], dtype=float)
    Y = np.asarray(cells["Y"], dtype=float)
    Z = np.asarray(cells["Z"], dtype=float)
    n = len(X)

    ixf = (X - X.min()) / step
    iyf = (Y - Y.min()) / step
    ix = np.rint(ixf).astype(int)
    iy = np.rint(iyf).astype(int)

    extent = max(ix.max(), iy.max()) + 1
    order = int(np.ceil(np.log2(max(extent, 2))))  # Hilbert curve order

    # Precompute Hilbert distance for every cell's lattice position.
    hdist = np.array([hilbert_xy2d(order, x, y) for x, y in zip(ix, iy)])

    # Partition into lifts (vertical bands), top-down.
    zmin, zmax = Z.min(), Z.max()
    if lift_thickness is None:
        n_lifts = max(2, int(round(np.sqrt(n))))
        edges = np.linspace(zmin, zmax, n_lifts + 1)
    else:
        n_lifts = max(1, int(np.ceil((zmax - zmin) / lift_thickness)))
        edges = zmin + lift_thickness * np.arange(n_lifts + 1)
        edges[-1] = max(edges[-1], zmax + 1e-9)
    # band index 0..n_lifts-1 from bottom; flip for top-down.
    band = np.clip(np.digitize(Z, edges[1:-1]), 0, n_lifts - 1)
    if z_descending:
        band = (n_lifts - 1) - band

    order_idx = []
    lift_id = []
    populated = 0  # count of non-empty lifts processed so far
    for lift in range(n_lifts):
        members = np.where(band == lift)[0]
        if members.size == 0:
            continue
        # sort this lift's members by Hilbert distance
        members = members[np.argsort(hdist[members], kind="stable")]
        # boustrophedon: traverse every other populated lift in reverse Hilbert
        # order so the END of one lift seeds (is spatially near the START of)
        # the next lift, keeping the 3-D top-down path continuous.
        if populated % 2 == 1:
            members = members[::-1]
        order_idx.extend(members.tolist())
        lift_id.extend([lift] * members.size)
        populated += 1
    return np.array(order_idx, dtype=int), np.array(lift_id, dtype=int)


def serpentine_order_3d(cells, step=GRID_STEP, z_descending=True,
                        lift_thickness=None):
    """
    Order a set of cut cells by a top-down boustrophedon (serpentine) sweep.

    Identical lift banding to hilbert_order_3d (so the two orderings are
    directly comparable): the cut is partitioned into horizontal lifts worked
    from the top down. Within each lift the cells are swept row by row with
    alternating row direction (a lawn-mower pattern without the row-return
    jumps of a plain raster scan); every other populated lift is traversed in
    reverse so the end of one lift stays spatially near the start of the next.

    Returns
    -------
    order_idx : int array
        Row indices into `cells` giving the visiting order.
    lift_id : int array (aligned to order_idx)
        Which lift each cell belongs to (0 = top lift).
    """
    X = np.asarray(cells["X"], dtype=float)
    Y = np.asarray(cells["Y"], dtype=float)
    Z = np.asarray(cells["Z"], dtype=float)
    n = len(X)

    ix = np.rint((X - X.min()) / step).astype(int)
    iy = np.rint((Y - Y.min()) / step).astype(int)

    # same lift partition as hilbert_order_3d
    zmin, zmax = Z.min(), Z.max()
    if lift_thickness is None:
        n_lifts = max(2, int(round(np.sqrt(n))))
        edges = np.linspace(zmin, zmax, n_lifts + 1)
    else:
        n_lifts = max(1, int(np.ceil((zmax - zmin) / lift_thickness)))
        edges = zmin + lift_thickness * np.arange(n_lifts + 1)
        edges[-1] = max(edges[-1], zmax + 1e-9)
    band = np.clip(np.digitize(Z, edges[1:-1]), 0, n_lifts - 1)
    if z_descending:
        band = (n_lifts - 1) - band

    order_idx = []
    lift_id = []
    populated = 0
    for lift in range(n_lifts):
        members = np.where(band == lift)[0]
        if members.size == 0:
            continue
        lift_seq = []
        for r, row in enumerate(sorted(np.unique(iy[members]))):
            k = members[iy[members] == row]
            k = k[np.argsort(ix[k], kind="stable")]
            if r % 2 == 1:
                k = k[::-1]
            lift_seq.extend(k.tolist())
        if populated % 2 == 1:
            lift_seq = lift_seq[::-1]
        order_idx.extend(lift_seq)
        lift_id.extend([lift] * len(lift_seq))
        populated += 1
    return np.array(order_idx, dtype=int), np.array(lift_id, dtype=int)


def face_advance_order(cells, gs, z_state0, z_design, gs_xy, step=GRID_STEP,
                       drainage_filter=True):
    """
    Drainage-safe face-advance excavation ordering (ADOPTED).

    Models how a cut is opened in practice: excavation starts at the cut's
    downhill (daylight) end and the working face advances uphill. At every
    step the next cell excavated is one that, once lowered to design grade,
    immediately drains into the already-open cut or the surrounding lower
    ground (i.e. has at least one strictly lower orthogonal neighbor on the
    CURRENT intermediate surface). Among all drainable candidates the one
    nearest the machine's current position is chosen, keeping repositioning
    travel short. Because surfaces only ever descend, cells that drain keep
    draining, so every intermediate state passes the drainage check by
    construction (violations, if geometrically unavoidable, are reported).

    Parameters
    ----------
    cells : DataFrame with X, Y, Z (design/working elevations) of the cluster.
    gs : full-site gridstep DataFrame (for neighbor elevations).
    z_state0 : ndarray
        Initial full-site surface (pre-cut: cluster cells raised by cut depth).
    z_design : ndarray
        Design (final) full-site surface.
    gs_xy : dict
        (round(x,3), round(y,3)) -> row index into gs / z arrays.
    step : float
        Grid spacing.
    drainage_filter : bool
        If False, the drainability test is skipped and the rule degenerates
        to plain greedy nearest-neighbor from the same (lowest) seed cell --
        the unconstrained control reported in the manuscript.

    Returns
    -------
    order_idx : int array
        Row indices into `cells` in excavation order.
    n_forced : int
        Number of steps where no drainable candidate existed and the nearest
        cell was excavated anyway (0 = the whole sequence is drainage-safe).
    """
    X = np.asarray(cells["X"], dtype=float)
    Y = np.asarray(cells["Y"], dtype=float)
    n = len(X)
    rows = np.array([gs_xy[(round(x, 3), round(y, 3))] for x, y in zip(X, Y)])
    z_state = z_state0.copy()

    # neighbor rows (N/S/E/W) for every gs cell involved
    def nbr_rows(x, y):
        out = []
        for dx, dy in ((step, 0), (-step, 0), (0, step), (0, -step)):
            r = gs_xy.get((round(x + dx, 3), round(y + dy, 3)))
            if r is not None:
                out.append(r)
        return out

    nbrs = [nbr_rows(x, y) for x, y in zip(X, Y)]

    def drains_if_cut(k):
        """Would cell k drain once excavated to design grade?"""
        if not drainage_filter:
            return True
        zk = z_design[rows[k]]
        nb = nbrs[k]
        if len(nb) < 4:          # grid-boundary cell: drains off-site (exempt)
            return True
        return any(z_state[r] < zk - 1e-9 for r in nb)

    remaining = set(range(n))
    order = []
    n_forced = 0
    # seed: the lowest-design drainable cell (the daylight end of the cut)
    Zd = np.array([z_design[rows[k]] for k in range(n)])
    seed_cands = [k for k in remaining if drains_if_cut(k)]
    if seed_cands:
        cur = min(seed_cands, key=lambda k: Zd[k])
    else:
        cur = int(np.argmin(Zd))
        n_forced += 1
    order.append(cur)
    remaining.discard(cur)
    z_state[rows[cur]] = z_design[rows[cur]]
    cx, cy = X[cur], Y[cur]

    while remaining:
        cands = [k for k in remaining if drains_if_cut(k)]
        forced = not cands
        if forced:
            cands = list(remaining)
            n_forced += 1
        # nearest drainable candidate; ties -> lower design elevation first
        cur = min(cands, key=lambda k: (np.hypot(X[k] - cx, Y[k] - cy), Zd[k]))
        order.append(cur)
        remaining.discard(cur)
        z_state[rows[cur]] = z_design[rows[cur]]
        cx, cy = X[cur], Y[cur]
    return np.array(order, dtype=int), int(n_forced)


# =============================================================================
# (d) Top-down downhill parallel passes (dozer / scraper)
# =============================================================================
def top_down_passes(cells, step=GRID_STEP, pass_axis="auto"):
    """
    Generate downhill parallel machine passes for a dozer/scraper cluster such
    that the LOADED machine never travels uphill.

    The cut footprint is swept by parallel lanes (rows or columns of the
    lattice, whichever is the longer run -> fewer turns). Each lane is ordered
    so the machine travels from its HIGH end to its LOW end (loaded, downhill);
    successive lanes alternate direction (boustrophedon) so the empty return is
    short. The reported travel counts only the LOADED legs (within-lane moves),
    which must all be downhill.

    Parameters
    ----------
    cells : DataFrame with X, Y, Z.
    step : float
        Grid spacing.
    pass_axis : {'auto', 'x', 'y'}
        Lane orientation. 'auto' picks the lattice axis with the larger extent.

    Returns
    -------
    order_idx : int array
        Row indices into `cells` in pass order.
    lane_id : int array (row-aligned to order_idx)
        Which lane each visited cell belongs to.
    uphill_loaded_legs : int
        Number of within-lane loaded legs that go UPHILL (should be 0).
    """
    X = np.asarray(cells["X"], dtype=float)
    Y = np.asarray(cells["Y"], dtype=float)
    Z = np.asarray(cells["Z"], dtype=float)

    ix = np.rint((X - X.min()) / step).astype(int)
    iy = np.rint((Y - Y.min()) / step).astype(int)

    if pass_axis == "auto":
        pass_axis = "x" if (ix.max() - ix.min()) >= (iy.max() - iy.min()) else "y"

    # lane key = the cross-lane coordinate; along-lane coordinate orders cells
    if pass_axis == "x":
        lane_key, along = iy, ix
    else:
        lane_key, along = ix, iy

    order_idx = []
    lane_id = []
    uphill = 0
    lane_counter = 0
    for L in sorted(np.unique(lane_key)):
        members = np.where(lane_key == L)[0]
        if members.size == 0:
            continue
        # Within the lane, sort high -> low so loaded travel is downhill.
        members = members[np.argsort(-Z[members], kind="stable")]
        # Boustrophedon along the cross-axis only changes which physical end we
        # enter from; the downhill ordering by Z is preserved either way.
        zseq = Z[members]
        # count uphill loaded legs (consecutive z increases)
        uphill += int(np.sum(np.diff(zseq) > 1e-9))
        order_idx.extend(members.tolist())
        lane_id.extend([lane_counter] * members.size)
        lane_counter += 1
    return np.array(order_idx, dtype=int), np.array(lane_id, dtype=int), int(uphill)


# =============================================================================
# Travel-cost helpers
# =============================================================================
def path_length(cells, order_idx, step=GRID_STEP):
    """Total Euclidean travel along the ordered visiting sequence (m)."""
    X = np.asarray(cells["X"], dtype=float)[order_idx]
    Y = np.asarray(cells["Y"], dtype=float)[order_idx]
    if len(order_idx) < 2:
        return 0.0
    return float(np.sum(np.hypot(np.diff(X), np.diff(Y))))


def row_major_order(cells, step=GRID_STEP):
    """Naive lawn-mower order: sort by (row, col) -> raster scan."""
    X = np.asarray(cells["X"], dtype=float)
    Y = np.asarray(cells["Y"], dtype=float)
    ix = np.rint((X - X.min()) / step).astype(int)
    iy = np.rint((Y - Y.min()) / step).astype(int)
    return np.lexsort((ix, iy))  # primary key iy (row), secondary ix (col)


def random_order(cells, rng):
    n = len(cells["X"])
    idx = np.arange(n)
    rng.shuffle(idx)
    return idx


# =============================================================================
# Solved-grid loader
# =============================================================================
def _load_solved():
    """Solve the case and return its DataFrames. No cache: the bipartite LP
    takes well under a second, and the old pickle held the superseded data."""
    import case_zlatibor as cz
    g = cz.load_solved_grid()
    return {
        "df_gridcell": g.df_gridcell,
        "df_gridstep": g.df_gridstep,
        "df_transports": g.df_transports,
        "df_transports_sorted": g.df_transports_sorted,
        "df_clusters": g._df_clusters,
        "d_break": g.d_break,
        "lp_info": getattr(g, "lp_info", None),
    }


def _cluster_cut_cells(P, cluster_id):
    """
    Unique CUT cells of a package as a DataFrame X, Y, Z_existing, Z_design, Z.
    Z = Z_existing: the surface the lift-based orderings (serpentine, Hilbert,
    top-down passes) work down from.

    Endpoint convention: calc_qtt rows are FILL cells and columns CUT cells, and
    build_transports writes rows to start_*. So start_* = FILL, end_* = CUT.
    """
    import pandas as pd
    dt = P["df_transports"]
    gs = P["df_gridstep"]
    sub = dt[dt["cluster"] == cluster_id]
    cuts = sub[["end_x", "end_y"]].drop_duplicates().to_numpy()
    zmap = {(round(r.X, 3), round(r.Y, 3)): (r.Z_existing, r.Z_design)
            for r in gs.itertuples()}
    rows = [(x, y) + zmap[(round(x, 3), round(y, 3))] for x, y in cuts]
    df = pd.DataFrame(rows, columns=["X", "Y", "Z_existing", "Z_design"])
    df["Z"] = df["Z_existing"]
    return df


# =============================================================================
# Staged whole-site model
# =============================================================================
# Adopted fill rule of the site model: "transport" = fill as hauled.
FILL_RULE = "transport"


class SiteModel:
    """
    State of the whole site while the packages are worked one after another.

    Rules:
      * Start: every cell at its EXISTING elevation. End: DESIGN elevation.
      * A step = one cut cell worked by one package. The cell is lowered by
        that package's share of the cell's cut volume (a cell shared by two
        packages is lowered in two visits, in proportion to the volumes).
      * Fill placement (rule 'transport'): each fill cell
        rises as the transports from the worked cut cell arrive, so every step
        carries out the cut-fill pairs of the allocation. Where two packages
        fill the same cell, its depth is split between them by volume, in the
        order the packages are worked. Rule 'layers' (comparison only): the
        fill cells of the package rise in layers parallel to the design
        surface, deepest parts first; the volume placed equals the volume cut
        so far in the package. That rule does not follow the cut-fill pairs:
        on Zlatibor the hauls it implies cost 7.3% more than the allocation.
      * A worked cell moves towards its DESIGN mean level. For 11 cells with
        both cut and fill this is against the sign of their net volume (the
        cell's own cut is placed in the same cell).
      * Finishing state: every cell at design. This closes only the fill
        supplied by the dummy (borrow) node.
    """

    def __init__(self, P, step=GRID_STEP):
        gs = P["df_gridstep"]
        gc = P["df_gridcell"]
        dt = P["df_transports"]
        self.step = step
        self.gs = gs
        self.X = gs["X"].to_numpy(dtype=float)
        self.Y = gs["Y"].to_numpy(dtype=float)
        self.z_existing = gs["Z_existing"].to_numpy(dtype=float)
        self.z_design = gs["Z_design"].to_numpy(dtype=float)
        self.n = len(gs)
        key = lambda x, y: (round(float(x), 3), round(float(y), 3))
        self.row = {key(x, y): i for i, (x, y) in enumerate(zip(self.X, self.Y))}
        net = (gc["SUM"].to_numpy(dtype=float))
        assert np.allclose(gc["X"], self.X) and np.allclose(gc["Y"], self.Y)
        self.net = net

        # orthogonal neighbours; -1 = outside the grid (cell on the site edge)
        self.nbr = -np.ones((self.n, 4), dtype=int)
        for i, (x, y) in enumerate(zip(self.X, self.Y)):
            for j, (dx, dy) in enumerate(((step, 0), (-step, 0), (0, step), (0, -step))):
                self.nbr[i, j] = self.row.get(key(x + dx, y + dy), -1)
        self.edge = (self.nbr < 0).any(axis=1)

        # cells in which a sink is counted: the cells of
        # the works (cells with cut or fill), less the cells that are sinks on the
        # design surface itself. A hollow in ground that is not worked is not part
        # of the sequencing problem, and a low point of the design belongs to the
        # design and its permanent drainage: no order of work removes it. The mask
        # is used by sinks(), that is, by the drainage test and by the count of
        # sink-free states alike.
        self.works = (gc["CUT"].to_numpy(dtype=float) != 0) | (gc["FILL"].to_numpy(dtype=float) != 0)
        self.design_sinks = self.raw_sinks(self.z_design)
        self.counted = self.works & ~self.design_sinks

        # targets of the two stages
        # A worked cell goes to its design mean. In 11 cells that hold both cut
        # and fill the mean moves against the sign of the net volume (a net-cut
        # cell ends up to 0.76 m higher): the cell's own fill is placed with it.
        self.z_cut_target = self.z_design
        self.z_fill_target = self.z_design

        # per package: cut cells, their share of the cell's cut, and the hauls
        self.packages = sorted(int(c) for c in dt["cluster"].unique())
        cut_total = np.zeros(self.n)
        for t in dt.itertuples():
            cut_total[self.row[key(t.end_x, t.end_y)]] += t.qtt
        self.cut_total = cut_total
        self.fill_need = np.where(net > 0, net, 0.0)
        self.pkg = {}
        for p in self.packages:
            sub = dt[dt["cluster"] == p]
            hauls = {}
            vol = {}
            for t in sub.itertuples():
                c = self.row[key(t.end_x, t.end_y)]
                f = self.row[key(t.start_x, t.start_y)]
                hauls.setdefault(c, []).append((f, t.qtt))
                vol[c] = vol.get(c, 0.0) + t.qtt
            cells = np.array(sorted(vol), dtype=int)
            self.pkg[p] = {
                "cells": cells,
                "share": np.array([vol[c] / cut_total[c] for c in cells]),
                "vol": np.array([vol[c] for c in cells]),
                "volume": float(sum(vol.values())),
                "hauls": hauls,
            }

    # ---- drainage -----------------------------------------------------------
    def raw_sinks(self, z):
        """Bool array: interior cells with no strictly lower orthogonal neighbour
        (the geometric test alone, on every cell of the window)."""
        zn = np.where(self.nbr >= 0, z[np.clip(self.nbr, 0, None)], np.inf)
        return ~self.edge & ~(zn < z[:, None] - 1e-9).any(axis=1)

    def sinks(self, z):
        """Bool array: the sinks that are counted. A sink is counted only in a
        cell of the works, and not in a cell that is a sink on the design
        surface (see self.counted)."""
        return self.raw_sinks(z) & self.counted

    def pond_depth(self, z):
        """Depth of standing water in every cell if the surface z were filled
        to its spill levels (priority flood from the cells on the window edge,
        orthogonal neighbours). Zero everywhere on a sink-free surface."""
        import heapq
        filled = np.full(self.n, np.inf)
        seen = np.zeros(self.n, dtype=bool)
        heap = []
        for i in np.flatnonzero(self.edge):
            filled[i] = z[i]
            seen[i] = True
            heapq.heappush(heap, (float(z[i]), int(i)))
        while heap:
            h, i = heapq.heappop(heap)
            for j in self.nbr[i]:
                if j < 0 or seen[j]:
                    continue
                seen[j] = True
                filled[j] = max(z[j], h)
                heapq.heappush(heap, (float(filled[j]), int(j)))
        assert seen.all(), "a cell is not connected to the window edge"
        return filled - z

    # ---- fill plan for a package order ---------------------------------------
    def _plan_fills(self, package_order):
        """Height interval [lo, hi] that each package builds in each of its fill
        cells: the cell's fill depth is split between the packages in proportion
        to the volumes they bring, stacked in the order the packages are worked."""
        span = self.z_fill_target - self.z_existing
        cum = np.zeros(self.n)
        plan = {}
        for p in package_order:
            vol = {}
            for hs in self.pkg[p]["hauls"].values():
                for f, q in hs:
                    vol[f] = vol.get(f, 0.0) + q
            F = np.array(sorted(vol), dtype=int)
            v = np.array([vol[f] for f in F])
            lo = self.z_existing[F] + span[F] * np.minimum(cum[F] / self.fill_need[F], 1.0)
            cum[F] += v
            hi = self.z_existing[F] + span[F] * np.minimum(cum[F] / self.fill_need[F], 1.0)
            plan[p] = {"F": F, "v": v, "lo": lo, "hi": hi,
                       "pos": {f: i for i, f in enumerate(F)},
                       "live": np.abs(hi - lo) > 1e-9}
        return plan

    def _layer(self, fp, t):
        """Fill surface of a package when a fraction t of its volume is placed:
        the design surface lowered by an offset H and clipped to [lo, hi], with
        H set so that the placed volume is t of the total. Deepest parts fill
        first and the top stays parallel to the design surface."""
        lo, hi, v, live = fp["lo"], fp["hi"], fp["v"], fp["live"]
        if t >= 1.0 - 1e-12 or not live.any():
            return hi.copy()
        if t <= 0.0:
            return lo.copy()
        top = self.z_design[fp["F"]]
        w = v[live] / (hi[live] - lo[live])
        target = t * v[live].sum()
        a, b = 0.0, float((top - lo).max())
        for _ in range(40):
            H = 0.5 * (a + b)
            got = (w * (np.clip(top[live] - H, lo[live], hi[live]) - lo[live])).sum()
            if got > target:
                a = H
            else:
                b = H
        return np.clip(top - 0.5 * (a + b), lo, hi)

    # ---- state and steps ----------------------------------------------------
    def new_state(self, package_order, fill_rule=FILL_RULE):
        plan = self._plan_fills(package_order)
        return {"z": self.z_existing.copy(), "cut_frac": np.zeros(self.n),
                "done": {p: 0.0 for p in package_order}, "plan": plan,
                "recv": {p: np.zeros(len(plan[p]["F"])) for p in package_order},
                "fill_rule": fill_rule}

    def z_after_cut(self, st, p, k):
        pk = self.pkg[p]
        c = pk["cells"][k]
        fr = min(st["cut_frac"][c] + pk["share"][k], 1.0)
        return self.z_existing[c] + fr * (self.z_cut_target[c] - self.z_existing[c])

    def after(self, st, p, k):
        """Site surface after working cut cell k of package p (state unchanged).
        fill_rule 'transport': each fill cell rises as the transports from the
        worked cut cell arrive. 'layers': see _layer."""
        pk = self.pkg[p]
        fp = st["plan"][p]
        c = pk["cells"][k]
        z = st["z"].copy()
        z[c] = self.z_after_cut(st, p, k)
        if st["fill_rule"] == "layers":
            t = (st["done"][p] + pk["vol"][k]) / pk["volume"]
            z[fp["F"]] = self._layer(fp, t)
        else:
            recv = st["recv"][p].copy()
            for f, q in pk["hauls"][c]:
                recv[fp["pos"][f]] += q
            z[fp["F"]] = fp["lo"] + (fp["hi"] - fp["lo"]) * np.minimum(recv / fp["v"], 1.0)
        return z

    def commit(self, st, p, k, z):
        pk = self.pkg[p]
        c = pk["cells"][k]
        st["z"] = z
        st["cut_frac"][c] += pk["share"][k]
        st["done"][p] += pk["vol"][k]
        for f, q in pk["hauls"][c]:
            st["recv"][p][st["plan"][p]["pos"][f]] += q

    # ---- ordering of one package on the current site state ------------------
    def order_package(self, st, p, rule, rng=None):
        """
        Work package p from state `st` (modified in place).
        rule: 'face'  nearest cell whose step leaves no sink anywhere on the
                      site, cut and fill (drainage-constrained). If no cell
                      qualifies the step is FORCED: nearest among the cells
                      that leave the fewest sinks.
              'nn'    nearest cell, no drainage test (control),
              'row'   raster order, 'random'.
        The first cell of a package is its lowest cell after cutting (the
        daylight end), subject to the same test under 'face'.
        Returns (order, n_forced, per-step sink counts).
        """
        pk = self.pkg[p]
        cells = pk["cells"]
        n = len(cells)
        X, Y = self.X[cells], self.Y[cells]
        seq, sink_counts, n_forced = [], [], 0

        if rule in ("row", "random"):
            fixed = list(np.lexsort((X, Y))) if rule == "row" else list(rng.permutation(n))
            for k in fixed:
                z = self.after(st, p, k)
                self.commit(st, p, k, z)
                sink_counts.append(int(self.sinks(z).sum()))
            return np.array(fixed, dtype=int), 0, sink_counts

        remaining = set(range(n))
        cur = None
        while remaining:
            cands = sorted(remaining)
            trial = {}
            if rule == "face":
                trial = {k: self.after(st, p, k) for k in cands}
                ns = {k: int(self.sinks(trial[k]).sum()) for k in cands}
                best_n = min(ns.values())
                if best_n > 0:
                    n_forced += 1
                cands = [k for k in cands if ns[k] == best_n]
            zc = {k: self.z_after_cut(st, p, k) for k in cands}
            if cur is None:
                nxt = min(cands, key=lambda k: (zc[k], X[k], Y[k]))
            else:
                nxt = min(cands, key=lambda k: (round(np.hypot(X[k] - X[cur], Y[k] - Y[cur]), 6),
                                                zc[k], X[k], Y[k]))
            z = trial[nxt] if nxt in trial else self.after(st, p, nxt)
            self.commit(st, p, nxt, z)
            sink_counts.append(int(self.sinks(z).sum()))
            seq.append(nxt)
            remaining.discard(nxt)
            cur = nxt
        return np.array(seq, dtype=int), n_forced, sink_counts

    # ---- whole-site run -----------------------------------------------------
    def run(self, package_order, rule="face", fill_rule=FILL_RULE, seed=0):
        """
        Work the packages in the given order. A 'state' is the site after one
        step; the initial (existing) and finishing (design) states are reported
        separately.
        """
        rng = np.random.default_rng(seed)
        st = self.new_state(package_order, fill_rule)
        out = {"order": tuple(package_order), "rule": rule, "fill_rule": fill_rule,
               "packages": {},
               "sinks_existing": int(self.raw_sinks(self.z_existing).sum()),
               "sinks_design": int(self.raw_sinks(self.z_design).sum())}
        tot_travel = tot_transfer = 0.0
        tot_forced = tot_states = tot_dry = 0
        last_xy = None
        for p in package_order:
            cells = self.pkg[p]["cells"]
            seq, forced, sc = self.order_package(st, p, rule, rng=rng)
            xs, ys = self.X[cells][seq], self.Y[cells][seq]
            travel = float(np.hypot(np.diff(xs), np.diff(ys)).sum())
            transfer = 0.0 if last_xy is None else float(
                np.hypot(xs[0] - last_xy[0], ys[0] - last_xy[1]))
            last_xy = (xs[-1], ys[-1])
            dry = int(sum(1 for s in sc if s == 0))
            out["packages"][p] = {"n_steps": len(seq), "travel_m": travel,
                                  "transfer_m": transfer, "forced": forced,
                                  "dry_states": dry, "max_sinks": max(sc),
                                  "sinks_per_step": list(sc),
                                  "sequence": cells[seq]}
            tot_travel += travel
            tot_transfer += transfer
            tot_forced += forced
            tot_states += len(seq)
            tot_dry += dry
        z = st["z"]
        placed = sum(st["recv"][p].sum() for p in package_order)
        out.update(travel_m=tot_travel, transfer_m=tot_transfer, forced=tot_forced,
                   n_states=tot_states, dry_states=tot_dry,
                   cut_complete=bool(np.allclose(st["cut_frac"][self.cut_total > 0], 1.0)),
                   max_gap_to_design_m=float(np.abs(z - self.z_design).max()),
                   borrow_m3=float(self.fill_need.sum() - placed))
        return out

    def replay(self, run):
        """Replay a finished run step by step. Yields (package, cut cell, z,
        fill cells, volume placed in each of them at this step). The volume
        placed is read from the rise of the fill cells, so it holds for either
        fill rule."""
        st = self.new_state(run["order"], run["fill_rule"])
        for p in run["order"]:
            pk, fp = self.pkg[p], st["plan"][p]
            pos = {c: k for k, c in enumerate(pk["cells"])}
            F = fp["F"]
            span = np.where(fp["live"], fp["hi"] - fp["lo"], 1.0)
            for c in run["packages"][p]["sequence"]:
                z0 = st["z"][F].copy()
                z = self.after(st, p, pos[c])
                self.commit(st, p, pos[c], z)
                placed = np.where(fp["live"], (z[F] - z0) / span * fp["v"], 0.0)
                yield p, int(c), z, F, placed

    def realised_hauls(self, run):
        """Hauls implied by a finished run: at every step the volume placed in
        each fill cell is taken from the cut cell worked at that step. Returns
        (plan distance m, volume m3, package) per haul. With fill as hauled
        these are the transports of the allocation; with fill in layers they
        are not."""
        D, Q, PK = [], [], []
        for p, c, _, F, placed in self.replay(run):
            m = placed > 1e-9
            D.append(np.hypot(self.X[F][m] - self.X[c], self.Y[F][m] - self.Y[c]))
            Q.append(placed[m])
            PK.append(np.full(int(m.sum()), p))
        return np.concatenate(D), np.concatenate(Q), np.concatenate(PK)

    def best_package_order(self, rule="face", fill_rule=FILL_RULE):
        """All package orders, ranked by (forced steps, states with a sink,
        travel + transfers). Returns the list of runs, best first."""
        from itertools import permutations
        runs = [self.run(o, rule, fill_rule) for o in permutations(self.packages)]
        runs.sort(key=lambda r: (r["forced"], r["n_states"] - r["dry_states"],
                                 r["travel_m"] + r["transfer_m"], r["order"]))
        return runs


# =============================================================================
# Main: staged whole-site run on Zlatibor
# =============================================================================
def main():
    P = _load_solved()
    M = SiteModel(P)
    dt = P["df_transports"]

    print("=" * 72)
    print("Staged whole-site sequencing, Zlatibor (existing -> design)")
    print("=" * 72)
    print("LP:", P["lp_info"])
    r0 = M.run(M.packages, "face")
    print(f"Sinks on the existing terrain: {r0['sinks_existing']}; "
          f"on the design surface: {r0['sinks_design']} (of {M.n} cells, "
          f"{int((~M.edge).sum())} interior)")
    flagged, _, max_dh = adjacent_dh_guard(M.gs, max_dh=12.5)
    print(f"Adjacent-dH guard on the design surface (max 12.5 m): "
          f"{len(flagged)} pairs flagged, largest {max_dh:.2f} m")
    shared = sum(1 for c in np.flatnonzero(M.cut_total > 0)
                 if sum(c in M.pkg[p]["hauls"] for p in M.packages) > 1)
    print(f"Cut cells: {int((M.cut_total > 0).sum())}, shared by two or more "
          f"packages: {shared}")
    for p in M.packages:
        print(f"  package {p + 1}: {len(M.pkg[p]['cells'])} cut cells, "
              f"{M.pkg[p]['volume']:,.0f} m3")

    runs = M.best_package_order("face")
    best = runs[0]
    forced_all = np.array([r["forced"] for r in runs])
    wet_all = np.array([r["n_states"] - r["dry_states"] for r in runs])
    print(f"\nPackage orders tried: {len(runs)}. Forced steps: min "
          f"{forced_all.min()}, median {np.median(forced_all):.0f}, max "
          f"{forced_all.max()}; orders with none: {(forced_all == 0).sum()}. "
          f"States with a sink: min {wet_all.min()}, median "
          f"{np.median(wet_all):.0f}, max {wet_all.max()}.")
    name = lambda o: "-".join(str(p + 1) for p in o)
    print("Best five orders (forced, states with a sink, travel+transfer m):")
    for r in runs[:5]:
        print(f"  {name(r['order'])}: {r['forced']}, "
              f"{r['n_states'] - r['dry_states']}/{r['n_states']}, "
              f"{r['travel_m'] + r['transfer_m']:.0f}")
    natural = M.run(M.packages, "face")
    print(f"Order 1-2-3-4-5 for comparison: {natural['forced']}, "
          f"{natural['n_states'] - natural['dry_states']}/{natural['n_states']}, "
          f"{natural['travel_m'] + natural['transfer_m']:.0f}")

    order = best["order"]
    print(f"\nAdopted package order: {name(order)}")
    rnd = [M.run(order, "random", seed=s) for s in range(50)]
    table = [("face advance (drainage-constrained)", best),
             ("nearest neighbour (no drainage test)", M.run(order, "nn")),
             ("row-major", M.run(order, "row")),
             ("face advance, fill in layers", M.run(order, "face", "layers")),
             ("nearest neighbour, fill in layers", M.run(order, "nn", "layers"))]
    print(f"{'rule':38s} {'travel m':>9s} {'transfer m':>10s} {'forced':>6s} "
          f"{'dry states':>11s}")
    for label, r in table:
        print(f"{label:38s} {r['travel_m']:9.0f} {r['transfer_m']:10.0f} "
              f"{r['forced']:6d} {r['dry_states']:5d}/{r['n_states']}")
    print(f"{'random (mean of 50)':38s} "
          f"{np.mean([r['travel_m'] for r in rnd]):9.0f} "
          f"{np.mean([r['transfer_m'] for r in rnd]):10.0f} {'-':>6s} "
          f"{np.mean([r['dry_states'] for r in rnd]):5.0f}/{best['n_states']}")
    print("\nPer package, adopted order (travel m | forced | dry states):")
    for p in order:
        line = f"  package {p + 1}:"
        for label, r in table[:3]:
            q = r["packages"][p]
            line += (f"  {label.split()[0]} {q['travel_m']:.0f} | {q['forced']} | "
                     f"{q['dry_states']}/{q['n_steps']}")
        print(line)
    print(f"\nEnd of the last package: cut complete = {best['cut_complete']}, "
          f"fill still to place (borrow) = {best['borrow_m3']:,.0f} m3, largest "
          f"gap to design = {best['max_gap_to_design_m']:.2f} m (closed in the "
          f"finishing state).")

    # loaded hauls: from the cut cell's existing level to the fill's design level
    print("\nLoaded hauls going downhill (cut existing level -> fill design level):")
    key = lambda x, y: (round(float(x), 3), round(float(y), 3))
    for p in M.packages:
        sub = dt[dt["cluster"] == p]
        down = sum(1 for t in sub.itertuples()
                   if M.z_existing[M.row[key(t.end_x, t.end_y)]]
                   >= M.z_design[M.row[key(t.start_x, t.start_y)]] - 1e-9)
        print(f"  package {p + 1}: {down}/{len(sub)}")
    print("=" * 72)
    print("Figure not rebuilt: _build_figure still follows the submitted model.")
    return {"best": best, "runs": runs, "table": table}


def _build_figure(P, cut_cells, seq_order, seq_lift, td_order, pcp,
                  z_design, worked_rows, cutdepth, gs_xy,
                  red_vs_rowmajor, red_vs_random, deep_id):
    """Assemble the Fig. 5 contact sheet and save it."""
    gs = P["df_gridstep"]
    Xall = gs["X"].to_numpy(dtype=float)
    Yall = gs["Y"].to_numpy(dtype=float)

    fig = plt.figure(figsize=(13, 9))

    # ----- Panel row 1: gridstep surface at several sequence steps ----------
    # snapshots: pre-cut, 1/3, 2/3, final (design)
    cell_area = GRID_STEP * GRID_STEP
    snaps = []
    fracs = [0.0, 1 / 3, 2 / 3, 1.0]
    z_pre = z_design.copy()
    for k in range(len(cut_cells)):
        row = worked_rows[k]
        x = cut_cells["X"].iloc[k]; y = cut_cells["Y"].iloc[k]
        z_pre[row] = z_design[row] + cutdepth.get((round(x, 3), round(y, 3)), 0.0)
    for f in fracs:
        z_s = z_pre.copy()
        ncut = int(round(f * len(seq_order)))
        for k in seq_order[:ncut]:
            z_s[worked_rows[k]] = z_design[worked_rows[k]]
        snaps.append(z_s)

    titles = ["pre-cut surface", "1/3 excavated", "2/3 excavated",
              "final design grade"]
    zmin = min(s.min() for s in snaps); zmax = max(s.max() for s in snaps)
    for i, (z_s, ttl) in enumerate(zip(snaps, titles)):
        ax = fig.add_subplot(3, 4, i + 1, projection="3d")
        ax.plot_trisurf(Xall, Yall, z_s, cmap="terrain", linewidth=0,
                        antialiased=True, vmin=zmin, vmax=zmax)
        ax.set_title(ttl, fontsize=9)
        ax.view_init(elev=42, azim=-62)
        ax.set_xticks([]); ax.set_yticks([])
        ax.set_zlim(zmin, zmax)
        ax.tick_params(labelsize=6)
        ax.set_zlabel("Z (m)", fontsize=7)
    fig.text(0.01, 0.935, "(1) Gridstep surface across the excavation sequence "
             "(face advance, deep-cut cluster)", fontsize=10,
             fontweight="bold")

    # ----- Panel (2): drainage all-pass on the grid -------------------------
    ax2 = fig.add_subplot(3, 2, 3)
    good = pcp
    ax2.scatter(Xall[good], Yall[good], c="#1D9E75", s=16, marker="s",
                label=f"drains ({good.sum()})")
    if (~good).any():
        ax2.scatter(Xall[~good], Yall[~good], c="#E24B4A", s=28, marker="x",
                    label=f"ponding ({int((~good).sum())})")
    ax2.set_aspect("equal")
    ax2.set_title("(2) Drainage check on design surface "
                  f"({good.sum()}/{len(good)} drain)", fontsize=10,
                  fontweight="bold")
    ax2.set_xlabel("X (m)", fontsize=8); ax2.set_ylabel("Y (m)", fontsize=8)
    ax2.tick_params(labelsize=7)
    ax2.legend(fontsize=8, loc="lower right", framealpha=0.9)

    # ----- Panel (3): adopted (serpentine) path on the cut cells ------------
    ax3 = fig.add_subplot(3, 2, 4)
    Xc = cut_cells["X"].to_numpy()[seq_order]
    Yc = cut_cells["Y"].to_numpy()[seq_order]
    # colour the path by progress
    pts = np.column_stack([Xc, Yc]).reshape(-1, 1, 2)
    segs = np.concatenate([pts[:-1], pts[1:]], axis=1)
    lc = LineCollection(segs, cmap="plasma",
                        array=np.linspace(0, 1, len(segs)), linewidth=1.8)
    ax3.add_collection(lc)
    sc = ax3.scatter(Xc, Yc, c=cut_cells["Z"].to_numpy()[seq_order],
                     cmap="terrain", s=22, edgecolor="k", linewidth=0.3,
                     zorder=3)
    ax3.scatter([Xc[0]], [Yc[0]], c="lime", s=70, marker="*",
                edgecolor="k", zorder=4, label="start")
    ax3.scatter([Xc[-1]], [Yc[-1]], c="red", s=55, marker="s",
                edgecolor="k", zorder=4, label="end")
    ax3.set_aspect("equal")
    ax3.set_title("(3) Face-advance path over deep-cut cells "
                  f"(cluster {deep_id + 1})", fontsize=10, fontweight="bold")
    ax3.set_xlabel("X (m)", fontsize=8); ax3.set_ylabel("Y (m)", fontsize=8)
    ax3.tick_params(labelsize=7)
    ax3.legend(fontsize=8, loc="upper right")
    cb = fig.colorbar(sc, ax=ax3, shrink=0.8, pad=0.02)
    cb.set_label("cut-cell Z (m)", fontsize=8); cb.ax.tick_params(labelsize=7)

    # ----- Panel (4): travel-comparison bar ----------------------------------
    ax4 = fig.add_subplot(3, 2, 5)
    rm = row_major_order(cut_cells)
    Lrm = path_length(cut_cells, rm)
    Lsp = path_length(cut_cells, seq_order)
    Lh = path_length(cut_cells, hilbert_order_3d(cut_cells)[0])
    Ltd = path_length(cut_cells, td_order)
    rng = np.random.default_rng(0)
    Lr = float(np.mean([path_length(cut_cells, random_order(cut_cells, rng))
                        for _ in range(200)]))
    labels = ["face\nadvance", "row-major", "Hilbert\ntop-down",
              "random\n(mean)", "top-down\npasses"]
    vals = [Lsp, Lrm, Lh, Lr, Ltd]
    colors = ["#1D9E75", "#888780", "#534AB7", "#B4B2A9", "#6BAED6"]
    bars = ax4.bar(labels, vals, color=colors, edgecolor="k", linewidth=0.4)
    for b, v in zip(bars, vals):
        ax4.text(b.get_x() + b.get_width() / 2, v + max(vals) * 0.01,
                 f"{v:,.0f}", ha="center", va="bottom", fontsize=8)
    ax4.set_ylabel("machine repositioning travel (m)", fontsize=8)
    ax4.set_title(f"(4) Travel comparison: face advance adopted "
                  f"({red_vs_rowmajor:+.0f}% vs row-major, "
                  f"{red_vs_random:+.0f}% vs random)", fontsize=10,
                  fontweight="bold")
    ax4.tick_params(labelsize=7)

    # ----- Panel (5): top-down lanes coloured by lane ------------------------
    ax5 = fig.add_subplot(3, 2, 6)
    td_idx, td_lane, _ = top_down_passes(cut_cells)
    Xt = cut_cells["X"].to_numpy()[td_idx]
    Yt = cut_cells["Y"].to_numpy()[td_idx]
    ax5.plot(Xt, Yt, "-", color="#185FA5", linewidth=1.0, alpha=0.7, zorder=2)
    sc5 = ax5.scatter(Xt, Yt, c=td_lane, cmap="tab20", s=24, edgecolor="k",
                      linewidth=0.3, zorder=3)
    ax5.set_aspect("equal")
    ax5.set_title("(5) Top-down parallel passes (loaded = downhill)",
                  fontsize=10, fontweight="bold")
    ax5.set_xlabel("X (m)", fontsize=8); ax5.set_ylabel("Y (m)", fontsize=8)
    ax5.tick_params(labelsize=7)

    fig.suptitle("Fig. 5  Execution-dynamics layer on the Zlatibor case: "
                 "gridstep surface, drainage check, and machine sequencing",
                 fontsize=12, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.925])
    os.makedirs(os.path.dirname(FIG_PATH), exist_ok=True)
    fig.savefig(FIG_PATH, dpi=150, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main()
