"""Hito: ties and connectors for assemblies (fem/connectors.py).

Local cases (FEMKernel.solve_sync, inline meshes of separately meshed parts):
  1. Patch test of the dual-mortar tie: two blocks with non-matching T4 / T10 meshes in uniform tension must carry the
     exact linear field (either side as slave, and the automatic contact search).
  2. Cantilever cut at mid-span, halves meshed differently and tied: tip deflection vs the monolithic beam and
     Timoshenko.
  3. Remote moment through a rigid / distributing coupling: pure bending u = ML²/2EI, θ = ML/EI; a remote force at an
     offset point equals the force at the centroid plus the moment F × e (exact).
  4. Remote rotation θ prescribed on the tip coupling: reaction moment EIθ/L.
  5. Spring to ground at the tip: δ = fF / (1 + fk) with the flexibility f of the unsprung run (exact).
  6. Bolt (Timoshenko beam between two reference points): axial, transverse and torsional compliance of a bolt
     cantilevered from a grounded point, exact.
  7. Bolt preload: two tied plates clamped by a bolt — axial force = preload exactly, self-equilibrated; a separating
     load raises the bolt force by Φ·F with 0 < Φ < 1 (joint diagram).
  8. CAD assembly: a stepped bar made of two touching solids (one BREP; the second has a larger section, so the
     contact covers part of its face) meshed by cad_mesh (each solid on its own) and joined by the automatic tie =
     the same bar as one solid.
Server (--server URL, needs run.py + worker): a tied inline assembly and a graph study (parametric beam, LOAD «carga
remota», CONNECTOR spring) through the job queue.

Uso:  python validate_connectors.py [--server http://127.0.0.1:8080] [--keep] [--no-cad]
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

from app.design.services.fem import connectors as cn
from app.design.services.fem.kernel import FEMKernel
from app.design.services.fem.mesh import FEMMesh

E, NU = 210e9, 0.3
G = E / (2 * (1 + NU))
OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")
    return bool(cond)


def grid(x, y, z, n, order=2):
    return FEMMesh.generate_grid(np.linspace(x[0], x[1], n[0] + 1), np.linspace(y[0], y[1], n[1] + 1),
                                 np.linspace(z[0], z[1], n[2] + 1), order=order)


def inline(mesh: FEMMesh, **spec) -> dict:
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850.0},
         'bcs': [], 'loads': [], 'tier': 2}
    s.update(spec)
    return s


def solve(spec: dict) -> dict:
    return FEMKernel().solve_sync(spec)


def disp(res) -> np.ndarray:
    return np.asarray(res['displacement'])


def ref(res, label_or_ref) -> dict:
    return next(c for c in res['summary']['connections']['couplings'] if label_or_ref in (c['ref'], c['label']))


def eq_err(res) -> float:
    return float(res['summary']['equilibrium_error'])


# ── 1. patch test ────────────────────────────────────────────────────────────

def case_patch():
    print('── 1. Prueba de parche del tie mortar (mallas no coincidentes, tracción uniforme)')
    for order in (1, 2):
        a = grid((0, .1), (0, .05), (0, .05), (8, 4, 6), order)
        b = grid((.1, .2), (0, .05), (0, .05), (6, 8, 2), order)
        m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
        P = 1e5
        exx = P / .05 ** 2 / E
        exact = np.c_[exx * m.nodes[:, 0], -NU * exx * m.nodes[:, 1], -NU * exx * m.nodes[:, 2]]
        bcs = [{'face_set': 'A_x0', 'dofs': [0], 'values': [0]},
               {'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
               {'face_set': ['A_z0', 'B_z0'], 'dofs': [2], 'values': [0]}]
        for name, tie in (('esclavo B', {'master': 'A_x1', 'slave': 'B_x0'}),
                          ('esclavo A', {'master': 'B_x0', 'slave': 'A_x1'}), ('automático', {'auto': True})):
            res = solve(inline(m, bcs=bcs, loads=[{'face_set': 'B_x1', 'force': [P, 0, 0]}], ties=[tie]))
            err = np.abs(disp(res) - exact).max() / (exx * .2)
            tip = disp(res)[np.abs(m.nodes[:, 0] - .2) < 1e-12, 0].mean() / (exx * .2) - 1
            t = res['summary']['connections']['ties'][0]
            lim = 2e-4 if order == 2 else 1e-4
            check(err < lim and abs(tip) < 1e-6 and abs(abs(t['force_N'][0]) - P) < 1e-6 * P,
                  f"T{4 if order == 1 else 10} {name}: error máx. {err:.1e} (< {lim:.0e}), extremo {tip:+.1e}, "
                  f"fuerza en el tie {t['force_N'][0]:.6g} N, {t['n_tied']} nodos esclavos")


# ── 2. tied cantilever ───────────────────────────────────────────────────────

L, B, H = 0.5, 0.025, 0.025
I = B * H ** 3 / 12
A_ = B * H


def timoshenko(F):
    return F * L ** 3 / (3 * E * I) + F * L / (5 / 6 * G * A_)


def case_tied_beam():
    print('── 2. Viga en voladizo cortada a media luz, mitades con mallas distintas y unidas con tie')
    F = 1000.0
    mono = grid((0, L), (0, B), (0, H), (40, 4, 4))
    r0 = solve(inline(mono, bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                      loads=[{'face_set': 'x1', 'force': [0, 0, -F]}]))
    d0 = -disp(r0)[np.abs(mono.nodes[:, 0] - L) < 1e-12, 2].mean()
    a = grid((0, L / 2), (0, B), (0, H), (20, 4, 4))
    b = grid((L / 2, L), (0, B), (0, H), (14, 3, 3))
    m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
    r1 = solve(inline(m, bcs=[{'face_set': 'A_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                      loads=[{'face_set': 'B_x1', 'force': [0, 0, -F]}], ties=[{'auto': True}]))
    d1 = -disp(r1)[np.abs(m.nodes[:, 0] - L) < 1e-12, 2].mean()
    dt = timoshenko(F)
    check(abs(d1 / d0 - 1) < 3e-3, f'unida {d1 * 1e3:.5f} mm vs monolítica {d0 * 1e3:.5f} mm ({d1 / d0 - 1:+.2%})')
    check(abs(d1 / dt - 1) < 1e-2, f'vs Timoshenko {dt * 1e3:.5f} mm ({d1 / dt - 1:+.2%})')
    check(eq_err(r1) < 1e-8, f'equilibrio {eq_err(r1):.1e}; '
          f"{r1['summary']['connections']['n_bodies']} cuerpos, {r1['summary']['connections']['n_constraints']} "
          'GDL eliminados')


# ── 3–5. remote loads, remote rotation, spring ──────────────────────────────

def beam():
    return grid((0, L), (0, B), (0, H), (40, 4, 4))


FIX = {'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}


def case_remote():
    print('── 3. Momento remoto (flexión pura) y fuerza remota excéntrica')
    m = beam()
    M = 100.0
    for kind in ('rigid', 'distributing'):
        r = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'moment': [0, M, 0]}],
                         couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': kind}]))
        c = ref(r, 'tip')
        u, th = -c['displacement_m'][2], c['rotation_rad'][1]
        ue, te = M * L ** 2 / (2 * E * I), M * L / (E * I)
        check(abs(u / ue - 1) < 1e-2 and abs(th / te - 1) < 1e-2,
              f'{kind}: u {u * 1e3:.5f} mm ({u / ue - 1:+.2%} vs ML²/2EI), θ {th:.6f} ({th / te - 1:+.2%} vs ML/EI)')
    F, e = 500.0, np.array([0, 0.03, 0.0125])
    for kind in ('rigid', 'distributing'):
        cpl = {'ref': 'tip', 'face_set': 'x1', 'kind': kind}
        c0 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -F]}], couplings=[cpl]))
        cen = np.asarray(ref(c0, 'tip')['point_m'])
        p = cen + [0, e[1] - cen[1], 0]
        r1 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -F]}],
                          couplings=[{**cpl, 'point': p.tolist()}]))
        Mc = np.cross(p - cen, [0, 0, -F])
        r2 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -F], 'moment': Mc.tolist()}],
                          couplings=[cpl]))
        d = np.abs(disp(r1) - disp(r2)).max() / np.abs(disp(r2)).max()
        check(d < 1e-10 and eq_err(r1) < 1e-8, f'{kind}: fuerza en punto excéntrico = fuerza + momento F×e en el '
              f'centroide ({d:.1e}), equilibrio {eq_err(r1):.1e}')

    print('── 4. Rotación remota impuesta: reacción EIθ/L')
    th = 0.01
    for kind in ('rigid', 'distributing'):
        r = solve(inline(m, bcs=[FIX, {'reference': 'tip', 'dofs': [4], 'values': [th]}],
                         couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': kind}]))
        c = ref(r, 'tip')
        Mr = c['reaction']['values'][0]
        check(abs(c['rotation_rad'][1] - th) < 1e-12 and abs(Mr / (E * I * th / L) - 1) < 1e-2,
              f'{kind}: θ = {c["rotation_rad"][1]:.6g}, M {Mr:.4f} N·m vs EIθ/L {E * I * th / L:.4f} '
              f'({Mr / (E * I * th / L) - 1:+.2%})')

    print('── 5. Muelle a tierra en el extremo')
    F, k = 1000.0, 2e5
    cpl = [{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'}]
    r0 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -F]}], couplings=cpl))
    f = -ref(r0, 'tip')['displacement_m'][2] / F
    r1 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -F]}], couplings=cpl,
                      connectors=[{'kind': 'spring', 'a': 'tip', 'stiffness': [0, 0, k, 0, 0, 0]}]))
    d1 = -ref(r1, 'tip')['displacement_m'][2]
    ex = f * F / (1 + f * k)
    sp_f = r1['summary']['connections']['connectors'][0]['force_N'][2]
    check(abs(d1 / ex - 1) < 1e-9 and abs(sp_f - k * d1) < 1e-6 * F and eq_err(r1) < 1e-9,
          f'δ {d1 * 1e3:.6f} mm vs fF/(1+fk) {ex * 1e3:.6f} mm ({d1 / ex - 1:.1e}); fuerza del muelle '
          f'{sp_f:.3f} N; equilibrio {eq_err(r1):.1e}')


# ── 6–7. bolts ───────────────────────────────────────────────────────────────

def case_bolt_stiffness():
    print('── 6. Tornillo (viga de Timoshenko) en voladizo desde un punto fijo: rigideces exactas')
    d, Lb = 0.012, 0.06
    blk_a = grid((0, .04), (0, .04), (0, .02), (2, 2, 1))          # grounded block
    blk_b = grid((0, .04), (0, .04), (.08, .1), (2, 2, 1))         # floating block hanging on the bolt
    m = cn.merge_meshes([(blk_a, 'A_'), (blk_b, 'B_')])
    cpl = [{'ref': 'a', 'face_set': 'A_z1', 'kind': 'rigid', 'point': [.02, .02, .02]},
           {'ref': 'b', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.02, .02, .08]}]
    base = dict(bcs=[{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                     {'reference': 'a', 'dofs': list(range(6)), 'values': [0] * 6}], couplings=cpl,
                connectors=[{'kind': 'bolt', 'a': 'a', 'b': 'b', 'diameter': d}])
    Ab, Ib = np.pi * d ** 2 / 4, np.pi * d ** 4 / 64
    for what, load, k, ex in (('axial', {'force': [0, 0, 1e4]}, 2, 1e4 * Lb / (E * Ab)),
                              ('transversal', {'force': [1e3, 0, 0]}, 0,
                               1e3 * Lb ** 3 / (3 * E * Ib) + 1e3 * Lb / (cn.SHEAR_K * G * Ab)),
                              ('torsión', {'moment': [0, 0, 50.0]}, 5, 50.0 * Lb / (G * 2 * Ib))):
        r = solve(inline(m, **base, loads=[{'reference': 'b', **load}]))
        c = ref(r, 'b')
        got = (c['displacement_m'] + c['rotation_rad'])[k]
        check(abs(got / ex - 1) < 1e-8, f'{what}: {got:.6e} vs {ex:.6e} ({got / ex - 1:.1e})')


def case_bolt_preload():
    print('── 7. Pretensado de tornillo: dos chapas unidas con tie y apretadas con un tornillo')
    top = grid((0, .06), (0, .06), (.01, .02), (6, 6, 2))
    bot = grid((0, .06), (0, .06), (0, .01), (5, 5, 2))
    m = cn.merge_meshes([(top, 'T_'), (bot, 'B_')])
    P = 20e3
    spec = dict(
        bcs=[{'reference': 'nut', 'dofs': list(range(6)), 'values': [0] * 6}],      # held at the nut face only
        ties=[{'auto': True}],
        couplings=[{'ref': 'head', 'face_set': 'T_z1', 'kind': 'rigid', 'point': [.03, .03, .02]},
                   {'ref': 'nut', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.03, .03, 0.0]}],
        connectors=[{'kind': 'bolt', 'a': 'head', 'b': 'nut', 'diameter': 0.01, 'preload': P}])
    r = solve(inline(m, **spec))
    b = r['summary']['connections']['connectors'][0]
    check(abs(b['axial_force_N'] / P - 1) < 1e-10 and np.abs(r['summary']['reaction_N']).max() < 1e-8 * P,
          f"fuerza axial {b['axial_force_N']:.6f} N = pretensado {P:.0f} N; reacciones "
          f"{np.abs(r['summary']['reaction_N']).max():.1e} N (autoequilibrado); acortamiento "
          f"{b['shortening_m'] * 1e6:.2f} µm")
    Fs = 5e3
    r2 = solve(inline(m, **spec, loads=[{'face_set': 'T_z1', 'force': [0, 0, Fs]}]))
    b2 = r2['summary']['connections']['connectors'][0]
    phi = (b2['axial_force_N'] - P) / Fs
    check(0 < phi < 1 and eq_err(r2) < 1e-8, f'carga de separación {Fs:.0f} N: tornillo {b2["axial_force_N"]:.1f} N, '
          f'Φ = {phi:.3f} (diagrama de la unión), equilibrio {eq_err(r2):.1e}')


# ── 8. CAD assembly ─────────────────────────────────────────────────────────

def _brep(path, fused: bool):
    import gmsh
    from app.gmsh_init import initialize
    initialize(['-noenv'], read_config_files=False)
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.model.add('asm')
        a = gmsh.model.occ.addBox(0, 0, 0, 120, 20, 20)
        b = gmsh.model.occ.addBox(120, -5, -5, 120, 30, 30)       # larger section: partial, non-matching contact
        if fused:
            gmsh.model.occ.fuse([(3, a)], [(3, b)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def _signatures(brep):
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    with gmsh_session('sig'):
        import_brep(brep)
        gm = gmsh_signatures()
    return {'faces': [{**s, 'solid': s['volume_tag']} for s in gm['surfaces']],
            'solids': gm['volumes'], 'scale': gm['scale']}


def case_cad(tmp):
    from app.design.services.fem import cad_mesh as cm
    print('── 8. Ensamble CAD: barra de dos sólidos (un BREP) mallados por separado + tie automático')
    out = {}
    for fused in (False, True):
        p = tmp / f'bar_{"fused" if fused else "two"}.brep'
        _brep(p, fused)
        occ = _signatures(str(p))
        t0 = time.perf_counter()
        mesh, rep, _ = cm.mesh_brep(str(p), occ, 6.0, 2, 1e-3)
        h = [(mesh.nodes, mesh.elements)]
        mesh2, _, _ = cm.mesh_brep(str(p), occ, 6.0, 2, 1e-3)
        same = np.array_equal(mesh.nodes, mesh2.nodes) and np.array_equal(mesh.elements, mesh2.elements)
        X = mesh.nodes
        fix = [n for n, t in mesh.face_sets.items() if np.allclose(X[np.unique(t), 0], 0)]
        tip = [n for n, t in mesh.face_sets.items() if np.allclose(X[np.unique(t), 0], 0.24)]
        spec = inline(mesh, bcs=[{'face_set': fix, 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                      loads=[{'face_set': tip, 'force': [0, 0, -2000.0]}])
        if not fused:
            spec['ties'] = [{'auto': True}]
        r = solve(spec)
        ux = disp(r)[np.isclose(X[:, 0], 0.24), 2].mean()
        out[fused] = ux
        extra = ''
        if not fused:
            t = r['summary']['connections']['ties']
            extra = f", tie: {len(t)} par(es), {t[0]['n_tied']} nodos, hueco máx. {t[0]['max_gap_m']:.1e} m"
        print(f"   {'un sólido' if fused else 'dos sólidos'}: {rep['n_bodies']} cuerpo(s), {mesh.n_elements:,} tets, "
              f"{time.perf_counter() - t0:.1f} s, determinista {same}, flecha {ux * 1e3:.6f} mm{extra}")
        check(same and rep['n_bodies'] == (1 if fused else 2), 'malla determinista, número de cuerpos correcto')
    d = out[False] / out[True] - 1
    check(abs(d) < 3e-3, f'dos sólidos unidos vs un sólido: {d:+.4%}')


# ── server ──────────────────────────────────────────────────────────────────

def server(S, keep):
    import requests
    print(f'── Servidor {S}: cola de trabajos')
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    gid = requests.post(f'{G}/', json={'name': 'HITO uniones', 'tier': 2,
                                       'description': 'validate_connectors.py'}).json()['id']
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
        # a) inline tied assembly (request body = full spec)
        a = grid((0, L / 2), (0, B), (0, H), (12, 3, 3))
        b = grid((L / 2, L), (0, B), (0, H), (10, 2, 2))
        m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
        spec = inline(m, bcs=[{'face_set': 'A_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                      loads=[{'face_set': 'B_x1', 'force': [0, 0, -1000.0]}], ties=[{'auto': True}])
        local = solve(spec)
        r = requests.post(f'{V}/{gid}/run', json={**spec, 'physics': ['structural']})
        ok &= check(r.status_code in (200, 201, 202), f'POST /run (malla en línea con tie) → {r.status_code}')
        run_id = r.json().get('run_id')
        st = wait(run_id)
        res = requests.get(f'{V}/{run_id}/results').json()
        s = res.get('summary') or {}
        same = abs(s.get('max_displacement_mm', 0) - local['summary']['max_displacement_mm']) < 1e-9
        ok &= check(st == 'done' and same and (s.get('connections') or {}).get('ties'),
                    f"run {str(run_id)[:8]} {st}: flecha máx. {s.get('max_displacement_mm')} mm = local "
                    f"{local['summary']['max_displacement_mm']} mm; resumen con {len((s.get('connections') or {}).get('ties') or [])} tie(s)")
        # b) graph study: parametric beam + remote moment + spring to ground (CONNECTOR)
        add = lambda t, label, props: requests.post(f'{G}/{gid}/nodes', json={  # noqa: E731
            'node_type': t, 'label': label, 'properties': props, 'pos_x': 0, 'pos_y': 0}).json()['node_id']
        add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 20,
                                 'element_order': 2, 'tier': 1})
        add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850})
        add('BC', 'Empotramiento', {'bc_type': 'fixed', 'face_set': 'fixed'})
        add('LOAD', 'Momento remoto', {'load_type': 'remote_force', 'magnitude': 0, 'face_set': 'tip',
                                       'coupling': 'rigid', 'moment_y': 100.0})
        add('CONNECTOR', 'Muelle', {'connector_type': 'spring', 'face_set': 'tip', 'to_ground': True,
                                     'coupling': 'rigid', 'kz': 50.0, 'k_unit': 'N/mm'})
        r = requests.post(f'{V}/{gid}/run', json={})
        ok &= check(r.status_code in (200, 201, 202), f'POST /run (estudio del grafo) → {r.status_code} {r.text[:200] if r.status_code >= 300 else ""}')
        run_id = r.json().get('run_id')
        st = wait(run_id)
        res = requests.get(f'{V}/{run_id}/results').json()
        s = res.get('summary') or {}
        c = s.get('connections') or {}
        cps = c.get('couplings') or []
        spr = (c.get('connectors') or [{}])[0]
        ok &= check(st == 'done' and len(cps) == 2 and spr.get('kind') == 'spring' and abs(s.get('equilibrium_error', 1)) < 1e-8,
                    f"run {str(run_id)[:8]} {st}: {len(cps)} puntos de referencia, muelle {spr.get('force_N')} N, "
                    f"equilibrio {s.get('equilibrium_error')}")
        if st != 'done':
            print('   ', res.get('error_message'))
    finally:
        if not keep:
            requests.delete(f'{G}/{gid}', params={'cascade': 1})
    return ok


def main():
    import tempfile
    from pathlib import Path
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--no-cad', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    args = ap.parse_args()
    t0 = time.perf_counter()
    if not args.server_only:
        case_patch()
        case_tied_beam()
        case_remote()
        case_bolt_stiffness()
        case_bolt_preload()
        if not args.no_cad:
            with tempfile.TemporaryDirectory() as d:
                case_cad(Path(d))
    if args.server:
        global OK
        OK &= server(args.server.rstrip('/'), args.keep)
    print(f"\n{'HITO OK' if OK else 'HITO CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
