"""Hito: linear buckling and pre-stressed modal analysis (fem/buckling.py) vs theory, CalculiX and the server.

    python validate_buckling.py [--no-ccx] [--no-server] [--server-only] [--image caeviewer-ccx]

1. Euler cantilever (square 25 mm, L 500 mm, T10): λ₁ vs Euler + Engesser shear correction P/(1 + P/κGA), mesh
   convergence, two equal bending planes, second mode P₂/P₁ ≈ 9.
2. Pinned column (half model: symmetry plane at mid-span; the pin = a distributing coupling whose reference point
   is held laterally, so the end face can expand by Poisson) vs P = P_e / (1 + P_e/κGA + I k²/A) — Engesser plus the
   term of the 3-D initial-stress matrix that acts on the axial displacement −z w' (k = π/L); a face held rigid
   (or u_y = u_z = 0) blocks the Poisson expansion and its local lateral compression lowers P_cr ∝ ν a/L.
   Pre-stressed modal f²/f₀² = 1 ∓ P/P_cr (exact for the sine mode) in tension and compression; error past P_cr.
3. Lateral-torsional buckling of a narrow rectangular cantilever (5 × 50 mm) with a tip load at the centroid vs
   P_cr = 4.013 √(E I_z G J) / L² (Timoshenko & Gere, free warping), J = h b³/3 (1 − 0.630 b/h): the clamp of the
   solid also restrains warping (K = π/L √(E I_w / GJ)); the excess falls linearly with K (L 1 and 2 m) and its
   K → 0 extrapolation is the check. The load sign does not matter; mesh convergence at L 0.5 m.
4. CalculiX *BUCKLE on the exported decks (Docker image caeviewer-ccx): with the 4-point rule CalculiX uses for the
   C3D10 initial-stress matrix the factors agree to its print precision; with the kernel's exact rule the difference
   is CalculiX's under-integration (larger with stress gradients: lateral-torsional).
5. Server (app in process + worker): graph study with an ANALYSIS buckling node → queue → modes in the pack,
   dashboard metric «Factor de pandeo» with its RESULT target, pre-stressed modal study, CalculiX contrast through
   the queue.
"""
import argparse
import json
import logging
import os
import struct
import subprocess
import sys
import tempfile
import time

import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
E, NU, RHO = 210e9, 0.3, 7850.0
G_ = E / (2 * (1 + NU))
OK = [True]


def check(cond, msg):
    OK[0] &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")


def grid(L, b, h, nx, ny, nz):
    from app.design.services.fem.mesh import FEMMesh
    return FEMMesh.generate_grid(np.linspace(0, L, nx + 1), np.linspace(0, b, ny + 1), np.linspace(0, h, nz + 1),
                                 order=2)


def inline(mesh, **kw):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO},
         'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'tier': 3}
    s.update(kw)
    return s


def solve(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel().solve_sync(spec)


def engesser(Pe, A):
    kap = 10 * (1 + NU) / (12 + 11 * NU)
    return Pe / (1 + Pe / (kap * G_ * A))


def cantilever():
    print('1. Columna en voladizo (Euler + cortante), cuadrada 25 mm, L 500 mm, T10')
    L, a = 0.5, 0.025
    I = a ** 4 / 12
    Pe = np.pi ** 2 * E * I / (4 * L ** 2)
    ref = engesser(Pe, a * a)
    errs = []
    for nx, ny in ((10, 1), (20, 2), (40, 3)):
        t = time.perf_counter()
        r = solve(inline(grid(L, a, a, nx, ny, ny), loads=[{'face_set': 'x1', 'force': [-1000.0, 0, 0]}],
                         analysis={'type': 'buckling', 'n_modes': 4}))
        b = r['summary']['buckling']
        lam = np.array(b['load_factors'])
        e = lam[0] * 1000 / ref - 1
        errs.append(e)
        print(f'   {nx} × {ny} × {ny}: P₁ {lam[0]:.3f} kN ({100 * e:+.3f} %), P₂/P₁ {lam[2] / lam[0]:.3f}, planos '
              f'{abs(lam[1] / lam[0] - 1):.1e}, {b["eigen"]["method"]} {time.perf_counter() - t:.1f} s')
    check(abs(errs[-1]) < 5e-3, f'P_cr = Euler-Engesser {ref / 1000:.3f} kN a {100 * errs[-1]:+.2f} % (Euler sin '
                                f'cortante {Pe / 1000:.3f} kN; el resto = empotramiento 3-D, como la flecha −0.64 %)')
    check(abs(errs[-1]) < abs(errs[0]), f'converge con la malla: {100 * errs[0]:+.2f} → {100 * errs[-1]:+.2f} %')
    check(8.7 < lam[2] / lam[0] < 9.0, f'2.º modo P₂/P₁ = {lam[2] / lam[0]:.3f} (Euler 9; cortante lo baja)')


def pinned():
    print('2. Columna biarticulada (media columna con simetría, articulación = acoplamiento distribuido) + modal '
          'pretensado')
    Lh, a = 0.5, 0.025
    I, A = a ** 4 / 12, a * a
    k = np.pi / (2 * Lh)
    Pe = E * I * k * k
    kap = 10 * (1 + NU) / (12 + 11 * NU)
    ref = Pe / (1 + Pe / (kap * G_ * A) + I * k * k / A)
    m = grid(Lh, a, a, 80, 2, 2)

    def column(kind, nu=NU):
        return inline(m, bcs=[{'face_set': 'x0', 'dofs': [0], 'values': [0]},                 # symmetry plane
                              {'reference': 'pin', 'dofs': [1, 2, 3], 'values': [0, 0, 0]}],  # pin: rotations free
                      couplings=[{'ref': 'pin', 'face_set': 'x1', 'kind': kind}],
                      material={'type': 'linear_elastic_isotropic', 'E': E, 'nu': nu, 'rho': RHO},
                      loads=[{'reference': 'pin', 'force': [-1000.0, 0, 0]}])
    base = column('distributing')
    lam = solve({**base, 'analysis': {'type': 'buckling', 'n_modes': 2}})['summary']['buckling']['load_factors'][0]
    e = lam * 1000 / ref - 1
    check(abs(e) < 3e-4, f'P_cr {lam:.4f} kN vs P_e/(1 + P_e/κGA + Ik²/A) = {ref / 1000:.4f} kN ({100 * e:+.3f} %; '
                         f'Euler {Pe / 1000:.3f}, Engesser {engesser(Pe, A) / 1000:.3f} kN)')
    lr = [solve({**column('rigid', nu), 'analysis': {'type': 'buckling', 'n_modes': 1}}
                )['summary']['buckling']['load_factors'][0] for nu in (0.0, NU)]
    r0 = Pe / (1 + Pe / (10 / 12 * E / 2 * A) + I * k * k / A)
    check(abs(lr[0] * 1000 / r0 - 1) < 3e-4 and lr[1] < lam,
          f'cara del extremo rígida: ν = 0 {100 * (lr[0] * 1000 / r0 - 1):+.3f} % (igual), ν = 0.3 '
          f'{100 * (lr[1] / lam - 1):+.2f} % (la cara rígida impide la expansión de Poisson: compresión lateral local)')
    f0 = solve({**base, 'analysis': {'type': 'modal', 'n_modes': 2}})['summary']['modal']['frequencies_hz'][0]
    print(f'   f₀ = {f0:.3f} Hz (sin carga)')
    worst = 0.0
    for r in (-1.0, -0.5, 0.5, 0.9, 0.99):
        md = solve({**base, 'analysis': {'type': 'modal', 'n_modes': 2, 'prestress': True,
                                         'prestress_factor': r * lam}})['summary']['modal']
        f = md['frequencies_hz'][0]
        ratio, th = (f / f0) ** 2, 1 - r
        worst = max(worst, abs(ratio - th))
        print(f'   P = {r:+.2f} P_cr ({"compresión" if r > 0 else "tracción"}): f {f:8.3f} Hz, (f/f₀)² {ratio:.5f} '
              f'vs 1 − P/P_cr {th:.5f}')
    check(worst < 2e-3, f'(f/f₀)² = 1 − P/P_cr en tracción y compresión: desviación máx {worst:.1e} '
                        '(modo de vibración ≈ modo de pandeo en la viga biarticulada)')
    try:
        solve({**base, 'analysis': {'type': 'modal', 'n_modes': 2, 'prestress': True, 'prestress_factor': 1.2 * lam}})
        check(False, 'por encima de P_cr debería fallar')
    except ValueError as ex:
        check('pandeo' in str(ex), f'1.2 P_cr → error claro: «{str(ex)[:70]}…»')


def ltb():
    print('3. Pandeo lateral-torsional: voladizo 5 × 50 mm, carga en el centroide del extremo')
    b, h = 0.005, 0.05
    Iz = h * b ** 3 / 12
    J = h * b ** 3 / 3 * (1 - 0.630 * b / h)
    Iw = b ** 3 * h ** 3 / 144

    def case(L, nx, ny, nz, sign=-1.0):
        m = grid(L, b, h, nx, ny, nz)
        t = time.perf_counter()
        r = solve(inline(m, loads=[{'face_set': 'x1', 'force': [0, 0, sign]}],
                         analysis={'type': 'buckling', 'n_modes': 1}))
        lam = r['summary']['buckling']['load_factors'][0]
        u = np.asarray(r['dynamic']['displacement'][0])
        return m, lam, np.abs(u[:, 1]).max() / np.abs(u).max(), time.perf_counter() - t
    m05, l_c, lat, dt = case(0.5, 50, 2, 8)
    _, l_f, _, dt2 = case(0.5, 100, 3, 12)
    _, l_up, _, _ = case(0.5, 50, 2, 8, +1.0)
    print(f'   L 0.5 m: 50 × 2 × 8 → P_cr {l_c:.2f} N ({dt:.0f} s), 100 × 3 × 12 → {l_f:.2f} N ({dt2:.0f} s), modo '
          f'lateral (|u_y| / |u| máx) {lat:.2f}')
    check(abs(l_f / l_c - 1) < 0.01, f'malla ×2: {100 * (l_f / l_c - 1):+.2f} %')
    check(abs(l_up / l_c - 1) < 5e-4, f'carga hacia arriba: mismo λ ({abs(l_up / l_c - 1):.1e}; la división de Kuhn de '
                                      f'la malla no es simétrica en z)')
    rows = []
    for L, nx, lam in ((0.5, 50, l_c),) + tuple((L, nx, case(L, nx, 2, 8)[1]) for L, nx in ((1.0, 100), (2.0, 200))):
        ref = 4.013 * np.sqrt(E * Iz * G_ * J) / L ** 2
        K = np.pi / L * np.sqrt(E * Iw / (G_ * J))
        rows.append((L, K, lam / ref - 1))
        print(f'   L {L:.1f} m: P_cr {lam:9.3f} N vs 4.013 √(EI_z GJ)/L² {ref:9.3f} N ({100 * (lam / ref - 1):+.2f} %), '
              f'K = {K:.4f}')
    (_, K1, e1), (_, K2, e2) = rows[1], rows[2]
    c0 = e2 - (e1 - e2) / (K1 - K2) * K2
    check(abs(c0) < 0.01 and e2 < e1 < rows[0][2], f'el exceso baja con el alabeo impedido K: extrapolado a K → 0 '
                                                   f'{100 * c0:+.2f} % (empotramiento 3-D, como en el voladizo)')
    return m05


def calculix(image, ltb_mesh):
    from app.design.services.fem import buckling as bk
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    print('4. CalculiX *BUCKLE sobre el mazo exportado')
    cases = [('voladizo Euler', inline(grid(0.5, 0.025, 0.025, 20, 2, 2),
                                        loads=[{'face_set': 'x1', 'force': [-1000.0, 0, 0]}],
                                        analysis={'type': 'buckling', 'n_modes': 4})),
             ('lateral-torsional', inline(ltb_mesh, loads=[{'face_set': 'x1', 'force': [0, 0, -1.0]}],
                                          analysis={'type': 'buckling', 'n_modes': 2}))]
    d = tempfile.mkdtemp(prefix='ccx_buckle_')
    for i, (name, spec) in enumerate(cases):
        mesh, _ = FEMKernel()._build_mesh(spec)
        lk = np.array(solve(spec)['summary']['buckling']['load_factors'])
        orig = bk._rule
        bk._rule = lambda et, _o=orig: (tb.GAUSS_TET4, tb.W_TET4) if et == 'T10' else _o(et)
        try:
            l4 = np.array(solve(spec)['summary']['buckling']['load_factors'])
        finally:
            bk._rule = orig
        key = f'b{i}'
        open(os.path.join(d, key + '.inp'), 'w', encoding='utf-8', newline='\n').write(write_deck(mesh, spec, 'inp'))
        t = time.perf_counter()
        p = subprocess.run(['docker', 'run', '--rm', '-v', f'{d}:/work', '-e', 'OMP_NUM_THREADS=1', image,
                            '/opt/conda/bin/ccx', '-i', key], capture_output=True, text=True,
                           env=dict(os.environ, MSYS_NO_PATHCONV='1'))
        lc = []
        if p.returncode == 0:
            on = False
            for line in open(os.path.join(d, key + '.dat'), errors='replace'):
                if 'B U C K L I N G' in line:
                    on = True
                    continue
                f = line.split()
                if on and len(f) == 2 and f[0].isdigit():
                    lc.append(float(f[1]))
        if len(lc) != len(lk):
            check(False, f'{name}: ccx exit {p.returncode}, {len(lc)} factores')
            continue
        e4 = np.abs(np.array(lc) / l4 - 1).max()
        ee = np.abs(np.array(lc) / lk - 1).max()
        check(e4 < 5e-5 and ee < 1e-3,
              f'{name}: CalculiX {", ".join(f"{x:.7g}" for x in lc)}; vs kernel con la regla de 4 puntos {e4:.1e} '
              f'(precisión impresa), con la regla exacta {ee:.1e} (subintegración de CalculiX), ccx '
              f'{time.perf_counter() - t:.1f} s')


def server():
    from app import create_app
    from app.extensions import db
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    G, V, P = '/api/design/graph', '/api/design/solver', '/api/design/post'
    print('5. Servidor: estudio de grafo con nodo ANÁLISIS «pandeo» → cola → pack, tablero, modal pretensado, CalculiX')

    def wait(rid, limit=600):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    gid = c.post(f'{G}/', json={'name': 'HITO pandeo', 'tier': 1}).get_json()['id']
    try:
        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Columna', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25,
                                          'n_div': 20, 'element_order': 2})
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add('LOAD', 'Compresión', {'load_type': 'force', 'magnitude': 10, 'unit': 'kN',
                                         'dir_x': -1, 'dir_y': 0, 'dir_z': 0})
        an = add('ANALYSIS', 'Pandeo', {'analysis_type': 'buckling', 'n_modes': 4})
        add('RESULT', 'Objetivos', {'target_min_buckling_factor': 10})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO'),
                        (an, geo, 'DEPENDS_ON')):
            r = c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})
            assert r.status_code == 201, r.get_json()
        bad = c.put(f'{G}/{gid}/nodes/{an}', json={'properties': {'analysis_type': 'buckling', 'n_modes': 80}})
        check(bad.status_code == 422, f'60+ modos de pandeo → {bad.status_code} (esquema)')
        pf = c.get(f'{V}/{gid}/preflight').get_json()
        check(pf.get('ready') and 'pandeo' in (pf.get('physics_label') or ''), f'preflight: {pf.get("physics_label")}')
        rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st = wait(rid)
        s = c.get(f'{V}/{rid}/results').get_json().get('summary') or {}
        lam = (s.get('buckling') or {}).get('load_factors') or [0]
        Pe = engesser(np.pi ** 2 * E * 0.025 ** 4 / 12 / (4 * 0.5 ** 2), 0.025 ** 2)
        check(st == 'done' and abs(lam[0] * 1e4 / Pe - 1) < 0.01,
              f'run por la cola {st}: λ₁ {lam[0]:.4f} × 10 kN = {lam[0] * 10:.2f} kN vs {Pe / 1e3:.2f} kN '
              f'({100 * (lam[0] * 1e4 / Pe - 1):+.2f} %)')
        sf = c.get(f'{V}/{rid}/surface', query_string={'step': 2})
        n = struct.unpack('<I', sf.data[:4])[0]
        hdr = json.loads(sf.data[4:4 + n])
        dyn = hdr.get('dynamic') or {}
        check(dyn.get('kind') == 'buckling' and len(dyn.get('values') or []) == 4 and dyn.get('step') == 2,
              f'pack: {dyn.get("kind")}, {len(dyn.get("values") or [])} modos, ?step=2 → {dyn.get("step")}')
        dash = c.get(f'{P}/{gid}/dashboard').get_json()
        row = dash['versions'][0]
        check(abs(row['run'].get('buckling_factor', 0) - lam[0]) < 1e-12 and row['lights'].get('buckling_factor')
              == 'fail', f'tablero: factor de pandeo {row["run"].get("buckling_factor", 0):.3f} vs objetivo ≥ 10 → '
                         f'{row["lights"].get("buckling_factor")}')
        r = c.post(f'{V}/{rid}/calculix')
        if r.status_code != 202:
            check(False, f'CalculiX: {r.status_code} {r.get_json()}')
        else:
            cid = r.get_json()['run_id']
            st = wait(cid)
            k = (c.get(f'{V}/{cid}/results').get_json().get('summary') or {}).get('contrast') or {}
            check(st == 'done' and k.get('kind') == 'buckling' and k['max_rel_f'] < 2e-6 and k['min_mac'] > 0.9999,
                  f'CalculiX por la cola {st}: Δλ máx {k.get("max_rel_f", 1):.1e}, MAC mín {k.get("min_mac", 0):.6f}')
        # pre-stressed modal of the same study: half the critical load
        c.put(f'{G}/{gid}/nodes/{an}', json={'properties': {'analysis_type': 'modal', 'n_modes': 3}})
        r0 = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st0 = wait(r0)
        c.put(f'{G}/{gid}/nodes/{an}', json={'properties': {'analysis_type': 'modal', 'n_modes': 3, 'prestress': True,
                                                             'prestress_factor': 0.5 * lam[0]}})
        r1 = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st1 = wait(r1)
        f0 = c.get(f'{V}/{r0}/results').get_json()['summary']['modal']['frequencies_hz'][0]
        m1 = c.get(f'{V}/{r1}/results').get_json()['summary']['modal']
        f1 = m1['frequencies_hz'][0]
        check(st0 == st1 == 'done' and f1 < f0 and m1.get('prestress', {}).get('factor') == 0.5 * lam[0],
              f'modal pretensado a ½ P_cr: f₁ {f0:.2f} → {f1:.2f} Hz ((f/f₀)² {(f1 / f0) ** 2:.3f}; voladizo: '
              f'≈ 1 − P/P_cr)')
    finally:
        c.delete(f'{G}/{gid}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-ccx', action='store_true')
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--image', default='caeviewer-ccx')
    a = ap.parse_args()
    t = time.perf_counter()
    if not a.server_only:
        cantilever()
        pinned()
        m = ltb()
        if not a.no_ccx:
            calculix(a.image, m)
    if not a.no_server:
        server()
    print(f'{"HITO OK" if OK[0] else "HITO FALLA"} ({time.perf_counter() - t:.0f} s)')
    sys.exit(0 if OK[0] else 1)


if __name__ == '__main__':
    main()
