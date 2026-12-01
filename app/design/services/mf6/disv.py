"""MODFLOW 6 DISV grid of a Darcy study that is not a box (FASE 10.8), DB-free.

The study domain must have a **single-valued top and bottom** over its footprint: boundary faces within ~6° of vertical
(|n_z| < ``WALL_TOL``: the chord triangles of a curved T10 wall tilt by sagitta / height, 0.02 for 40 m edges on a
500 m radius — a 1e-6 threshold made them top / bottom faces and halved the wall area) are walls, the others are up /
down faces whose projected areas must each equal the footprint's (``AREA_TOL``: an overhang or a cavity covers part of
it twice). Any plan shape (curved walls, re-entrant corners, holes) and any top / bottom elevation (sloping base,
variable thickness, pinch-outs).

Plan cells = **Voronoi cells of a rectangular lattice** (spacing ``hx``, ``hy``) clipped to the footprint polygon:
interior cells are the lattice rectangles (a box gives exactly the DIS grid), the connection between two generators is
perpendicular to their shared edge (what MODFLOW's CVFD assumes: cell centre = the generator), boundary cells are cut
by the walls. Lattice points closer than ``hx·hy``-scaled ``MARGIN`` to the walls are dropped (no slivers). A Voronoi
region that the footprint splits (a notch narrower than a cell) keeps the piece holding its generator; a lost area
> 1e-6 of the footprint → ModelError (refine).

Vertical: ``nlay`` layers of equal fraction of the local thickness (σ-like), cell top / bottom = the surfaces at the
plan cell's **centroid** (a linear surface: area × centroid value = the exact volume). Cell ids (c, l): plan cell c,
layer l from the top (MODFLOW layer l + 1). Arrays per cell are (ncpl, nlay); flat order = c·nlay + l.
"""
from __future__ import annotations

import numpy as np

WALL_TOL = 0.1           # |n_z| / |n| below which a boundary face is a wall
MARGIN = 0.25            # lattice points nearer than MARGIN · min(hx, hy) to a wall are dropped
AREA_TOL = 1e-3          # projected area of the top / bottom vs the footprint
LOST_TOL = 1e-6          # footprint area left out of the clipped Voronoi cells


class PrismError(ValueError):
    pass


# ── footprint and surfaces ───────────────────────────────────────────────────────────────────────────────────────
class Prism:
    """Footprint polygon (shapely) + top / bottom surface triangles (corner coordinates) of a tet mesh."""

    def __init__(self, mesh):
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        from app.design.services.fem import tet_batch as tb
        X = mesh.nodes
        bf = tb.boundary_faces(mesh.elements)[:, :3]
        T = X[bf]
        n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        nn = np.linalg.norm(n, axis=1)
        nz = n[:, 2] / np.where(nn > 0, nn, 1.0)
        up, down = nz > WALL_TOL, nz < -WALL_TOL
        a_up = 0.5 * np.abs(n[up, 2]).sum()
        a_dn = 0.5 * np.abs(n[down, 2]).sum()
        ext = float(np.ptp(X, axis=0).max()) or 1.0
        foot = unary_union([Polygon(t[:, :2]) for t in T[up]]).buffer(0)
        if foot.geom_type != 'Polygon':
            raise PrismError('MODFLOW 6 (DISV): la planta del acuífero no es un único polígono conexo.')
        foot = foot.simplify(1e-9 * ext, preserve_topology=True)
        A = float(foot.area)
        if A <= 0 or abs(a_up / A - 1) > AREA_TOL or abs(a_dn / A - 1) > AREA_TOL:
            raise PrismError('MODFLOW 6 (DISV) necesita un acuífero con techo y base de un solo valor sobre su planta '
                             f'(sin voladizos ni cavidades; área proyectada techo {a_up / A:.4f}, base {a_dn / A:.4f} '
                             'veces la planta).')
        self.footprint, self.area, self.extent = foot, A, ext
        self.top, self.bot = T[up], T[down]
        self.wall_keys = np.sort(bf[~(up | down)], axis=1)            # corner ids of the wall triangles
        self.wall = T[~(up | down)]
        self.zrange = (float(X[:, 2].min()), float(X[:, 2].max()))
        self._st, self._sb = _Surface(self.top), _Surface(self.bot)

    def nearest_wall(self, P):
        """(index into ``wall_keys``, distance) of the wall triangle closest to each point."""
        from scipy.spatial import cKDTree
        W = self.wall
        if not len(W):
            return np.full(len(P), -1), np.full(len(P), np.inf)
        tree = cKDTree(W.mean(1))
        k = min(12, len(W))
        _, cand = tree.query(P, k=k)
        cand = np.atleast_2d(cand).reshape(len(P), k)
        d = np.stack([_point_tri_dist(P, W[cand[:, j]]) for j in range(k)], axis=1)
        j = np.argmin(d, axis=1)
        r = np.arange(len(P))
        return cand[r, j], d[r, j]

    def z_top(self, xy):
        return self._st(xy)

    def z_bot(self, xy):
        return self._sb(xy)

    def top_slope(self, xy):
        """|n_z| of the top surface at the points (recharge on a sloping top acts on the true area)."""
        return self._st.nz(xy)


def _point_tri_dist(P, T):
    """Distance from points P (n,3) to triangles T (n,3,3), row by row (Ericson's closest-point regions)."""
    a, b, c = T[:, 0], T[:, 1], T[:, 2]
    ab, ac, ap = b - a, c - a, P - a
    dot = lambda u, v: np.einsum('ij,ij->i', u, v)       # noqa: E731
    d1, d2 = dot(ab, ap), dot(ac, ap)
    bp, cp = P - b, P - c
    d3, d4, d5, d6 = dot(ab, bp), dot(ac, bp), dot(ab, cp), dot(ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    den = va + vb + vc
    den = np.where(np.abs(den) > 0, den, 1.0)
    v, w = vb / den, vc / den
    Q = a + ab * v[:, None] + ac * w[:, None]                          # interior (the last region)
    done = np.zeros(len(P), bool)

    def put(m, X):
        m = m & ~done
        Q[m] = X[m]
        done[m] = True
    sd = lambda x: np.where(x != 0, x, 1.0)                            # noqa: E731
    put((d1 <= 0) & (d2 <= 0), a)                                      # Ericson's order of the regions
    put((d3 >= 0) & (d4 <= d3), b)
    put((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + ab * (d1 / sd(d1 - d3))[:, None])
    put((d6 >= 0) & (d5 <= d6), c)
    put((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + ac * (d2 / sd(d2 - d6))[:, None])
    put((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0),
        b + (c - b) * ((d4 - d3) / sd((d4 - d3) + (d5 - d6)))[:, None])
    return np.linalg.norm(P - Q, axis=1)


class _Surface:
    """z(x, y) of a single-valued triangulated surface (barycentric in the projected triangle; outside → the nearest
    triangle's plane)."""

    def __init__(self, T):
        from scipy.spatial import cKDTree
        self.T = T
        P = T[:, :, :2]
        self.cent = P.mean(1)
        self.rad = float(np.linalg.norm(P - self.cent[:, None], axis=2).max())
        self.tree = cKDTree(self.cent)
        n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        self._nz = np.abs(n[:, 2]) / np.linalg.norm(n, axis=1)

    def _locate(self, xy):
        xy = np.atleast_2d(np.asarray(xy, float))
        tri = np.zeros(len(xy), int)
        W = np.zeros((len(xy), 3))
        for i, p in enumerate(xy):
            cand = self.tree.query_ball_point(p, self.rad * 1.0001)
            if not cand:
                cand = [int(self.tree.query(p)[1])]
            best, bw, bv = -1, None, -np.inf
            for t in cand:
                a, b, c = self.T[t, :, :2]
                d = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
                if d == 0:
                    continue
                w1 = ((b[0] - p[0]) * (c[1] - p[1]) - (c[0] - p[0]) * (b[1] - p[1])) / d
                w2 = ((c[0] - p[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (c[1] - p[1])) / d
                w = np.array([w1, w2, 1.0 - w1 - w2])
                if w.min() > bv:
                    best, bw, bv = t, w, w.min()
                    if bv >= 0:
                        break
            tri[i], W[i] = best, bw
        return tri, W

    def __call__(self, xy):
        tri, W = self._locate(xy)
        return np.einsum('ij,ij->i', W, self.T[tri, :, 2])

    def nz(self, xy):
        tri, _ = self._locate(xy)
        return self._nz[tri]


# ── plan cells ───────────────────────────────────────────────────────────────────────────────────────────────────
def plan_cells(foot, hx: float, hy: float):
    """(generators (n,2), vertices (nv,2), cells [clockwise vertex index arrays], centroids (n,2), areas (n,))."""
    from scipy.spatial import Voronoi, cKDTree
    from shapely.geometry import Point, Polygon
    from shapely.geometry.polygon import orient
    x0, y0, x1, y1 = foot.bounds
    nx, ny = max(1, int(round((x1 - x0) / hx))), max(1, int(round((y1 - y0) / hy)))
    hx, hy = (x1 - x0) / nx, (y1 - y0) / ny
    gx, gy = x0 + hx * (np.arange(nx) + 0.5), y0 + hy * (np.arange(ny) + 0.5)
    G = np.stack(np.meshgrid(gx, gy, indexing='ij'), -1).reshape(-1, 2)
    inner = foot.buffer(-MARGIN * min(hx, hy))
    keep = np.array([inner.contains(Point(p)) for p in G], bool) if not inner.is_empty else np.zeros(len(G), bool)
    G = G[keep]
    if len(G) < 1:
        raise PrismError('MODFLOW 6 (DISV): la planta es más estrecha que una celda: reduzca el tamaño de celda.')
    W, H = x1 - x0, y1 - y0
    frame = np.array([[x0 - 3 * W, y0 - 3 * H], [x1 + 3 * W, y0 - 3 * H], [x1 + 3 * W, y1 + 3 * H],
                      [x0 - 3 * W, y1 + 3 * H], [0.5 * (x0 + x1), y0 - 3 * H], [0.5 * (x0 + x1), y1 + 3 * H],
                      [x0 - 3 * W, 0.5 * (y0 + y1)], [x1 + 3 * W, 0.5 * (y0 + y1)]])
    if len(G) == 1:
        regions = [foot]
    else:
        vor = Voronoi(np.vstack([G, frame]), qhull_options='Qbb Qc Qz')
        regions = []
        for i in range(len(G)):
            reg = vor.regions[vor.point_region[i]]
            if -1 in reg or len(reg) < 3:
                raise PrismError('MODFLOW 6 (DISV): región de Voronoi abierta (error interno).')
            regions.append(Polygon(vor.vertices[reg]).convex_hull)
    polys, lost = [], 0.0
    for i, r in enumerate(regions):
        c = r.intersection(foot)
        if c.geom_type != 'Polygon':
            parts = [g for g in getattr(c, 'geoms', []) if g.geom_type == 'Polygon']
            mine = [g for g in parts if g.buffer(1e-9 * max(W, H)).contains(Point(G[i]))]
            if not mine:
                raise PrismError('MODFLOW 6 (DISV): celda sin su generador (error interno).')
            lost += sum(g.area for g in parts) - mine[0].area
            c = mine[0]
        if c.interiors:
            raise PrismError('MODFLOW 6 (DISV): una celda rodea un hueco de la planta: reduzca el tamaño de celda.')
        polys.append(orient(c, sign=-1.0))           # clockwise (MODFLOW)
    A_tot = sum(p.area for p in polys)
    if lost > LOST_TOL * foot.area or abs(A_tot / foot.area - 1) > 1e-9 + lost / foot.area:
        raise PrismError(f'MODFLOW 6 (DISV): las celdas no cubren la planta (falta {lost / foot.area:.2e} del área: '
                         'hay entrantes más estrechos que una celda; reduzca el tamaño de celda).')
    # shared vertices: snap coordinates that agree to round-off
    rings = [np.asarray(p.exterior.coords)[:-1] for p in polys]
    allv = np.vstack(rings)
    tol = 1e-9 * max(W, H)
    rep = np.arange(len(allv))
    for a, b in sorted(cKDTree(allv).query_pairs(tol)):
        ra, rb = rep[a], rep[b]
        while rep[ra] != ra:
            ra = rep[ra]
        while rep[rb] != rb:
            rb = rep[rb]
        if ra != rb:
            rep[max(ra, rb)] = min(ra, rb)
    for i in range(len(rep)):
        r = rep[i]
        while rep[r] != r:
            r = rep[r]
        rep[i] = r
    uniq, inv = np.unique(rep, return_inverse=True)
    V = allv[uniq]
    cells, off = [], 0
    for ring in rings:
        ids = inv[off:off + len(ring)]
        off += len(ring)
        ids = [int(v) for k, v in enumerate(ids) if v != ids[k - 1]]
        cells.append(np.array(ids))
    cen = np.array([[p.centroid.x, p.centroid.y] for p in polys])
    area = np.array([p.area for p in polys])
    return G, V, cells, cen, area, (hx, hy)


# ── the grid ─────────────────────────────────────────────────────────────────────────────────────────────────────
class VGrid:
    kind = 'DISV'

    def __init__(self, prism: Prism, hx: float, hy: float, nlay: int):
        self.prism = prism
        self.gen, self.verts, self.cells, self.cen, self.area, (self.hx, self.hy) = plan_cells(prism.footprint, hx, hy)
        self.nlay = int(nlay)
        self.ncpl = len(self.gen)
        self.n = (self.ncpl, self.nlay)
        self.top = prism.z_top(self.cen)
        self.bot = prism.z_bot(self.cen)
        if np.any(self.top - self.bot <= 0):
            raise PrismError('MODFLOW 6 (DISV): espesor nulo o negativo en alguna celda.')
        f = np.arange(self.nlay + 1) / self.nlay
        self.zi = self.top[:, None] - f[None] * (self.top - self.bot)[:, None]      # (ncpl, nlay + 1) from the top
        self.hmax = float(max(self.hx, self.hy, np.sqrt(self.area.max())))
        self._edges = None
        self._tri = None

    # ids / ordering
    def mf(self, c, l) -> tuple:
        return (int(l) + 1, int(c) + 1)

    def mf_order(self, A) -> np.ndarray:
        """(ncpl, nlay) → MODFLOW order (layer, cell)."""
        return np.asarray(A).reshape(self.n).T.ravel()

    def store(self, H, vals, nrow, ncol, ilay):
        H[:, ilay - 1] = vals[:self.ncpl]

    def centres(self) -> np.ndarray:
        zc = 0.5 * (self.zi[:, :-1] + self.zi[:, 1:])
        X = np.repeat(self.gen, self.nlay, axis=0)
        return np.column_stack([X, zc.ravel()])

    def cell_of(self, p) -> tuple:
        c = int(np.argmin(np.sum((self.gen - np.asarray(p[:2], float)) ** 2, axis=1)))     # nearest generator = its cell
        t, b = self.top[c], self.bot[c]
        l = int(np.clip(np.floor((t - p[2]) / (t - b) * self.nlay), 0, self.nlay - 1))
        return (c, l)

    def volumes(self) -> np.ndarray:
        return (self.area[:, None] * -np.diff(self.zi, axis=1)).ravel()

    # boundary faces
    def boundary_edges(self):
        """[(cell, va, vb)] of plan edges used by one cell only (the walls)."""
        if self._edges is None:
            cnt = {}
            for c, ids in enumerate(self.cells):
                for k in range(len(ids)):
                    a, b = int(ids[k]), int(ids[(k + 1) % len(ids)])
                    cnt.setdefault((min(a, b), max(a, b)), []).append((c, a, b))
            self._edges = [v[0] for v in cnt.values() if len(v) == 1]
        return self._edges

    def candidate_faces(self, K):
        """All boundary cell faces: (idx (m,2), centres (m,3), areas (m,), half widths (m,), K normal (m,), lateral
        (m,) bool — wall faces, matched to the mesh by the nearest wall triangle, see ``wall_member``)."""
        idx, cen, area, half, kn, lat = [], [], [], [], [], []
        E = self.boundary_edges()
        if E:
            c = np.array([e[0] for e in E])
            Pa, Pb = self.verts[[e[1] for e in E]], self.verts[[e[2] for e in E]]
            mid = 0.5 * (Pa + Pb)
            L = np.linalg.norm(Pb - Pa, axis=1)
            t = (Pb - Pa) / L[:, None]
            nrm = np.column_stack([t[:, 1], -t[:, 0]])
            d = np.abs(np.einsum('ij,ij->i', self.gen[c] - Pa, nrm))
            zt, zb = self.prism.z_top(mid), self.prism.z_bot(mid)
            for l in range(self.nlay):
                z_hi = zt - l / self.nlay * (zt - zb)
                z_lo = zt - (l + 1) / self.nlay * (zt - zb)
                idx.append(np.column_stack([c, np.full(len(c), l)]))
                cen.append(np.column_stack([mid, 0.5 * (z_hi + z_lo)]))
                area.append(L * (z_hi - z_lo))
                half.append(d)
                k1, k2 = K[c, l, 0], K[c, l, 1]
                kn.append(k1 * k2 / (k2 * nrm[:, 0] ** 2 + k1 * nrm[:, 1] ** 2))
                lat.append(np.ones(len(c), bool))
        thk = (self.top - self.bot) / self.nlay
        cc = np.arange(self.ncpl)
        for l, z, nz in ((0, self.top, self.prism.top_slope(self.cen)), (self.nlay - 1, self.bot, None)):
            idx.append(np.column_stack([cc, np.full(self.ncpl, l)]))
            cen.append(np.column_stack([self.cen, z]))
            area.append(self.area / (nz if nz is not None else self.prism._sb.nz(self.cen)))
            half.append(0.5 * thk)
            kn.append(K[cc, l, 2])
            lat.append(np.zeros(self.ncpl, bool))
        return (np.vstack(idx), np.vstack(cen), np.concatenate(area), np.concatenate(half), np.concatenate(kn),
                np.concatenate(lat))

    def wall_member(self, P, tris) -> np.ndarray:
        """Wall cell faces (centres P) whose nearest wall triangle of the mesh is one of ``tris``: a cell face lies on
        the top polygon's chord, the curved wall's chord triangles tilt away from it by up to the sagitta, so an exact
        point-on-triangle test misses them."""
        wi, dist = self.prism.nearest_wall(P)
        if not len(self.prism.wall_keys):
            return np.zeros(len(P), bool)
        keys = {tuple(k) for k in np.sort(np.asarray(tris)[:, :3], axis=1)}
        own = np.array([tuple(self.prism.wall_keys[i]) in keys for i in wi], bool)
        return own & (dist < 0.5 * self.hmax)

    # input file
    def dis_text(self) -> str:
        from .model import _arr
        out = ['BEGIN options\n  LENGTH_UNITS meters\nEND options\n',
               f'BEGIN dimensions\n  NLAY {self.nlay}\n  NCPL {self.ncpl}\n  NVERT {len(self.verts)}\nEND dimensions\n',
               'BEGIN griddata\n  top\n    INTERNAL\n' + _arr(self.top) + '\n  botm LAYERED\n']
        for l in range(self.nlay):
            out.append('    INTERNAL\n' + _arr(self.zi[:, l + 1]) + '\n')
        out.append('END griddata\nBEGIN vertices\n')
        out += [f'  {i + 1} {x:.15g} {y:.15g}\n' for i, (x, y) in enumerate(self.verts)]
        out.append('END vertices\nBEGIN cell2d\n')
        for c, ids in enumerate(self.cells):
            out.append(f'  {c + 1} {self.gen[c, 0]:.15g} {self.gen[c, 1]:.15g} {len(ids)} '
                       + ' '.join(str(int(v) + 1) for v in ids) + '\n')
        out.append('END cell2d\n')
        return ''.join(out)

    # nodal interpolation
    def interpolate(self, H, pts) -> np.ndarray:
        """Linear in plan on the Delaunay triangles of the generators (linear extrapolation outside their hull),
        linear between the layer centres in the local σ coordinate (extrapolated in the outer half layers)."""
        pts = np.atleast_2d(np.asarray(pts, float))
        H = np.asarray(H, float).reshape(self.n)
        idx, W = self._plan_weights(pts[:, :2])
        Hl = np.einsum('pk,pkl->pl', W, H[idx])                        # (p, nlay)
        zt = np.einsum('pk,pk->p', W, self.top[idx])
        zb = np.einsum('pk,pk->p', W, self.bot[idx])
        if self.nlay == 1:
            return Hl[:, 0]
        s = (zt - pts[:, 2]) / np.where(zt > zb, zt - zb, 1.0) * self.nlay - 0.5   # 0 = centre of the top layer
        k = np.clip(np.floor(s).astype(int), 0, self.nlay - 2)
        f = s - k
        r = np.arange(len(pts))
        return (1 - f) * Hl[r, k] + f * Hl[r, k + 1]

    def _plan_weights(self, xy):
        from scipy.spatial import Delaunay, cKDTree
        if self.ncpl == 1:
            return np.zeros((len(xy), 1), int), np.ones((len(xy), 1))
        if self._tri is None:
            G = self.gen - self.gen.mean(0)
            sv = np.linalg.svd(G, compute_uv=False)
            self._tri = 'line'
            if len(G) >= 3 and sv[1] > 1e-9 * sv[0]:
                # default options (no joggle: QJ makes slivers of collinear hull points, whose transform is NaN)
                tri = Delaunay(self.gen)
                S = tri.simplices
                P = self.gen[S]
                A = 0.5 * np.abs(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]))
                good = np.flatnonzero(A > 1e-9 * self.hx * self.hy)
                self._tri, self._good = tri, good
                self._tcen = cKDTree(P[good].mean(1))
            else:                                       # one row of cells: linear along the row
                d = np.linalg.svd(G)[2][0]
                t = self.gen @ d
                self._line = (d, np.argsort(t), np.sort(t))
        if isinstance(self._tri, str):
            d, order, ts = self._line
            t = xy @ d
            k = np.clip(np.searchsorted(ts, t) - 1, 0, len(ts) - 2)
            f = (t - ts[k]) / (ts[k + 1] - ts[k])
            return np.column_stack([order[k], order[k + 1]]), np.column_stack([1 - f, f])
        tri = self._tri
        s = tri.find_simplex(xy)
        out = s < 0
        if out.any():
            s[out] = self._good[self._tcen.query(xy[out])[1]]
        T = tri.transform[s]
        b = np.einsum('pij,pj->pi', T[:, :2], xy - T[:, 2])
        W = np.column_stack([b, 1 - b.sum(1)])
        return tri.simplices[s], W


def build_grid(mesh, settings: dict) -> VGrid:
    """DISV grid of the study: plan spacing from ``cells`` [nx, ny, nlay] over the footprint's box, else the mean edge
    of the mesh; ``refine`` divides the spacing and multiplies the layers."""
    prism = Prism(mesh)
    x0, y0, x1, y1 = prism.footprint.bounds
    cells = settings.get('cells')
    refine = int(settings.get('refine') or 1)
    if cells:
        nx, ny, nl = (int(v) for v in cells)
        hx, hy = (x1 - x0) / nx, (y1 - y0) / ny
    else:
        from app.design.services.fem import tet_batch as tb
        X = mesh.nodes[mesh.elements[:, :2]]
        h = float(np.linalg.norm(X[:, 1] - X[:, 0], axis=1).mean())
        hx = hy = h
        thick = float(np.abs(tb.volumes(mesh.nodes, mesh.elements[:, :4])).sum()) / prism.area     # mean thickness
        nl = max(1, int(round(thick / h)))
    return VGrid(prism, hx / refine, hy / refine, nl * refine)
