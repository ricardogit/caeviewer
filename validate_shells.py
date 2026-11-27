"""Hito FASE 11.7 (láminas): elemento MITC3 plano, 6 GDL por nodo (fem/shell.py).

    python validate_shells.py [--quick] [--server] [--keep]

1. Patch tests en una malla distorsionada: membrana (tracción uniforme → σ constante) y flexión pura (momento
   uniforme → curvatura constante con su anticlástica −ν κ): exactos.
2. Placa de Kirchhoff cuadrada con presión uniforme, apoyada y empotrada: flecha central frente a Timoshenko
   (0,004062 / 0,001265 qa⁴/D), orden de convergencia, sin bloqueo por cortante (a/t = 100 … 10 000 igual).
3. Cubierta de Scordelis–Lo (MacNeal–Harder): flecha en el centro del borde libre frente a 0,3024.
4. Cilindro pellizcado con diafragmas (MacNeal–Harder): flecha bajo la carga frente a 1,8248e-5.
5. Espesor como parámetro: flecha ∝ t⁻³ en placa delgada, masa = ρ A t.
6. ``--server``: estudio del grafo (GEOMETRY ``shell_cylinder``, apoyos de lámina, gravedad) por la cola de trabajos
   (worker en marcha) = la solución local; el espesor aparece como parámetro de exploración; topología → 422.
"""
import argparse
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from app.design.services.fem import shell as sh  # noqa: E402

FAILS = []
ISO = {'E': 2.1e11, 'nu': 0.3}


def check(ok, msg):
    print(('  ✓ ' if ok else '  ✗ ') + msg)
    if not ok:
        FAILS.append(msg)


def distorted_plate(L, B, n, amp, seed=1):
    X, T, ns = sh.plate(L, B, n, n)
    inner = np.setdiff1d(np.arange(len(X)), np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
    X[inner, :2] += np.random.default_rng(seed).uniform(-amp, amp, (len(inner), 2)) * [L / n, B / n]
    return X, T, ns


def to_global(X, T, V):
    """In-plane tensors (xx, yy, xy) of each element from its own frame (e1 = first edge) to the plate's x, y."""
    R, _, _ = sh.frames(X, T)
    c, s = R[:, 0, 0], R[:, 0, 1]
    xx, yy, xy = V[:, 0], V[:, 1], V[:, 2]
    return np.column_stack([c * c * xx + s * s * yy - 2 * c * s * xy, s * s * xx + c * c * yy + 2 * c * s * xy,
                            c * s * (xx - yy) + (c * c - s * s) * xy])


def corner(ns, a, b):
    return np.intersect1d(ns[a], ns[b])


def section_1():
    print('── 1. Patch tests (malla distorsionada ±30 % del elemento) ──')
    L, B, t, P = 2.0, 1.0, 0.01, 1000.0
    X, T, ns = distorted_plate(L, B, 8, 0.3)
    ns['c00'] = corner(ns, 'x0', 'y0')
    r = sh.solve(X, T, t, ISO, [{'node_set': 'x0', 'dofs': [0]}, {'node_set': 'c00', 'dofs': [1]},
                                {'node_set': 'all', 'dofs': [2, 3, 4]}],
                 [{'node_set': 'x1', 'force': [P, 0, 0]}], ns)
    N = to_global(X, T, r['N'])
    s0 = P / (B * t)
    err_m = max(np.abs(N[:, 0] / t / s0 - 1).max(), np.abs(N[:, 1:]).max() / (s0 * t))
    eps = s0 / ISO['E']
    err_u = np.abs(r['u6'][:, 0] - eps * X[:, 0]).max() / (eps * L)
    check(err_m < 1e-10 and err_u < 1e-10, f'membrana: σxx = P/(B t) en todos los elementos {err_m:.1e}, u lineal {err_u:.1e}')

    m = 50.0                                                     # moment per unit length [N·m/m] about +y on x1
    ns['c0B'] = corner(ns, 'x0', 'y1')
    ns['cL0'] = corner(ns, 'x1', 'y0')
    r = sh.solve(X, T, t, ISO, [{'node_set': 'c00', 'dofs': [0, 1, 2]}, {'node_set': 'c0B', 'dofs': [0, 2]},
                                {'node_set': 'cL0', 'dofs': [2]}],
                 [{'node_set': 'x1', 'moment': [0, m * B, 0]}, {'node_set': 'x0', 'moment': [0, -m * B, 0]}], ns)
    k = 12 * m / (ISO['E'] * t ** 3)                             # free sides: M_y = 0 → κx = m/(E t³/12), κy = −ν κx
    M = to_global(X, T, r['M'])
    err_M = max(np.abs(M[:, 0] / m - 1).max(), np.abs(M[:, 1:]).max() / m)
    th = r['u6']
    err_k = max(np.abs((th[:, 4] - th[ns['c00'][0], 4]) - k * X[:, 0]).max(),
                np.abs((-th[:, 3] + th[ns['c00'][0], 3]) + ISO['nu'] * k * X[:, 1]).max()) / (k * L)
    check(err_M < 1e-9 and err_k < 1e-9, f'flexión pura: M = m en todos los elementos {err_M:.1e}, curvaturas κx y '
                                         f'anticlástica −ν κx exactas {err_k:.1e}')


def plate_center(n, t, clamped, q=1.0, E=1e7, nu=0.3):
    X, T, ns = sh.plate(1.0, 1.0, n, n)
    ns['edge'] = np.unique(np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
    bcs = [{'node_set': 'edge', 'dofs': [0, 1, 2, 3, 4, 5]}] if clamped else \
        [{'node_set': 'edge', 'dofs': [2]}, {'node_set': 'x0', 'dofs': [0, 1]}, {'node_set': 'y0', 'dofs': [0, 1]}]
    r = sh.solve(X, T, t, {'E': E, 'nu': nu}, bcs, [{'pressure': q}], ns)
    D = E * t ** 3 / (12 * (1 - nu ** 2))
    return -r['u6'][ns['center'][0], 2] * D / q


def section_2(quick):
    print('── 2. Placa de Kirchhoff (cuadrada, presión uniforme, a/t = 1000) ──')
    ns_ = (8, 16, 32) if quick else (8, 16, 32, 64)
    for clamped, ref, name in ((False, 0.00406235, 'apoyada'), (True, 0.00126532, 'empotrada')):
        vals = [plate_center(n, 1e-3, clamped) for n in ns_]
        errs = [abs(v / ref - 1) for v in vals]
        order = np.log2(errs[-2] / errs[-1])
        print('     ' + name + ': ' + ' · '.join(f'n {n} {v / ref - 1:+.2%}' for n, v in zip(ns_, vals)))
        check(errs[-1] < (0.015 if quick else 0.003) and order > 1.7,
              f'{name}: n {ns_[-1]} {vals[-1] / ref - 1:+.3%} vs Timoshenko, orden {order:.2f}')
    vt = [plate_center(16, t, False) for t in (1e-2, 1e-3, 1e-4)]
    spread = max(vt) / min(vt) - 1
    check(spread < 0.02, f'sin bloqueo: a/t 100 / 1000 / 10 000 → {" / ".join(f"{v:.6f}" for v in vt)} '
                         f'(dispersión {spread:.2%}; a/t 100 incluye el cortante de Mindlin)')


def scordelis(n):
    X, T, ns = sh.cylinder(25.0, 25.0, 0, np.radians(40), n, n)
    bcs = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
           {'node_set': 'phi0', 'dofs': [0, 4, 5]}]
    r = sh.solve(X, T, 0.25, {'E': 4.32e8, 'nu': 0.0}, bcs, [{'body_force': [0, 0, -90 / 0.25]}], ns)
    return r['u6'][np.intersect1d(ns['y1'], ns['phi1'])[0], 2]


def section_3(quick):
    print('── 3. Cubierta de Scordelis–Lo (cuarto de modelo, R 25, L 50, 40°, t 0,25, peso 90/área) ──')
    ref = -0.3024
    ns_ = (4, 8, 16) if quick else (4, 8, 16, 32)
    vals = [scordelis(n) for n in ns_]
    print('     ' + ' · '.join(f'n {n} {v / ref:.4f}' for n, v in zip(ns_, vals)))
    check(abs(vals[-1] / ref - 1) < (0.05 if quick else 0.012) and all(np.diff(np.abs(vals)) > 0),
          f'n {ns_[-1]}: uz {vals[-1]:.4f} vs {ref} ({vals[-1] / ref:.4f}), convergencia monótona')


def pinched(n):
    X, T, ns = sh.cylinder(300.0, 300.0, 0, np.pi / 2, n, n)
    ns['load'] = np.intersect1d(ns['y1'], ns['phi0'])
    bcs = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
           {'node_set': 'phi0', 'dofs': [0, 4, 5]}, {'node_set': 'phi1', 'dofs': [2, 3, 4]}]
    r = sh.solve(X, T, 3.0, {'E': 3e6, 'nu': 0.3}, bcs, [{'node_set': 'load', 'force': [0, 0, -0.25]}], ns)
    return r['u6'][ns['load'][0], 2]


def section_4(quick):
    print('── 4. Cilindro pellizcado con diafragmas (octante, R 300, L 600, t 3, P = 1) ──')
    ref = -1.8248e-5
    ns_ = (8, 16, 32) if quick else (8, 16, 32, 64)
    t0 = time.perf_counter()
    vals = [pinched(n) for n in ns_]
    print('     ' + ' · '.join(f'n {n} {v / ref:.4f}' for n, v in zip(ns_, vals)) + f' ({time.perf_counter() - t0:.1f} s)')
    check(abs(vals[-1] / ref - 1) < (0.06 if quick else 0.012) and all(np.diff(np.abs(vals)) > 0),
          f'n {ns_[-1]}: w {vals[-1]:.4e} vs {ref:.4e} ({vals[-1] / ref:.4f}), convergencia monótona')


def section_5():
    print('── 5. Espesor como parámetro (kernel, placa apoyada 1 × 1 m) ──')
    from app.design.services.fem.kernel import FEMKernel
    out = []
    for t in (2e-3, 4e-3, 8e-3):
        spec = {'mesh_source': 'shell', 'tier': 2, 'physics': ['structural'],
                'shell': {'shape': 'plate', 'length': 1.0, 'width': 1.0, 'nx': 16, 'ny': 16, 'thickness': t},
                'material': {'type': 'linear_elastic_isotropic', 'E': 2.1e11, 'nu': 0.3, 'rho': 7850.0},
                'bcs': [{'node_set': k, 'shell_dofs': [0, 1, 2], 'dofs': [0, 1, 2]} for k in ('x0', 'x1', 'y0', 'y1')],
                'loads': [{'pressure': 1000.0}]}
        s = FEMKernel().solve_sync(spec)['summary']
        out.append((t, s['max_displacement_m'], s['shell']['mass_kg']))
    r1 = out[0][1] / out[1][1] / 8 - 1
    r2 = out[1][1] / out[2][1] / 8 - 1
    mass_ok = all(abs(m / (7850 * t) - 1) < 1e-12 for t, _, m in out)
    check(abs(r1) < 2e-3 and abs(r2) < 5e-3 and mass_ok,
          f'flecha ×8 al dividir t por 2: {r1:+.2e} / {r2:+.2e} (cortante de Mindlin), masa = ρ A t exacta {mass_ok}')


def section_6(keep):
    print('── 6. Estudio del grafo por la cola (app en proceso + worker) ──')
    import logging
    from app import create_app
    from app.extensions import db
    app = create_app()
    with app.app_context():
        db.engine.echo = False
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    gid = c.post(f'{G}/', json={'name': 'HITO 11.7 láminas', 'tier': 1}).get_json()['id']
    try:
        def node(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        node('GEOMETRY', 'cubierta', {'shape': 'shell_cylinder', 'radius_mm': 25000, 'length_mm': 25000,
                                      'angle_deg': 40, 'thickness_mm': 250, 'n_div': 16, 'n_div_y': 16})
        node('MATERIAL', 'hormigón', {'E': 4.32e8, 'nu': 0.0, 'rho': 360.0})
        node('BC', 'diafragma', {'bc_type': 'fixed', 'shell_support': 'diaphragm_y', 'face_set': 'y0'})
        node('BC', 'simetría centro', {'bc_type': 'symmetry', 'shell_support': 'symmetry_y', 'face_set': 'y1'})
        node('BC', 'simetría cumbrera', {'bc_type': 'symmetry', 'shell_support': 'symmetry_x', 'face_set': 'phi0'})
        node('LOAD', 'peso', {'load_type': 'gravity', 'magnitude': 1.0, 'dir_x': 0, 'dir_y': 0, 'dir_z': -1})
        bad = c.post(f'{G}/{gid}/nodes', json={'node_type': 'GEOMETRY', 'label': 'mal',
                                                'properties': {'shape': 'shell_plate', 'thickness_mm': -1}})
        pf = c.get(f'{V}/{gid}/preflight').get_json()
        r = c.post(f'{V}/{gid}/run', json={})
        run_id = r.get_json().get('run_id')
        t0 = time.time()
        st = {}
        while time.time() - t0 < 120:
            st = c.get(f'{V}/{run_id}/status').get_json()
            if st.get('status') in ('done', 'failed', 'error'):
                break
            time.sleep(0.5)
        uz = scordelis(16)
        local = None
        if st.get('status') == 'done':
            from app.design.services.fem.kernel import FEMKernel
            from app.design.services.graph_to_solver_spec import graph_to_solver_spec
            with app.app_context():
                spec = graph_to_solver_spec(gid)
            local = FEMKernel().solve_sync(spec)['summary']
        check(r.status_code in (200, 201, 202) and st.get('status') == 'done' and local is not None and pf.get('ready')
              and local['result_hash'] == st.get('result_hash') and bad.status_code == 422,
              f"preflight listo {pf.get('ready')} ({(pf.get('size') or {}).get('n_dof')} GDL, tier ok {pf.get('tier_ok')}), "
              f"run {st.get('status')} = solución local bit a bit {bool(local) and local['result_hash'] == st.get('result_hash')} "
              f"(|u|máx {local and local['max_displacement_mm']:.2f} mm; uz borde libre {uz:.4f} m vs −0,3024), "
              f'espesor negativo → {bad.status_code}')
        surf = c.get(f'{V}/{run_id}/surface')
        check(surf.status_code == 200 and len(surf.data) > 1000, f'paquete de superficie {surf.status_code}, '
                                                                f'{len(surf.data):,} bytes')
        setup = c.get(f'/api/design/explore/{gid}/setup').get_json() or {}
        ids = [p.get('id', '') for p in setup.get('candidates') or setup.get('parameters') or []]
        top = c.post(f'/api/design/topology/{gid}/run-simp', json={})
        check(any(i.endswith(':thickness_mm') for i in ids) and top.status_code == 422,
              f"espesor como parámetro de exploración {any(i.endswith(':thickness_mm') for i in ids)}, "
              f'topología → {top.status_code} ({(top.get_json() or {}).get("kind")})')
    finally:
        if not keep:
            c.delete(f'{G}/{gid}', query_string={'cascade': 1})


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--server', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    section_1()
    section_2(a.quick)
    section_3(a.quick)
    section_4(a.quick)
    section_5()
    if a.server:
        section_6(a.keep)
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if not FAILS else f'HITO: {len(FAILS)} comprobación(es) fallan')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
