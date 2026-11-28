"""Export of linear static studies to Abaqus / CalculiX (.inp) and Nastran (.bdf) decks (fem/export_deck.py).

The decks are read back by meshio (mesh) and by the independent readers of validate_export.py (sets, supports,
loads with each format's conventions), solved, and compared with the kernel. API test needs the scratch DB."""
import numpy as np
import pytest

from app.design.services.fem.export_deck import ExportError, face_elements, write_deck
from app.design.services.fem.mesh import FEMMesh
from test_step_files_api import app  # noqa: F401  (module-scoped scratch-DB fixture)
from validate_export import assembly_cases, beam, check_assembly_case, check_case


def test_face_elements_maps_boundary_triangles():
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=4, order=2)
    tris = np.asarray(m.face_sets['tip'])
    el, fc = face_elements(m.elements, tris)
    local = np.array([[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]])
    got = np.sort(m.elements[el[:, None], local[fc]], axis=1)
    assert np.array_equal(got, np.sort(tris[:, :3], axis=1))


def test_decks_reproduce_the_kernel_problem(capsys):
    assert check_case('viga T10', beam(loads=[{'face_set': 'tip', 'force': [0, 300, -1000]},
                                              {'face_set': 'z1', 'pressure': 2e4}, {'gravity': [0, 0, -9.81]}]))
    assert check_case('viga T4', beam(order=1, bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                                                    {'face_set': 'tip', 'dofs': [1], 'values': [1e-4]}]))


@pytest.mark.parametrize('k', range(6))
def test_assembly_decks_reproduce_the_kernel(k, capsys):
    """Couplings, springs, bolts (preload in two steps) solved again from the decks; tie / contact surfaces fed back
    to the kernel (validate_export.py section 2)."""
    name, spec = assembly_cases()[k]
    assert check_assembly_case(name, spec)


def test_assembly_conflicts_and_cards():
    from app.design.services.fem.export_deck import write_deck as wd
    name, spec = assembly_cases()[1]                   # rigid coupling on a face with a partial support
    m = FEMMesh(np.asarray(spec['nodes']), np.asarray(spec['elements']),
                face_sets={k: np.asarray(v) for k, v in spec['face_sets'].items()})
    inp, bdf = wd(m, spec, 'inp'), wd(m, spec, 'bdf')
    assert inp.count('*KINEMATIC') == 2 and '*DISTRIBUTING' in inp and 'TYPE=SPRING2' in inp
    # CalculiX 2.24 (run in Docker): ≤ 20 characters per field, one node per node-based surface line, a facial
    # surface for *DISTRIBUTING, and the header lists what it does not reproduce
    assert max(len(f.strip()) for ln in inp.splitlines() if not ln.startswith('*')
               for f in ln.split(',')) <= 20
    lines = inp.splitlines()
    k = next(i for i, ln in enumerate(lines) if ln.startswith('*SURFACE, TYPE=NODE'))
    assert ',' not in lines[k + 1]
    k = lines.index('*DISTRIBUTING')
    surf = lines[k - 1].split('SURFACE=')[1]
    assert f'*SURFACE, TYPE=ELEMENT, NAME={surf}' in inp
    assert '** CalculiX: elements on a *DISTRIBUTING reference node' in inp
    from app.design.services.fem.export_deck import _fnum
    assert len(_fnum(-1.219727444046192e-15)) <= 20 and float(_fnum(1 / 3)) == 1 / 3
    assert bdf.count('RBE2    ') == 2 and 'RBE3*' in bdf and 'CELAS2*' in bdf
    name, spec = assembly_cases()[0]                   # remote uz on a distributing reference → RBE3 UM
    m = FEMMesh(np.asarray(spec['nodes']), np.asarray(spec['elements']),
                face_sets={k: np.asarray(v) for k, v in spec['face_sets'].items()})
    inp, bdf = wd(m, spec, 'inp'), wd(m, spec, 'bdf')
    assert '*PRE-TENSION SECTION' in inp and '*BOUNDARY, FIXED' in inp and inp.count('*STEP') == 2
    assert 'UM' in bdf and 'BOLTLD = 1' in bdf and 'BOLTFOR*' in bdf and 'CBAR*' in bdf
    bad = {**spec, 'connectors': [{'kind': 'bolt', 'a': 'ha', 'b': 'nope', 'diameter': 0.008}]}
    with pytest.raises(ExportError, match='nope'):
        wd(m, bad, 'inp')


def test_cae_parser_reads_flat_exported_deck(tmp_path):
    from app.cae.services.mesh_parser import parse_mesh
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=4, order=2)
    p = tmp_path / 'deck.inp'
    p.write_text(write_deck(m, beam(n=4), 'inp'), encoding='utf-8')
    r = parse_mesh(str(p))
    assert len(r['nodes']) == m.n_nodes and len(r['elements']['tetra10']) == len(m.elements)


def test_unsupported_studies_are_rejected():
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=4, order=1)
    for spec, msg in (({**beam(), 'physics': ['thermal']}, 'estructurales'),
                      ({**beam(), 'material': {'type': 'hyperelastic_neo_hookean', 'E': 1e6, 'nu': 0.45}},
                       'isótropo'),
                      ({**beam(), 'loads': [{'face_set': 'tip', 'convection': {'h': 10, 'T_inf': 20}}]},
                       'no exportable'),
                      ({**beam(), 'time': {'t_end': 1}}, 'transitorios')):
        with pytest.raises(ExportError, match=msg):
            write_deck(m, spec, 'inp')
    with pytest.raises(ExportError, match='desconocido'):
        write_deck(m, beam(), 'stl')


def test_export_api(app):  # noqa: F811
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import mesh_hash
    from app.extensions import db
    c = app.test_client()
    gid = c.post('/api/design/graph/', json={'name': 'export deck test', 'tier': 1}).get_json()['id']
    spec = beam(n=6)
    mesh, _ = FEMKernel()._build_mesh(spec)
    with app.app_context():
        runs = []
        for purpose, h in (('run', mesh_hash(mesh.nodes, mesh.elements)), ('adaptive', None), ('run', '0' * 64)):
            r = SimulationRun(graph_id=gid, graph_version=1, hash='a' * 64, purpose=purpose, status='done', tier=1,
                              solver_config=spec, mesh_hash=h)
            db.session.add(r)
            runs.append(r)
        db.session.commit()
        ok, adaptive, stale = (str(r.id) for r in runs)
    for fmt, marker in (('inp', '*ELEMENT, TYPE=C3D10'), ('bdf', 'SOL 101')):
        r = c.get(f'/api/design/solver/{ok}/export?format={fmt}')
        assert r.status_code == 200 and marker in r.get_data(as_text=True)
        assert f'.{fmt}' in r.headers['Content-Disposition']
    assert c.get(f'/api/design/solver/{adaptive}/export').status_code == 422
    assert c.get(f'/api/design/solver/{stale}/export').status_code == 409
    assert c.get(f'/api/design/solver/{ok}/export?format=stl').status_code == 422
    assert c.delete(f'/api/design/graph/{gid}?cascade=1').status_code in (200, 204)


@pytest.mark.parametrize('k', range(9))
def test_joint_decks_reproduce_the_kernel(k):
    """Welds, adhesive (DMIG / TIED), washer couplings, chosen pairs, solid bolts with / without preload: each deck
    read back and solved = the kernel run (validate_export_joints section 1)."""
    import validate_export_joints as vj
    items = [c for c in vj.cases() if c[3] is not None]
    if k >= len(items):
        pytest.skip()
    vj.OK = True
    vj.section_decks([items[k]])
    assert vj.OK


def test_joint_export_refusals():
    import validate_export_joints as vj
    from app.design.services.ccx.service import CCXError, check
    from app.design.services.fem.kernel import FEMKernel
    spec = next(c[1] for c in vj.cases() if c[2] == 'adhesive')
    mesh, sp = FEMKernel().deck_mesh(spec)
    with pytest.raises(ExportError, match='adhesiv'):
        write_deck(mesh, {**sp, 'analysis': {'type': 'modal', 'n_modes': 4}}, 'inp')
    with pytest.raises(CCXError, match='adhesivo'):
        check({**spec, 'analysis': {'type': 'modal'}})
    with pytest.raises(CCXError, match='en línea'):
        check({k: v for k, v in spec.items() if k not in ('nodes', 'elements')})
    bolt = next(c[1] for c in vj.cases() if 'pretensado 5 kN' in c[0])
    m2, s2 = FEMKernel().deck_mesh(bolt)
    assert len(m2.nodes) > len(bolt['nodes'])           # the cut duplicates the section nodes
    text = write_deck(m2, s2, 'inp')
    assert '*EQUATION' in text and 'PRELOAD' in text
    bdf = write_deck(m2, s2, 'bdf')
    assert 'SUBCOM' in bdf and 'MPC' in bdf
