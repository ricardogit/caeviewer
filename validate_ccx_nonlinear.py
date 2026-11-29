"""Hito FASE 11.11 — CalculiX contrast of thermal, thermo-mechanical and non-linear-material runs (ccx/nonlinear.py).

1. Adapter without DB: the deck of ``ccx.nonlinear.write`` → ccx (local or Docker image caeviewer-ccx) → .frd →
   kernel-format result, contrasted with the kernel solve of the same spec, with closed-form references where they
   exist:
   A. steady conduction: bar with a fixed temperature, tip heat flux and a volumetric source (parabola: exact in both),
      a convective fin (*FILM, CalculiX's face rule), orthotropic conductivity along rotated axes;
   B. thermo-mechanical (*COUPLED TEMPERATURE-DISPLACEMENT): bar clamped at both ends heated uniformly (σ = −EαΔT),
      cantilever with a linear temperature through the height (tip deflection αΔT L² / 2h), orthotropic expansion;
   C. J2 plasticity: uniaxial bar loaded past yield and unloaded (σ = σy + H εp, permanent elongation), cantilever
      with linear / Voce / table hardening loaded and unloaded, thick cylinder at 0.9 of the collapse pressure;
   D. Neo-Hookean (NLGEOM): uniaxial stretch +30 % at ν 0.3 and 0.49 (same isochoric law, other volumetric function:
      the gap shrinks towards incompressibility), large-deflection cantilever;
   E. orthotropic linear static (ENGINEERING CONSTANTS + *ORIENTATION);
   F. refusals: assembly, thermal modal, a hardening table longer than CalculiX reads.
2. Server (app in process + worker on default,solve): graph thermal study (temperature + convection) and J2 study
   through the queue → «Contrastar con CalculiX» → contrast, ΔT field in the surface pack, no u comparison on the
   thermal contrast; Code_Aster on those runs → 422.

    python validate_ccx_nonlinear.py [--no-server] [--server-only]
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import struct
import sys
import tempfile
import time

import numpy as np

OK = True
FRD = 2e-5            # the .frd prints 6 significant digits: what is left of an identical discretisation


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f'   {"✓" if cond else "✗"} {msg}')


def beam(L=0.2, b=0.02, h=0.02, n=10, **kw):
    s = {'mesh_source': 'cantilever', 'tier': 2,
         'mesh_params': {'length': L, 'width': b, 'height': h, 'n_along_length': n, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850, 'k': 45.0,
                      'alpha': 1.2e-5, 'T_ref': 20.0},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'loads': []}
    s.update(kw)
    return json.loads(json.dumps(s))


def solve_both(spec):
    from app.design.services.ccx import frd, nonlinear as nl, service as ccx
    from app.design.services.fem.kernel import FEMKernel
    k = FEMKernel()
    t0 = time.perf_counter()
    res = k.solve_sync(json.loads(json.dumps(spec)))
    tk = time.perf_counter() - t0
    mesh = k._build_mesh(json.loads(json.dumps(spec)))[0]

    def get(key, shape=(-1,)):
        return None if res.get(key) is None else np.asarray(res[key], float).reshape(shape)
    kf = {'u': get('displacement', (-1, 3)), 'vm': get('von_mises_nodal'), 'T': get('temperature'),
          'q': get('heat_flux_nodal', (-1, 3)), 'ep': get('equivalent_plastic_strain')}
    text, ni = nl.write(mesh, json.loads(json.dumps(spec)), 'hito')
    info = ccx.run_ccx(text, tempfile.mkdtemp(prefix='ccxnl_'))
    out = nl.build_result(mesh, frd.read(info['frd']), kf, spec, {**info, **ni}, ni['kind'])
    out['_kernel_s'], out['_mesh'], out['_kf'], out['_res'] = tk, mesh, kf, res
    return out


def thermal_case(label, spec, ref=None):
    out = solve_both(spec)
    c = out['summary']['contrast']
    msg = (f'{label}: |ΔT| máx {c["max_abs_dT"]:.2e} °C = {c["rel_dT"]:.1e} del rango {c["T_range_kernel"]:.4g} °C, '
           f'flujo pico {c["rel_peak_q"]:+.1e}')
    if ref is not None:
        X = out['_mesh'].nodes
        Tr = ref(X)
        msg += (f'; vs analítica kernel {np.abs(out["_kf"]["T"] - Tr).max():.1e} °C, '
                f'CalculiX {np.abs(np.asarray(out["temperature"]) - Tr).max():.1e} °C')
    return out, c, msg


def neo_hooke_uniaxial(E, nu, lam):
    """(σ_axial Cauchy, lateral strain μ − 1) under uniaxial stretch λ for the kernel's compressible Neo-Hookean
    (W = μ/2 (I1 − 3) − μ ln J + λL/2 (ln J)²) and CalculiX's NEO HOOKE (C10 (Ī1 − 3) + (J − 1)²/D1, same μ, K)."""
    from scipy.optimize import brentq
    mu = E / (2 * (1 + nu))
    lamL = E * nu / ((1 + nu) * (1 - 2 * nu))
    K = lamL + 2 * mu / 3

    def kernel(m):
        J = lam * m * m
        return (mu * (m * m - 1) + lamL * math.log(J)) / J, (mu * (lam * lam - 1) + lamL * math.log(J)) / J

    def ccx(m):
        J = lam * m * m
        tr = (lam * lam + 2 * m * m) / 3
        dev = mu / J * J ** (-2 / 3)
        return dev * (m * m - tr) + K * (J - 1), dev * (lam * lam - tr) + K * (J - 1)
    out = []
    for f in (kernel, ccx):
        m = brentq(lambda m: f(m)[0], 0.3, 1.0)
        out.append((f(m)[1], m - 1))
    return out


def local():
    from app.design.services.ccx import nonlinear as nl, service as ccx
    from app.design.services.fem.export_deck import ExportError
    print(f'1. Adaptador sin BD ({ccx.available()})')
    E, NU, ALPHA, K = 210e9, 0.3, 1.2e-5, 45.0

    print('── A. Conducción estacionaria (*HEAT TRANSFER) ─────────────────────────')
    L, T0, q, Q = 0.2, 100.0, 5e4, 2e6
    _, c, msg = thermal_case('barra: T fija + flujo en la punta + fuente', beam(
        physics=['thermal'], bcs=[{'face_set': 'fixed', 'temperature': T0}],
        loads=[{'face_set': 'tip', 'heat_flux': q}, {'heat_source': Q}]),
        ref=lambda X: T0 + (q + Q * L) * X[:, 0] / K - Q * X[:, 0] ** 2 / (2 * K))
    check(c['rel_dT'] < FRD and abs(c['rel_peak_q']) < 1e-4, msg)
    _, c, msg = thermal_case('aleta: T raíz 100 °C, convección h 50 en el resto (*FILM)', beam(
        physics=['thermal'], bcs=[{'face_set': 'fixed', 'temperature': 100.0}],
        loads=[{'face_set': '@free', 'convection': {'h': 50.0, 'T_inf': 20.0}}]))
    check(c['rel_dT'] < 1e-4, msg + ' (regla de cara de CalculiX)')
    _, c, msg = thermal_case('conductividad ortótropa k [60, 5, 5] W/mK, eje 1 a 45° en xz', beam(
        physics=['thermal'], material={'k': [60.0, 5.0, 5.0], 'axis_1': [1, 0, 1], 'axis_2': [0, 1, 0]},
        bcs=[{'face_set': 'fixed', 'temperature': 100.0}, {'face_set': 'tip', 'temperature': 0.0}],
        loads=[{'face_set': 'z1', 'heat_flux': 2e4}]))
    check(c['rel_dT'] < FRD, msg)

    print('── B. Termomecánico (*COUPLED TEMPERATURE-DISPLACEMENT) ────────────────')
    dT = 100.0
    out = solve_both(beam(physics=['structural', 'thermal'],
                          bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                               {'face_set': 'tip', 'dofs': [0], 'values': [0.0]},
                               {'face_set': ['fixed', 'tip'], 'temperature': 20.0 + dT}]))
    c = out['summary']['contrast']
    X = out['_mesh'].nodes
    mid = np.abs(X[:, 0] - 0.1) < 0.011
    sxx_k = -np.asarray(out['_res']['von_mises_nodal'])[mid].mean()
    sxx_c = -np.asarray(out['von_mises_nodal'])[mid].mean()
    check(c['rel_du'] < FRD and abs(c['rel_peak_vm']) < 1e-4 and abs(sxx_c / (-E * ALPHA * dT) - 1) < 0.03,
          f'barra empotrada en los dos extremos, ΔT {dT:g} K: σ a media luz {sxx_k / 1e6:.2f} (kernel) / '
          f'{sxx_c / 1e6:.2f} MPa (CalculiX) vs −EαΔT {-E * ALPHA * dT / 1e6:.1f} (empotramiento total: +1.7 %), '
          f'|Δu| {c["rel_du"]:.1e}, σ pico {c["rel_peak_vm"]:+.1e}')
    Lb, hb, dTz = 0.5, 0.025, 100.0
    out = solve_both(beam(L=Lb, b=0.025, h=hb, n=20, physics=['structural', 'thermal'],
                          bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                               {'face_set': 'z0', 'temperature': 20.0}, {'face_set': 'z1', 'temperature': 20.0 + dTz}]))
    c = out['summary']['contrast']
    tip = np.abs(out['_mesh'].nodes[:, 0] - Lb) < 1e-9
    w_ref = ALPHA * dTz * Lb ** 2 / (2 * hb)
    wk = -np.asarray(out['_kf']['u'])[tip, 2].mean()
    wc = -np.asarray(out['displacement'])[tip, 2].mean()
    check(c['rel_du'] < FRD and abs(c['rel_dT']) < FRD and abs(wc / w_ref - 1) < 0.02,
          f'viga con T lineal en el canto (ΔT {dTz:g} K): flecha {wk * 1e3:.4f} (kernel) / {wc * 1e3:.4f} mm '
          f'(CalculiX) vs αΔT L²/2h {w_ref * 1e3:.4f} ({wc / w_ref - 1:+.2%}, empotramiento), |Δu| {c["rel_du"]:.1e}')
    out = solve_both(beam(physics=['structural', 'thermal'],
                          material={'type': 'linear_elastic_orthotropic', 'E1': 135e9, 'E2': 9e9, 'E3': 9e9,
                                    'G12': 5e9, 'G13': 5e9, 'G23': 3e9, 'nu12': 0.3, 'nu13': 0.3, 'nu23': 0.45,
                                    'rho': 1600, 'axis_1': [1, 1, 0], 'axis_2': [-1, 1, 0], 'k': [5.0, 0.6, 0.6],
                                    'alpha': [-0.5e-6, 30e-6, 30e-6], 'T_ref': 20.0},
                          bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                               {'face_set': 'fixed', 'temperature': 20.0}, {'face_set': 'tip', 'temperature': 120.0}]))
    c = out['summary']['contrast']
    check(c['rel_du'] < FRD and abs(c['rel_peak_vm']) < 1e-4 and c['rel_dT'] < FRD,
          f'CFRP ortótropo (k, α y E a 45°) calentado 100 K: |Δu| {c["rel_du"]:.1e}, σ pico {c["rel_peak_vm"]:+.1e}, '
          f'|ΔT| {c["rel_dT"]:.1e}')

    print('── C. Plasticidad J2 (*PLASTIC) ────────────────────────────────────────')
    SY, H = 250e6, 2e9
    A = 0.02 * 0.02
    F = 1.2 * SY * A                                    # σ = 1.2 σy uniaxial
    out = solve_both(beam(material={'type': 'elastoplastic_vonmises', 'E': E, 'nu': NU, 'sigma_y': SY,
                                    'hardening': {'type': 'linear', 'H': H}},
                          bcs=[{'face_set': 'fixed', 'dofs': [0], 'values': [0.0]},
                               {'face_set': 'y0', 'dofs': [1], 'values': [0.0]},
                               {'face_set': 'z0', 'dofs': [2], 'values': [0.0]}],
                          loads=[{'face_set': 'tip', 'force': [F, 0, 0]}], load_path=[1.0, 0.0], n_load_steps=5))
    c = out['summary']['contrast']
    ep_ref = (1.2 * SY - SY) / H                         # J2 uniaxial: σ = σy + H εp
    ux_ref = ep_ref * 0.2                                # permanent elongation after unloading
    tip = np.abs(out['_mesh'].nodes[:, 0] - 0.2) < 1e-9
    uxc = np.asarray(out['displacement'])[tip, 0].mean()
    check(abs(c['max_ep_ccx'] / ep_ref - 1) < 1e-4 and abs(uxc / ux_ref - 1) < 1e-4 and c['rel_du'] < FRD,
          f'barra uniaxial a 1.2 σy y descarga: εp {c["max_ep_kernel"]:.6e} (kernel) / {c["max_ep_ccx"]:.6e} '
          f'(CalculiX) vs (σ − σy)/H {ep_ref:.6e}; alargamiento permanente {uxc * 1e3:.5f} mm vs εp L '
          f'{ux_ref * 1e3:.5f}')
    rows, _ = nl._hardening_rows({'sigma_y': SY, 'hardening': {'type': 'voce', 'Q': 1.2e8, 'b': 30.0, 'H': 5e8}})
    for name, hard in (('lineal H 2 GPa', {'type': 'linear', 'H': H}),
                       ('Voce Q 120 MPa, b 30, H 0.5 GPa', {'type': 'voce', 'Q': 1.2e8, 'b': 30.0, 'H': 5e8}),
                       ('tabla de 40 puntos (ajuste de ensayo)',
                        {'type': 'table', 'ep': list(np.linspace(0, 0.2, 40)),
                         'sy': list(SY + 1.2e8 * np.tanh(np.linspace(0, 0.2, 40) / 0.02))})):
        out = solve_both(beam(material={'type': 'elastoplastic_vonmises', 'E': E, 'nu': NU, 'sigma_y': SY,
                                        'hardening': hard},
                              loads=[{'face_set': 'tip', 'force': [0, 0, -2400]}], load_path=[1.0, 0.0],
                              n_load_steps=8))
        c = out['summary']['contrast']
        check(c['rel_du'] < 1e-4 and c['rel_dep'] < 1e-4,
              f'voladizo 2.4 kN (1.44 × primera plastificación) y descarga, {name}: εp máx {c["max_ep_kernel"]:.4e} '
              f'/ {c["max_ep_ccx"]:.4e}, |Δεp| {c["rel_dep"]:.1e} de εp máx, |Δu| residual {c["rel_du"]:.1e} de '
              f'{c["max_u_kernel_m"] * 1e6:.2f} µm')
    a, b, t = 0.01, 0.02, 0.002
    p_lim = 2 * SY / math.sqrt(3) * math.log(b / a)
    out = solve_both({
        'mesh_source': 'ring', 'tier': 2, 'mesh_params': {'inner_radius': a, 'outer_radius': b, 'thickness': t,
                                                          'order': 2, 'mesh_size': (b - a) / 8},
        'material': {'type': 'elastoplastic_vonmises', 'E': E, 'nu': NU, 'sigma_y': SY,
                     'hardening': {'type': 'perfect'}},
        'bcs': [{'face_set': 'x0', 'dofs': [0], 'values': [0.0]}, {'face_set': 'y0', 'dofs': [1], 'values': [0.0]},
                {'face_set': ['z0', 'z1'], 'dofs': [2], 'values': [0.0]}],
        'loads': [{'face_set': 'inner', 'pressure': 0.9 * p_lim}], 'n_load_steps': 10})
    c = out['summary']['contrast']
    check(c['rel_du'] < 1e-3 and abs(c['rel_max_ep']) < 1e-2,
          f'cilindro grueso b/a 2, plástico perfecto, p = 0.9 p_colapso ({0.9 * p_lim / 1e6:.1f} MPa): |u| '
          f'{c["max_u_kernel_m"] * 1e6:.3f} / {c["max_u_ccx_m"] * 1e6:.3f} µm (|Δu| {c["rel_du"]:.1e}), εp máx '
          f'{c["max_ep_kernel"]:.4e} / {c["max_ep_ccx"]:.4e} ({c["rel_max_ep"]:+.1e}), '
          f'{out["summary"]["n_nodes"]} nodos')

    print('── D. Neo-Hookean (*HYPERELASTIC, NLGEOM) ──────────────────────────────')
    for nu in (0.3, 0.49):
        ref_k, ref_c = neo_hooke_uniaxial(5e6, nu, 1.3)
        out = solve_both(beam(material={'type': 'hyperelastic_neohookean', 'E': 5e6, 'nu': nu, 'rho': 1100},
                              bcs=[{'face_set': 'fixed', 'dofs': [0], 'values': [0.0]},
                                   {'face_set': 'y0', 'dofs': [1], 'values': [0.0]},
                                   {'face_set': 'z0', 'dofs': [2], 'values': [0.0]},
                                   {'face_set': 'tip', 'dofs': [0], 'values': [0.06]}], n_load_steps=6))
        X = out['_mesh'].nodes
        sel = np.abs(X[:, 1] - 0.02) < 1e-9
        lat_k = np.asarray(out['_kf']['u'])[sel, 1].mean() / 0.02
        lat_c = np.asarray(out['displacement'])[sel, 1].mean() / 0.02
        sk, sc = out['_kf']['vm'].mean(), np.asarray(out['von_mises_nodal']).mean()
        check(abs(sk / ref_k[0] - 1) < 1e-6 and abs(sc / ref_c[0] - 1) < 2e-4 and abs(lat_k - ref_k[1]) < 1e-6
              and abs(lat_c - ref_c[1]) < 2e-5,
              f'tracción uniaxial +30 %, ν {nu}: σ de Cauchy {sk / 1e6:.5f} (kernel) vs su ley {ref_k[0] / 1e6:.5f}, '
              f'{sc / 1e6:.5f} (CalculiX) vs la suya {ref_c[0] / 1e6:.5f} MPa; contracción lateral {lat_k:+.5f} / '
              f'{lat_c:+.5f}; entre leyes {sc / sk - 1:+.2%} (función volumétrica: se cierra con ν → 0.5)')
    E_nh, inertia = 5e6, 0.02 ** 4 / 12
    P = 2 * E_nh * inertia / 0.2 ** 2                         # α = PL²/EI = 2
    out = solve_both(beam(material={'type': 'hyperelastic_neohookean', 'E': E_nh, 'nu': 0.45, 'rho': 1100},
                          loads=[{'face_set': 'tip', 'force': [0, 0, -P]}], n_load_steps=10))
    c = out['summary']['contrast']
    check(c['rel_du'] < 2e-3,
          f'voladizo con gran flecha (PL²/EI = 2), ν 0.45: |u| {c["max_u_kernel_m"] * 1e3:.3f} / '
          f'{c["max_u_ccx_m"] * 1e3:.3f} mm ({c["max_u_kernel_m"] / 0.2:.0%} de L), |Δu| {c["rel_du"]:.1e}, σ pico '
          f'{c["rel_peak_vm"]:+.1e}')

    print('── E. Ortótropo lineal (ENGINEERING CONSTANTS + *ORIENTATION) ──────────')
    out = solve_both(beam(material={'type': 'linear_elastic_orthotropic', 'E1': 135e9, 'E2': 9e9, 'E3': 9e9,
                                    'G12': 5e9, 'G13': 5e9, 'G23': 3e9, 'nu12': 0.3, 'nu13': 0.3, 'nu23': 0.45,
                                    'rho': 1600, 'axis_1': [1, 0, 1], 'axis_2': [0, 1, 0]},
                          loads=[{'face_set': 'tip', 'force': [0, 100, -300]}, {'face_set': 'z1', 'pressure': 2e4}]))
    c = out['summary']['contrast']
    check(c['rel_du'] < FRD and abs(c['rel_peak_vm']) < 1e-4,
          f'CFRP con las fibras a 45° en xz, fuerza + presión: |Δu| {c["rel_du"]:.1e}, σ pico {c["rel_peak_vm"]:+.1e}')

    print('── F. Rechazos ─────────────────────────────────────────────────────────')
    th_spec = beam(physics=['thermal'], bcs=[{'face_set': 'fixed', 'temperature': 1.0}])
    long_tab = {'type': 'table', 'ep': list(np.linspace(0, 1, 250)), 'sy': list(SY + 1e8 * np.linspace(0, 1, 250))}
    for label, bad in (('térmico con tie', {**th_spec, 'ties': [{'auto': True}]}),
                       ('térmico modal', {**th_spec, 'analysis': {'type': 'modal'}}),
                       ('tabla de 250 puntos', beam(material={'type': 'elastoplastic_vonmises', 'E': E, 'nu': NU,
                                                              'sigma_y': SY, 'hardening': long_tab}))):
        try:
            ccx.check(bad)
            check(False, f'{label}: aceptado')
        except (ExportError, ccx.CCXError) as e:
            check(True, f'{label} → «{str(e)[:110]}»')


def server():
    from app import create_app
    from app.extensions import db
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    created = []
    print('2. Servidor: runs térmico y J2 → «Contrastar con CalculiX» (job ccx.solve en el worker)')

    def wait(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def study(name, mat, extra):
        gid = c.post(f'{G}/', json={'name': name, 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'viga', {'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20,
                                       'n_div': 12, 'element_order': 2})
        edges = [(add('MATERIAL', 'material', mat), geo, 'CONSTRAINS_MATERIAL')]
        for t, label, props, et in extra:
            edges.append((add(t, label, props), geo, et))
        for s, t, k in edges:
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
        return gid

    def contrast(gid, label):
        rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st = wait(rid)
        r = c.post(f'{V}/{rid}/calculix')
        if st != 'done' or r.status_code != 202:
            check(False, f'{label}: kernel {st}, calculix {r.status_code} {r.get_json()}')
            return None, None, None
        cid = r.get_json()['run_id']
        st = wait(cid)
        res = c.get(f'{V}/{cid}/results').get_json()
        if st != 'done':
            check(False, f'{label}: CalculiX {st} {res.get("error_message")}')
            return None, None, None
        return rid, cid, res['summary']

    try:
        steel = {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850, 'k': 45.0,
                 'alpha': 1.2e-5, 'T_ref': 20}
        gid = study('HITO CalculiX térmico', steel,
                    [('BC', 'base 120 °C', {'bc_type': 'temperature', 'temperature': 120.0}, 'CONSTRAINS_BC'),
                     ('LOAD', 'aire', {'load_type': 'convection', 'h': 25.0, 'T_inf': 20.0}, 'APPLIED_TO')])
        rid, cid, s = contrast(gid, 'térmico')
        if cid:
            k = s['contrast']
            check(k['kind'] == 'thermal' and k['rel_dT'] < 1e-4,
                  f'aleta por la cola: T máx {k["max_T_kernel"]:.4f} / {k["max_T_ccx"]:.4f} °C, T mín '
                  f'{k["min_T_kernel"]:.4f} / {k["min_T_ccx"]:.4f}, |ΔT| {k["rel_dT"]:.1e} del rango, CalculiX '
                  f'{s["calculix"]["version"]} {s["calculix"]["wall_s"]:.1f} s ({s["calculix"]["procedure"]})')
            sf = c.get(f'{V}/{cid}/surface')
            n = struct.unpack('<I', sf.data[:4])[0]
            hdr = json.loads(sf.data[4:4 + n])
            ex = {e.get('key'): e for e in hdr.get('extra_fields') or []}
            dT = ex.get('dT') or {}
            check(sf.status_code == 200 and 'T' in hdr.get('fields', []) and 'dT' in ex,
                  f'/surface del run CalculiX: campos {hdr.get("fields")} + extra ΔT [{dT.get("min", 0):.2e}, '
                  f'{dT.get("max", 0):.2e}] °C')
            r = c.post(f'{V}/{rid}/code_aster')
            check(r.status_code == 422, f'Code_Aster sobre el run térmico → {r.status_code}')
        F_y = 250e6 * 0.02 ** 3 / 6 / 0.2
        gid = study('HITO CalculiX J2', {'model_type': 'elastoplastic_vonmises', 'E': 210e9, 'nu': 0.3, 'rho': 7850,
                                         'yield_strength': 250e6, 'hardening_type': 'linear', 'H': 2e9},
                    [('BC', 'empotrado', {'bc_type': 'fixed'}, 'CONSTRAINS_BC'),
                     ('LOAD', 'punta', {'load_type': 'force', 'magnitude': 1.3 * F_y, 'unit': 'N', 'dir_z': -1},
                      'APPLIED_TO')])
        rid, cid, s = contrast(gid, 'J2')
        if cid:
            k = s['contrast']
            check(k['kind'] == 'plastic' and k['rel_du'] < 1e-4 and k['rel_dep'] < 1e-3,
                  f'voladizo J2 1.3 × primera plastificación por la cola: |u| {k["max_u_kernel_m"] * 1e3:.5f} / '
                  f'{k["max_u_ccx_m"] * 1e3:.5f} mm, εp máx {k["max_ep_kernel"]:.4e} / {k["max_ep_ccx"]:.4e}, '
                  f'|Δεp| {k["rel_dep"]:.1e}')
            sf = c.get(f'{V}/{cid}/surface?against={rid}')
            n = struct.unpack('<I', sf.data[:4])[0]
            cmp_ = json.loads(sf.data[4:4 + n]).get('compare') or {}
            check(sf.status_code == 200 and cmp_.get('mode') == 'exact',
                  f'/surface?against= modo {cmp_.get("mode")}, |Δσ| máx {cmp_.get("max_abs_d_vm_mpa", 0):.2e} MPa')
            runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
            kr = next(r for r in runs if r['run_id'] == rid)
            check(kr.get('material_type') == 'elastoplastic_vonmises',
                  f'lista de runs: material_type {kr.get("material_type")}')
            r = c.post(f'{V}/{rid}/code_aster')
            check(r.status_code == 422, f'Code_Aster sobre el run J2 → {r.status_code} ({r.get_json().get("kind")})')
    finally:
        for gid in created:
            c.delete(f'{G}/{gid}?cascade=1')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    t0 = time.perf_counter()
    if not a.server_only:
        local()
    if not a.no_server:
        server()
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if OK else 'HITO FALLA')
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
