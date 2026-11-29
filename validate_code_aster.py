"""Hito FASE 11.11 — Code_Aster as a solver run from the job queue: automatic kernel ↔ Code_Aster contrast.

1. Adapter without DB: the case of ``aster.deck`` (.mail + .comm) → run_aster (local or Docker image caeviewer-aster,
   docker/code_aster.Dockerfile = conda-forge code-aster) → MED → kernel-format result, contrasted with the kernel
   solve of the same spec: T10 beam with face force + pressure + gravity + body force + node-set force, a prescribed
   displacement, T4 beam, plate with a hole in tension (peak σvM at the hole), modal 6 modes (MAC on clusters of
   repeated frequencies), linear buckling of a compressed column (only positive load factors), a free-free modal (6
   rigid modes) and a larger T10 mesh for the time. Refusals: an assembly (tie), a harmonic analysis, a shell.
2. Server (app in process + worker on default,solve that knows ``aster.solve``): graph beam study static + modal →
   «Contrastar con Code_Aster» (POST /solver/<run>/code_aster → job aster.solve) → contrast in the summary,
   /surface?against= in mode exact (same mesh hash), purpose aster, contrasting an aster run → 422, an assembly study →
   422 ``code_aster_unsupported``.

    python validate_code_aster.py [--no-server] [--server-only] [--keep]
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import struct
import sys
import tempfile
import time

import numpy as np

OK = True
EXACT = 1e-8          # same discretisation, same quadrature: what is left is the two direct solvers' round-off


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f'   {"✓" if cond else "✗"} {msg}')


class _KRD:
    """Minimal kernel-run stand-in for build_result (u, vm in memory; modal shapes compared here)."""
    def __init__(self, res):
        self.u = np.asarray(res['displacement']).reshape(-1, 3)
        self.vm = np.asarray(res['von_mises_nodal'])
        self.dynamic = None


def beam(order=2, n=12, **kw):
    s = {'mesh_source': 'cantilever', 'tier': 2,
         'mesh_params': {'length': 0.5, 'width': 0.025, 'height': 0.025, 'n_along_length': n, 'order': order},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'tip', 'force': [0, 0, -1000]}]}
    s.update(kw)
    return s


def solve_both(spec, keep, label):
    from app.design.services.aster import deck, med, service as aster
    from app.design.services.fem.kernel import FEMKernel
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    case = deck.write_case(mesh, spec, label)
    work = tempfile.mkdtemp(prefix='asterh_')
    try:
        info = aster.run_case(case, work)
        info['deck_lines'] = case['comm'].count('\n') + 1
        fields = med.read_fields(info['rmed'])
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f'      (caso en {work})')
    out = aster.build_result(mesh, fields, _KRD(res), spec, info, case)
    return res, out, info, mesh


def eig_contrast(res, out):
    from app.design.services.ccx import service as ccx
    fk = list(res['dynamic']['values'])
    ks = [np.asarray(d) for d in res['dynamic']['displacement']]
    fa = list(out['dynamic']['values'])
    n = min(len(fk), len(fa))
    rel = max(abs(fa[i] / fk[i] - 1) for i in range(n) if abs(fk[i]) > 1e-3)
    macs = []
    for i in range(n):
        cl = [j for j in range(len(fk)) if abs(fk[j] - fk[i]) <= ccx.CLUSTER_TOL * max(abs(fk[i]), 1.0)]
        macs.append(ccx.subspace_mac(np.asarray(out['dynamic']['displacement'][i]), [ks[j] for j in cl]))
    return fk, fa, rel, min(macs)


def local(keep):
    from app.design.services.aster import deck, service as aster
    from app.design.services.fem.export_deck import ExportError
    from validate_export import assembly_cases
    print('1. Adaptador: malla .mail + comandos .comm → run_aster → MED → campos, contraste con el kernel')
    av = aster.available()
    check(av['available'], f'Code_Aster disponible ({av.get("via") or av.get("reason")})')
    if not av['available']:
        return
    statics = [
        ('viga T10: fuerza en cara + presión + gravedad + fuerza volumétrica + fuerza en conjunto de nodos',
         beam(loads=[{'face_set': 'tip', 'force': [0, 300, -1000]}, {'face_set': 'z1', 'pressure': 2e4},
                     {'gravity': [0, 0, -9.81]}, {'body_force': [0, 2e3, 0]},
                     {'node_set': 'tip', 'force': [50, 0, 0]}])),
        ('viga T10: desplazamiento impuesto en la punta (2 mm) + apoyo deslizante',
         beam(bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                   {'face_set': 'tip', 'dofs': [2], 'values': [-2e-3]}], loads=[{'gravity': [0, 0, -9.81]}])),
        ('viga T4', beam(order=1)),
        ('placa 200 × 100 × 10 mm con agujero Ø 40 a tracción (T10)',
         {'mesh_source': 'plate', 'tier': 2,
          'mesh_params': {'length': 0.2, 'height': 0.1, 'thickness': 0.01, 'mesh_size': 0.004, 'hole_radius': 0.02,
                          'order': 2},
          'material': {'type': 'linear_elastic_isotropic', 'E': 70e9, 'nu': 0.33, 'rho': 2700},
          'bcs': [{'face_set': 'left', 'dofs': [0], 'values': [0]}, {'face_set': 'bottom', 'dofs': [1], 'values': [0]},
                  {'face_set': 'back', 'dofs': [2], 'values': [0]}],
          'loads': [{'face_set': 'right', 'pressure': -50e6}]}),
    ]
    plate = statics[-1][1]
    statics.append(('la misma placa en T4 (elementos rectos)',
                    dict(plate, mesh_params=dict(plate['mesh_params'], order=1, mesh_size=0.003))))
    for name, spec in statics:
        res, out, info, mesh = solve_both(spec, keep, name[:40])
        c = out['summary']['contrast']
        # curved T10 (mids on the hole): the integrand is not polynomial, Aster's and the kernel's Gauss rules differ
        # (and the nodal stresses are extrapolated from different points); straight elements are exact
        curved = 'agujero' in name and spec['mesh_params']['order'] == 2
        tu, tv = (5e-5, 2e-3) if curved else (EXACT, EXACT)
        check(c['rel_du'] <= tu and abs(c['rel_peak_vm']) <= tv,
              f'{name}: {mesh.n_nodes} nodos, |Δu|/|u| {c["rel_du"]:.1e}, σvM pico {c["peak_vm_kernel_pa"] / 1e6:.3f} '
              f'MPa ({c["rel_peak_vm"]:+.1e}), 1 % más cargado {c["rel_vm_top1pct"]:.1e}; Code_Aster '
              f'{info["version"]} {info["wall_s"]:.1f} s')
    # modal: square beam → repeated bending pairs
    spec = beam(n=16, loads=[], analysis={'type': 'modal', 'n_modes': 6})
    res, out, info, _ = solve_both(spec, keep, 'modal')
    fk, fa, rel, mac = eig_contrast(res, out)
    check(rel <= EXACT and mac > 1 - 1e-9,
          f'modal 6 modos: f {fk[0]:.4f} / {fk[2]:.3f} / {fk[4]:.2f} Hz, Δf máx {rel:.1e}, MAC mín {mac:.9f} '
          f'(masa consistente de Code_Aster = la del kernel; CalculiX 1e-4 con su regla de 4 puntos)')
    vm_ok = all(np.isfinite(v).all() and v.max() > 0 for v in out['dynamic']['von_mises'])
    check(vm_ok, 'tensiones modales (SIGM_NOEU) en todos los modos')
    # free-free: 6 rigid modes, then the first elastic one
    spec = beam(n=12, bcs=[], loads=[], analysis={'type': 'modal', 'n_modes': 8})
    try:
        res, out, info, _ = solve_both(spec, keep, 'libre')
        fa = out['dynamic']['values']
        fk = res['dynamic']['values']
        nr = sum(1 for f in fa if abs(f) < 1e-2 * fk[6])
        rig = out['summary']['modal']['modes']
        nr_flag = sum(1 for m in rig if m['rigid'])
        # the eigensolver's convergence next to the rigid cluster leaves ~1e-8 on the first elastic mode
        check(nr == 6 and nr_flag == 6 and out['dynamic']['default_step'] == 6 and abs(fa[6] / fk[6] - 1) < 1e-7,
              f'libre-libre: {nr} modos rígidos (|f| ≤ {max(abs(f) for f in fa[:6]):.1e} Hz), primer elástico '
              f'{fa[6]:.4f} vs {fk[6]:.4f} Hz ({fa[6] / fk[6] - 1:+.1e})')
    except Exception as e:                                       # noqa: BLE001
        check(False, f'libre-libre: {str(e)[:200]}')
    # linear buckling of the compressed column
    spec = beam(n=16, loads=[{'face_set': 'tip', 'force': [-1000, 0, 0]}],
                analysis={'type': 'buckling', 'n_modes': 4})
    res, out, info, _ = solve_both(spec, keep, 'pandeo')
    fk, fa, rel, mac = eig_contrast(res, out)
    check(rel <= EXACT and mac > 1 - 1e-9 and all(x > 0 for x in fa),
          f'pandeo de la columna: λ {fk[0]:.4f} / {fk[2]:.3f} (kernel) vs {fa[0]:.4f} / {fa[2]:.3f}, Δλ máx {rel:.1e}, '
          f'MAC mín {mac:.9f}; solo λ > 0 (MODE_FLAMB PLUS_PETITE ordena por |λ|)')
    # time on a larger mesh
    spec = beam(n=60, loads=[{'face_set': 'tip', 'force': [0, 300, -1000]}])
    t0 = time.perf_counter()
    res, out, info, mesh = solve_both(spec, keep, 'grande')
    c = out['summary']['contrast']
    check(c['rel_du'] <= EXACT, f'viga T10 {mesh.n_nodes} nodos ({3 * mesh.n_nodes} GDL): |Δu|/|u| {c["rel_du"]:.1e}, '
          f'Code_Aster {info["wall_s"]:.1f} s (contenedor incluido), total {time.perf_counter() - t0:.1f} s')
    # refusals
    tie = next(s for n, s in assembly_cases() if 'tie' in n.lower() or 'pegado' in n.lower())
    for label, sp in (('ensamblaje con tie', tie),
                      ('armónico', beam(analysis={'type': 'harmonic', 'f_start': 1, 'f_end': 10})),
                      ('lámina', {'mesh_source': 'shell', 'material': beam()['material'], 'bcs': [], 'loads': []})):
        try:
            deck.check(sp)
            check(False, f'{label}: debía rechazarse')
        except ExportError as e:
            check(True, f'{label} rechazado: «{str(e)[:90]}»')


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
    print('2. Servidor: run del kernel → «Contrastar con Code_Aster» (job aster.solve en el worker)')

    def wait(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def study(name, geo_props, extra):
        gid = c.post(f'{G}/', json={'name': name, 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'pieza', geo_props)
        mat = add('MATERIAL', 'acero', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3,
                                        'rho': 7850, 'yield_strength': 355e6})
        edges = [(mat, geo, 'CONSTRAINS_MATERIAL')]
        for t, label, props, et in extra:
            edges.append((add(t, label, props), geo, et))
        for s, t, k in edges:
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
        return gid

    def contrast(gid, label):
        rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st = wait(rid)
        r = c.post(f'{V}/{rid}/code_aster')
        if st != 'done' or r.status_code != 202:
            check(False, f'{label}: kernel {st}, code_aster {r.status_code} {r.get_json()}')
            return None, None, None
        cid = r.get_json()['run_id']
        st = wait(cid)
        res = c.get(f'{V}/{cid}/results').get_json()
        if st != 'done':
            check(False, f'{label}: Code_Aster {st} {res.get("error_message")}')
            return None, None, None
        return rid, cid, res['summary']

    st = c.get(f'{V}/code_aster/status').get_json()
    check(st.get('available'), f'/code_aster/status: {st}')
    beam_g = {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 16, 'element_order': 2}
    fixed = ('BC', 'empotrado', {'bc_type': 'fixed'}, 'CONSTRAINS_BC')
    try:
        tip = {'load_type': 'force', 'magnitude': 1000, 'unit': 'N', 'dir_x': 0, 'dir_y': 0.3, 'dir_z': -1}
        gid = study('HITO Code_Aster viga', beam_g, [fixed, ('LOAD', 'punta', tip, 'APPLIED_TO')])
        rid, cid, s = contrast(gid, 'viga estática')
        if cid:
            k = s['contrast']
            check(k['rel_du'] < EXACT and abs(k['rel_peak_vm']) < EXACT,
                  f'viga T10 estática por la cola: |u| {k["max_u_kernel_m"] * 1e3:.6f} mm (kernel) vs '
                  f'{k["max_u_aster_m"] * 1e3:.6f} (Code_Aster), |Δu|/|u| {k["rel_du"]:.1e}, σvM pico '
                  f'{k["rel_peak_vm"]:+.1e}, Code_Aster {s["code_aster"]["version"]} {s["code_aster"]["wall_s"]:.1f} s '
                  f'({s["code_aster"]["command"]})')
            sf = c.get(f'{V}/{cid}/surface?against={rid}')
            n = struct.unpack('<I', sf.data[:4])[0]
            cmp_ = json.loads(sf.data[4:4 + n]).get('compare') or {}
            check(sf.status_code == 200 and cmp_.get('mode') == 'exact',
                  f'/surface?against= modo {cmp_.get("mode")}, |Δσ| máx {cmp_.get("max_abs_d_vm_mpa", 0):.2e} MPa')
            runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
            ar = next(r for r in runs if r['run_id'] == cid)
            check(ar['purpose'] == 'aster' and ar.get('parent_run_id') == rid,
                  'el run de Code_Aster cuelga del run del kernel (purpose aster)')
            ad = c.post(f'{V}/{cid}/code_aster')
            check(ad.status_code == 422, f'contrastar un run «aster» → {ad.status_code}')
        gid = study('HITO Code_Aster viga modal', beam_g, [fixed, ('ANALYSIS', 'modal', {
            'analysis_type': 'modal', 'n_modes': 6}, 'DEPENDS_ON')])
        rid, cid, s = contrast(gid, 'viga modal')
        if cid:
            k = s['contrast']
            check(k['max_rel_f'] < EXACT and k['min_mac'] > 1 - 1e-9,
                  f'viga modal por la cola: f1 {k["modes"][0]["f_kernel_hz"]:.4f} Hz, Δf máx {k["max_rel_f"]:.1e}, '
                  f'MAC mín {k["min_mac"]:.9f}')
        spring = {'connector_type': 'spring', 'face_set': 'tip', 'to_ground': True, 'kz': 100, 'k_unit': 'N/mm'}
        extra = [fixed, ('CONNECTOR', 'muelle', spring, 'APPLIED_TO'), ('LOAD', 'punta', tip, 'APPLIED_TO')]
        gid = study('HITO Code_Aster muelle', beam_g, extra)
        rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        if wait(rid) == 'done':
            r = c.post(f'{V}/{rid}/code_aster')
            check(r.status_code == 422 and r.get_json().get('kind') == 'code_aster_unsupported',
                  f'estudio con un muelle → {r.status_code} {r.get_json().get("kind")}: '
                  f'«{(r.get_json().get("error") or "")[:80]}»')
        else:
            check(False, 'estudio con un muelle: el run del kernel no terminó')
    finally:
        for gid in created:
            c.delete(f'{G}/{gid}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    t0 = time.perf_counter()
    if not a.server_only:
        local(a.keep)
    if not a.no_server:
        server()
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if OK else 'HITO FALLA')
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
