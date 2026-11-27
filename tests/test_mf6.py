"""FASE 10.8: MODFLOW 6 adapter (grid on the study box, face conditions, head file, contrast).

Model building / reading are DB-free; the solve test needs mf6 (local or the caeviewer-mf6 Docker image) and is
skipped otherwise.
"""
import struct

import numpy as np
import pytest

from app.design.services.fem.mesh import FEMMesh
from app.design.services.mf6 import model as mm, service as svc


def _mesh(nx=6, ny=2, nz=2, L=60.0):
    return FEMMesh.generate_grid(np.linspace(0, L, nx + 1), np.linspace(0, 10, ny + 1), np.linspace(0, 10, nz + 1),
                                 order=2)


def _spec(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'physics': ['darcy'],
         'material': {'type': 'porous_medium', 'K': 1e-4},
         'bcs': [{'face_set': 'x0', 'hydraulic_head': 10.0}, {'face_set': 'x1', 'hydraulic_head': 4.0}], 'loads': []}
    s.update(kw)
    return s


def test_grid_follows_the_study_mesh_and_mf_order():
    m = _mesh()
    g = mm.Grid(mm.grid_lines(m, mm.box_of(m)))
    assert g.n == (6, 2, 2)
    assert g.mf(0, 0, 0) == (2, 2, 1)                     # bottom-south-west cell: last layer, last row, column 1
    assert g.cell_of([59.9, 9.9, 9.9]) == (5, 1, 1)
    g2 = mm.Grid(mm.grid_lines(m, mm.box_of(m), refine=2))
    assert g2.n == (12, 4, 4)


def test_box_check_rejects_other_shapes():
    ring = FEMMesh.generate_ring(inner_radius=10.0, outer_radius=20.0, thickness=5.0, mesh_size=3.0, order=1)
    with pytest.raises(mm.ModelError):
        mm.box_of(ring)


def test_face_conditions_become_half_cell_ghb_and_wel():
    m = _mesh()
    spec = _spec(m, material={'type': 'porous_medium', 'K': [1e-4, 2e-4, 1e-5]},
                 loads=[{'face_set': 'z1', 'recharge': 1e-8},
                        {'face_set': 'z1', 'leakage': {'conductance': 1e-6, 'head': 12.0}},
                        {'well': {'rate': 1e-3, 'point': [35.0, 5.0, 5.0]}}])
    mod = mm.build(m, spec)
    ghb = mod['files']['gwf.ghb'].splitlines()
    heads = [ln for ln in ghb if ln.strip().endswith('head')]
    assert len(heads) == 2 * 2 * 2                         # 4 cell faces on x0 and on x1
    lay, row, col, h, cond = heads[0].split()[:5]
    assert float(cond) == pytest.approx(1e-4 * 25.0 / 5.0)  # K_x A / (Δx / 2): A = 5 × 5, Δx = 10
    leak = [ln for ln in ghb if ln.strip().endswith('leakage')]
    C = float(leak[0].split()[4])
    assert C == pytest.approx(1.0 / (1.0 / (1e-6 * 50.0) + 2.5 / (1e-5 * 50.0)))   # A = 10 × 5, Δz/2 = 2.5, K_z
    wel = mod['files']['gwf.wel']
    assert '-0.001 well' in wel and mod['wells'] == [(3, 1, 1)]
    rch = [ln for ln in wel.splitlines() if ln.strip().endswith('recharge')]
    assert len(rch) == 6 * 2 and float(rch[0].split()[3]) == pytest.approx(1e-8 * 50.0)
    assert 'STO6' not in mod['files']['gwf.nam']


def test_unsupported_inputs():
    m = _mesh()
    with pytest.raises(mm.ModelError):
        mm.build(m, _spec(m, bcs=[{'face_set': 'x0', 'hydraulic_head': 1.0, 'history': [[0, 1], [10, 2]]}]))
    with pytest.raises(mm.ModelError):                    # rotated material axes
        mm.build(m, _spec(m, material={'type': 'porous_medium', 'K': [1e-4, 1e-5, 1e-5], 'axis_1': [1, 1, 0],
                                       'axis_2': [-1, 1, 0]}))
    with pytest.raises(mm.ModelError):
        mm.build(m, _spec(m, time={'t_end': 100.0, 'n_steps': 4}))     # transient without S_s
    with pytest.raises(svc.MF6Error):
        svc.check({'material': {'type': 'linear_elastic_isotropic'}, 'physics': ['structural']})


def test_head_file_reader(tmp_path):
    m = _mesh(nx=3, ny=2, nz=2)
    g = mm.Grid(mm.grid_lines(m, mm.box_of(m)))
    H = np.arange(12, dtype=float).reshape(3, 2, 2)
    with open(tmp_path / 'gwf.hds', 'wb') as f:
        for kstp, t in ((1, 5.0), (2, 9.0)):
            for lay in (1, 2):
                k = 2 - lay
                vals = (H[:, :, k] * kstp)[:, ::-1].T          # (row, col), row 1 = max y
                f.write(struct.pack('<iidd16siii', kstp, 1, t, t, b'            HEAD', 3, 2, lay))
                f.write(vals.astype('<f8').tobytes())
    out = mm.read_heads(str(tmp_path / 'gwf.hds'), g)
    assert [t for t, _ in out] == [5.0, 9.0]
    assert np.array_equal(out[0][1], H) and np.array_equal(out[1][1], 2 * H)
    lin = mm.interpolate(g, out[0][1], g.centres())
    assert np.allclose(lin, H.ravel())


def test_command_selection(monkeypatch, tmp_path):
    monkeypatch.setenv('MF6_COMMAND', 'mymf6')
    assert svc.command(str(tmp_path)) == ['mymf6']
    monkeypatch.delenv('MF6_COMMAND')
    monkeypatch.setattr(svc.shutil, 'which', lambda n: 'docker' if n == 'docker' else None)
    assert svc.command(str(tmp_path))[-1] == '/opt/conda/bin/mf6'
    monkeypatch.setattr(svc.shutil, 'which', lambda n: None)
    assert svc.available()['available'] is False


@pytest.mark.skipif(not svc.available()['available'], reason='MODFLOW 6 not available (mf6 / caeviewer-mf6)')
def test_linear_head_is_exact_in_both_codes(tmp_path):
    from app.design.services.fem.kernel import FEMKernel
    m = _mesh()
    spec = _spec(m, material={'type': 'porous_medium', 'K': 1e-4,
                              'K_zones': [{'box': [[20, 0, 0], [40, 10, 10]], 'K': 1e-5}]})
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    model = mm.build(mesh, spec)
    info = svc.run_mf6(model, str(tmp_path))
    info['discrepancy'] = mm.read_budget_discrepancy(info['lst'])
    heads = mm.read_heads(info['hds'], model['grid'])
    h = np.asarray(res['extra_fields']['h'])
    out = svc.build_result(mesh, model, heads, (None, [h]), spec, info)
    c = out['summary']['contrast']
    assert c['rel_max'] < 1e-8
    assert out['summary']['mesh_hash'] == res['summary']['mesh_hash']
    # the nodal field is the trilinear interpolation of the cell heads: exact away from the K jumps (x 20, 40)
    x = mesh.nodes[:, 0]
    away = (np.abs(x - 20) > 5) & (np.abs(x - 40) > 5)
    assert 'dh' in out['extra_fields'] and np.abs(out['extra_fields']['dh'][away]).max() < 1e-6
