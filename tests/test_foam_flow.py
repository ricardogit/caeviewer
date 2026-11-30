"""FASE 10.8: OpenFOAM contrast of laminar Navier–Stokes runs (foam/flow.py).

Case writer, checks and the cell-centroid interpolation are DB-free; the solve test needs OpenFOAM (simpleFoam on PATH
or the opencfd/openfoam-default:2406 image).
"""
import json

import numpy as np
import pytest

from app.design.services.foam import case as fc, flow, service as fs

L, H, W, MU, RHO, UM = 0.1, 0.01, 0.002, 1e-3, 1000.0, 0.005
DP = 8 * MU * L * UM / H ** 2                     # plane Poiseuille: u_max = ΔP H² / (8 μ L)


def _channel(nx=11, ny=5, **kw):
    from app.design.services.fem.mesh import FEMMesh
    m = FEMMesh.generate_grid(np.linspace(0, L, nx), np.linspace(0, H, ny), np.linspace(0, W, 2), order=2)
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: v.tolist() for k, v in m.face_sets.items()}, 'tier': 2, 'physics': ['fluid'],
         'material': {'type': 'newtonian_fluid', 'mu': MU, 'rho': RHO, 'inertia': True},
         'bcs': [{'face_set': 'y0', 'dofs': [0, 1, 2], 'values': [0, 0, 0], 'label': 'pared inferior'},
                 {'face_set': 'y1', 'dofs': [0, 1, 2], 'values': [0, 0, 0], 'label': 'pared superior'},
                 {'face_set': 'z0', 'dofs': [2], 'values': [0]}, {'face_set': 'z1', 'dofs': [2], 'values': [0]}],
         'loads': [{'face_set': 'x0', 'pressure': DP}]}
    s.update(kw)
    return json.loads(json.dumps(s))


def _mesh(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel()._build_mesh(json.loads(json.dumps(spec)))[0]


def test_checks():
    flow.check(_channel())
    assert flow.is_flow(_channel()) and not flow.is_flow({'material': {'type': 'scalar_transport'}})
    m = _channel()['material']
    for bad in (_channel(material={**m, 'inertia': False}),
                _channel(material={**m, 'turbulence': {'model': 'k_epsilon'}}),
                _channel(loads=[{'gravity': [0, -9.81, 0]}]),
                _channel(initial_velocity=[0.1, 0, 0]),
                _channel(time={'t_end': 1.0, 'n_steps': 10, 'scheme': 'cn'})):
        with pytest.raises(fc.CaseError):
            flow.check(bad)
    with pytest.raises(fs.FoamError):
        fs.check(_channel(material={**m, 'inertia': False}))


def test_case_patches_and_sub_tets():
    spec = _channel()
    mesh = _mesh(spec)
    model = flow.build(mesh, spec)
    kinds = {p['kind'] for p in model['patches']}
    assert kinds == {'velocity', 'slip', 'pressure', 'free'} and not model['enclosed']
    pm = model['pm']
    assert len(pm['volumes']) == 8 * mesh.n_elements
    assert np.isclose(pm['volumes'].sum(), L * H * W, rtol=1e-12)             # sub-tets tile the elements
    assert len(pm['nodes_used']) == mesh.n_nodes                                # every T10 node is a vertex
    nb = sum(n for _, _, n in pm['patches'])
    from app.design.services.fem import tet_batch as tb
    assert nb == 4 * len(tb.boundary_faces(mesh.elements))                      # 4 sub-triangles per T6 face
    p0 = next(p for p in model['patches'] if p['kind'] == 'pressure')
    assert f'value uniform {DP / RHO:.17g}' in model['files']['0/p'] and p0['name'] in model['files']['0/p']
    assert 'simpleFoam' in model['files']['system/controlDict'] and 'forces_' in model['files']['system/controlDict']
    fvs = model['files']['system/fvSolution']
    assert 'consistent yes' in fvs and 'pRefCell' not in fvs
    # closed box with a moving lid → pressure reference; transient → pimpleFoam with the kernel's output steps
    lid = _channel(bcs=[{'face_set': f, 'dofs': [0, 1, 2], 'values': [0, 0, 0]} for f in ('x0', 'x1', 'y0')]
                   + [{'face_set': 'y1', 'dofs': [0, 1, 2], 'values': [0.01, 0, 0], 'history': [[0, 0], [0.5, 1]]},
                      {'face_set': 'z0', 'dofs': [2]}, {'face_set': 'z1', 'dofs': [2]}],
                   loads=[], time={'t_end': 1.0, 'n_steps': 20, 'n_output': 4})
    m2 = flow.build(mesh, lid)
    assert m2['enclosed'] and 'pRefCell 0' in m2['files']['system/fvSolution']
    assert m2['application'] == 'pimpleFoam' and m2['write_steps'] == [5, 10, 15, 20]
    assert 'writeInterval 5;' in m2['files']['system/controlDict'] and 'uniformFixedValue' in m2['files']['0/U']


def test_nodal_profile_and_bad_slip():
    spec = _channel()
    mesh = _mesh(spec)
    inlet = np.unique(mesh.face_sets['x0'])
    bcs = [b for b in spec['bcs']]
    for i in inlet:                                                             # parabolic inflow node by node
        y = mesh.nodes[i, 1]
        spec.setdefault('node_sets', {})[f'in{i}'] = [int(i)]
        bcs.append({'node_set': f'in{i}', 'dofs': [0, 1, 2], 'values': [4 * UM * y * (H - y) / H ** 2, 0, 0]})
    spec['bcs'], spec['loads'] = bcs, []
    mesh = _mesh(spec)
    model = flow.build(mesh, spec)
    assert any(p['kind'] == 'nodal' for p in model['patches'])
    nd = next(iter(model['nodal'].values()))                                   # written after polyDualMesh
    assert len(nd['tris']) == 4 * len(mesh.face_sets['x0'])
    bad = _channel(bcs=[{'face_set': 'y0', 'dofs': [0], 'values': [0]}])           # x fixed on a y face: not slip
    with pytest.raises(fc.CaseError):
        flow.build(_mesh(bad), bad)


def test_dual_mapping_is_exact_for_linear_fields():
    rng = np.random.default_rng(0)
    C = rng.random((400, 3))
    nodes = rng.random((50, 3)) * 0.8 + 0.1
    g = np.array([1.5, -2.0, 0.25])
    assert np.allclose(flow.to_nodes_from_cells(nodes, C, C @ g + 3.0), nodes @ g + 3.0, atol=1e-12)
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
    tris = np.array([[0, 1, 2], [1, 3, 2]])
    pval = np.column_stack([X[:, 0] + 2 * X[:, 1], np.zeros(4), np.zeros(4)])
    pts = np.array([[0.2, 0.3, 0.0], [0.7, 0.9, 0.0], [0.5, 0.5, 1e-3]])
    v = flow.nodal_patch_values(X, tris, pval, pts)
    assert np.allclose(v[:, 0], pts[:, 0] + 2 * pts[:, 1], atol=1e-12)


def test_kernel_steady_forces_on_walls():
    from app.design.services.fem.kernel import FEMKernel
    res = FEMKernel().solve_sync(_channel())
    fl = res['summary']['fluid']
    walls = {f['label']: f['force_N'] for f in fl['forces']}
    tau = DP * H / (2 * L)                                                       # wall shear of Poiseuille
    for lab in ('pared inferior', 'pared superior'):
        assert np.isclose(walls[lab][0], tau * L * W, rtol=1e-6)


foam_missing = not fs.available()['available']


@pytest.mark.skipif(foam_missing, reason='OpenFOAM not available (simpleFoam / Docker image)')
def test_poiseuille_contrast(tmp_path):
    from app.design.services.fem.kernel import FEMKernel
    spec = _channel(nx=21, ny=9)
    k = FEMKernel()
    res = k.solve_sync(json.loads(json.dumps(spec)))
    mesh = k._build_mesh(json.loads(json.dumps(spec)))[0]
    model = flow.build(mesh, spec)
    out = flow.run(model, str(tmp_path), fs.run_case)
    r = flow.build_result(mesh, model, out, flow.kernel_from_result(res), fs.FOAM_ADAPTER_VERSION)
    c = r['summary']['contrast']
    assert r['summary']['openfoam']['steady_converged']
    assert r['summary']['openfoam']['cells'] == mesh.n_nodes                       # polyDualMesh: a cell per node
    # max |Δv|: first cell rows by the pressure inlet (FV boundary scheme); RMS over the volume
    assert c['rel_rms_dv'] < 2e-2 and c['rel_dv_interior'] < 8e-2 and c['rel_rms_dp'] < 2e-2
    assert all(abs(f['rel_dq']) < 1.5e-2 for f in c['flows'])                  # Poiseuille Q: kernel exact, FV +0.8 %
    assert len(c['forces']) == 2 and all(f['rel_df'] < 2e-2 for f in c['forces'])
