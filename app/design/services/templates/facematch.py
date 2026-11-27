"""Face mapping between two different parts (FASE 11.10), DB-free.

A template remembers, for every slot (the CAD faces one condition uses), the signatures of its source faces; on a new
part each slot gets the target faces that look most alike **relative to the part**: centroid in bbox-normalised
coordinates (so a longer / thicker variant of the same design maps its end faces onto the end faces), outward normal,
surface type, area and radius relative to the part size (log ratios: a scaled part costs nothing). Per slot a 1:1
assignment (Hungarian) of its k source faces to k target faces. A slot is accepted when the worst pair costs at most
``MAX_COST`` (a change of surface type alone costs ``W_TYPE`` = 3: a hole never maps onto a plane) and no other target
face is almost as good (margin < ``AMBIGUITY``: ``ambiguous``, e.g. two holes placed symmetrically about the source
hole) — a feature that moved (a hole at 33 % of the length instead of 50 %) still maps when it is the only one of its
kind. ``confidence`` = e^(−cost/2) of the worst pair (1 = identical relative geometry). Signatures: {surface_type, area, centroid,
normal, radius, solid} in the part's units; bbox [xmin, ymin, zmin, xmax, ymax, zmax].
"""
from __future__ import annotations

import numpy as np

W_POS, W_NORMAL, W_TYPE, W_AREA, W_RADIUS = 4.0, 2.0, 3.0, 0.5, 0.5
AMBIGUITY = 0.15
MAX_COST = 2.5
MIN_CONFIDENCE = float(np.exp(-MAX_COST / 2))


def _norm_box(bbox):
    b = np.asarray(bbox, float).reshape(2, 3)
    size = np.maximum(b[1] - b[0], 1e-9 * max(float(np.ptp(b, axis=0).max()), 1e-12))
    return b[0], size, float(np.linalg.norm(b[1] - b[0]))


def _features(faces, bbox):
    lo, size, diag = _norm_box(bbox)
    C = np.array([(np.asarray(f['centroid'], float) - lo) / size for f in faces]).reshape(-1, 3)
    N = []
    for f in faces:
        n = np.asarray(f.get('normal') or [0, 0, 0], float)
        N.append(n / np.linalg.norm(n) if np.linalg.norm(n) > 0 else n)
    A = np.array([max(float(f.get('area') or 0.0), 1e-30) / diag ** 2 for f in faces])
    R = np.array([(float(f['radius']) / diag) if f.get('radius') else np.nan for f in faces])
    T = [str(f.get('surface_type') or '') for f in faces]
    return C, np.array(N).reshape(-1, 3), A, R, T


def cost_matrix(src, src_bbox, tgt, tgt_bbox) -> np.ndarray:
    Cs, Ns, As, Rs, Ts = _features(src, src_bbox)
    Ct, Nt, At, Rt, Tt = _features(tgt, tgt_bbox)
    c = W_POS * np.linalg.norm(Cs[:, None, :] - Ct[None, :, :], axis=2)
    hs, ht = np.linalg.norm(Ns, axis=1)[:, None] > 0, np.linalg.norm(Nt, axis=1)[None, :] > 0
    ang = np.arccos(np.clip(Ns @ Nt.T, -1, 1)) / np.pi
    c += W_NORMAL * np.where(hs & ht, ang, np.where(hs == ht, 0.0, 0.5))   # one curved, one plane: half
    c += W_TYPE * (np.array(Ts)[:, None] != np.array(Tt)[None, :])
    c += W_AREA * np.abs(np.log(As[:, None] / At[None, :]))
    rr = np.abs(np.log(Rs[:, None] / Rt[None, :]))
    both = np.isfinite(Rs)[:, None] & np.isfinite(Rt)[None, :]
    c += W_RADIUS * np.where(both, rr, 0.0)
    return c


def match_slot(src, src_bbox, tgt, tgt_bbox) -> dict:
    """Best k distinct target faces for the k source faces of one slot."""
    from scipy.optimize import linear_sum_assignment
    if not src:
        return {'targets': [], 'cost': 0.0, 'confidence': 1.0, 'ambiguous': False}
    if len(tgt) < len(src):
        return {'targets': [], 'cost': float('inf'), 'confidence': 0.0, 'ambiguous': False,
                'error': 'la pieza nueva tiene menos caras que el grupo'}
    C = cost_matrix(src, src_bbox, tgt, tgt_bbox)
    r, c = linear_sum_assignment(C)
    pair = C[r, c]
    worst = float(pair.max())
    amb = False
    for i, j in zip(r, c):                       # runner-up for each source face (other faces than the chosen)
        row = np.delete(C[i], j)
        if len(row) and row.min() - C[i, j] < AMBIGUITY:
            amb = True
    order = np.argsort(r)
    return {'targets': [int(c[k]) for k in order], 'cost': float(pair.sum()), 'worst': worst,
            'confidence': float(np.exp(-worst / 2)), 'ambiguous': bool(amb),
            'pairs': [{'source': int(r[k]), 'target': int(c[k]), 'cost': float(pair[k])} for k in order]}


def match(slots: list, src_bbox, tgt: list, tgt_bbox) -> list:
    """slots [{id, faces [signature]}] → [{id, targets (indices into tgt), confidence, ambiguous, ok}]."""
    out = []
    for s in slots:
        m = match_slot(s.get('faces') or [], src_bbox, tgt, tgt_bbox)
        m['id'] = s['id']
        m['ok'] = bool(m['targets']) and m.get('worst', np.inf) <= MAX_COST and not m['ambiguous']
        out.append(m)
    return out
