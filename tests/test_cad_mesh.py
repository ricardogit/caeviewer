"""CAD mesher robustness (cad_mesh + mesh_repair): intersection detection, local T10 straightening, quality report,
repair-plan logic and the meshing loop on a Gmsh-built BREP (signatures from Gmsh itself, no pythonOCC / DB)."""
import hashlib

import numpy as np
import pytest

from app.design.services.fem import cad_mesh as cm
from app.design.services.fem import mesh_repair as mr
from app.design.services.fem import tet_batch as tb


def test_triangle_intersections():
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0],                # triangle in z = 0
                  [0.2, 0.2, -1], [0.3, 0.2, 1], [0.2, 0.3, 1],    # pierces it
                  [5, 5, 0], [6, 5, 0], [5, 6, 0],                 # far away
                  [1, 1, 0]], float)                               # shares an edge with the first
    T = np.array([[0, 1, 2], [3, 4, 5], [6, 7, 8], [1, 9, 2]])
    i, j = mr.triangle_intersections(X, T)
    assert sorted(zip(i.tolist(), j.tolist())) == [(0, 1)]
    a, b = mr.candidate_pairs(X[T])
    assert (0, 1) in set(zip(a.tolist(), b.tolist())) and (0, 2) not in set(zip(a.tolist(), b.tolist()))


def _t10(corners):
    X = np.array(corners, float)
    mids = [(X[a] + X[b]) / 2 for a, b in tb.T10_EDGES]
    return np.vstack([X, mids])


def test_straighten_only_invalid_t10():
    reg = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]
    n1 = _t10(reg)
    n2 = _t10([[2, 0, 0], [3, 0, 0], [2, 1, 0], [2, 0, 1]])
    n2[4] += [0, 0.05, 0.02]                       # mildly curved: stays valid and untouched
    n1[4] += [0, 0.9, 0.9]                         # mid of edge (0, 1) pushed through the element: inverted
    nodes = np.vstack([n1, n2])
    tets = np.array([np.arange(10), 10 + np.arange(10)])
    assert mr.invalid_t10(nodes, tets).tolist() == [True, False]
    fixed, n = mr.straighten_invalid_t10(nodes, tets)
    assert n == 1 and not mr.invalid_t10(fixed, tets).any()
    assert np.allclose(fixed[4], [0.5, 0, 0]) and np.array_equal(fixed[10:], nodes[10:])
    assert tb.volumes(fixed, tets).min() > 0


def test_tet_quality_regular_and_sliver():
    a = np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]], float)
    q = mr.tet_quality(a, np.array([[0, 1, 2, 3]]))
    assert q['dihedral_min_deg'] == pytest.approx(70.529, abs=1e-3) and q['mean_ratio_min'] == pytest.approx(1, abs=1e-4)
    s = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 1e-3]], float)       # flat cap
    q = mr.tet_quality(s, np.array([[0, 1, 2, 3]]))
    assert q['n_dihedral_lt_5'] == 1 and q['mean_ratio_min'] < 0.05


def test_repair_plan_logic():
    plan = {'targets': {}, 'compounds': [], 'meshadapt': set(), 'failed_faces': []}
    tries = {}
    h = 8.0
    for rnd in range(3):
        cm._update_plan(plan, {(3, 7): [11, 12]}, h, tries)
        if rnd < 2:
            assert plan['targets'] == {11: h / 2 / (2 ** rnd), 12: h / 2 / (2 ** rnd)} and not plan['compounds']
    assert plan['compounds'] == [{3, 7}]                              # third collision → compound
    for _ in range(4):
        cm._update_plan(plan, {(3, 9): [13]}, h, tries)
    assert plan['compounds'] == [{3, 7, 9}] and plan['targets'][13] == h / 4
    for _ in range(5):                                                # floor h/8
        cm._update_plan(plan, {(20, 21): [30]}, h, {})
    assert plan['targets'][30] == h / 8
    bad = [{'surface': 5, 'area_ratio': 6.5, 'chord': 20.0}]
    cm._update_plan(plan, {}, h, tries, bad)
    assert plan['meshadapt'] == {5} and not plan['failed_faces']
    cm._update_plan(plan, {}, h, tries, bad)                         # still bad with MeshAdapt → reported
    assert plan['failed_faces'] == bad


@pytest.fixture(scope='module')
def bracket_brep(tmp_path_factory):
    """Plate with a hole and a fillet, written as BREP by Gmsh's OCC kernel."""
    import gmsh
    from app.gmsh_init import initialize
    path = tmp_path_factory.mktemp('cad') / 'bracket.brep'
    initialize(['-noenv'], read_config_files=False)
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.model.add('b')
        box = gmsh.model.occ.addBox(0, 0, 0, 60, 30, 10)
        cyl = gmsh.model.occ.addCylinder(20, 15, -1, 0, 0, 12, 6)
        out, _ = gmsh.model.occ.cut([(3, box)], [(3, cyl)])
        gmsh.model.occ.synchronize()
        top_end = [e for _, e in gmsh.model.occ.getEntities(1)               # edge x = 60, z = 10
                   if abs(gmsh.model.occ.getCenterOfMass(1, e)[0] - 60) < 1e-6
                   and abs(gmsh.model.occ.getCenterOfMass(1, e)[2] - 10) < 1e-6]
        gmsh.model.occ.fillet([out[0][1]], top_end, [4])
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return str(path)


def _signatures(brep):
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    with gmsh_session('sig') as g:
        import_brep(brep)
        gm = gmsh_signatures()
        vol = sum(g.model.occ.getMass(3, t) for _, t in g.model.getEntities(3))
    occ = {'faces': [{**s, 'solid': 1} for s in gm['surfaces']], 'solids': [{**v, 'index': 1} for v in gm['volumes']],
           'scale': gm['scale']}
    return occ, vol


def test_mesh_brep_t10_volume_faces_determinism(bracket_brep):
    occ, vol = _signatures(bracket_brep)
    runs = []
    for _ in range(2):
        mesh, rep, _secs = cm.mesh_brep(bracket_brep, occ, 4.0, 2, 1e-3)
        runs.append(hashlib.sha256(mesh.nodes.tobytes() + mesh.elements.tobytes()).hexdigest())
    assert runs[0] == runs[1]                                         # traceability: bitwise deterministic
    assert mesh.element_type == 'T10' and len(mesh.face_sets) == len(occ['faces'])
    v = float(tb.volumes(mesh.nodes, mesh.elements).sum()) * 1e9      # m³ → mm³
    assert abs(v / vol - 1) < 2e-3, (v, vol)
    assert rep['attempts'][-1]['ok'] and rep['attempts'][-1]['algorithm3d'] == cm.ALGORITHMS_3D[0]
    assert set(rep['quality']) >= {'dihedral_min_deg', 'n_dihedral_lt_5', 'mean_ratio_min'}
    assert rep['repair']['rounds'] == 1 and not rep['absorbed_faces']
    assert not mr.invalid_t10(mesh.nodes, mesh.elements).any()
    # every face set lies on its CAD face: the hole's triangles are at r = 6 mm from the axis
    hole = [s['index'] for s in occ['faces'] if s['surface_type'] == 'cylinder' and abs(s['centroid'][0] - 20) < 1e-6]
    tri = mesh.face_sets[f'F_{hole[0]}']
    r = np.hypot(mesh.nodes[tri, 0] * 1e3 - 20, mesh.nodes[tri, 1] * 1e3 - 15)
    assert np.allclose(r, 6, atol=1e-6)


def test_mesh_brep_size_cap(bracket_brep, monkeypatch):
    occ, _ = _signatures(bracket_brep)
    monkeypatch.setattr(cm, 'MAX_SURFACE_TRIANGLES', 50)
    with pytest.raises(cm.CADMeshError, match='aumenta el tamaño'):
        cm.mesh_brep(bracket_brep, occ, 4.0, 2, 1e-3)


def test_surface_thickness_and_thin_wall_sizes():
    """Plate 100×50×2 mm with a Ø16×20 boss: wall thickness 2 on the plate faces, 20 at the boss top (rays from
    the cap); orientation from the mesh alone (no isInside), chord / corner artefacts filtered."""
    from app.geometry.gmsh_bridge import gmsh_session
    with gmsh_session('thick') as g:
        b = g.model.occ.addBox(0, 0, 0, 100, 50, 2)
        c = g.model.occ.addCylinder(50, 25, 0, 0, 0, 20, 8)
        g.model.occ.fuse([(3, b)], [(3, c)])
        g.model.occ.synchronize()
        g.option.setNumber('Mesh.MeshSizeMax', 5)
        g.option.setNumber('Mesh.MeshSizeMin', 1.25)
        g.model.mesh.generate(2)
        th = mr.surface_thickness(g, 5.0, 2)
        planes = {s: v for s, v in th.items() if g.model.getType(2, s) == 'Plane'}
        vol = g.model.occ.getMass(3, g.model.getEntities(3)[0][1])
    thin = [v[0] for v in planes.values() if v[0] < 5]
    assert len(thin) >= 2 and np.allclose(thin, 2.0, atol=1e-9)
    assert all(v[0] >= 1.99 for v in th.values())                  # no sagitta / corner artefacts below the wall
    sizes, info = cm.thin_wall_sizes(th, 5.0, 2, vol)
    assert info['budget_limited'] and info['min_thickness'] == pytest.approx(2.0)
    assert info['estimated_tets'] <= cm.THIN_BUDGET * vol / (cm.REGULAR_TET * 5.0 ** 3) * 1.01
    assert all(1.0 <= s < 5.0 for s in sizes.values()) and 0.4 < info['layers_min'] < 2
    roomy, info2 = cm.thin_wall_sizes(th, 5.0, 2, vol * 1e3)        # plenty of budget → t / layers exactly
    assert not info2['budget_limited'] and min(roomy.values()) == pytest.approx(1.0)
