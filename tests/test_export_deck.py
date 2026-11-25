"""Export of linear static studies to Abaqus / CalculiX (.inp) and Nastran (.bdf) decks (fem/export_deck.py).

The decks are read back by meshio (mesh) and by the independent readers of validate_export.py (sets, supports,
loads with each format's conventions), solved, and compared with the kernel. API test needs the scratch DB."""
import numpy as np
import pytest

from app.design.services.fem.export_deck import ExportError, face_elements, write_deck
from app.design.services.fem.mesh import FEMMesh
from test_step_files_api import app  # noqa: F401  (module-scoped scratch-DB fixture)
from validate_export import beam, check_case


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
