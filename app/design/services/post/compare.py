"""Case comparison (FASE 11.2): fields of run B on run A's surface nodes and the difference A − B.

Same mesh (``mesh_hash`` equal and same node count) → node by node, exact. Otherwise B's nodal fields are
interpolated at A's surface nodes with B's element shape functions (T4 linear, T10 quadratic): every point is
located in B's mesh (k nearest tet centroids, barycentric test, vectorised); points outside B (geometry changed)
take the clipped barycentric projection on the closest candidate and are counted in ``outside_fraction``.
"""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

from app.design.services.post.data import RunData

T10_EDGES = np.array([[0, 1], [1, 2], [0, 2], [0, 3], [1, 3], [2, 3]])


def locate(nodes: np.ndarray, elements: np.ndarray, pts: np.ndarray, k: int = 16, chunk: int = 4096):
    """→ element index (n,), barycentric L (n, 4), distance to the mesh [m] (n,). Points not inside any of their k
    nearest-centroid tets are retried with 4k candidates (elongated tets have far centroids), up to 256."""
    V = nodes[elements[:, :4]]
    T = np.transpose(V[:, 1:] - V[:, :1], (0, 2, 1))
    det = np.linalg.det(T)
    ok = np.abs(det) > 1e-30
    Tinv = np.zeros_like(T)
    Tinv[ok] = np.linalg.inv(T[ok])
    tree = cKDTree(V.mean(axis=1))
    el = np.empty(len(pts), np.int64)
    Lout = np.empty((len(pts), 4))
    dist = np.empty(len(pts))
    todo = np.arange(len(pts))
    k = min(k, len(elements))
    while len(todo):
        last = k >= min(256, len(elements))
        inside_all = np.zeros(len(todo), bool)
        for s in range(0, len(todo), chunk):
            ids = todo[s:s + chunk]
            e, L, dd, ins = _locate_k(V, Tinv, tree, pts[ids], k)
            el[ids], Lout[ids], dist[ids] = e, L, dd
            inside_all[s:s + chunk] = ins
        if last:
            break
        todo = todo[~inside_all]
        k = min(4 * k, 256, len(elements))
    return el, Lout, dist


def _locate_k(V, Tinv, tree, P, k):
    _, cand = tree.query(P, k=k)
    cand = cand.reshape(len(P), k)
    xi = np.einsum('nkij,nkj->nki', Tinv[cand], P[:, None, :] - V[cand, 0])      # (n, k, 3)
    L = np.concatenate([1 - xi.sum(2, keepdims=True), xi], axis=2)               # (n, k, 4)
    score = L.min(2)
    j = score.argmax(1)
    r = np.arange(len(P))
    inside = score[r, j] >= -1e-9
    Lc = np.clip(L, 0, None)
    Lc /= np.maximum(Lc.sum(2, keepdims=True), 1e-300)
    proj = np.einsum('nkv,nkvd->nkd', Lc, V[cand])
    d = np.linalg.norm(proj - P[:, None, :], axis=2)
    jo = d.argmin(1)
    jj = np.where(inside, j, jo)
    return (cand[r, jj], np.where(inside[:, None], L[r, jj], Lc[r, jj]), np.where(inside, 0.0, d[r, jo]), inside)


def shape_values(L: np.ndarray, n_el_nodes: int) -> np.ndarray:
    """Shape functions (n, 4 | 10) from barycentrics (T10 mids in the kernel's VTK order)."""
    if n_el_nodes == 4:
        return L
    corners = L * (2 * L - 1)
    mids = 4 * L[:, T10_EDGES[:, 0]] * L[:, T10_EDGES[:, 1]]
    return np.concatenate([corners, mids], axis=1)


def interpolate(src: RunData, pts: np.ndarray, fields: dict) -> tuple[dict, np.ndarray]:
    el, L, dist = locate(src.nodes, src.elements, pts)
    N = shape_values(L, src.elements.shape[1])
    conn = src.elements[el]
    out = {}
    for name, f in fields.items():
        f = np.asarray(f)
        out[name] = np.einsum('nj,nj...->n...', N, f[conn])
    return out, dist


def compare(a: RunData, b: RunData, same_mesh: bool) -> dict:
    """B's σvM and displacement on A's surface nodes + differences (A − B)."""
    idx = a.surface_nodes
    if same_mesh and len(a.nodes) == len(b.nodes):
        bvm, bu = b.vm[idx], b.u[idx]
        mode, outside = 'exact', 0.0
        dmax = 0.0
    else:
        vals, dist = interpolate(b, a.nodes[idx], {'vm': b.vm, 'u': b.u})
        bvm, bu = vals['vm'], vals['u']
        tol = 0.25 * b.mean_edge()
        mode = 'interpolated'
        outside = float(np.mean(dist > tol)) if len(dist) else 0.0
        dmax = float(dist.max()) if len(dist) else 0.0
    d_vm = a.vm[idx] - bvm
    du = a.u[idx] - bu
    peak = max(float(np.abs(a.vm[idx]).max()), 1e-30)
    return {'nodes': idx, 'b_vm': bvm, 'b_u': bu, 'd_vm': d_vm, 'd_u': du,
            'info': {'mode': mode, 'outside_fraction': outside, 'max_distance_mm': dmax * 1000.0,
                     'max_abs_d_vm_mpa': float(np.abs(d_vm).max() / 1e6) if len(d_vm) else 0.0,
                     'max_rel_d_vm': float(np.abs(d_vm).max() / peak) if len(d_vm) else 0.0,
                     'max_d_u_mm': float(np.linalg.norm(du, axis=1).max() * 1000.0) if len(du) else 0.0,
                     'max_vm_a_mpa': float(a.vm[idx].max() / 1e6), 'max_vm_b_mpa': float(b.vm.max() / 1e6)}}
