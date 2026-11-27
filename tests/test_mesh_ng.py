"""FASE 11.7 mesh: sliver removal, feature size templates, assemblies meshed solid by solid (DB-free)."""
import numpy as np
import pytest

from app.design.services.fem import cad_mesh as cm
from app.design.services.fem import mesh_repair as mr
from app.design.services.fem import sliver as sv
from app.design.services.fem import tet_batch as tb
from app.design.services.fem.mesh import FEMMesh
from app.design.services.fem.mesh_templates import TemplateError, normalise


def _keys(F):
    return {tuple(sorted(f[:3])) for f in np.asarray(F)}


def _perturbed_cube(order, seed=0, n=5):
    m = FEMMesh.generate_grid(np.linspace(0, 1, n), np.linspace(0, 1, n), np.linspace(0, 1, n), order=order)
    X = m.nodes.copy()
    bnd = np.zeros(len(X), bool)
    bnd[tb.boundary_faces(m.elements)[:, :3].ravel()] = True
    corner = np.zeros(len(X), bool)
    corner[np.unique(m.elements[:, :4])] = True
    inner = np.where(corner & ~bnd)[0]
    rng = np.random.default_rng(seed)
    X[inner] += rng.uniform(-0.09, 0.09, (len(inner), 3))      # interior corners jiggled: slivers appear
    if order == 2:
        e = m.elements
        for k, (a, b) in enumerate(tb.T10_EDGES):
            X[e[:, 4 + k]] = 0.5 * (X[e[:, a]] + X[e[:, b]])
    return X, tb.canonicalize(X, m.elements, reorder_mids=False), m.face_sets


@pytest.mark.parametrize('order', [1, 2])
def test_sliver_removal_keeps_volume_and_boundary(order):
    X, E, fs = _perturbed_cube(order)
    d0 = sv.dihedral_min(X[E[:, :4]])
    X2, E2, fs2, rep = sv.remove_slivers(X, E, fs)
    d1 = sv.dihedral_min(X2[E2[:, :4]])
    assert rep['before']['lt_10'] == int((d0 < 10).sum()) > 0
    assert rep['after']['lt_10'] < rep['before']['lt_10'] and d1.min() > d0.min()
    assert rep['edge_removals'] + rep['flips_23'] + rep['relocated'] > 0
    assert tb.volumes(X2, E2).sum() == pytest.approx(1.0, abs=1e-12) and (tb.volumes(X2, E2) > 0).all()
    assert _keys(tb.boundary_faces(E2)) == _keys(tb.boundary_faces(E2)) and \
        len(tb.boundary_faces(E2)) == len(tb.boundary_faces(E))
    bnd0 = np.unique(tb.boundary_faces(E)[:, :3])
    assert np.allclose(np.sort(X2[np.unique(tb.boundary_faces(E2)[:, :3])], 0), np.sort(X[bnd0], 0))
    for k in fs:                                     # face sets: same triangles, same places
        assert np.allclose(np.sort(X2[fs2[k]].reshape(-1, 3), 0), np.sort(X[fs[k]].reshape(-1, 3), 0))
    if order == 2:
        assert not mr.invalid_t10(X2, E2).any()
        mids = X2[E2[:, 4:]]
        ends = 0.5 * (X2[E2[:, tb.T10_EDGES[:, 0]]] + X2[E2[:, tb.T10_EDGES[:, 1]]])
        assert np.abs(mids - ends).max() < 1e-12      # straight mesh stays straight
    mesh = FEMMesh(X2, E2, face_sets=fs2, canonical=True)   # usable as is
    assert mesh.n_nodes == len(np.unique(E2)) and set(mesh.face_sets) == set(fs)
    a = sv.remove_slivers(X, E, fs)                  # deterministic
    assert np.array_equal(a[0], X2) and np.array_equal(a[1], E2)


def test_dihedral_and_narrow_faces():
    reg = np.array([[[0, 0, 0], [1, 0, 0], [0.5, np.sqrt(3) / 2, 0], [0.5, np.sqrt(3) / 6, np.sqrt(2 / 3)]]])
    assert sv.dihedral_min(reg)[0] == pytest.approx(np.degrees(np.arccos(1 / 3)), abs=1e-9)
    flat = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0.01]]])
    assert sv.dihedral_min(flat)[0] < 2.0
    X = np.array([[0, 0, 0], [10, 0, 0], [10, 0.2, 0], [0, 0.2, 0]], float)     # 10 × 0.2 strip, 2 needles
    out = sv.narrow_faces(X, {'F_1': np.array([[0, 1, 2], [0, 2, 3]])}, h=1.0)
    assert out[0]['face'] == 'F_1' and out[0]['needles'] == 2 and out[0]['width_m'] == pytest.approx(0.2 * 20 / 20.4)


def test_template_settings():
    assert normalise(None, 2) is None and normalise(False, 2) is None
    assert normalise(True, 2) == {'fillet_per_90': 2, 'hole_per_360': 12, 'chamfer_across': 1}
    assert normalise({'hole_per_360': 24, 'chamfer_across': 0}, 1) == {'fillet_per_90': 3, 'hole_per_360': 24,
                                                                       'chamfer_across': 0}
    for bad in ({'hole_per_360': 2}, {'nope': 1}, 'yes'):
        with pytest.raises(TemplateError):
            normalise(bad, 2)


@pytest.fixture(scope='module')
def part_breps(tmp_path_factory):
    """Plate 60 × 30 × 10 mm with a Ø 6 mm hole, a 2 mm fillet on a vertical edge and a 1.5 mm chamfer on a top
    edge; and an assembly of two touching boxes (two solids)."""
    import gmsh
    from app.gmsh_init import initialize
    d = tmp_path_factory.mktemp('ng')
    initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.model.add('p')
        occ = gmsh.model.occ
        box = occ.addBox(0, 0, 0, 60, 30, 10)
        cyl = occ.addCylinder(20, 15, -1, 0, 0, 12, 3)
        out, _ = occ.cut([(3, box)], [(3, cyl)])
        occ.synchronize()

        def edge(x=None, y=None, z=None):
            for _, e in occ.getEntities(1):
                c = occ.getCenterOfMass(1, e)
                if all(v is None or abs(c[i] - v) < 1e-6 for i, v in enumerate((x, y, z))):
                    return e
        v = out[0][1]
        out = occ.fillet([v], [edge(x=60, y=30)], [2.0])
        occ.synchronize()
        v = out[0][1]
        out = occ.chamfer([v], [edge(y=0, z=10)], [s for _, s in occ.getEntities(2)
                                                  if abs(occ.getCenterOfMass(2, s)[2] - 10) < 1e-6], [1.5])
        occ.synchronize()
        gmsh.write(str(d / 'plate.brep'))
        gmsh.model.add('asm')
        occ.addBox(0, 0, 0, 40, 20, 10)
        occ.addBox(0, 0, 10, 40, 20, 6)
        occ.synchronize()
        gmsh.write(str(d / 'asm.brep'))
    finally:
        gmsh.finalize()
    return str(d / 'plate.brep'), str(d / 'asm.brep')


def _occ(brep):
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    with gmsh_session('sig') as g:
        import_brep(brep)
        gm = gmsh_signatures()
        types = {s['index']: g.model.getType(2, s['index']) for s in gm['surfaces']}
    occ = {'faces': [{**s, 'solid': s['volume_tag']} for s in gm['surfaces']], 'solids': gm['volumes'],
           'scale': gm['scale']}
    return occ, types


def _ring(mesh, face):
    """Corner nodes of a face set."""
    return np.unique(mesh.face_sets[face][:, :3])


def test_feature_templates_classify_and_refine(part_breps):
    from app.design.services.fem import mesh_templates as mt
    from app.geometry.gmsh_bridge import gmsh_session, import_brep
    plate, _ = part_breps
    with gmsh_session('cls') as g:
        import_brep(plate)
        feats = {f['surface']: f for f in mt.classify(g, 8.0)}
    kinds = sorted(f['kind'] for f in feats.values())
    assert kinds.count('hole') == 1 and kinds.count('fillet') == 1 and kinds.count('chamfer') >= 1
    hole = next(f for f in feats.values() if f['kind'] == 'hole')
    fil = next(f for f in feats.values() if f['kind'] == 'fillet')
    assert hole['r'] == pytest.approx(3.0, rel=1e-6) and fil['r'] == pytest.approx(2.0, rel=1e-6)
    assert fil['span_deg'] == pytest.approx(90.0, abs=1e-6) and fil['concave'] is False
    occ, _ = _occ(plate)
    with cm._gmsh_lock:
        m0, r0, _ = cm.mesh_brep(plate, occ, 8.0, 2, 1e-3)
        m1, r1, _ = cm.mesh_brep(plate, occ, 8.0, 2, 1e-3, templates={'hole_per_360': 16})
    assert 'templates' not in r0 and r1['templates']['hole'] == 1 and r1['templates']['fillet'] == 1
    hf = f"F_{next(f['face'] for f in r1['templates']['faces'] if f['kind'] == 'hole')}"
    X = m1.nodes[_ring(m1, hf)] * 1e3                 # nodes around the hole at its top rim (z = 10)
    top1 = np.sum(np.abs(X[:, 2] - 10) < 1e-6)
    X0 = m0.nodes[_ring(m0, hf)] * 1e3
    top0 = np.sum(np.abs(X0[:, 2] - 10) < 1e-6)
    assert top1 >= 16 > top0                           # 16 corners per turn with the template (size 1.18 mm ≥ floor h/8), fewer without
    v = tb.volumes(m1.nodes, m1.elements).sum() * 1e9
    assert v == pytest.approx(60 * 30 * 10 - np.pi * 9 * 10 - (4 - np.pi) * 10 - 1.5 ** 2 / 2 * 60, rel=2e-4)


def test_assembly_meshed_solid_by_solid(part_breps):
    _, asm = part_breps
    occ, _ = _occ(asm)
    assert len(occ['solids']) == 2
    parts = []
    with cm._gmsh_lock:
        for s, h in zip(sorted(occ['solids'], key=lambda s: s['index']), (5.0, 2.5)):
            sub = {'faces': [f for f in occ['faces'] if f['solid'] == s['index']], 'solids': [s],
                   'scale': occ['scale']}
            mesh, rep, secs = cm.mesh_brep(asm, sub, h, 2, 1e-3, solid=s['index'])
            assert len(mesh.face_sets) == 6 and rep['n_bodies'] == 1
            parts.append(({'solid': s['index'], 'h': h}, mesh, {**rep, 'cache_hit': False, 'mesh_seconds': secs,
                                                                'n_elements': mesh.n_elements,
                                                                'n_nodes': mesh.n_nodes}))
    def edge(m):
        e = m.elements[:, tb.T10_EDGES]
        return np.median(np.linalg.norm(m.nodes[e[..., 0]] - m.nodes[e[..., 1]], axis=-1)) * 1e3
    assert edge(parts[0][1]) / edge(parts[1][1]) == pytest.approx(2.0, rel=0.25)   # each solid at its own size
    mesh, meta = cm._merge_parts(parts, {'mesh_size': 5.0, 'order': 2})
    assert meta['n_bodies'] == 2 and len(mesh.face_sets) == 12
    assert [p['mesh_size'] for p in meta['solids']] == [5.0, 2.5]
    v = tb.volumes(mesh.nodes, mesh.elements).sum() * 1e9
    assert v == pytest.approx(40 * 20 * 16, rel=1e-9)
    assert cm._solid_h(5.0, {'2': 2.5}, 2) == 2.5 and cm._solid_h(5.0, {'2': 2.5}, 1) == 5.0


def test_graph_mesh_options():
    from app.design.services import graph_to_solver_spec as g2s
    mp = {'order': 2}
    g2s._mesh_options(mp, {'mesh_templates': True, 'mesh_hole_per_360': 24,
                           'solid_mesh_sizes': [{'solid': 2, 'mesh_size_mm': 1.5}]})
    assert mp['templates'] == {'fillet_per_90': 2, 'hole_per_360': 24, 'chamfer_across': 1}
    assert mp['solid_sizes'] == {'2': 1.5}
    assert cm.mesh_options(mp) == {'templates': mp['templates'], 'solid_sizes': {'2': 1.5}}
    with pytest.raises(g2s.GraphSpecError):
        g2s._mesh_options({'order': 2}, {'mesh_templates': True, 'mesh_hole_per_360': 2})
    with pytest.raises(g2s.GraphSpecError):
        g2s._mesh_options({'order': 2}, {'solid_mesh_sizes': [{'solid': 1, 'mesh_size_mm': 0}]})
    mp = {'order': 2}
    g2s._mesh_options(mp, {'mesh_hole_per_360': 24})     # counts without the switch: off
    assert mp == {'order': 2}
