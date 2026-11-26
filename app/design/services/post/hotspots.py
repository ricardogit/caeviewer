"""Hot spots (FASE 11.2): local maxima of nodal σvM on the surface, one per region.

A surface node is a candidate when its σvM is ≥ every 1-ring neighbour's. Candidates are taken by decreasing value
and a candidate closer than ``radius`` to an accepted one belongs to that hot spot (non-maximum suppression),
until ``n_max`` hot spots or the value drops under ``min_fraction`` × the peak. Per hot spot: value, point, the
CAD face (face set ``F_<index>``) or named face set it lies on, the area around it above 90 % of its value, the
safety factor against the limit (σy or the declared allowable) and, when an earlier run of the same inputs on
another mesh exists, the change of the value at that point (local mesh convergence).
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp
from scipy.spatial import cKDTree

from app.design.services.post.data import RunData

N_MAX = 8
MIN_FRACTION = 0.3
REGION_FRACTION = 0.9
CONVERGED_TOL = 0.05


def surface_adjacency(tris: np.ndarray, n: int) -> sp.csr_matrix:
    t = tris[:, :3]
    r = np.concatenate([t[:, 0], t[:, 1], t[:, 2], t[:, 1], t[:, 2], t[:, 0]])
    c = np.concatenate([t[:, 1], t[:, 2], t[:, 0], t[:, 0], t[:, 1], t[:, 2]])
    A = sp.coo_matrix((np.ones(len(r), bool), (r, c)), shape=(n, n)).tocsr()
    A.data[:] = True
    return A


def local_maxima(vm: np.ndarray, adj: sp.csr_matrix, nodes_on_surface: np.ndarray) -> np.ndarray:
    """Surface nodes whose value is ≥ every neighbour's (plateaus keep every node; NMS merges them)."""
    out = []
    ip, ix = adj.indptr, adj.indices
    for i in nodes_on_surface:
        nb = ix[ip[i]:ip[i + 1]]
        if len(nb) and vm[i] >= vm[nb].max():
            out.append(i)
    return np.asarray(out, np.int64)


def find(rd: RunData, n_max: int = N_MAX, min_fraction: float = MIN_FRACTION, radius: float | None = None,
         face_sets: dict | None = None) -> dict:
    X, vm = rd.nodes, rd.vm
    surf = rd.surface_nodes
    if not len(surf) or float(vm[surf].max()) <= 0:
        return {'hotspots': [], 'radius_m': 0.0, 'peak_pa': 0.0}
    diag = float(np.linalg.norm(X[surf].max(0) - X[surf].min(0)))
    h = rd.mean_edge()
    r = float(radius) if radius else max(0.06 * diag, 3 * h)
    adj = surface_adjacency(rd.tris, len(X))
    cand = local_maxima(vm, adj, surf)
    cand = cand[np.argsort(-vm[cand], kind='stable')]
    peak = float(vm[surf].max())
    accepted = []
    for i in cand:
        if vm[i] < min_fraction * peak or len(accepted) >= n_max:
            break
        if any(np.linalg.norm(X[i] - X[j]) < r for j in accepted):
            continue
        accepted.append(int(i))
    areas = rd.node_areas()
    node_face = _node_faces(rd, face_sets) if face_sets else {}
    out = []
    for rank, i in enumerate(accepted):
        region = _region(i, vm, adj, X, REGION_FRACTION * vm[i], 2 * r)
        out.append({'rank': rank + 1, 'node': i, 'value_pa': float(vm[i]),
                    'point_mm': (X[i] * 1000.0).tolist(), 'displacement_mm': float(np.linalg.norm(rd.u[i]) * 1000),
                    'region_area_mm2': float(areas[region].sum() * 1e6), 'region_nodes': int(len(region)),
                    'face': (node_face.get(i) or [None])[0], 'faces': node_face.get(i) or []})
    return {'hotspots': out, 'radius_m': r, 'peak_pa': peak, 'mean_edge_m': h}


def _region(seed: int, vm, adj, X, level: float, max_dist: float) -> np.ndarray:
    """Surface nodes connected to ``seed`` with σvM ≥ level and within max_dist (flood fill)."""
    seen = {seed}
    stack = [seed]
    ip, ix = adj.indptr, adj.indices
    x0 = X[seed]
    while stack:
        i = stack.pop()
        for j in ix[ip[i]:ip[i + 1]]:
            if j not in seen and vm[j] >= level and np.linalg.norm(X[j] - x0) <= max_dist:
                seen.add(int(j))
                stack.append(int(j))
    return np.fromiter(seen, np.int64)


def _node_faces(rd: RunData, face_sets: dict) -> dict:
    """node → face set names touching it, smallest face first: a peak on the edge between a hole / fillet and a
    large flat face is reported on the hole / fillet (the feature that concentrates the stress)."""
    touch, total = {}, {}
    for name, tri in face_sets.items():
        tri = np.asarray(tri, np.int64)
        if not len(tri):
            continue
        total[name] = float(_areas(rd.nodes, tri).sum())
        for i in np.unique(tri):                    # T10 faces: mid nodes too (a peak can sit on one)
            touch.setdefault(int(i), []).append(name)
    return {i: sorted(names, key=lambda n: total[n]) for i, names in touch.items()}


def _areas(nodes, tri):
    P = nodes[tri[:, :3]]
    return 0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1)


def assess(result: dict, limit_pa: float | None, limit_source: str | None, relative: bool = False) -> dict:
    """Safety factor / margin per hot spot against ``limit_pa``; modal shapes are relative (no margin)."""
    for hs in result['hotspots']:
        hs['value_mpa'] = hs['value_pa'] / 1e6
        if limit_pa and not relative and hs['value_pa'] > 0:
            sf = limit_pa / hs['value_pa']
            hs['safety_factor'] = sf
            hs['margin'] = sf - 1.0
            hs['status'] = 'fail' if sf < 1 else 'warn' if sf < 1.1 else 'ok'
    result['limit_mpa'] = limit_pa / 1e6 if limit_pa else None
    result['limit_source'] = limit_source
    result['relative'] = relative
    return result


def convergence(result: dict, ref: RunData, ref_info: dict) -> dict:
    """Peak of the reference run (other mesh, same inputs) around each hot spot → relative change. The reference
    value is the max over its surface nodes within half the hot spot radius (at least 1.5 of its element sizes):
    interpolating at the point averages the peak away with lower values of neighbouring faces."""
    pts = ref.nodes[ref.surface_nodes]
    tree = cKDTree(pts)
    rr = max(0.5 * result.get('radius_m', 0.0), 1.5 * ref.mean_edge())
    for hs in result['hotspots']:
        p = np.asarray(hs['point_mm']) / 1000.0
        near = tree.query_ball_point(p, rr)
        if not near:
            hs['convergence'] = None
            continue
        v_ref = float(ref.vm[ref.surface_nodes[near]].max())
        ch = (hs['value_pa'] - v_ref) / hs['value_pa'] if hs['value_pa'] else 0.0
        hs['convergence'] = {'ref_value_mpa': v_ref / 1e6, 'change': ch, 'converged': abs(ch) < CONVERGED_TOL}
    result['convergence_ref'] = {**ref_info, 'search_radius_mm': rr * 1000.0}
    return result
