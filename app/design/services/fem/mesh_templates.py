"""Mesh size templates per CAD feature type (FASE 11.7): fillets, holes, chamfers.

Inside a Gmsh session with the BREP loaded, every surface is classified from its own geometry (no pythonOCC):

- **hole**: a cylinder that is *concave* (its axis lies outside the material) and spans ≥ 180° (holes come as one
  face or two half faces) → size 2πr / ``hole_per_360``;
- **fillet**: a cylinder or a torus spanning ≤ 100° of its (minor) circle, concave or convex → size
  r·(π/2) / ``fillet_per_90``;
- **chamfer**: a plane or cone whose mean width 2·area / perimeter is below the element size (chamfers, shoulders of
  a shaft — an annulus gives exactly R − r —, narrow strips) → size width / ``chamfer_across``.

Concavity: the centre of curvature is p ± r·n (n = Gmsh normal at the middle of the face); the right sign is the one
that keeps a second point of the same circle at distance r; the face is concave when that centre is outside the solid
(`isInside`). Sizes are clamped to [h / ``FLOOR``, h] (a 0.5 mm hole in a part meshed at 10 mm must not blow the mesh
up) and enter as Constant size fields on the face (see ``cad_mesh._apply_plan``), together with the curvature and
wall-thickness sizes (the smallest wins). B-spline blends are not classified.
"""
from __future__ import annotations

import numpy as np

DEFAULTS = {1: {'fillet_per_90': 3, 'hole_per_360': 16, 'chamfer_across': 2},
            2: {'fillet_per_90': 2, 'hole_per_360': 12, 'chamfer_across': 1}}
KEYS = ('fillet_per_90', 'hole_per_360', 'chamfer_across')
LIMITS = {'fillet_per_90': (1, 16), 'hole_per_360': (3, 96), 'chamfer_across': (1, 8)}
FLOOR = 8                    # smallest template size = h / FLOOR
FILLET_MAX_SPAN = np.radians(100.0)
HOLE_MIN_SPAN = np.pi - 1e-3


class TemplateError(ValueError):
    pass


def normalise(templates, order: int) -> dict | None:
    """Spec value → {key: count | 0} with defaults per element order, or None (templates off). ``True`` = defaults;
    a dict overrides some counts, 0 turns a feature type off."""
    if not templates:
        return None
    out = dict(DEFAULTS[order])
    if isinstance(templates, dict):
        for k, v in templates.items():
            if k not in KEYS:
                raise TemplateError(f'Plantilla de malla desconocida: {k} (válidas: {", ".join(KEYS)}).')
            if v in (None, ''):
                continue
            n = int(v)
            lo, hi = LIMITS[k]
            if n != 0 and not lo <= n <= hi:
                raise TemplateError(f'{k} = {n}: debe estar entre {lo} y {hi} (0 = desactivado).')
            out[k] = n
    elif templates is not True:
        raise TemplateError('mesh_templates debe ser true o un diccionario de contadores.')
    return out


def _centre(gmsh, s: int, uv, duv, r: float):
    """Centre of curvature of the circle through uv along the parametric direction duv (radius r), or None."""
    p = np.asarray(gmsh.model.getValue(2, s, list(uv)))
    n = np.asarray(gmsh.model.getNormal(s, list(uv)))
    nn = np.linalg.norm(n)
    if nn == 0:
        return None
    n = n / nn
    q = np.asarray(gmsh.model.getValue(2, s, [uv[0] + duv[0], uv[1] + duv[1]]))
    errs = [abs(np.linalg.norm(q - (p + sg * r * n)) - r) for sg in (1.0, -1.0)]
    sg = 1.0 if errs[0] <= errs[1] else -1.0
    if min(errs) > 1e-3 * r + 1e-9:
        return None
    return p + sg * r * n


def classify(gmsh, h: float) -> list[dict]:
    """[{surface, kind hole|fillet|chamfer, r | width, span_deg}] for the surfaces of the current model."""
    owner = {}
    for _, v in gmsh.model.getEntities(3):
        for s in gmsh.model.getAdjacencies(3, v)[1]:
            owner.setdefault(int(s), v)
    out = []
    for _, s in gmsh.model.getEntities(2):
        typ = gmsh.model.getType(2, s)
        try:
            (u0, v0), (u1, v1) = gmsh.model.getParametrizationBounds(2, s)
        except Exception:
            continue
        area = gmsh.model.occ.getMass(2, s)
        if typ in ('Cylinder', 'Torus'):
            if typ == 'Cylinder':
                span, r = u1 - u0, area / max((u1 - u0) * (v1 - v0), 1e-300)
                uv, duv = ((u0 + u1) / 2, (v0 + v1) / 2), ((u1 - u0) * 0.25, 0.0)
            else:
                from app.design.services.fem.mesh_repair import face_radius
                r = face_radius(gmsh, s)
                if not r:
                    continue
                span = v1 - v0
                uv, duv = ((u0 + u1) / 2, (v0 + v1) / 2), (0.0, (v1 - v0) * 0.25)
            if r <= 0:
                continue
            c = _centre(gmsh, s, uv, duv, r)
            vol = owner.get(int(s))
            concave = None
            if c is not None and vol is not None:
                try:
                    concave = not gmsh.model.isInside(3, vol, list(c))
                except Exception:
                    concave = None
            if typ == 'Cylinder' and concave and span >= HOLE_MIN_SPAN:
                out.append({'surface': int(s), 'kind': 'hole', 'r': float(r), 'span_deg': float(np.degrees(span))})
            elif span <= FILLET_MAX_SPAN:
                out.append({'surface': int(s), 'kind': 'fillet', 'r': float(r), 'span_deg': float(np.degrees(span)),
                            'concave': concave})
        elif typ in ('Plane', 'Cone'):
            curves = gmsh.model.getBoundary([(2, s)], oriented=False)
            per = sum(gmsh.model.occ.getMass(1, abs(c)) for _, c in curves)
            width = 2 * area / per if per > 0 else 0.0
            if 0 < width < h:
                out.append({'surface': int(s), 'kind': 'chamfer', 'width': float(width)})
    return out


def feature_sizes(gmsh, h: float, tpl: dict) -> tuple[dict, dict]:
    """→ ({surface: size}, report {fillet, hole, chamfer counts, min_size, faces[…]})."""
    sizes, faces = {}, []
    floor = h / FLOOR
    for f in classify(gmsh, h):
        if f['kind'] == 'hole' and tpl['hole_per_360']:
            size = 2 * np.pi * f['r'] / tpl['hole_per_360']
        elif f['kind'] == 'fillet' and tpl['fillet_per_90']:
            size = f['r'] * np.radians(min(f['span_deg'], 90.0)) / tpl['fillet_per_90'] \
                if f['span_deg'] < 90 else f['r'] * np.pi / 2 / tpl['fillet_per_90']
        elif f['kind'] == 'chamfer' and tpl['chamfer_across']:
            size = f['width'] / tpl['chamfer_across']
        else:
            continue
        size = float(min(h, max(floor, size)))
        f['size'] = size
        faces.append(f)
        if size < h:
            sizes[f['surface']] = size
    rep = {k: sum(1 for f in faces if f['kind'] == k) for k in ('hole', 'fillet', 'chamfer')}
    rep.update(refined=len(sizes), min_size=min(sizes.values()) if sizes else None, floor=floor, templates=tpl)
    return sizes, {**rep, 'faces': faces}
