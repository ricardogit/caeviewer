"""Sample assemblies built with Gmsh (OCC kernel) for the FASE 11.4 hito and tests — not used by the app.

``bolted_plates(h, bolt=False)``: two plates 60 × 40 × 8 mm stacked along z (A: z 0..8, B: z 8..16) with a Ø 11 mm
clearance hole (M10, ISO 273 medium) at (30, 20) (``tapped``: B has a blind Ø 8.5 × 6 mm tap-drill hole instead); ``bolt=True`` adds an M10 bolt as one solid: head Ø 16 × 6 on B,
shank Ø 10 from the nut to the head (0.5 mm radial clearance in the hole), nut Ø 16 × 6 under A. Every volume is
meshed on its own (non-matching interfaces, as `cad_mesh` does for assemblies). → (FEMMesh in m with one face set
``S<tag>`` per Gmsh surface, faces [{id, index, solid, surface_type, X mm}] for the bolt detector, info).
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem.mesh import FEMMesh

GMSH_TET10_TO_INTERNAL = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]


def bolted_plates(h: float = 3.0, bolt: bool = False, order: int = 2, hole_r: float = 5.5, tapped: bool = False):
    import gmsh
    from app.design.services.fem import tet_batch as tb
    own = not gmsh.isInitialized()
    if own:
        gmsh.initialize()
    gmsh.option.setNumber('General.Terminal', 0)
    gmsh.model.add('bolted')
    occ = gmsh.model.occ
    vols = {}
    for name, z0 in (('A', 0.0), ('B', 8.0)):
        box = occ.addBox(0, 0, z0, 60, 40, 8)
        if tapped and name == 'B':                     # blind M10 tap-drill hole Ø 8.5, 6 mm deep from the joint
            cyl = occ.addCylinder(30, 20, z0 - 1, 0, 0, 7, 4.25)
        else:
            cyl = occ.addCylinder(30, 20, z0 - 1, 0, 0, 10, hole_r)
        out, _ = occ.cut([(3, box)], [(3, cyl)])
        vols[name] = out[0][1]
    if bolt:
        head = occ.addCylinder(30, 20, 16, 0, 0, 6, 8)
        shank = occ.addCylinder(30, 20, -6, 0, 0, 22, 5)
        nut = occ.addCylinder(30, 20, -6, 0, 0, 6, 8)
        out, _ = occ.fuse([(3, shank)], [(3, head), (3, nut)])
        vols['bolt'] = out[0][1]
    occ.synchronize()
    gmsh.option.setNumber('Mesh.MeshSizeMax', h)
    gmsh.option.setNumber('Mesh.MeshSizeMin', h / 3)
    gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', 12)
    gmsh.option.setNumber('Mesh.ElementOrder', order)
    gmsh.option.setNumber('Mesh.SecondOrderLinear', 0)
    gmsh.option.setNumber('General.NumThreads', 1)
    gmsh.model.mesh.generate(3)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    pos = {int(t): i for i, t in enumerate(tags)}
    nodes = xyz.reshape(-1, 3) * 1e-3
    els, faces, fs, solid_of = [], [], {}, {}
    for k, (name, v) in enumerate(vols.items(), start=1):
        et, _, en = gmsh.model.mesh.getElements(3, v)
        for t, conn in zip(et, en):
            npe = 10 if t == 11 else 4
            e = np.vectorize(pos.get)(conn.reshape(-1, npe))
            els.append(e[:, GMSH_TET10_TO_INTERNAL] if npe == 10 else e)
        for _, s in gmsh.model.getBoundary([(3, v)], oriented=False):
            solid_of[abs(s)] = (k, name)
    elements = np.vstack(els)
    mesh0 = FEMMesh(nodes, elements)
    for s, (k, name) in solid_of.items():
        et, _, en = gmsh.model.mesh.getElements(2, s)
        npe = 6 if et[0] == 9 else 3
        tri = np.vectorize(pos.get)(en[0].reshape(-1, npe))
        sgn = tb.outward_sign(mesh0.nodes, mesh0.elements, tri)
        tri = np.where(sgn[:, None] > 0, tri, tri[:, [0, 2, 1, 5, 4, 3]] if npe == 6 else tri[:, [0, 2, 1]])
        fs[f'S{s}'] = tri
        typ = gmsh.model.getType(2, s).lower()
        faces.append({'id': f'S{s}', 'index': s, 'solid': k, 'body': name,
                      'surface_type': 'cylinder' if 'cylinder' in typ else 'plane' if 'plane' in typ else typ,
                      'X': mesh0.nodes[tri[:, :3]] * 1e3})
    info = {'volumes': {n: k for k, n in enumerate(vols, start=1)},
            'surfaces': {f['id']: (f['body'], f['surface_type'],
                                   np.round(f['X'].reshape(-1, 3).mean(0), 2).tolist()) for f in faces}}
    if own:
        gmsh.finalize()
    mesh = FEMMesh(mesh0.nodes, mesh0.elements, face_sets=fs, canonical=True)
    return mesh, faces, info


def face_at(info: dict, body: str, kind: str, near_mm, tol: float = 1.0) -> list:
    """Face sets of ``body`` of type ``kind`` whose centroid is within ``tol`` mm of ``near_mm`` on the given
    coordinates (None = any)."""
    out = []
    for k, (b, t, c) in info['surfaces'].items():
        if b == body and t == kind and all(v is None or abs(c[i] - v) <= tol for i, v in enumerate(near_mm)):
            out.append(k)
    return out
