"""
Reference volumes for the Zlatibor window, independent of GCM.

Both surfaces are read as 3D faces from the open zlat5.dwg, through the handle
lists of the GCM surface files (top.srf = design, bot.srf = existing), and
sampled at the centres of S x S m squares. Cut and fill are summed per sample,
so nothing is netted above the sample size. The result is compared, per 25 m
cell and in total, with the GCM exports at 25 m and at 12.5 m.

The drawing and the surface files are not part of this repository, so the
script cannot be run from it; its output is stored in exact_volumes_output.txt.
Where the drawing is at hand, the faces are cached next to this script
(zlat5_faces.npz) so that a second run does not need AutoCAD.

    python analyses/review_checks/exact_volumes.py
"""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
BASE = ""   # folder of the GCM surface files top.srf and bot.srf (not part of this repository)
CACHE = os.path.join(HERE, "zlat5_faces.npz")
S = 0.5                      # sample spacing, m
X1, Y1 = 1275.0, 350.0       # the paper's window


def read_faces():
    if os.path.exists(CACHE):
        d = np.load(CACHE)
        return d["top"], d["bot"]
    import pythoncom
    import win32com.client

    def retry(f, n=120):
        for i in range(n):
            try:
                return f()
            except pythoncom.com_error:
                if i == n - 1:
                    raise
                time.sleep(0.25)

    doc = retry(lambda: win32com.client.GetActiveObject("AutoCAD.Application")).ActiveDocument
    assert doc.FullName.lower().endswith("zlat5.dwg"), doc.FullName
    out = {}
    for f, lay in (("top.srf", "top"), ("bot.srf", "bot")):
        hs = [l.strip() for l in open(BASE + f).read().splitlines()][5:]
        t0 = time.time()
        co = []
        for h in hs:
            o = retry(lambda: doc.HandleToObject(h))
            co.append(retry(lambda: o.Coordinates))
        out[lay] = np.array(co, dtype=float).reshape(-1, 4, 3)
        print("%s: %d faces from %s (%.0f s)" % (lay, len(hs), f, time.time() - t0), flush=True)
    np.savez(CACHE, **out)
    return out["top"], out["bot"]


def rasterise(faces):
    """Elevation of a face soup at the sample centres; NaN where no face covers the point."""
    nx, ny = int(round(X1 / S)), int(round(Y1 / S))
    Z = np.full((nx, ny), np.nan)
    tris = []
    for f in faces:
        tris.append(f[[0, 1, 2]])
        if not np.allclose(f[3], f[2]) and not np.allclose(f[3], f[0]):
            tris.append(f[[0, 2, 3]])
    for t in tris:
        (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = t
        det = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(det) < 1e-12:
            continue
        i0 = max(int(np.floor(min(x0, x1, x2) / S - 0.5)), 0)
        i1 = min(int(np.ceil(max(x0, x1, x2) / S - 0.5)), nx - 1)
        j0 = max(int(np.floor(min(y0, y1, y2) / S - 0.5)), 0)
        j1 = min(int(np.ceil(max(y0, y1, y2) / S - 0.5)), ny - 1)
        if i1 < i0 or j1 < j0:
            continue
        xs = (np.arange(i0, i1 + 1) + 0.5) * S
        ys = (np.arange(j0, j1 + 1) + 0.5) * S
        Xg, Yg = np.meshgrid(xs, ys, indexing="ij")
        a = ((y1 - y2) * (Xg - x2) + (x2 - x1) * (Yg - y2)) / det
        b = ((y2 - y0) * (Xg - x2) + (x0 - x2) * (Yg - y2)) / det
        c = 1 - a - b
        inside = (a >= -1e-9) & (b >= -1e-9) & (c >= -1e-9)
        sub = Z[i0:i1 + 1, j0:j1 + 1]
        sub[inside] = (a * z0 + b * z1 + c * z2)[inside]
    return Z, len(tris)


def per_cell(D, cell):
    """Cut and fill per cell (arrays [ix, iy]) from the sample differences D."""
    n = int(round(cell / S))
    nx, ny = D.shape[0] // n, D.shape[1] // n
    B = np.nan_to_num(D).reshape(nx, n, ny, n)
    fill = np.clip(B, 0, None).sum(axis=(1, 3)) * S * S
    cut = -np.clip(B, None, 0).sum(axis=(1, 3)) * S * S
    return cut, fill


def main():
    top, bot = read_faces()
    t0 = time.time()
    Zd, nd = rasterise(top)
    Ze, ne = rasterise(bot)
    D = Zd - Ze
    both = ~np.isnan(D)
    print("design: %d faces -> %d triangles, covers %.1f%% of the window; existing: %d -> %d, covers %.1f%%; both %.1f%% (%.0f s)" % (
        len(top), nd, 100 * (~np.isnan(Zd)).mean(), len(bot), ne, 100 * (~np.isnan(Ze)).mean(), 100 * both.mean(), time.time() - t0))
    ref_cut, ref_fill = -np.clip(np.nan_to_num(D), None, 0).sum() * S * S, np.clip(np.nan_to_num(D), 0, None).sum() * S * S
    print("reference (samples of %.2f m): cut %.0f, fill %.0f, fill - cut %+.0f; deepest cut %.2f m, highest fill %.2f m" % (
        S, ref_cut, ref_fill, ref_fill - ref_cut, np.nanmin(D), np.nanmax(D)))

    for name, cell in (("zlat5-dedup-25m-51x14", 25.0), ("zlat5-dedup-12.5m-102x28", 12.5)):
        gc = pd.read_csv(os.path.join(ROOT, "S2_gridcell.csv") if cell == 25.0
                         else os.path.join(HERE, name + "_gridcell.csv"))
        cut, fill = per_cell(D, cell)
        ix, iy = np.floor(gc.X / cell).astype(int).to_numpy(), np.floor(gc.Y / cell).astype(int).to_numpy()
        rc, rf = cut[ix, iy], fill[ix, iy]
        gcut, gfill = -gc.CUT.to_numpy(), gc.FILL.to_numpy()
        dc, df = gcut - rc, gfill - rf
        net_g, net_r = gfill - gcut, rf - rc
        print("\nGCM at %g m (%d cells): cut %.0f, fill %.0f, fill - cut %+.0f" % (cell, len(gc), gcut.sum(), gfill.sum(), (gfill - gcut).sum()))
        print("   GCM against the reference: cut %+.0f m3 (%+.2f%%), fill %+.0f m3 (%+.2f%%)" % (
            dc.sum(), 100 * dc.sum() / rc.sum(), df.sum(), 100 * df.sum() / rf.sum()))
        print("   per cell, cut: |difference| mean %.1f m3, largest %.1f m3; cells off by more than 5%% and 10 m3: %d of %d with cut" % (
            np.abs(dc).mean(), np.abs(dc).max(), int(((np.abs(dc) > 0.05 * np.maximum(rc, 1e-9)) & (np.abs(dc) > 10)).sum()), int((rc > 1).sum())))
        print("   per cell, fill: |difference| mean %.1f m3, largest %.1f m3; cells off by more than 5%% and 10 m3: %d of %d with fill" % (
            np.abs(df).mean(), np.abs(df).max(), int(((np.abs(df) > 0.05 * np.maximum(rf, 1e-9)) & (np.abs(df) > 10)).sum()), int((rf > 1).sum())))
        print("   per cell, net volume: |difference| mean %.1f m3, largest %.1f m3; sign of the net differs in %d cells (|net| > 10 m3)" % (
            np.abs(net_g - net_r).mean(), np.abs(net_g - net_r).max(),
            int(((np.sign(net_g) != np.sign(net_r)) & (np.abs(net_r) > 10) & (np.abs(net_g) > 10)).sum())))
        worst = np.argsort(-np.abs(dc))[:6]
        print("   largest cut differences (X, Y, GCM, reference): " + "; ".join(
            "%.1f, %.1f: %.0f / %.0f" % (gc.X[i], gc.Y[i], gcut[i], rc[i]) for i in worst))


if __name__ == "__main__":
    sys.exit(main())
