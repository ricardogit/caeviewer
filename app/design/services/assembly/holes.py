"""Automatic bolt proposals (FASE 11.4): coaxial holes through several solids of a CAD assembly.

DB-free core: ``propose_bolts(faces)`` works on per-face triangles (mm, outward winding — the H1c ``view.glb``
tessellation or a mesh boundary), each face {id, index, solid, surface_type, X (k, 3, 3)}. Steps:

1. every cylindrical face → axis (null direction of its normals), centre (circle fit), radius, extent along the axis;
   a *hole* when its outward normals point to the axis (concave), faces of one hole split in halves are merged;
2. holes of different solids on one line (parallel axes, line distance ≲ 5 % r, radii within 25 %, extents
   contiguous) → a stack (≥ 2 solids);
3. at each end of the stack the planar face of the end solid that is normal to the axis, lies at the end and touches
   the hole rim = head / nut seat; an end without one is a tapped hole (the bolt grips its cylinder);
4. size: the largest ISO metric bolt whose medium clearance hole (ISO 273) fits the hole, washer ISO 7089 (≈ 2 d),
   suggested preload 0.7 · Rp0.2 · A_s for class 8.8.

A proposal is a suggestion: the user reviews it before CONNECTOR nodes are created.
"""
from __future__ import annotations

import numpy as np

# ISO metric coarse: (name, d mm, clearance hole medium ISO 273 mm, tap drill mm, stress area A_s mm², washer OD mm)
ISO_BOLTS = [('M3', 3, 3.4, 2.5, 5.03, 7), ('M4', 4, 4.5, 3.3, 8.78, 9), ('M5', 5, 5.5, 4.2, 14.2, 10),
             ('M6', 6, 6.6, 5.0, 20.1, 12), ('M8', 8, 9.0, 6.8, 36.6, 16), ('M10', 10, 11.0, 8.5, 58.0, 20),
             ('M12', 12, 13.5, 10.2, 84.3, 24), ('M14', 14, 15.5, 12.0, 115, 28), ('M16', 16, 17.5, 14.0, 157, 30),
             ('M20', 20, 22.0, 17.5, 245, 37), ('M24', 24, 26.0, 21.0, 353, 44), ('M27', 27, 30.0, 24.0, 459, 50),
             ('M30', 30, 33.0, 26.5, 561, 56), ('M36', 36, 39.0, 32.0, 817, 66)]
RP02_88 = 640.0          # MPa, property class 8.8
PRELOAD_FRACTION = 0.7
MAX_RADIUS_MM = 40.0     # larger cylinders are bores / shafts, not bolt holes


def _unit(v):
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def cylinder(X: np.ndarray) -> dict | None:
    """Axis / centre / radius / extent of a cylindrical face from its triangles (mm)."""
    nr = np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0])
    a = np.linalg.norm(nr, axis=1)
    ok = a > 0
    if ok.sum() < 3:
        return None
    n = nr[ok] / a[ok][:, None]
    M = np.einsum('k,ki,kj->ij', a[ok], n, n)
    ev, V = np.linalg.eigh(M)
    if ev[0] > 0.02 * ev[2] or ev[1] < 0.05 * ev[2]:       # not a cylinder, or a sliver of one
        return None
    ax = V[:, 0]
    ax = ax * (1 if ax[np.argmax(np.abs(ax))] > 0 else -1)
    P = X.reshape(-1, 3)
    e1 = _unit(np.cross(ax, np.eye(3)[np.argmin(np.abs(ax))]))
    e2 = np.cross(ax, e1)
    x, y = P @ e1, P @ e2
    sol = np.linalg.lstsq(np.c_[2 * x, 2 * y, np.ones(len(x))], x * x + y * y, rcond=None)[0]
    r = float(np.sqrt(max(sol[2] + sol[0] ** 2 + sol[1] ** 2, 0)))
    c0 = sol[0] * e1 + sol[1] * e2                         # axis point (component along the axis = 0)
    t = P @ ax
    cen = X.mean(1)[ok]
    radial = cen - c0 - np.outer(cen @ ax, ax)
    concave = float(np.einsum('ki,ki->k', n, radial).sum()) < 0
    ang = np.sort(np.arctan2(y - sol[1], x - sol[0]))
    gaps = np.diff(np.concatenate([ang, [ang[0] + 2 * np.pi]]))
    return {'axis': ax, 'origin': c0, 'radius': r, 't0': float(t.min()), 't1': float(t.max()), 'concave': concave,
            'arc_deg': float(360 - np.degrees(gaps.max()))}


def _coaxial(a: dict, b: dict, rtol: float = 0.05) -> bool:
    if abs(float(a['axis'] @ b['axis'])) < np.cos(np.radians(2)):
        return False
    d = b['origin'] - a['origin']
    d = d - (d @ a['axis']) * a['axis']
    return float(np.linalg.norm(d)) <= rtol * max(a['radius'], b['radius']) + 0.05


def _size(d_hole: float, tapped: bool) -> dict:
    col = 3 if tapped else 2
    fit = [b for b in ISO_BOLTS if b[col] <= d_hole * 1.02]
    if not fit:
        d = 0.9 * d_hole
        return {'bolt': None, 'diameter_mm': round(d, 2), 'washer_d_mm': round(2 * d, 1),
                'stress_area_mm2': round(np.pi * (0.85 * d) ** 2 / 4, 2)}
    name, d, _, _, As, wd = fit[-1]
    return {'bolt': name, 'diameter_mm': float(d), 'washer_d_mm': float(wd), 'stress_area_mm2': float(As)}


def propose_bolts(faces: list, max_radius_mm: float = MAX_RADIUS_MM) -> list:
    """faces: [{id, index, solid, surface_type, X (k, 3, 3) mm}] → bolt proposals (see the module docstring)."""
    holes = []
    for f in faces:
        if f.get('surface_type') != 'cylinder' or not f.get('solid'):
            continue
        c = cylinder(np.asarray(f['X'], float))
        if c is None or not c['concave'] or c['radius'] > max_radius_mm or c['arc_deg'] < 90:
            continue
        for h in holes:                                     # halves of one hole: same solid, axis, radius
            if h['solid'] == f['solid'] and _coaxial(h, c) and abs(h['radius'] - c['radius']) <= 0.02 * c['radius']:
                h['faces'].append(f['id'])
                t0, t1 = sorted((c['t0'], c['t1']) if float(h['axis'] @ c['axis']) > 0 else (-c['t1'], -c['t0']))
                h['t0'], h['t1'] = min(h['t0'], t0), max(h['t1'], t1)
                break
        else:
            holes.append({**c, 'solid': f['solid'], 'faces': [f['id']]})
    planes = []
    for f in faces:
        if f.get('surface_type') != 'plane' or not f.get('solid'):
            continue
        X = np.asarray(f['X'], float)
        nr = np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]).sum(0)
        if np.linalg.norm(nr) > 0:
            planes.append({'id': f['id'], 'solid': f['solid'], 'n': _unit(nr), 'P': X.reshape(-1, 3)})

    used, out = set(), []
    for i, h in enumerate(holes):
        if i in used:
            continue
        ax = h['axis']
        group = [i] + [j for j in range(i + 1, len(holes)) if j not in used and holes[j]['solid'] != h['solid']
                       and _coaxial(h, holes[j]) and abs(holes[j]['radius'] - h['radius']) <= 0.25 * h['radius']]
        if len({holes[j]['solid'] for j in group}) < 2:
            continue
        ext = []
        for j in group:                                     # extents along the first hole's axis (absolute)
            g = holes[j]
            s = 1.0 if float(g['axis'] @ ax) > 0 else -1.0
            lo, hi = sorted((s * g['t0'], s * g['t1']))
            ext.append((lo, hi, j))
        ext.sort()
        chain = [ext[0]]                                    # contiguous run of extents (stacked parts)
        for e in ext[1:]:
            if e[0] - chain[-1][1] <= 0.5 * h['radius'] + 0.1:
                chain.append(e)
        if len({holes[j]['solid'] for _, _, j in chain}) < 2:
            continue
        used.update(j for _, _, j in chain)
        t_lo, t_hi = chain[0][0], chain[-1][1]
        base = h['origin']

        def seat(end_t, sign, hole):
            solid, r_min = hole['solid'], hole['radius']
            best = None
            for p in planes:
                if p['solid'] != solid or float(p['n'] @ ax) * sign < 0.99:
                    continue
                if abs(float(p['P'][0] @ ax) - end_t) > 0.02 * h['radius'] + 0.05:
                    continue
                rad = np.linalg.norm(p['P'] - base - np.outer(p['P'] @ ax, ax), axis=1)
                if abs(float(rad.min()) - r_min) <= 0.15 * r_min + 0.05:
                    if best is None or float(rad.max()) > best[1]:
                        best = (p['id'], float(rad.max()))
            return best

        head = seat(t_lo, -1.0, holes[chain[0][2]])
        nut = seat(t_hi, 1.0, holes[chain[-1][2]])
        if head is None and nut is None:
            continue
        if head is None:                                    # tapped at the low end: flip so the head comes first
            ax, chain = -ax, [(-hi, -lo, j) for lo, hi, j in reversed(chain)]
            t_lo, t_hi = chain[0][0], chain[-1][1]
            head, nut = nut, None
        tapped = nut is None
        thread = holes[chain[-1][2]]
        clearance = [holes[j] for _, _, j in (chain[:-1] if tapped else chain)]
        d_hole = 2 * min(g['radius'] for g in clearance)
        size = _size(2 * thread['radius'], True) if tapped else _size(d_hole, False)
        pa = base + t_lo * ax
        if tapped:
            th = [e for e in chain if e[2] == chain[-1][2]][0]
            pb = base + 0.5 * (th[0] + th[1]) * ax
        else:
            pb = base + t_hi * ax
        P = PRELOAD_FRACTION * RP02_88 * size['stress_area_mm2']
        out.append({
            'kind': 'tapped' if tapped else 'through', 'axis': [float(v) for v in ax],
            'head_point_mm': [float(v) for v in pa], 'nut_point_mm': [float(v) for v in pb],
            'grip_mm': float(t_hi - t_lo) if not tapped else float(chain[-1][0] - t_lo),
            'hole_diameter_mm': round(float(d_hole), 3), **size,
            'preload_kN': round(P / 1000.0, 2),
            'solids': [int(holes[j]['solid']) for _, _, j in chain],
            'head_faces': [head[0]], 'nut_faces': [] if tapped else [nut[0]],
            'thread_faces': list(thread['faces']) if tapped else [],
            'hole_faces': [fid for _, _, j in chain for fid in holes[j]['faces']],
        })
    out.sort(key=lambda p: (p['head_point_mm'][2], p['head_point_mm'][1], p['head_point_mm'][0]))
    for k, p in enumerate(out):
        p['label'] = f"Tornillo {p['bolt'] or ''} {k + 1}".replace('  ', ' ')
    return out


def connector_props(p: dict) -> dict:
    """A proposal → CONNECTOR node properties (beam bolt with rigid washer couplings)."""
    props = {'connector_type': 'bolt', 'coupling': 'rigid', 'diameter_mm': p['diameter_mm'],
             'preload': p['preload_kN'], 'preload_unit': 'kN', 'entity_ids': p['head_faces'],
             'point_x': p['head_point_mm'][0], 'point_y': p['head_point_mm'][1], 'point_z': p['head_point_mm'][2],
             'b_point_x': p['nut_point_mm'][0], 'b_point_y': p['nut_point_mm'][1], 'b_point_z': p['nut_point_mm'][2],
             'proposal': {'kind': p['kind'], 'bolt': p['bolt'], 'hole_diameter_mm': p['hole_diameter_mm'],
                          'grip_mm': p['grip_mm'], 'solids': p['solids']}}
    if p['kind'] == 'tapped':
        props['entity_ids_b'] = p['thread_faces']
        props['washer_d_mm'] = p['washer_d_mm']          # the head side only: the coupling on B is the thread
        props['washer_side'] = 'a'
    else:
        props['entity_ids_b'] = p['nut_faces']
        props['washer_d_mm'] = p['washer_d_mm']
    return props
