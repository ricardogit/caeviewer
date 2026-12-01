"""Near-field buoyant jet (FASE 10.4) + Elder dispersion of the 2-D tracers."""
import math

import numpy as np
import pytest

from app.design.services.fem import nearfield as nf
from app.design.services.fem import shallow_water as sw
from app.design.services.fem import sw3d


def lin_t(T, S):
    return 1000.0 * (1 - 2e-4 * (np.asarray(T, float) - 10.0))


def test_pure_jet_spreads_linearly():
    r = nf.jet(0.01, 0.1, depth=1000, eos=lin_t, ambient=nf.uniform_ambient(T=10), T0=10, S0=35, s_max=10)
    b = 0.05 + 2 * nf.ALPHA_J * r['s']
    assert r['reason'] == 'length'
    assert r['b'] == pytest.approx(b, rel=1e-9)
    assert r['dilution'] == pytest.approx(b / 0.05, rel=1e-9)


def test_pure_plume_matches_mtt_power_law():
    r = nf.jet(1e-3, 0.2, depth=600, eos=lin_t, ambient=nf.uniform_ambient(T=10), T0=30, S0=35, s_max=300)
    tr = r['trajectory']
    z = np.array([p['z'] for p in tr])
    b = np.array([p['b'] for p in tr])
    i = z > 150
    assert np.polyfit(z[i], b[i], 1)[0] == pytest.approx(6 * nf.ALPHA_P / 5, rel=1e-4)


def test_entrainment_law_plume_limit():
    # pure-plume F_l² = 5 / (8 α_p) gives exactly α_p
    al = nf.ALPHA_J + nf.ALPHA_2 * 8 * nf.ALPHA_P / 5
    assert al == pytest.approx(nf.ALPHA_P)


def test_stratified_plume_is_trapped_below_surface():
    N = 0.01
    dSdz = -N ** 2 / (9.81 * 7.6e-4)
    eos = lambda T, S: 1000.0 * (1 + 7.6e-4 * (np.asarray(S, float) - 35.0))   # noqa: E731
    r = nf.jet(1e-3, 0.3, depth=500, eos=eos, ambient=lambda z: (0.0, 0.0, 10.0, 35.0 + dSdz * z), T0=10,
               S0=35 - 10 / 9.81 / 7.6e-4)
    assert r['reason'] == 'trapped'
    assert 0 < r['z_neutral'] < r['z'] < 500
    assert r['z_layer'] == r['z_neutral']
    assert r['b'] < 0.5 * r['z']                       # radius at the neutral level, not the singular top


def test_dense_jet_reaches_bed_and_bad_inputs():
    r = nf.jet(0.05, 0.2, depth=20, eos=lin_t, ambient=nf.uniform_ambient(T=30), T0=10, S0=35, angle_deg=60,
               height=1.0)
    assert r['reason'] in ('bed', 'trapped')
    with pytest.raises(nf.NearFieldError):
        nf.jet(0.05, 0.2, depth=5, eos=lin_t, ambient=nf.uniform_ambient(), T0=10, S0=35, height=6)


def test_layer_and_cell_weights():
    w = nf.layer_weights(np.linspace(0, 1, 5), 20.0, 10.0, 2.5)
    assert w.sum() == pytest.approx(1.0) and w[0] == 0 and w[1] == pytest.approx(0.5)
    g = sw.SWGrid(*sw.rect_grid(np.linspace(0, 100, 11), np.linspace(0, 100, 11), lambda x, y: 5 + 0 * x)[:3], {})
    cells, wc = nf.cell_weights(g, 0, [50.0, 50.0], 12.0, np.ones(g.nc, bool))
    assert len(cells) > 4 and wc.sum() == pytest.approx(1.0)
    cells, wc = nf.cell_weights(g, 0, [50.0, 50.0], 0.1, np.ones(g.nc, bool))
    assert len(cells) == 1


def test_nearfield_source_in_2d_keeps_budgets():
    g = sw.SWGrid(*sw.rect_grid(np.linspace(0, 200, 21), np.linspace(0, 100, 11), lambda x, y: 30 + 0 * x)[:3], {})
    cell = int(g.locate([[100.0, 50.0]])[0])
    src = nf.NearFieldSource({'diameter': 0.3, 'angle_deg': 90, 'T0': 20.0, 'S0': 0.0, 'ambient_T': 15.0,
                              'ambient_S': 35.0, 'update_s': 50.0}, cell, g.cen[cell], 0.2, sw3d.density_unesco)
    r = sw.solve(g, {'order': 1, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': [{'D': 0.1}],
                     'sources': [{'cell': cell, 'Q': 0.2, 'mass': [0.2], 'nf': src}]}, {}, t_end=200.0, eta0=0.0,
                 n_output=1)
    assert r['tracers'][0]['balance_error'] < 1e-12 and r['balance_error'] < 1e-12
    assert len(src.history) >= 4 and src.history[0]['reason'] == 'surface'
    s = src.summary()
    assert s['dilution_min'] > 1 and s['updates'] == len(src.history)


def test_elder_tensor_and_rotation():
    g = sw.SWGrid(*sw.rect_grid(np.linspace(0, 100, 3), np.linspace(0, 100, 3), lambda x, y: 4 + 0 * x)[:3], {})
    s = sw.ShallowWater(g, {'manning': 0.02, 'tracers': [{'D': 0}],
                            'dispersion': {'model': 'elder', 'kL': 6.0, 'kT': 1.0}}, {})
    U = np.zeros((4, g.nc))
    U[0] = 4.0
    U[1], U[2] = 4.0 * 0.6, 4.0 * 0.8
    dxx, dxy, dyy, dl = s.dispersion_tensor(U)
    us = math.sqrt(sw.G) * 0.02 * 1.0 / 4 ** (1 / 6)
    DL, DT = 6 * 4 * us, 4 * us
    assert dl[0] == pytest.approx(DL)
    assert dxx[0] == pytest.approx(DT + (DL - DT) * 0.36)
    assert dxy[0] == pytest.approx((DL - DT) * 0.48)
    assert dyy[0] == pytest.approx(DT + (DL - DT) * 0.64)
    with pytest.raises(ValueError):
        sw.ShallowWater(g, {'tracers': [{'D': 0}], 'dispersion': {'model': 'elder', 'kL': 1, 'kT': 2}}, {})
    with pytest.raises(ValueError):
        sw.ShallowWater(g, {'tracers': [{'D': 0}], 'dispersion': {'model': 'fischer'}}, {})


def test_elder_keeps_uniform_concentration_and_mass():
    nodes, tris, depth, bnd = sw.rect_grid(np.linspace(0, 2000, 11), np.linspace(0, 400, 3), lambda x, y: 5 + 0 * x)
    g = sw.SWGrid(nodes, tris, depth, {'in': bnd['x0'], 'out': bnd['x1']})
    r = sw.solve(g, {'order': 2, 'manning': 0.03, 'tracers': [{'D': 0.0}],
                     'dispersion': {'model': 'elder'}},
                 {'in': {'kind': 'river', 'signal': lambda t: 400.0, 'c_in': [2.0]},
                  'out': {'kind': 'level', 'signal': lambda t: 0.0}}, t_end=1800.0, eta0=0.0, n_output=1, c0=[2.0])
    U = r['snaps'][-1][1]
    assert np.abs(U[3] / U[0] - 2).max() < 1e-10
    assert r['tracers'][0]['balance_error'] < 1e-12


def test_3d_refuses_elder():
    g = sw.SWGrid(*sw.rect_grid(np.linspace(0, 100, 3), np.linspace(0, 100, 3), lambda x, y: 4 + 0 * x)[:3], {})
    with pytest.raises(ValueError, match='Elder'):
        sw3d.Stratified3D(g, {'layers': 3, 'tracers': [{'name': 'c'}], 'dispersion': {'model': 'elder'}}, {})


def test_graph_mapping_and_refusals():
    from app.design.services.graph_to_solver_spec import _sw_outfall, GraphSpecError
    from app.design.services.inputs import schema
    from app.design.services.telemac import service as tsvc

    class N:
        def __init__(self, props):
            self.properties, self.label = props, 'E'
    o = _sw_outfall(N({'lon': 1, 'lat': 2, 'discharge': 1, 'near_field': True, 'port_diameter_mm': 300,
                       'port_angle_deg': 0, 'nf_update_min': 5, 'ambient_T': 12}))['outfall']
    assert o['near_field'] == {'diameter': 0.3, 'angle_deg': 0.0, 'azimuth_deg': 0.0, 'height': 0.0,
                               'update_s': 300.0, 'ambient_T': 12.0}
    with pytest.raises(GraphSpecError):
        _sw_outfall(N({'lon': 1, 'lat': 2, 'discharge': 1, 'near_field': True}))
    with pytest.raises(GraphSpecError):
        _sw_outfall(N({'lon': 1, 'lat': 2, 'discharge': 0, 'near_field': True, 'port_diameter_mm': 300}))
    errs = schema.validate('MATERIAL', {'model_type': 'shallow_water', 'dispersion_model': 'elder', 'elder_kL': 1,
                                        'elder_kT': 2}, 'save')
    assert errs
    spec = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water', 'dispersion': {'model': 'elder'}}}
    with pytest.raises(tsvc.TelemacError, match='Elder'):
        tsvc.check(spec)
