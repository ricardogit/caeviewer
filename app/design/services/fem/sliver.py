"""Sliver removal on a tetrahedral mesh (FASE 11.7), DB-free.

Gmsh's own optimizers leave slivers (min dihedral ≲ 1° on the example parts): on Cuerpo Relocate3D took the tets under
5° from 418 to 403 and Netgen made the count worse (652, it optimises another measure). This pass works on the corner
tets after Gmsh (T4, or T10 with its mid nodes) with local operations, each accepted only when the smallest
**dihedral angle** of the tets it touches grows by ≥ `MIN_GAIN` (a mean-ratio criterion raised the count: 418 → 433)
and, on T10, no new element is invalid (det J ≤ 0 at the check points):

- **flips** 2-3 (an interior face shared by two tets → three tets around the edge joining their apexes) and **edge
  removal** (an interior edge with a closed ring of 3 … `MAX_RING` tets → 2(k − 2) tets on the best fan
  triangulation of the ring; k = 3 is the 3-2 flip); new edges get straight mid nodes;
- **interior node relocation**: a corner node on no boundary face moves (pattern search from the 1-ring centroid)
  to maximise the smallest dihedral of its tets; its edges are interior, so their mids stay at the midpoints.

Boundary nodes never move and boundary faces never change, so every face set keeps its triangles. What remains are
slivers standing on **needle surface triangles** of CAD faces narrower than the element size (Cuerpo has 0.26 mm
strips 500 mm long) and caps on CAD edges where two faces meet almost flat (removing them would move the CAD edge);
`narrow_faces` lists the first kind.
"""
from __future__ import annotations

import numpy as np

TARGET_DIHEDRAL = 10.0       # degrees: tets below this are candidates
MAX_SWEEPS = 6
SMOOTH_STEPS = 8
MAX_RING = 7                # edge removal for rings of 3 … 7 tets
MIN_GAIN = 0.25             # degrees: an operation must raise the local min dihedral by at least this
EDGES = ((0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3))     # internal T10 mid order
FACES = ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))


_OPP = ((1, 2, 3), (0, 2, 3), (0, 1, 3), (0, 1, 2))     # face opposite vertex i
_PAIRS = ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))  # the two faces meeting at an edge


def _cross(u, v):
    """Row-wise cross product (np.cross is ~5× slower on the small arrays of the local operations)."""
    return np.stack([u[..., 1] * v[..., 2] - u[..., 2] * v[..., 1], u[..., 2] * v[..., 0] - u[..., 0] * v[..., 2],
                     u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]], axis=-1)


def dihedral_min(P: np.ndarray) -> np.ndarray:
    """Minimum dihedral angle [deg] of corner tets P (m, 4, 3): π − angle between outward face normals."""
    N = []
    for i, (a, b, c) in enumerate(_OPP):
        n = _cross(P[:, b] - P[:, a], P[:, c] - P[:, a])
        sgn = np.sign(np.einsum('ij,ij->i', n, P[:, i] - P[:, a]))
        n = n * (-sgn / np.maximum(np.sqrt(np.einsum('ij,ij->i', n, n)), 1e-300))[:, None]
        N.append(n)
    cmin = np.min([np.einsum('ij,ij->i', N[k], N[l]) for k, l in _PAIRS], axis=0)   # smallest angle ↔ largest −n_k·n_l
    return np.degrees(np.arccos(np.clip(-cmin, -1.0, 1.0)))


def _vol(X, a, b, c, d):
    """6 × signed volume of the tet (a, b, c, d), plain floats."""
    ax, ay, az = X[a]
    ux, uy, uz = X[b][0] - ax, X[b][1] - ay, X[b][2] - az
    vx, vy, vz = X[c][0] - ax, X[c][1] - ay, X[c][2] - az
    wx, wy, wz = X[d][0] - ax, X[d][1] - ay, X[d][2] - az
    return float((uy * vz - uz * vy) * wx + (uz * vx - ux * vz) * wy + (ux * vy - uy * vx) * wz)


class _Mesh:
    def __init__(self, nodes, elements):
        self.X = [np.asarray(p, float) for p in nodes]          # list: nodes are appended (new mids)
        self.t10 = elements.shape[1] == 10
        self.C = [tuple(int(x) for x in e[:4]) for e in elements]
        self.alive = [True] * len(self.C)
        self.mid = {}
        if self.t10:
            for e in elements:
                for k, (i, j) in enumerate(EDGES):
                    self.mid.setdefault(_ek(e[i], e[j]), int(e[4 + k]))
        self.f2t, self.e2t, self.n2t = {}, {}, {}
        self.failed = set()                  # nodes whose relocation failed; cleared when a tet around them changes
        self.tried = set()                   # (face | edge, its tets) already tried without success: flips give new
        #                                      tet ids (the key goes stale by itself), a relocation drops its tets' keys
        for t, c in enumerate(self.C):
            self._link(t, c)
        self.bnode = set()
        for k, ts in self.f2t.items():
            if len(ts) == 1:
                self.bnode.update(k)
        self.stats = {'flips_23': 0, 'edge_removals': 0, 'relocated': 0}

    # ── connectivity ──
    def _link(self, t, c):
        for n in c:
            self.failed.discard(n)
            self.n2t.setdefault(n, set()).add(t)
        for f in FACES:
            self.f2t.setdefault(_fk(c[f[0]], c[f[1]], c[f[2]]), set()).add(t)
        for i, j in EDGES:
            self.e2t.setdefault(_ek(c[i], c[j]), set()).add(t)

    def _unlink(self, t):
        c = self.C[t]
        for n in c:
            self.n2t[n].discard(t)
        for f in FACES:
            k = _fk(c[f[0]], c[f[1]], c[f[2]])
            s = self.f2t[k]
            s.discard(t)
            if not s:
                del self.f2t[k]
        for i, j in EDGES:
            k = _ek(c[i], c[j])
            s = self.e2t[k]
            s.discard(t)
            if not s:
                del self.e2t[k]
        self.alive[t] = False

    def _add(self, c):
        self.C.append(tuple(c))
        self.alive.append(True)
        t = len(self.C) - 1
        self._link(t, c)
        if self.t10:
            for i, j in EDGES:
                k = _ek(c[i], c[j])
                if k not in self.mid:
                    self.X.append(0.5 * (self.X[c[i]] + self.X[c[j]]))
                    self.mid[k] = len(self.X) - 1
        return t

    # ── quality ──
    def P(self, cs):
        return np.array([[self.X[i] for i in c] for c in cs])

    def q(self, cs):
        """Quality = min dihedral [deg], negative for inverted tets (the quantity slivers are judged by)."""
        P = self.P(cs)
        v = np.einsum('ij,ij->i', _cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), P[:, 3] - P[:, 0])
        return np.where(v > 0, dihedral_min(P), -1.0)

    def t10_ok(self, cs):
        """New elements valid as T10 (existing curved mids kept, new edges straight)."""
        if not self.t10:
            return True
        from app.design.services.fem.mesh_repair import invalid_t10
        X = []
        for c in cs:
            row = [self.X[i] for i in c]
            for i, j in EDGES:
                m = self.mid.get(_ek(c[i], c[j]))
                row.append(self.X[m] if m is not None else 0.5 * (self.X[c[i]] + self.X[c[j]]))
            X.append(row)
        X = np.array(X)
        el = np.arange(len(cs) * 10).reshape(-1, 10)
        return not invalid_t10(X.reshape(-1, 3), el).any()

    # ── operations ──
    def flip23(self, key):
        ts = self.f2t.get(key)
        if not ts or len(ts) != 2:
            return False
        memo = (key, frozenset(ts))
        if memo in self.tried:
            return False
        self.tried.add(memo)
        t1, t2 = sorted(ts)
        a, b, c = key
        d = next(x for x in self.C[t1] if x not in key)
        e = next(x for x in self.C[t2] if x not in key)
        if _ek(d, e) in self.e2t:
            return False
        X = self.X
        vs = [_vol(X, a, b, d, e), _vol(X, b, c, d, e), _vol(X, c, a, d, e)]
        if not (all(v > 0 for v in vs) or all(v < 0 for v in vs)):
            return False
        new = [(a, b, d, e), (b, c, d, e), (c, a, d, e)] if vs[0] > 0 else [(b, a, d, e), (c, b, d, e), (a, c, d, e)]
        old = [self.C[t1], self.C[t2]]
        if self.q(new).min() <= self.q(old).min() + MIN_GAIN or not self.t10_ok(new):
            return False
        self._unlink(t1)
        self._unlink(t2)
        for n in new:
            self._add(n)
        self.stats['flips_23'] += 1
        return True

    def remove_edge(self, key):
        """Edge removal: an interior edge (a, b) with a closed ring of k ≤ MAX_RING tets is replaced by 2(k − 2) tets
        on a fan triangulation of its ring (k = 3 is the 3-2 flip); the best valid fan wins."""
        ts = self.e2t.get(key)
        if not ts or not 3 <= len(ts) <= MAX_RING:
            return False
        memo = (key, frozenset(ts))
        if memo in self.tried:
            return False
        self.tried.add(memo)
        a, b = key
        pairs = {}
        for t in ts:
            x, y = [v for v in self.C[t] if v not in key]
            pairs.setdefault(x, []).append(y)
            pairs.setdefault(y, []).append(x)
        if len(pairs) != len(ts) or any(len(v) != 2 for v in pairs.values()):
            return False                                 # open ring (boundary edge) or non-manifold
        start = min(pairs)
        ring, prev = [start], None
        while len(ring) < len(ts):
            cur = ring[-1]
            nxt = min(v for v in pairs[cur] if v != prev) if prev is None else next(v for v in pairs[cur] if v != prev)
            prev = cur
            ring.append(nxt)
        k = len(ring)
        X = self.X
        old = [self.C[t] for t in sorted(ts)]
        q_old = self.q(old).min()
        best, qb = None, q_old + MIN_GAIN
        for i in range(k if k > 3 else 1):
            r = ring[i:] + ring[:i]
            tris = [(r[0], r[j], r[j + 1]) for j in range(1, k - 1)]
            if any(_ek(r[0], r[j]) in self.e2t for j in range(2, k - 1)):
                continue                                 # a fan diagonal already exists elsewhere
            if any(_fk(*tr) in self.f2t for tr in tris):
                continue
            va = [_vol(X, *tr, a) for tr in tris]
            vb = [_vol(X, *tr, b) for tr in tris]
            if not ((all(v > 0 for v in va) and all(v < 0 for v in vb))
                    or (all(v < 0 for v in va) and all(v > 0 for v in vb))):
                continue
            new = []
            for (x, y, z), v in zip(tris, va):
                new += [(x, y, z, a), (y, x, z, b)] if v > 0 else [(y, x, z, a), (x, y, z, b)]
            qn = self.q(new).min()
            if qn > qb:
                best, qb = new, qn
        if best is None or not self.t10_ok(best):
            return False
        for t in sorted(ts):
            self._unlink(t)
        for n in best:
            self._add(n)
        self.stats['edge_removals'] += 1
        return True

    def relocate(self, n):
        if n in self.bnode or n in self.failed:
            return False
        ts = sorted(self.n2t.get(n, ()))
        if not ts:
            return False
        cs = [self.C[t] for t in ts]
        x0 = self.X[n].copy()
        P0 = self.P(cs)
        k = [c.index(n) for c in cs]
        rows = np.arange(len(cs))

        def qual(xs):                                  # min dihedral of the tets for each trial position
            P = np.repeat(P0[None], len(xs), 0)
            P[:, rows, k] = xs[:, None, :]
            P = P.reshape(-1, 4, 3)
            v = np.einsum('ij,ij->i', _cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), P[:, 3] - P[:, 0])
            return np.where(v > 0, dihedral_min(P), -1.0).reshape(len(xs), -1).min(1)
        ring = sorted({i for c in cs for i in c} - {n})
        R = np.array([self.X[i] for i in ring])
        L = np.linalg.norm(R - x0, axis=1).mean()
        q0 = qual(x0[None])[0]
        best, qb = x0, q0
        cand = R.mean(0)
        qc = qual(cand[None])[0]
        if qc > qb:
            best, qb = cand, qc
        step = 0.1 * L
        dirs = np.vstack([np.eye(3), -np.eye(3)])
        for _ in range(SMOOTH_STEPS):
            trial = best + step * dirs
            qs = qual(trial)
            i = int(np.argmax(qs))
            if qs[i] > qb:
                best, qb = trial[i], qs[i]
            else:
                step *= 0.5
        if qb <= q0 + MIN_GAIN:
            self.failed.add(n)
            return False
        mids = [self.mid[_ek(c[i], c[j])] for c in cs for i, j in EDGES if n in (c[i], c[j])] if self.t10 else []
        old_mid = {m: self.X[m].copy() for m in mids}
        self.X[n] = best
        for c in cs:
            for i, j in EDGES:
                if self.t10 and n in (c[i], c[j]):
                    self.X[self.mid[_ek(c[i], c[j])]] = 0.5 * (self.X[c[i]] + self.X[c[j]])
        if not self.t10_ok(cs):
            self.X[n] = x0
            for m, x in old_mid.items():
                self.X[m] = x
            self.failed.add(n)
            return False
        for c in cs:                                   # neighbours of the moved node may improve now
            self.failed.difference_update(c)
        self.tried = {mm for mm in self.tried if not (mm[1] & self.n2t[n])}
        self.stats['relocated'] += 1
        return True


def _fk(a, b, c):
    return tuple(sorted((int(a), int(b), int(c))))


def _ek(a, b):
    a, b = int(a), int(b)
    return (a, b) if a < b else (b, a)


def remove_slivers(nodes: np.ndarray, elements: np.ndarray, face_sets: dict,
                   target_deg: float = TARGET_DIHEDRAL, max_sweeps: int = MAX_SWEEPS):
    """→ (nodes, elements, face_sets, report). Elements in canonical internal order (T4 / T10)."""
    import time
    t0 = time.perf_counter()
    nodes = np.asarray(nodes, float)
    elements = np.asarray(elements, np.int64)
    P = nodes[elements[:, :4]]
    d0 = dihedral_min(P)
    before = {'lt_5': int((d0 < 5).sum()), 'lt_10': int((d0 < 10).sum()), 'min_deg': float(d0.min())}
    if before['lt_10'] == 0 and d0.min() >= target_deg:
        return nodes, elements, face_sets, {'before': before, 'after': before, 'sweeps': 0, 'seconds': 0.0}
    m = _Mesh(nodes, elements)
    sweeps = 0
    for sweeps in range(1, max_sweeps + 1):
        live = [t for t in range(len(m.C)) if m.alive[t]]
        dm = dihedral_min(m.P([m.C[t] for t in live]))
        cand = [live[i] for i in np.argsort(dm, kind='stable') if dm[i] < target_deg]
        if not cand:
            break
        changed = 0
        for t in cand:
            if not m.alive[t]:
                continue
            c = m.C[t]
            done = False
            for f in FACES:
                if m.flip23(_fk(*(c[i] for i in f))):
                    done = True
                    break
            if not done:
                for i, j in EDGES:
                    if m.remove_edge(_ek(c[i], c[j])):
                        done = True
                        break
            if not done:
                for n in c:
                    if m.relocate(n):
                        done = True
            changed += done
        if not changed:
            break
    X, els, fs, rep = _finish(m, nodes, elements, face_sets, before, sweeps)
    rep['seconds'] = round(time.perf_counter() - t0, 2)
    return X, els, fs, rep


def _finish(m: _Mesh, nodes, elements, face_sets, before, sweeps):
    live = [t for t in range(len(m.C)) if m.alive[t]]
    X = np.array(m.X)
    if m.t10:
        els = np.array([list(m.C[t]) + [m.mid[_ek(m.C[t][i], m.C[t][j])] for i, j in EDGES] for t in live],
                       dtype=np.int64)
    else:
        els = np.array([m.C[t] for t in live], dtype=np.int64)
    # drop orphan nodes (mids of edges removed by flips), keep the order of the others
    used = np.zeros(len(X), bool)
    used[els.ravel()] = True
    for v in face_sets.values():
        used[np.asarray(v).ravel()] = True
    new_id = np.cumsum(used) - 1
    X = X[used]
    els = new_id[els]
    fs = {k: new_id[np.asarray(v)] for k, v in face_sets.items()}
    d1 = dihedral_min(X[els[:, :4]])
    after = {'lt_5': int((d1 < 5).sum()), 'lt_10': int((d1 < 10).sum()), 'min_deg': float(d1.min())}
    report = {'before': before, 'after': after, 'sweeps': sweeps, **m.stats}
    return X, els, fs, report


def narrow_faces(nodes: np.ndarray, face_sets: dict, h: float, needle_deg: float = 5.0) -> list[dict]:
    """Face sets meshed with needle triangles (min angle < ``needle_deg``) whose mean width 2·area / perimeter is
    below the element size h: thin strips of the CAD that force slivers on the elements standing on them."""
    out = []
    for name, tris in face_sets.items():
        T = np.asarray(tris)[:, :3]
        A = nodes[T]
        ang = []
        for i in range(3):
            u = A[:, (i + 1) % 3] - A[:, i]
            v = A[:, (i + 2) % 3] - A[:, i]
            ang.append(np.degrees(np.arccos(np.clip((u * v).sum(1) / (np.linalg.norm(u, axis=1)
                                                                        * np.linalg.norm(v, axis=1) + 1e-300), -1, 1))))
        needles = int((np.min(ang, 0) < needle_deg).sum())
        if not needles:
            continue
        area = 0.5 * np.linalg.norm(np.cross(A[:, 1] - A[:, 0], A[:, 2] - A[:, 0]), axis=1).sum()
        e = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [0, 2]]]), 1)
        u, cnt = np.unique(e, axis=0, return_counts=True)
        be = u[cnt == 1]
        per = np.linalg.norm(nodes[be[:, 0]] - nodes[be[:, 1]], axis=1).sum()
        width = 2 * area / per if per > 0 else 0.0
        if width < h:
            out.append({'face': name, 'width_m': float(width), 'needles': needles, 'triangles': len(T)})
    return sorted(out, key=lambda r: -r['needles'])
