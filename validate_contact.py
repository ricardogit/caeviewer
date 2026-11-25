"""Hito: contact with separation and Coulomb friction (fem/contact.py).

Local cases (FEMKernel.solve_sync, inline meshes of separately meshed parts):
  1. Contact patch test: two blocks with non-matching T4 / T10 meshes pressed together — uniform stress exactly,
     every slave node closed, contact force = applied force, pressure = p.
  2. Friction: a pressed block dragged by its top face — sliding: friction force = μN exactly; a small drag sticks and
     equals the same model with a tie (bonded) bit for bit.
  3. Lift-off: a cantilever lying on a block, tip load up → the contact opens everywhere and the deflection equals the
     beam alone; tip load down → closed, pressure ≥ 0, no penetration.
  4. Bolted joint with contact (no tie): preload alone → bolt force = P = contact force; a separating load F → bolt
     P + ΦF (0 < Φ < 1) while closed; F past the separation load → contact fully open, bolt force = F exactly; a
     transverse load above μP → the joint slips, friction = μ × contact force.
  5. Hertz: quarter sphere R 10 mm on a block (Gmsh, refined contact zone, T10), displacement controlled — contact
     radius and peak pressure (fit of p² = p0²(1 − r²/a²)) vs Hertz for the measured force, two meshes.
  6. CAD assembly: the stepped bar of two solids (validate_connectors case 8) with automatic frictional contact pushed
     together = the tied bar.
Server (--server URL, needs run.py + worker): the T10 patch-test blocks with automatic frictional contact through
the job queue = local, pressure / status fields in the surface pack (the graph mapping of CONNECTOR «contacto» is
covered by tests/test_contact.py: two bodies need a CAD assembly).

Uso:  python validate_contact.py [--server http://127.0.0.1:8080] [--keep] [--quick] [--no-cad]
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

from app.design.services.fem import connectors as cn
from validate_connectors import E, NU, grid, inline, solve, disp, ref

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")
    return bool(cond)


def contact(res, i=0):
    return res['summary']['connections']['contacts'][i]


def csol(res):
    return res['summary']['connections']['contact_solution']


def eq(res):
    return float(res['summary']['equilibrium_error'])


# ── 1. patch test ────────────────────────────────────────────────────────────

def blocks(order):
    a = grid((0, .05), (0, .05), (0, .02), (4, 4, 2), order)
    b = grid((0, .05), (0, .05), (.02, .04), (3, 5, 2), order)
    return cn.merge_meshes([(a, 'A_'), (b, 'B_')])


def case_patch():
    print('── 1. Prueba de parche de contacto (mallas no coincidentes, compresión uniforme)')
    P = 1e6
    for order in (1, 2):
        m = blocks(order)
        ezz = -P / E
        exact = np.c_[-NU * ezz * m.nodes[:, 0], -NU * ezz * m.nodes[:, 1], ezz * m.nodes[:, 2]]
        bcs = [{'face_set': ['A_x0', 'B_x0'], 'dofs': [0], 'values': [0]},
               {'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
               {'face_set': 'A_z0', 'dofs': [2], 'values': [0]}]
        for name, c in (('esclava arriba', {'master': 'A_z1', 'slave': 'B_z0'}),
                        ('esclava abajo', {'master': 'B_z0', 'slave': 'A_z1'}), ('automático', {'auto': True})):
            r = solve(inline(m, bcs=bcs, loads=[{'face_set': 'B_z1', 'pressure': P}], contacts=[c]))
            err = np.abs(disp(r) - exact).max() / abs(ezz * .04)
            k = contact(r)
            # error = the tie's on the same meshes (quadrature of the mortar integrals on non-matching faces)
            check(err < 5e-4 and k['n_closed'] == k['n_slave_nodes'] and abs(k['normal_force_N'] / (P * .05 ** 2) - 1)
                  < 1e-9 and abs(k['max_pressure_Pa'] / P - 1) < 1e-3 and eq(r) < 1e-9,
                  f"T{4 if order == 1 else 10} {name}: error {err:.1e}, {k['n_closed']}/{k['n_slave_nodes']} cerrados, "
                  f"N {k['normal_force_N']:.6g} N, p máx. {k['max_pressure_Pa'] / 1e6:.6f} MPa, "
                  f"{csol(r)['iterations']} it., equilibrio {eq(r):.1e}")


# ── 2. friction ──────────────────────────────────────────────────────────────

def case_friction():
    print('── 2. Rozamiento: bloque apretado y arrastrado por su cara superior')
    P, mu = 1e6, 0.3
    N = P * .05 ** 2
    for order in (1, 2):
        m = blocks(order)
        base = [{'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
                {'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}]
        lab = f'T{4 if order == 1 else 10}'
        r = solve(inline(m, bcs=base + [{'face_set': 'B_z1', 'dofs': [0], 'values': [1e-4]}],
                         loads=[{'face_set': 'B_z1', 'pressure': P}],
                         contacts=[{'master': 'A_z1', 'slave': 'B_z0', 'friction': mu}]))
        k = contact(r)
        check(abs(-k['force_on_slave_N'][0] / (mu * N) - 1) < 1e-6 and k['n_slip'] == k['n_slave_nodes']
              and csol(r)['converged'] and eq(r) < 1e-8,
              f"{lab} desliza (0.1 mm): rozamiento {-k['force_on_slave_N'][0]:.6f} N = μN {mu * N:.0f} N, "
              f"{k['n_slip']} nodos deslizan, {csol(r)['iterations']} it.")
        d = 2e-8                              # no support on interface nodes: the stuck interface = the tie exactly
        pull = [{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                {'face_set': 'B_z1', 'dofs': [0, 1], 'values': [d, 0]}]
        r = solve(inline(m, bcs=pull, loads=[{'face_set': 'B_z1', 'pressure': P}],
                         contacts=[{'master': 'A_z1', 'slave': 'B_z0', 'friction': mu}]))
        t = solve(inline(m, bcs=pull,
                         loads=[{'face_set': 'B_z1', 'pressure': P}],
                         ties=[{'master': 'A_z1', 'slave': 'B_z0'}]))
        k = contact(r)
        diff = np.abs(disp(r) - disp(t)).max() / np.abs(disp(t)).max()
        check(k['n_stick'] == k['n_slave_nodes'] and diff < 1e-9 and k['max_stick_utilisation'] < 1,
              f"{lab} adherido (20 nm): {k['n_stick']} nodos adheridos, = tie ({diff:.1e}), "
              f"fuerza tangencial {-k['force_on_slave_N'][0]:.2f} N < μN, |t|/μp ≤ {k['max_stick_utilisation']:.2f}")


# ── 3. lift-off ──────────────────────────────────────────────────────────────

def case_liftoff():
    print('── 3. Despegue: voladizo apoyado sobre un bloque')
    beam = grid((0, .2), (0, .02), (.02, .04), (20, 2, 2), 2)
    base = grid((.05, .2), (0, .02), (0, .02), (12, 3, 2), 2)
    m = cn.merge_meshes([(beam, 'V_'), (base, 'K_')])
    fix = [{'face_set': 'V_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
           {'face_set': 'K_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}]
    cont = [{'master': 'K_z1', 'slave': 'V_z0', 'friction': 0.2}]
    alone = solve(inline(beam, bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                         loads=[{'face_set': 'x1', 'force': [0, 0, 500.0]}]))
    r = solve(inline(m, bcs=fix, loads=[{'face_set': 'V_x1', 'force': [0, 0, 500.0]}], contacts=cont))
    k = contact(r)
    nb = beam.n_nodes
    diff = np.abs(disp(r)[:nb] - disp(alone)).max() / np.abs(disp(alone)).max()
    check(k['n_closed'] == 0 and diff < 1e-10 and k['normal_force_N'] == 0,
          f"carga hacia arriba: {k['n_closed']} nodos cerrados, flecha = viga sola ({diff:.1e}), "
          f"hueco máx. {k['max_open_gap_m'] * 1e3:.4f} mm")
    r = solve(inline(m, bcs=fix, loads=[{'face_set': 'V_x1', 'force': [0, 0, -500.0]}], contacts=cont))
    k = contact(r)
    check(k['n_closed'] > 0 and k['max_penetration_m'] < 1e-12 and abs(k['normal_force_N']) > 500 and eq(r) < 1e-8
          and csol(r)['converged'] and k['max_stick_utilisation'] <= 1 + 1e-6,
          f"carga hacia abajo: {k['n_closed']}/{k['n_slave_nodes']} cerrados, N {k['normal_force_N']:.1f} N "
          f"(apoyo + palanca), {k['n_stick']} adheridos / {k['n_slip']} deslizan, penetración "
          f"{k['max_penetration_m']:.1e} m, {csol(r)['iterations']} it.")


# ── 4. bolted joint with contact ─────────────────────────────────────────────

def case_bolted():
    print('── 4. Unión atornillada con contacto (sin tie): pretensado, separación y deslizamiento')
    top = grid((0, .04), (0, .04), (.01, .02), (4, 4, 2), 2)
    bot = grid((0, .04), (0, .04), (0, .01), (3, 3, 2), 2)
    m = cn.merge_meshes([(top, 'T_'), (bot, 'B_')])
    P, mu = 1e4, 0.2
    spec = dict(bcs=[{'reference': 'nut', 'dofs': list(range(6)), 'values': [0] * 6}],
                contacts=[{'master': 'B_z1', 'slave': 'T_z0', 'friction': mu}],
                couplings=[{'ref': 'head', 'face_set': 'T_z1', 'kind': 'rigid', 'point': [.02, .02, .02]},
                           {'ref': 'nut', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.02, .02, 0.0]}],
                connectors=[{'kind': 'bolt', 'a': 'head', 'b': 'nut', 'diameter': 0.008, 'preload': P}])

    def bolt(res):
        return res['summary']['connections']['connectors'][0]['axial_force_N']

    r = solve(inline(m, **spec))
    k = contact(r)
    check(abs(bolt(r) / P - 1) < 1e-9 and abs(k['normal_force_N'] / P - 1) < 1e-9 and eq(r) < 1e-8,
          f"pretensado: tornillo {bolt(r):.4f} N, contacto {k['normal_force_N']:.4f} N, "
          f"{k['n_closed']}/{k['n_slave_nodes']} cerrados")
    side = {'face_set': ['T_x1'], 'force': [0, 0, 0]}
    F = 0.5 * P
    r = solve(inline(m, **spec, loads=[{'face_set': 'T_z1', 'force': [0, 0, F]}]))
    k = contact(r)
    phi = (bolt(r) - P) / F
    check(0 < phi < 1 and abs(bolt(r) - k['normal_force_N'] - F) < 1e-6 * P,
          f"separación F = {F:.0f} N: tornillo {bolt(r):.1f} N (Φ = {phi:.3f}), contacto {k['normal_force_N']:.1f} N, "
          f"tornillo − contacto = F")
    F = 3 * P
    r = solve(inline(m, **spec, loads=[{'face_set': 'T_z1', 'force': [0, 0, F]}]))
    k = contact(r)
    check(k['n_closed'] == 0 and abs(bolt(r) / F - 1) < 1e-9,
          f"F = {F:.0f} N > carga de separación: contacto abierto ({k['n_closed']} cerrados, hueco "
          f"{k['max_open_gap_m'] * 1e6:.2f} µm), tornillo {bolt(r):.3f} N = F")
    Q = 3 * mu * P
    r = solve(inline(m, **spec, loads=[{'face_set': 'T_x1', 'force': [-Q, 0, 0]}]))
    k = contact(r)
    fr = float(np.hypot(*k['force_on_slave_N'][:2]))
    check(k['n_slip'] == k['n_closed'] and abs(fr / (mu * k['normal_force_N']) - 1) < 1e-6 and csol(r)['converged'],
          f"cortante Q = {Q:.0f} N > μP: desliza ({k['n_slip']} nodos), rozamiento {fr:.2f} N = μ·N "
          f"{mu * k['normal_force_N']:.2f} N, el tornillo flecta ({r['summary']['connections']['connectors'][0]['shear_force_N']:.0f} N)")
    del side


# ── 5. Hertz ─────────────────────────────────────────────────────────────────

R_MM, B_MM = 10.0, 20.0


def hertz_mesh(hmin, order=2, hmax=3.0, grow=0.3, rc=1.5):
    from app.design.services.fem.mesh import FEMMesh, gmsh_extract
    from app.design.services.fem.tet_batch import canonicalize
    from app.geometry.gmsh_bridge import gmsh_session
    R, B = R_MM, B_MM
    with gmsh_session('hertz') as gmsh:
        occ = gmsh.model.occ
        occ.addBox(0, 0, -B, B, B, B)
        sph = occ.addSphere(0, 0, R, R)
        cut = occ.addBox(0, 0, 0, R, R, R)
        quarter, _ = occ.intersect([(3, sph)], [(3, cut)])
        occ.synchronize()
        names = {}
        for _, tag in gmsh.model.getEntities(2):
            c = occ.getCenterOfMass(2, tag)
            body = 'S' if quarter[0][1] in gmsh.model.getAdjacencies(2, tag)[0] else 'K'
            if abs(c[0]) < 1e-9:
                n = 'x0'
            elif abs(c[1]) < 1e-9:
                n = 'y0'
            elif body == 'K' and abs(c[2]) < 1e-9:
                n = 'top'
            elif body == 'K' and abs(c[2] + B) < 1e-9:
                n = 'bottom'
            elif body == 'S' and abs(c[2] - R) < 1e-9:
                n = 'top'
            elif body == 'S':
                n = 'sphere'
            else:
                n = 'side'
            names.setdefault(f'{body}_{n}', []).append(tag)
        f = gmsh.model.mesh.field.add('MathEval')
        gmsh.model.mesh.field.setString(f, 'F', f'Min({hmax}, {hmin} + {grow}*Max(0, Sqrt(x*x+y*y+z*z) - {rc}))')
        gmsh.model.mesh.field.setAsBackgroundMesh(f)
        for k, v in (('Mesh.MeshSizeExtendFromBoundary', 0), ('Mesh.MeshSizeFromPoints', 0),
                     ('Mesh.MeshSizeFromCurvature', 0), ('General.NumThreads', 1), ('Mesh.Algorithm3D', 10),
                     ('Mesh.Optimize', 1)):
            gmsh.option.setNumber(k, v)
        gmsh.model.mesh.generate(3)
        if order == 2:
            gmsh.model.mesh.setOrder(2)
        surf = {f'{n}#{i}': t for n, tags in names.items() for i, t in enumerate(tags)}
        nodes, tets, faces = gmsh_extract(gmsh, surf)
    nodes = nodes * 1e-3
    fs = {}
    for k, v in faces.items():
        b = k.split('#')[0]
        fs[b] = np.concatenate([fs[b], v]) if b in fs else v
    if order == 2:
        tets = canonicalize(nodes, tets, reorder_mids=False)
    return FEMMesh(nodes, tets, face_sets=fs, mids_known=True)


def case_hertz(quick):
    print('── 5. Hertz: cuarto de esfera R 10 mm sobre un bloque (T10, desplazamiento impuesto 0.08 mm)')
    Es = E / (2 * (1 - NU ** 2))
    for h in ((0.3,) if quick else (0.3, 0.14)):
        t0 = time.perf_counter()
        m = hertz_mesh(h)
        spec = inline(m, bcs=[{'face_set': ['S_x0', 'K_x0'], 'dofs': [0], 'values': [0]},
                              {'face_set': ['S_y0', 'K_y0'], 'dofs': [1], 'values': [0]},
                              {'face_set': 'K_bottom', 'dofs': [2], 'values': [0]},
                              {'face_set': 'S_top', 'dofs': [2], 'values': [-0.08e-3]}],
                      contacts=[{'master': 'K_top', 'slave': 'S_sphere', 'search': 0.6e-3}])
        r = solve(spec)
        k = contact(r)
        F = 4 * k['normal_force_N']
        a_h = (3 * F * R_MM * 1e-3 / (4 * Es)) ** (1 / 3)
        p0_h = 3 * F / (2 * np.pi * a_h ** 2)
        cp = np.asarray(r['extra_fields']['cpress']) * 1e6
        rr = np.hypot(m.nodes[:, 0], m.nodes[:, 1])
        sel = cp > 0.25 * cp.max()
        c0, c1 = np.linalg.lstsq(np.c_[np.ones(sel.sum()), rr[sel] ** 2], cp[sel] ** 2, rcond=None)[0]
        p0, a = np.sqrt(c0), np.sqrt(-c0 / c1)
        lim = 0.02 if h > 0.2 else 0.005
        check(abs(a / a_h - 1) < lim and abs(p0 / p0_h - 1) < lim and k['max_penetration_m'] < 1e-12 and eq(r) < 1e-7,
              f"h {h} mm ({m.n_nodes:,} nodos, {time.perf_counter() - t0:.0f} s): F {F:.0f} N, a {a * 1e3:.4f} mm vs "
              f"Hertz {a_h * 1e3:.4f} ({a / a_h - 1:+.2%}), p0 {p0 / 1e6:.0f} vs {p0_h / 1e6:.0f} MPa "
              f"({p0 / p0_h - 1:+.2%}), {csol(r)['iterations']} it.")


# ── 6. CAD assembly ─────────────────────────────────────────────────────────

def case_cad(tmp):
    from app.design.services.fem import cad_mesh as cm
    from validate_connectors import _brep, _signatures
    print('── 6. Ensamble CAD: barra de dos sólidos con contacto automático con rozamiento, comprimida = unida')
    p = tmp / 'bar_two.brep'
    _brep(p, False)
    mesh, rep, _ = cm.mesh_brep(str(p), _signatures(str(p)), 6.0, 2, 1e-3)
    X = mesh.nodes
    fix = [n for n, t in mesh.face_sets.items() if np.allclose(X[np.unique(t), 0], 0)]
    tip = [n for n, t in mesh.face_sets.items() if np.allclose(X[np.unique(t), 0], 0.24)]
    sup = [{'face_set': fix, 'dofs': [0, 1, 2], 'values': [0, 0, 0]}]
    # interface at x = 120 mm, section 20 × 20: compression N 5 kN + lateral V → moment V·120 mm at the joint;
    # V 50 N: eccentricity 1.2 mm < h/6 → the whole face stays pressed (= the tied bar); V 600 N: 14 mm > h/2 → no
    # equilibrium without tension (the joint opens) → clear error instead of a garbage solution.
    load = [{'face_set': tip, 'force': [-5000.0, 0, -50.0]}]
    t = solve(inline(mesh, bcs=sup, loads=load, ties=[{'auto': True}]))
    r = solve(inline(mesh, bcs=sup, loads=load, contacts=[{'auto': True, 'friction': 0.5}]))
    k = contact(r)
    d = np.abs(disp(r) - disp(t)).max() / np.abs(disp(t)).max()
    check(d < 1e-6 and k['n_stick'] == k['n_closed'] == k['n_slave_nodes'] and k['max_penetration_m'] < 1e-12
          and csol(r)['converged'],
          f"V 50 N: {k['n_closed']}/{k['n_slave_nodes']} cerrados ({k['n_stick']} adheridos), = tie ({d:.1e}), "
          f"N {k['normal_force_N']:.0f} N, {csol(r)['iterations']} it., arranque adherido {csol(r)['stuck_start']}")
    r = solve(inline(mesh, bcs=sup, loads=[{'face_set': tip, 'force': [-5000.0, 0, -300.0]}],
                     contacts=[{'auto': True, 'friction': 0.5}]))
    k = contact(r)
    check(0 < k['n_closed'] < k['n_slave_nodes'] and k['max_open_gap_m'] > 0 and csol(r)['converged']
          and eq(r) < 1e-6,
          f"V 300 N (excentricidad 7.2 mm): se abre en parte, {k['n_closed']}/{k['n_slave_nodes']} cerrados, hueco "
          f"máx. {k['max_open_gap_m'] * 1e6:.2f} µm, N {k['normal_force_N']:.0f} N, {csol(r)['iterations']} it.")
    try:
        solve(inline(mesh, bcs=sup, loads=[{'face_set': tip, 'force': [-5000.0, 0, -600.0]}],
                     contacts=[{'auto': True, 'friction': 0.5}]))
        check(False, 'V 600 N: debía fallar (sin equilibrio sin tracción)')
    except cn.ConnectorError as e:
        check('singular' in str(e), f'V 600 N (excentricidad 14 mm > h/2): error claro — {str(e)[:70]}…')


# ── server ──────────────────────────────────────────────────────────────────

def server(S, keep):
    import requests
    print(f'── Servidor {S}: bloques en contacto por la cola de trabajos')
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    gid = requests.post(f'{G}/', json={'name': 'HITO contacto', 'tier': 2,
                                       'description': 'validate_contact.py'}).json()['id']
    ok = True
    try:
        m = blocks(2)
        spec = inline(m, bcs=[{'face_set': ['A_x0', 'B_x0'], 'dofs': [0], 'values': [0]},
                              {'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
                              {'face_set': 'A_z0', 'dofs': [2], 'values': [0]}],
                      loads=[{'face_set': 'B_z1', 'pressure': 1e6}],
                      contacts=[{'auto': True, 'friction': 0.3}])
        local = solve(spec)
        r = requests.post(f'{V}/{gid}/run', json={**spec, 'physics': ['structural']})
        ok &= check(r.status_code in (200, 201, 202), f'POST /run (bloques en contacto) → {r.status_code}')
        run_id = r.json().get('run_id')
        t0, st = time.perf_counter(), 'queued'
        while time.perf_counter() - t0 < 600:
            st = requests.get(f'{V}/{run_id}/status').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                break
            time.sleep(1)
        res = requests.get(f'{V}/{run_id}/results').json()
        s = res.get('summary') or {}
        k = ((s.get('connections') or {}).get('contacts') or [{}])[0]
        same = abs(s.get('max_displacement_mm', 0) - local['summary']['max_displacement_mm']) < 1e-9
        keys, cp = [], {}
        if st == 'done':
            import json
            import struct
            surf = requests.get(f'{V}/{run_id}/surface').content
            hdr = json.loads(surf[4:4 + struct.unpack('<I', surf[:4])[0]])
            keys = [x['key'] for x in hdr.get('extra_fields', [])]
            cp = next((x for x in hdr.get('extra_fields', []) if x['key'] == 'cpress'), {})
        ok &= check(st == 'done' and same and k.get('n_closed') == k.get('n_slave_nodes')
                    and {'cpress', 'cstatus'} <= set(keys) and abs(cp.get('max', 0) - 1.0) < 1e-3,
                    f"run {str(run_id)[:8]} {st}: = local, {k.get('n_closed')}/{k.get('n_slave_nodes')} nodos "
                    f"cerrados, campos {keys}, presión máx. {cp.get('max')} MPa")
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
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--no-cad', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    args = ap.parse_args()
    t0 = time.perf_counter()
    global OK
    if not args.server_only:
        case_patch()
        case_friction()
        case_liftoff()
        case_bolted()
        case_hertz(args.quick)
        if not args.no_cad:
            with tempfile.TemporaryDirectory() as d:
                case_cad(Path(d))
    if args.server:
        OK &= server(args.server.rstrip('/'), args.keep)
    print(f"\n{'HITO OK' if OK else 'HITO CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
