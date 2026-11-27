"""«Paso a sólido» of a frame (FASE 11.9), DB-free: the conceptual frame → a B-rep solid (STEP) for the 3-D study.

Each member = its section outline (the same polygons / circles the solver draws; tubes with their hole) extruded
along the member with Gmsh OCC. At a node where several members meet, every member is extended by the largest
half-depth of the sections there (so mitred / T joints close), then everything is fused into one solid; free ends
are not extended. Superelement components are not included (they already have their own geometry). The caller
holds the Gmsh lock. Units: the STEP is written in mm (OCC's default), the frame is in m.
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import frame as fr


def _outline_surface(occ, loops, round_, R, x0):
    """Plane surface of the section at x0 with local axes R (rows e1, e2, e3), mm."""
    curves = []
    for loop in loops:
        loop = loop if not curves else loop[::-1]        # holes are stored reversed (drawing)
        if round_:
            r = float(np.linalg.norm(loop[0])) * 1000.0
            c = occ.addCircle(*(x0 * 1000.0), r, zAxis=R[0].tolist(), xAxis=R[1].tolist())
            curves.append(occ.addCurveLoop([c]))
            continue
        pts = [occ.addPoint(*((x0 + R[1] * y + R[2] * z) * 1000.0)) for y, z in loop]
        lines = [occ.addLine(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
        curves.append(occ.addCurveLoop(lines))
    return occ.addPlaneSurface(curves)


def build(frame_spec: dict, material: dict | None = None, path: str | None = None) -> dict:
    """→ {volume_m3, n_members, path}; writes the STEP when ``path`` is given."""
    import gmsh
    m = fr.Frame(frame_spec, material or {'E': 210e9, 'nu': 0.3})
    if not m.members:
        raise fr.FrameError('El pórtico no tiene barras que convertir en sólido.')
    count = np.zeros(m.N, int)
    half = np.zeros(m.N)
    for mb in m.members:
        h = max(mb['p']['cy'], mb['p']['cz'])
        for n in (mb['a'], mb['b']):
            count[n] += 1
            half[n] = max(half[n], h)
    own = gmsh.isInitialized()
    if not own:
        gmsh.initialize(['-noenv'])
    gmsh.option.setNumber('General.Terminal', 0)
    gmsh.model.add('frame_solid')
    try:
        occ = gmsh.model.occ
        vols = []
        for mb in m.members:
            xa = m.X[mb['a']]
            R = mb['R']
            ea = half[mb['a']] if count[mb['a']] > 1 else 0.0
            eb = half[mb['b']] if count[mb['b']] > 1 else 0.0
            x0 = xa - R[0] * ea
            length = mb['L'] + ea + eb
            s = _outline_surface(occ, mb['p']['outline'], bool(mb['p'].get('round')), R, x0)
            out = occ.extrude([(2, s)], *(R[0] * length * 1000.0))
            vols += [t for t in out if t[0] == 3]
        if len(vols) > 1:
            vols, _ = occ.fuse(vols[:1], vols[1:])
        occ.synchronize()
        vol = sum(occ.getMass(3, t) for d, t in gmsh.model.getEntities(3)) * 1e-9
        if path:
            gmsh.write(path)
        return {'volume_m3': float(vol), 'n_members': len(m.members), 'n_solids': len(gmsh.model.getEntities(3)),
                'path': path}
    finally:
        gmsh.model.remove()
        if not own:
            gmsh.finalize()
