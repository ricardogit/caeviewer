"""Hito FASE 11.4: joints for assemblies (fem/connectors.py) and the assembly review (services/assembly).

Local cases (FEMKernel.solve_sync, inline meshes of separately meshed parts, T10):
  1. Adhesive butt joint, non-matching meshes: two bars + the layer in series — tip displacement F·(2L/EA + t/(Ea A)),
     uniform peel stress F/A, force on A = −F (exact).
  2. Adhesive in shear between (almost) rigid blocks: force = kt·δ·A, kt = Ga/t (exact).
  3. Spot welds on a lap joint: one weld carries the whole load, two symmetric welds share it; seam weld across the
     width: mean line load F/L exact; a seam covering the whole overlap = the tie of the same faces (1e-10).
  4. Solid bolt in a bar clamped at both ends: section tension = preload, σ = P/A (exact), opening ≈ PL/EA.
  5. Bolted plates built with Gmsh (OCC): bolt detection (through hole → M10, grip 16 mm, head / nut seats; blind
     tap-drill hole → tapped M10 gripping the thread), contact pair review (area = plate − hole), and the bolted joint
     under preload P = 20 kN + a lifting load F = 2 kN with frictionless contact between the plates: meshed bolt
     (pretension section, head / nut tied) vs beam bolt (rigid washer couplings) — bolt − contact = F in both, bolt
     tensions within 0.5 %, preload alone T = P.
Server (--server URL, needs run.py + worker): the adhesive butt joint through the job queue = local; the assembly API
on a study without CAD (bolts → 422, pairs → one body).

Uso:  python validate_joints.py [--server http://127.0.0.1:8080] [--keep] [--no-gmsh] [--server-only]
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

from app.design.services.fem import connectors as cn
from app.design.services.fem.kernel import FEMKernel
from app.design.services.fem.mesh import FEMMesh

OK = True
E_AL, NU = 70e9, 0.3


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")
    return bool(cond)


def grid(x, y, z, n, order=2):
    return FEMMesh.generate_grid(np.linspace(*x, n[0] + 1), np.linspace(*y, n[1] + 1), np.linspace(*z, n[2] + 1),
                                 order=order)


def inline(m, E=E_AL, **kw):
    return {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
            'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'physics': ['structural'],
            'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 2700}, 'tier': 2, **kw}


def solve(spec):
    return FEMKernel().solve_sync(spec)


def butt():
    a = grid((0, .02), (0, .02), (0, .04), (3, 3, 4))
    b = grid((0, .02), (0, .02), (.04, .08), (4, 4, 5))
    return cn.merge_meshes([(a, 'a_'), (b, 'b_')])


ROLLERS = [{'face_set': 'a_x0', 'dofs': [0], 'values': [0]}, {'face_set': 'a_y0', 'dofs': [1], 'values': [0]},
           {'face_set': 'b_x0', 'dofs': [0], 'values': [0]}, {'face_set': 'b_y0', 'dofs': [1], 'values': [0]}]
F_BUTT, T_ADH, E_ADH = 1000.0, 2e-4, 3e9


def butt_spec():
    return inline(butt(), bcs=[{'face_set': 'a_z0', 'dofs': [2], 'values': [0]}] + ROLLERS,
                  loads=[{'face_set': 'b_z1', 'force': [0, 0, F_BUTT]}],
                  adhesives=[{'label': 'cola', 'a': ['b_z0'], 'b': ['a_z1'], 'thickness': T_ADH, 'E': E_ADH,
                              'nu': 0.4}])


def case_adhesive():
    print('── 1-2. Adhesivo (capa elástica entre caras de mallas distintas)')
    spec = butt_spec()
    r = solve(spec)
    m = butt()
    u = np.asarray(r['displacement']).reshape(-1, 3)
    A = 0.02 ** 2
    top = np.unique(np.asarray(m.face_sets['b_z1']))
    ex = 2 * F_BUTT * 0.04 / (E_AL * A) + F_BUTT * T_ADH / (E_ADH * A)
    e = u[top, 2].mean() / ex - 1
    check(abs(e) < 1e-7, f'unión a tope: u tope {u[top, 2].mean() * 1e3:.6f} mm vs {ex * 1e3:.6f} mm ({e:.1e}), '
                         f'dispersión {np.ptp(u[top, 2]):.0e} m')
    ad = r['summary']['connections']['adhesives'][0]
    sn = (ad['min_normal_stress_Pa'], ad['max_normal_stress_Pa'])
    check(abs(sn[0] / (F_BUTT / A) - 1) < 1e-3 and abs(sn[1] / (F_BUTT / A) - 1) < 1e-3
          and abs(ad['force_N'][2] / -F_BUTT - 1) < 1e-9,
          f'σn {sn[0] / 1e6:.5f}…{sn[1] / 1e6:.5f} MPa (F/A = {F_BUTT / A / 1e6:.3f}), fuerza sobre A '
          f'{ad["force_N"][2]:.6f} N, equilibrio {r["summary"]["equilibrium_error"]:.0e}')
    d, nu_a = 1e-6, 0.4
    spec = inline(butt(), E=1e17, bcs=[{'face_set': 'a_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                                       {'face_set': 'b_z1', 'dofs': [0, 1, 2], 'values': [d, 0, 0]}],
                  loads=[], adhesives=[{'label': 'cola', 'a': ['b_z0'], 'b': ['a_z1'], 'thickness': T_ADH,
                                        'E': E_ADH, 'nu': nu_a}])
    ad = solve(spec)['summary']['connections']['adhesives'][0]
    kt = E_ADH / (2 * (1 + nu_a)) / T_ADH
    ex = kt * d * A
    check(abs(abs(ad['force_N'][0]) / ex - 1) < 1e-3,
          f'cortadura con bloques rígidos: {abs(ad["force_N"][0]):.4f} N vs kt·δ·A {ex:.4f} N, '
          f'τ máx. {ad["max_shear_stress_Pa"] / 1e6:.4f} MPa vs {kt * d / 1e6:.4f}')


def lap():
    p1 = grid((0, .04), (0, .02), (0, .002), (16, 8, 1))
    p2 = grid((.02, .06), (0, .02), (.002, .004), (12, 6, 1))
    return cn.merge_meshes([(p1, 'a_'), (p2, 'b_')])


def case_welds():
    print('── 3. Soldadura por puntos y cordón (junta solapada)')
    base = inline(lap(), bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 0]}])
    w = solve({**base, 'welds': [{'label': 'P', 'kind': 'spot', 'a': ['b_z0'], 'b': ['a_z1'], 'diameter': .005,
                                  'points': [[.03, .01, .002]]}]})['summary']['connections']['welds'][0]
    check(abs(w['force_N'][0] / -500 - 1) < 1e-8,
          f'1 punto Ø 5 mm: cortante {w["shear_force_N"]:.4f} N, normal {w["normal_force_N"]:.2e} N, '
          f'τ pepita {w["shear_stress_Pa"] / 1e6:.2f} MPa, área unida / pepita {w["patch_area_m2"] / w["nugget_area_m2"]:.2f}')
    ws = solve({**base, 'welds': [{'label': 'P', 'kind': 'spot', 'a': ['b_z0'], 'b': ['a_z1'], 'diameter': .005,
                                   'points': [[.03, .005, .002], [.03, .015, .002]]}]})['summary']['connections']['welds']
    tot = sum(x['force_N'][0] for x in ws)
    check(abs(tot / -500 - 1) < 1e-8 and abs(ws[0]['shear_force_N'] / ws[1]['shear_force_N'] - 1) < 1e-2,
          f'2 puntos simétricos: {ws[0]["shear_force_N"]:.3f} + {ws[1]["shear_force_N"]:.3f} N = {-tot:.6f} N')
    w = solve({**base, 'welds': [{'label': 'C', 'kind': 'seam', 'a': ['b_z0'], 'b': ['a_z1'], 'width': .004,
                                  'points': [[.03, 0, .002], [.03, .02, .002]]}]})['summary']['connections']['welds'][0]
    check(abs(w['line_load_N_m'] / (500 / .02) - 1) < 1e-8,
          f'cordón transversal L 20 mm: q media {w["line_load_N_m"] / 1e3:.4f} N/mm (F/L = 25), máx. '
          f'{w["max_line_load_N_m"] / 1e3:.2f} N/mm (bordes)')
    load = {**base, 'loads': [{'face_set': 'b_x1', 'force': [500, 0, 300]}]}
    ut = np.asarray(solve({**load, 'ties': [{'label': 't', 'master': ['a_z1'], 'slave': ['b_z0']}]})['displacement'])
    uw = np.asarray(solve({**load, 'welds': [{'label': 'C', 'kind': 'seam', 'a': ['b_z0'], 'b': ['a_z1'],
                                              'width': .05, 'points': [[.03, -.01, .002], [.03, .03, .002]]}]})
                    ['displacement'])
    e = np.abs(uw - ut).max() / np.abs(ut).max()
    check(e < 1e-10, f'cordón que cubre todo el solape = tie de las mismas caras ({e:.0e})')


def case_solid_bar():
    print('── 4. Tornillo sólido: barra empotrada en los dos extremos')
    bar = grid((0, .01), (0, .01), (0, .1), (2, 2, 10))
    P = 5000.0
    r = solve(inline(bar, bcs=[{'face_set': 'z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                               {'face_set': 'z1', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                     loads=[], connectors=[{'label': 'M10', 'kind': 'solid_bolt', 'point': [.005, .005, .052],
                                            'axis': [0, 0, 1], 'preload': P}]))
    c = r['summary']['connections']['connectors'][0]
    check(abs(c['axial_force_N'] / P - 1) < 1e-9 and abs(c['axial_stress_Pa'] / (P / 1e-4) - 1) < 1e-9,
          f'T {c["axial_force_N"]:.6f} N = P, σ {c["axial_stress_Pa"] / 1e6:.4f} MPa = P/A, área '
          f'{c["area_m2"] * 1e6:.4f} mm², flexión {c["bending_moment_Nm"]:.1e} N·m')
    ex = P * 0.1 / (E_AL * 1e-4)
    check(abs(c['shortening_m'] / ex - 1) < 0.05,
          f'apertura de la sección {c["shortening_m"] * 1e6:.3f} µm vs PL/EA {ex * 1e6:.3f} µm (empotramientos '
          f'laterales: algo más rígido)')


def case_gmsh():
    from app.design.services.assembly.holes import propose_bolts
    from app.design.services.assembly.samples import bolted_plates, face_at
    from app.design.services.assembly.service import mesh_pairs
    print('── 5. Placas atornilladas (Gmsh OCC): detección, parejas, tornillo sólido vs viga')
    mesh, faces, info = bolted_plates(h=4.0)
    props = propose_bolts(faces)
    p = props[0] if len(props) == 1 else {}
    hf = info['surfaces'].get((p.get('head_faces') or [''])[0], (None, None, [0, 0, -1]))
    nf = info['surfaces'].get((p.get('nut_faces') or [''])[0], (None, None, [0, 0, -1]))
    check(len(props) == 1 and p['kind'] == 'through' and p['bolt'] == 'M10' and abs(p['grip_mm'] - 16) < 0.05
          and sorted([hf[2][2], nf[2][2]]) == [0.0, 16.0],
          f'agujero pasante Ø {p.get("hole_diameter_mm")} → {p.get("bolt")} (agarre {p.get("grip_mm", 0):.2f} mm, '
          f'asientos z = {hf[2][2]} / {nf[2][2]} mm, pretensado sugerido {p.get("preload_kN")} kN)')
    _, faces_t, info_t = bolted_plates(h=4.0, tapped=True)
    pt = propose_bolts(faces_t)
    q = pt[0] if len(pt) == 1 else {}
    check(len(pt) == 1 and q['kind'] == 'tapped' and q['bolt'] == 'M10' and not q['nut_faces']
          and info_t['surfaces'][q['thread_faces'][0]][:2] == ('B', 'cylinder'),
          f'agujero ciego Ø 8.5 → roscado {q.get("bolt")}, lado B = cilindro de la rosca')
    check(propose_bolts([f for f in faces if f['solid'] == 1]) == [], 'una sola pieza: ninguna propuesta')
    pairs = mesh_pairs(mesh)
    ex = 60 * 40 - np.pi * 5.5 ** 2
    check(len(pairs) == 1 and abs(pairs[0]['area_mm2'] / ex - 1) < 0.01 and pairs[0]['max_gap_mm'] < 1e-9,
          f'parejas: {len(pairs)}, área {pairs[0]["area_mm2"]:.1f} mm² vs {ex:.1f} (placa − agujero; teselado)')

    P, F = 20000.0, 2000.0
    MAT = {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850}

    def plates_spec(m, inf):
        A_end = face_at(inf, 'A', 'plane', [0, None, None])[0]
        B_end = face_at(inf, 'B', 'plane', [60, None, None])[0]
        A_top, B_bot = face_at(inf, 'A', 'plane', [None, None, 8])[0], face_at(inf, 'B', 'plane', [None, None, 8])[0]
        s = inline(m, bcs=[{'face_set': A_end, 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                   loads=[{'face_set': B_end, 'force': [0, 0, F]}],
                   contacts=[{'label': 'placas', 'master': [A_top], 'slave': [B_bot], 'friction': 0.0}])
        s['material'] = MAT
        return s

    t = time.perf_counter()
    spec = plates_spec(mesh, info)
    spec['couplings'] = [{'ref': 'h', 'face_set': face_at(info, 'A', 'plane', [None, None, 0]), 'kind': 'rigid',
                          'point': [.03, .02, 0], 'radius': .008},
                         {'ref': 'n', 'face_set': face_at(info, 'B', 'plane', [None, None, 16]), 'kind': 'rigid',
                          'point': [.03, .02, .016], 'radius': .008}]
    spec['connectors'] = [{'label': 'M10', 'kind': 'bolt', 'a': 'h', 'b': 'n', 'diameter': .01, 'preload': P}]
    r = solve(spec)
    s = r['summary']['connections']
    Tb, Nb = s['connectors'][0]['axial_force_N'], s['contacts'][0]['normal_force_N']
    check(s['contact_solution']['converged'] and abs(Tb - Nb - F) < 1e-3 * F,
          f'tornillo viga: T {Tb:.1f} N, contacto {Nb:.1f} N, T − N = {Tb - Nb:.4f} N (F = {F:.0f}), '
          f'{s["contact_solution"]["iterations"]} it., {time.perf_counter() - t:.0f} s')

    mesh_s, _, info_s = bolted_plates(h=4.0, bolt=True)
    spec = plates_spec(mesh_s, info_s)
    spec['ties'] = [{'label': 'cabeza', 'master': face_at(info_s, 'B', 'plane', [None, None, 16]),
                     'slave': face_at(info_s, 'bolt', 'plane', [None, None, 16])},
                    {'label': 'tuerca', 'master': face_at(info_s, 'A', 'plane', [None, None, 0]),
                     'slave': face_at(info_s, 'bolt', 'plane', [None, None, 0])}]
    spec['connectors'] = [{'label': 'M10', 'kind': 'solid_bolt', 'preload': P,
                           'shank': face_at(info_s, 'bolt', 'cylinder', [30, 20, 8], tol=1.5)}]
    t = time.perf_counter()
    r = solve(spec)
    s = r['summary']['connections']
    c = s['connectors'][0]
    Ts, Ns = c['axial_force_N'], s['contacts'][0]['normal_force_N']
    check(s['contact_solution']['converged'] and abs(Ts - Ns - F) < 1e-3 * F,
          f'tornillo sólido ({mesh_s.n_nodes} nodos): T {Ts:.1f} N, contacto {Ns:.1f} N, T − N = {Ts - Ns:.4f} N, '
          f'σ sección {c["axial_stress_Pa"] / 1e6:.1f} MPa, flexión {c["bending_moment_Nm"]:.2f} N·m, '
          f'{time.perf_counter() - t:.0f} s')
    check(abs(Ts / Tb - 1) < 5e-3, f'sólido vs viga: T {(Ts / Tb - 1) * 100:+.3f} % (Φ sólido '
                                   f'{(Ts - P) / F:+.4f}, viga {(Tb - P) / F:+.4f})')
    spec['loads'] = [{'face_set': spec['loads'][0]['face_set'], 'force': [0, 0, 1e-6]}]
    s = solve(spec)['summary']['connections']
    T0 = s['connectors'][0]['axial_force_N']
    check(abs(T0 / P - 1) < 1e-6 and abs(s['contacts'][0]['normal_force_N'] / P - 1) < 1e-6,
          f'solo pretensado: T {T0:.4f} N = P, contacto {s["contacts"][0]["normal_force_N"]:.4f} N')


def server(S, keep):
    import requests
    print(f'── Servidor {S}: cola de trabajos y API de ensamblaje')
    G, V, A = f'{S}/api/design/graph', f'{S}/api/design/solver', f'{S}/api/design/assembly'
    gid = requests.post(f'{G}/', json={'name': 'HITO uniones 11.4', 'tier': 2,
                                       'description': 'validate_joints.py'}).json()['id']
    ok = True

    def wait(run_id, timeout=600):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            st = requests.get(f'{V}/{run_id}/status').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    try:
        spec = butt_spec()
        local = solve(spec)
        r = requests.post(f'{V}/{gid}/run', json=spec)
        ok &= check(r.status_code in (200, 201, 202), f'POST /run (adhesivo en línea) → {r.status_code}')
        run_id = r.json().get('run_id')
        st = wait(run_id)
        res = requests.get(f'{V}/{run_id}/results').json()
        s = res.get('summary') or {}
        ad = ((s.get('connections') or {}).get('adhesives') or [{}])[0]
        same = abs(s.get('max_displacement_mm', 0) - local['summary']['max_displacement_mm']) < 1e-12
        ok &= check(st == 'done' and same and 'adh_sn' in {f['key'] for f in s.get('extra_fields') or []},
                    f"run {str(run_id)[:8]} {st}: u máx. {s.get('max_displacement_mm')} mm = local, σn máx. "
                    f"{(ad.get('max_normal_stress_Pa') or 0) / 1e6:.4f} MPa, campos adh_sn / adh_tau")
        sf = requests.get(f'{V}/{run_id}/surface')
        ok &= check(sf.status_code == 200, f'/surface → {sf.status_code} ({len(sf.content)} bytes)')
        add = lambda t, label, props: requests.post(f'{G}/{gid}/nodes', json={  # noqa: E731
            'node_type': t, 'label': label, 'properties': props, 'pos_x': 0, 'pos_y': 0})
        add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 6,
                                 'element_order': 2})
        add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850})
        rb = requests.get(f'{A}/{gid}/bolts')
        ok &= check(rb.status_code == 422, f'GET /assembly/bolts sin CAD → {rb.status_code} ({rb.json().get("error")})')
        rp = requests.get(f'{A}/{gid}/pairs')
        ok &= check(rp.status_code == 200 and rp.json().get('n_bodies') == 1 and rp.json().get('pairs') == [],
                    f'GET /assembly/pairs (viga paramétrica) → {rp.status_code}, {rp.json().get("n_bodies")} cuerpo')
        bad = add('CONNECTOR', 'Punto', {'connector_type': 'spot_weld', 'diameter_mm': -2})
        ok &= check(bad.status_code == 422, f'CONNECTOR spot_weld con Ø < 0 → {bad.status_code} (esquema)')
    finally:
        if not keep:
            requests.delete(f'{G}/{gid}', params={'cascade': 1})
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--no-gmsh', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    args = ap.parse_args()
    t0 = time.perf_counter()
    if not args.server_only:
        case_adhesive()
        case_welds()
        case_solid_bar()
        if not args.no_gmsh:
            case_gmsh()
    if args.server:
        global OK
        OK &= server(args.server.rstrip('/'), args.keep)
    print(f"\n{'HITO OK' if OK else 'HITO CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
