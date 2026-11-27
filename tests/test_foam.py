"""FASE 10.8: OpenFOAM (scalarTransportFoam) adapter — polyMesh from the study tets, case files, readers, contrast.

Mesh / case building and reading are DB-free; the solve test needs OpenFOAM (local or the Docker image) and is
skipped otherwise.
"""
import numpy as np
import pytest

from app.design.services.fem.mesh import FEMMesh
from app.design.services.foam import case as fc, service as svc


def _mesh(nx=4, order=2):
    return FEMMesh.generate_grid(np.linspace(0, 1, nx + 1), np.linspace(0, 0.2, 3), np.linspace(0, 0.2, 2),
                                 order=order)


def _spec(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'physics': ['transport'],
         'material': {'type': 'scalar_transport', 'velocity': [0.01, 0, 0], 'species': [{'name': 'c', 'D': 1e-3}]},
         'bcs': [{'face_set': 'x0', 'concentration': 1.0}], 'loads': []}
    s.update(kw)
    return s


def test_poly_mesh_is_a_valid_openfoam_mesh():
    m = _mesh()
    model = fc.build(m, _spec(m))
    pm = model['pm']
    n_int = len(pm['neighbour'])
    own, nei, F, P = pm['owner'], pm['neighbour'], pm['faces'], pm['points']
    assert len(pm['volumes']) == m.n_elements and np.all(pm['volumes'] > 0)
    assert np.all(own[:n_int] < nei)                                     # upper-triangular order
    assert np.all(np.diff(own[:n_int]) >= 0)
    key = own[:n_int].astype(np.int64) * m.n_elements + nei
    assert np.all(np.diff(key) > 0)
    S = 0.5 * np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    d = P[F].mean(1) - pm['centres'][own]
    assert np.all(np.einsum('ij,ij->i', S, d) > 0)                       # normals point out of the owner
    closed = np.zeros((len(pm['volumes']), 3))
    np.add.at(closed, own, S)
    np.add.at(closed, nei, -S[:n_int])
    assert np.abs(closed).max() < 1e-15                                  # every cell is closed
    names = [p[0] for p in pm['patches']]
    assert names == ['p_x0', 'walls']
    assert sum(p[2] for p in pm['patches']) == len(F) - n_int
    assert pm['patches'][0][2] == len(m.face_sets['x0'])


def test_case_files_follow_the_study_conditions():
    m = _mesh()
    spec = _spec(m, material={'type': 'scalar_transport', 'velocity': [0.01, 0, 0],
                              'species': [{'name': 'c', 'D': 2e-3, 'decay': 1e-3}]},
                 bcs=[{'face_set': 'x0', 'concentration': 1.0}],
                 loads=[{'face_set': 'y0', 'species_flux': 4e-3}, {'species_source': 5e-4},
                        {'point_source': {'point': [0.5, 0.1, 0.1], 'rate': 1e-6}}],
                 time={'t_end': 10.0, 'n_steps': 20, 'n_output': 5})
    model = fc.build(m, spec)
    f = model['species'][0]['files']
    T = f['0/T']
    assert 'type fixedValue;\n        value uniform 1;' in T
    assert 'type fixedGradient;\n        gradient uniform 2;' in T          # q / D
    assert 'zeroGradient' in T
    opts = f['system/fvOptions']
    assert 'scalarCodedSource' in opts and 'dimless/dimTime, 0.001' in opts   # implicit decay
    assert 'explicit 0.00050000000000000001' in opts and 'selectionMode   points' in opts
    assert 'default backward;' in f['system/fvSchemes'] and 'leastSquares' in f['system/fvSchemes']
    assert 'writeInterval 4;' in f['system/controlDict'] and 'deltaT 0.5;' in f['system/controlDict']
    steady = fc.build(m, _spec(m))['species'][0]['files']
    assert 'steadyState' in steady['system/fvSchemes'] and 'residualControl' in steady['system/fvSolution']
    assert 'system/fvOptions' not in steady


def test_unsupported_inputs():
    m = _mesh(order=1)
    for bad in ({'material': {'type': 'scalar_transport', 'velocity': {'run_id': 'x'}, 'species': [{'D': 1e-3}]}},
                {'loads': [{'face_set': 'x1', 'exchange': {'k': 1e-5, 'c_ext': 0}}]},
                {'loads': [{'face_set': 'x0', 'species_flux': 1e-3}]},          # crossed by the flow
                {'bcs': [{'face_set': 'x0', 'concentration': 1.0, 'history': [[0, 0], [1, 1]]}]},
                {'time': {'t_end': 1.0, 'n_steps': 4, 'scheme': 'cn'}},
                {'material': {'type': 'porous_medium', 'K': 1e-4}}):
        with pytest.raises(fc.CaseError):
            fc.build(m, _spec(m, **bad))
    with pytest.raises(svc.FoamError):
        svc.check({'material': {'type': 'linear_elastic_isotropic'}})


def test_readers_and_masses(tmp_path):
    p = tmp_path / 'T'
    p.write_text('FoamFile {}\ndimensions [0 0 0 0 0 0 0];\ninternalField nonuniform List<scalar>\n3\n(\n1\n2.5\n-3e-2\n)\n;\n')
    assert np.allclose(fc.read_scalar_field(str(p), 3), [1, 2.5, -0.03])
    p.write_text('internalField uniform 4;\n')
    assert np.allclose(fc.read_scalar_field(str(p), 2), [4, 4])
    for d in ('0', '0.5', '1', 'constant'):
        (tmp_path / d).mkdir()
    for d in ('0', '1', '0.5'):
        (tmp_path / d / 'T').write_text('')
    assert [t for t, _ in fc.time_dirs(str(tmp_path))] == [0.0, 0.5, 1.0]
    m = _mesh()
    model = fc.build(m, _spec(m))
    vol = model['pm']['volumes']
    q = 2 + 3 * m.nodes[:, 0] ** 2                                      # quadratic: exact in the T10 integral
    exact = 2 * 0.04 + 3 * 0.04 / 3
    assert svc.kernel_mass(m, q, vol) == pytest.approx(exact, rel=1e-12)
    C = model['pm']['centres']
    lin = svc.nodal(m, model['pm'], 1 + C[:, 0] - 2 * C[:, 1] + 0.5 * C[:, 2])     # linear: exact at every node
    assert np.allclose(lin, 1 + m.nodes[:, 0] - 2 * m.nodes[:, 1] + 0.5 * m.nodes[:, 2], atol=1e-12)


def test_command_selection(monkeypatch, tmp_path):
    monkeypatch.setenv('FOAM_COMMAND', 'myfoam -x')
    assert svc.command(str(tmp_path)) == ['myfoam', '-x']
    monkeypatch.delenv('FOAM_COMMAND')
    monkeypatch.setattr(svc.shutil, 'which', lambda n: 'docker' if n == 'docker' else None)
    cmd = svc.command(str(tmp_path))
    assert cmd[0] == 'docker' and 'su - foam' in cmd[-1]                 # coded sources refuse root
    monkeypatch.setattr(svc.shutil, 'which', lambda n: None)
    assert svc.available()['available'] is False


@pytest.mark.skipif(not svc.available()['available'], reason='OpenFOAM not available (local or Docker image)')
def test_linear_profile_is_exact_in_both_codes(tmp_path):
    from app.design.services.fem.kernel import FEMKernel
    m = _mesh(nx=6)
    spec = _spec(m, material={'type': 'scalar_transport', 'velocity': [0, 0, 0], 'species': [{'name': 'c', 'D': 1e-3}]},
                 bcs=[{'face_set': 'x0', 'concentration': 1.0}, {'face_set': 'x1', 'concentration': 0.0}])
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    model = fc.build(mesh, spec)
    foam, info = svc.run_all(model, str(tmp_path))
    out = svc.build_result(mesh, model, foam, (None, [[np.asarray(res['extra_fields']['c0'])]]), spec, info)
    c = out['summary']['contrast']['species'][0]
    assert c['rel_max'] < 1e-8 and abs(c['rel_mass']) < 1e-8
    assert out['summary']['openfoam']['cases'][0]['steady_converged']
    assert out['summary']['mesh_hash'] == res['summary']['mesh_hash']
