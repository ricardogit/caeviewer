"""Hito FASE 11.11 — CalculiX as a solver run from the job queue: automatic kernel ↔ CalculiX contrast.

1. Adapter without DB: the deck of the exporter → ccx (local or Docker image caeviewer-ccx) → .frd → kernel-format
   result, contrasted with the kernel solve of the same spec (static: beam T10 with force + pressure + gravity, T4,
   rigid coupling with a remote force, springs between rigid references, distributing coupling, mortar tie; modal:
   cantilever 6 modes, MAC on clusters of repeated frequencies). A bolted model is refused (CalculiX cannot reproduce
   B31 bolts).
2. Server (app in process + worker on default,solve): graph beam study static + modal → «Contrastar con CalculiX»
   (POST /solver/<run>/calculix → job ccx.solve) → contrast in the ccx run summary, /surface?against= in mode exact
   (same mesh hash), adaptive run → 422; CAD plate with a hole (sample geometry, Gmsh in the worker) → same.

    python validate_ccx_adapter.py [--no-server] [--no-cad] [--keep]
"""
from __future__ import annotations

import argparse
import logging
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

OK = True
FRD_DIGITS = 5e-6       # the .frd prints 6 significant digits (1.30272E+07)


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f'   {"✓" if cond else "✗"} {msg}')


class _KRD:
    """Minimal kernel-run stand-in for build_result (u, vm, modal shapes in memory)."""
    def __init__(self, res):
        self.u = np.asarray(res['displacement']).reshape(-1, 3)
        self.vm = np.asarray(res['von_mises_nodal'])
        self.dynamic = None
        dyn = res.get('dynamic')
        if dyn:
            self.dynamic = {'values': list(dyn['values'])}
            self.shapes = [np.asarray(d) for d in dyn['displacement']]


def local(keep):
    from validate_calculix import cases
    from validate_export import assembly_cases, beam
    from app.design.services.ccx import frd, service as ccx
    from app.design.services.fem.kernel import FEMKernel
    print('1. Adaptador: mazo de la exportación → ccx → .frd → campos, contraste con el kernel')
    sel = [c for c in cases() if not c[0].startswith(('rígido: desplazamiento', 'rígido sobre', 'distribuido: momento'))]
    for name, spec, tol in sel[:7]:
        k = FEMKernel()
        res = k.solve_sync(spec)
        mesh, _ = k._build_mesh(spec)
        work = tempfile.mkdtemp(prefix='ccxh_')
        try:
            info = ccx.run_ccx(ccx.deck_for(mesh, spec, name), work)
            out = ccx.build_result(mesh, frd.read(info['frd']), _KRD(res), spec, info)
        finally:
            if not keep:
                shutil.rmtree(work, ignore_errors=True)
        c = out['summary']['contrast']
        tol = max(tol, FRD_DIGITS)
        check(c['rel_du'] <= tol, f'{name}: |Δu|/|u| {c["rel_du"]:.1e} (tol. {tol:.0e}), σvM pico '
              f'{c["rel_peak_vm"]:+.1e}, ccx {info["wall_s"]:.1f} s')
    # modal: repeated frequencies of the square beam → MAC on the cluster
    spec = dict(beam(n=16), analysis={'type': 'modal', 'n_modes': 6}, loads=[])
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    krd = _KRD(res)
    work = tempfile.mkdtemp(prefix='ccxh_')
    try:
        info = ccx.run_ccx(ccx.deck_for(mesh, spec, 'modal'), work)
        r = frd.read(info['frd'])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out = ccx.build_result(mesh, r, None, spec, info)
    fk, fc = krd.dynamic['values'], out['dynamic']['values']
    rel = max(abs(b / a - 1) for a, b in zip(fk, fc))
    macs = []
    for i, psi in enumerate(out['dynamic']['displacement']):
        cl = [j for j in range(len(fk)) if abs(fk[j] / fk[i] - 1) < ccx.CLUSTER_TOL]
        macs.append(ccx.subspace_mac(psi, [krd.shapes[j] for j in cl]))
    check(rel < 1e-5 and min(macs) > 0.9999,
          f'modal 6 modos: f {fk[0]:.4f} / {fk[2]:.3f} / {fk[4]:.2f} Hz, Δf máx {rel:.1e}, MAC mín {min(macs):.6f}')
    vm_ok = all(np.isfinite(v).all() and v.max() > 0 for v in out['dynamic']['von_mises'])
    check(vm_ok, 'tensiones modales de CalculiX (*EL FILE S) en todos los modos')
    bolt = next(s for n, s in assembly_cases() if 'tornillo' in n)
    mesh, _ = FEMKernel()._build_mesh(bolt)
    try:
        ccx.deck_for(mesh, bolt, 'bolt')
        check(False, 'modelo con tornillo rechazado')
    except ccx.CCXError as e:
        check('tornillo' in str(e).lower() or 'b31' in str(e).lower(), f'tornillo rechazado: «{str(e)[:90]}…»')


def server(cad):
    from app import create_app
    from app.extensions import db
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    created, geos = [], []
    print('2. Servidor: run del kernel → «Contrastar con CalculiX» (job ccx.solve en el worker)')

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
        r = c.post(f'{V}/{rid}/calculix')
        if st != 'done' or r.status_code != 202:
            check(False, f'{label}: kernel {st}, calculix {r.status_code} {r.get_json()}')
            return None, None
        cid = r.get_json()['run_id']
        st = wait(cid)
        res = c.get(f'{V}/{cid}/results').get_json()
        if st != 'done':
            check(False, f'{label}: ccx {st} {res.get("error_message")}')
            return None, None
        return rid, cid, res['summary']

    beam = {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 16, 'element_order': 2}
    fixed = ('BC', 'empotrado', {'bc_type': 'fixed'}, 'CONSTRAINS_BC')
    try:
        gid = study('HITO 11.11 viga', beam, [fixed, ('LOAD', 'punta', {'load_type': 'force', 'magnitude': 1000,
                                              'unit': 'N', 'dir_x': 0, 'dir_y': 0.3, 'dir_z': -1}, 'APPLIED_TO')])
        rid, cid, s = contrast(gid, 'viga estática')
        if cid:
            k = s['contrast']
            check(k['rel_du'] < 1e-5 and abs(k['rel_peak_vm']) < 1e-4,
                  f'viga T10 estática por la cola: |u| {k["max_u_kernel_m"] * 1e3:.5f} mm (kernel) vs '
                  f'{k["max_u_ccx_m"] * 1e3:.5f} (ccx), |Δu|/|u| {k["rel_du"]:.1e}, σvM pico {k["rel_peak_vm"]:+.1e}, '
                  f'ccx {s["calculix"]["version"]} {s["calculix"]["wall_s"]:.1f} s ({s["calculix"]["command"]})')
            sf = c.get(f'{V}/{cid}/surface?against={rid}')
            import json
            import struct
            n = struct.unpack('<I', sf.data[:4])[0]
            hdr = json.loads(sf.data[4:4 + n])
            cmp_ = hdr.get('compare') or {}
            check(sf.status_code == 200 and cmp_.get('mode') == 'exact',
                  f'/surface?against= modo {cmp_.get("mode")}, |Δσ| máx {cmp_.get("max_abs_d_vm_mpa", 0):.2e} MPa')
            runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
            ccxr = next(r for r in runs if r['run_id'] == cid)
            check(ccxr['purpose'] == 'ccx' and ccxr.get('parent_run_id') == rid,
                  'el run de CalculiX cuelga del run del kernel (purpose ccx)')
            ad = c.post(f'{V}/{cid}/calculix')
            check(ad.status_code == 422, f'contrastar un run «ccx» → {ad.status_code}')
        gid = study('HITO 11.11 viga modal', beam, [fixed, ('ANALYSIS', 'modal', {'analysis_type': 'modal',
                                                                                   'n_modes': 6}, 'DEPENDS_ON')])
        rid, cid, s = contrast(gid, 'viga modal')
        if cid:
            k = s['contrast']
            check(k['max_rel_f'] < 1e-5 and k['min_mac'] > 0.9999,
                  f'viga modal por la cola: f1 {k["modes"][0]["f_kernel_hz"]:.4f} Hz, Δf máx {k["max_rel_f"]:.1e}, '
                  f'MAC mín {k["min_mac"]:.6f} (grupos de frecuencias repetidas)')
        if cad:
            from app.design.services.templates import samples
            tmp = Path(tempfile.mkdtemp(prefix='ccxcad_'))
            with app.app_context():
                g = samples.register(samples.build_plate(tmp / 'p.brep', 200, 60, 10, [(100, 30, 20)]),
                                     'HITO 11.11 placa')
                geos.append(g.id)
                fx = samples.face_id(g.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0]) < 1e-6)
                ld = samples.face_id(g.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0] - 200) < 1e-6)
                gid_geo = str(g.id)
            gid = study('HITO 11.11 placa', {'geometry_id': gid_geo, 'mesh_size_mm': 5, 'element_order': 2},
                        [('BC', 'empotrado', {'bc_type': 'fixed', 'entity_ids': fx}, 'CONSTRAINS_BC'),
                         ('LOAD', 'tracción', {'load_type': 'force', 'magnitude': 20, 'unit': 'kN', 'dir_x': 1,
                                               'dir_y': 0, 'dir_z': 0, 'entity_ids': ld}, 'APPLIED_TO')])
            rid, cid, s = contrast(gid, 'placa CAD')
            if cid:
                k = s['contrast']
                check(k['rel_du'] < 1e-5 and abs(k['rel_peak_vm']) < 1e-3,
                      f'placa CAD con agujero (T10, {s["n_elements"]} tet): σvM pico {k["peak_vm_kernel_pa"] / 1e6:.2f} '
                      f'vs {k["peak_vm_ccx_pa"] / 1e6:.2f} MPa ({k["rel_peak_vm"]:+.1e}), |Δu|/|u| {k["rel_du"]:.1e}')
            shutil.rmtree(tmp, ignore_errors=True)
    finally:
        for gid in created:
            c.delete(f'{G}/{gid}', query_string={'cascade': 1})
        if geos:
            with app.app_context():
                from app.geometry.models import Geometry
                for gidd in geos:
                    g = db.session.get(Geometry, gidd)
                    if g is not None:
                        shutil.rmtree(Path(app.config['DATA_DIR']) / 'meshes' / str(g.id), ignore_errors=True)
                        db.session.delete(g)
                db.session.commit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--no-cad', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    t0 = time.perf_counter()
    local(a.keep)
    if not a.no_server:
        server(not a.no_cad)
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if OK else 'HITO FALLA')
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
