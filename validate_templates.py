"""Hito FASE 11.10 — study templates, face mapping onto other parts, batches and the Python SDK.

  1. Face mapping (DB-free, Gmsh plates): a family of 6 plates with a hole (length 150…400 mm, width, thickness, hole
     diameter and position changed, face order of each part different) — the 4 slots of the template (clamped end,
     loaded end, hole, top face) land on the right faces of every part; a part with two holes placed symmetrically
     about the source hole is flagged ambiguous; a part without the hole has a low confidence.
  2. Batch through the job queue (app in process + worker on the dev DB): template of a CAD study (T10 plate in
     tension, force as parameter) → batch over 4 plates with different forces → every run = a study built by hand on
     that part with its own faces, **bit for bit** (result hash); elongation vs the 1-D estimate
     F/E ∫dx/A(x) (hole included); the symmetric part → variant «mapping_failed», the others still run; face_map fixes it.
  3. SDK over HTTP (``sdk/caeviewer.py``; the app served on a free local port, or ``--server``): study built with the SDK
     (parametric beam), run + wait, deflection vs Timoshenko; template of it with the length as parameter → batch of 3
     lengths through the SDK → δ ∝ L³ (Timoshenko for each); APIError on an invalid value (422).

    python validate_templates.py [--server http://127.0.0.1:8091] [--keep]
Needs the job worker running (python -m app.jobs.worker --queues default,solve).
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent / 'sdk'))

FAILS = []
E, NU, RHO = 210e9, 0.3, 7850.0


def check(ok, msg):
    print(('  OK   ' if ok else '  FAIL ') + msg)
    if not ok:
        FAILS.append(msg)


def plate_family():
    # (L, W, T, hole x, hole y, d)
    return [(200, 60, 10, 100, 30, 10), (150, 50, 8, 75, 25, 12), (300, 80, 12, 150, 40, 16),
            (400, 60, 10, 130, 30, 10), (250, 100, 15, 125, 50, 30), (180, 40, 6, 90, 20, 8)]


def section_1(tmp: Path):
    print('── 1. Emparejado de caras entre piezas distintas (sin BD) ──')
    from app.design.services.templates import facematch, samples
    sigs = []
    for k, (L, W, T, x, y, d) in enumerate(plate_family()):
        p = samples.build_plate(tmp / f'f{k}.brep', L, W, T, [(x, y, d)])
        s = samples.signatures(p)
        faces = s['surfaces']
        if k % 2:
            faces = faces[::-1]                    # different face order
        sigs.append((faces, s['bbox'], (L, W, T, x, y, d)))

    def pick(faces, L, W, T):
        def f(pred):
            return [i for i, s in enumerate(faces) if pred(s)]
        return {'fix': f(lambda s: s['surface_type'] == 'plane' and abs(s['centroid'][0]) < 1e-6),
                'load': f(lambda s: s['surface_type'] == 'plane' and abs(s['centroid'][0] - L) < 1e-6),
                'hole': f(lambda s: s['surface_type'] == 'cylinder'),
                'top': f(lambda s: s['surface_type'] == 'plane' and abs(s['centroid'][2] - T) < 1e-6)}
    src, sb, (L0, W0, T0, *_) = sigs[0]
    truth0 = pick(src, L0, W0, T0)
    slots = [{'id': k, 'faces': [src[i] for i in v]} for k, v in truth0.items()]
    worst, all_ok = 1.0, True
    for faces, bb, (L, W, T, *_) in sigs[1:]:
        truth = pick(faces, L, W, T)
        res = facematch.match(slots, sb, faces, bb)
        for r in res:
            all_ok &= r['ok'] and r['targets'] == truth[r['id']]
            worst = min(worst, r['confidence'])
    check(all_ok, f'5 piezas (L 150…400 mm, agujero Ø 8…30, otro orden de caras): extremo fijo, extremo cargado, '
                  f'agujero y cara superior en su sitio; confianza mínima {worst * 100:.0f} %')
    p = samples.build_plate(tmp / 'sym.brep', 200, 60, 10, [(80, 30, 10), (120, 30, 10)])
    s = samples.signatures(p)
    r = facematch.match([slots[2]], sb, s['surfaces'], s['bbox'])[0]
    check(r['ambiguous'] and not r['ok'], 'dos agujeros simétricos respecto al de origen → grupo «agujero» ambiguo '
                                          '(no se asigna)')
    p = samples.build_plate(tmp / 'plain.brep', 200, 60, 10, [])
    s = samples.signatures(p)
    r = facematch.match([slots[2]], sb, s['surfaces'], s['bbox'])[0]
    check(not r['ok'] and r['confidence'] < facematch.MIN_CONFIDENCE,
          f'pieza sin agujero → confianza {r["confidence"] * 100:.0f} % < {facematch.MIN_CONFIDENCE * 100:.0f} %')


def delta_1d(F, L, W, T, x, d, n=20000):
    r = d / 2
    xs = np.linspace(0, L, n + 1)
    w = np.full_like(xs, float(W))
    inside = np.abs(xs - x) < r
    w[inside] = W - 2 * np.sqrt(r * r - (xs[inside] - x) ** 2)
    a = w * T * 1e-6
    return F / E * float(np.trapz(1.0 / a, xs * 1e-3))


def wait_runs(app, run_ids, timeout=900):
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    t0 = time.time()
    while time.time() - t0 < timeout:
        db.session.expire_all()
        st = [db.session.get(SimulationRun, r).status for r in run_ids]
        if all(s in ('done', 'failed', 'cancelled') for s in st):
            return st
        time.sleep(1.0)
    raise TimeoutError('runs not finished (is the worker running?)')


def section_2(app, tmp: Path, keep: bool):
    print('── 2. Lote por la cola: plantilla CAD sobre 4 piezas = estudios hechos a mano, bit a bit ──')
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services.templates import samples
    c = app.test_client()
    G = '/api/design/graph'
    T = '/api/design/templates'
    fam = [(200, 60, 10, 100, 30, 10), (300, 80, 12, 150, 40, 16), (150, 50, 8, 60, 25, 12), (400, 60, 10, 130, 30, 10)]
    forces = [10.0, 20.0, 5.0, 15.0]
    created = []
    with app.app_context():
        geos = [samples.register(samples.build_plate(tmp / f'b{k}.brep', L, W, Tt, [(x, y, d)]), f'HITO 11.10 placa {k}')
                for k, (L, W, Tt, x, y, d) in enumerate(fam)]
        sym = samples.register(samples.build_plate(tmp / 'bsym.brep', 200, 60, 10, [(80, 30, 10), (120, 30, 10)]),
                               'HITO 11.10 dos agujeros')
        gids = [str(g.id) for g in geos]

        def faces(g, L):
            fx = samples.face_id(g.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0]) < 1e-6)
            ld = samples.face_id(g.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0] - L) < 1e-6)
            hl = samples.face_id(g.id, lambda e: e.surface_type == 'cylinder')
            return fx, ld, hl
        fset = [faces(g, f[0]) for g, f in zip(geos, fam)]
        sym_holes = samples.face_id(sym.id, lambda e: e.surface_type == 'cylinder')
        sym_id = str(sym.id)

    def study(name, geo_id, fx, ld, hl, F):
        gid = c.post(f'{G}/', json={'name': name, 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'placa', {'geometry_id': geo_id, 'mesh_size_mm': 8, 'element_order': 2})
        mat = add('MATERIAL', 'acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO,
                                        'yield_strength': 355e6})
        bc = add('BC', 'empotrado', {'bc_type': 'fixed', 'entity_ids': fx})
        ldn = add('LOAD', 'tracción', {'load_type': 'force', 'magnitude': F, 'unit': 'kN', 'dir_x': 1, 'dir_y': 0,
                                       'dir_z': 0, 'entity_ids': ld})
        hn = add('LOAD', 'presión agujero', {'load_type': 'pressure', 'magnitude': 0.0, 'unit': 'MPa',
                                             'entity_ids': hl})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ldn, geo, 'APPLIED_TO'),
                        (hn, geo, 'APPLIED_TO')):
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
        return gid, ldn

    try:
        src, ld_node = study('HITO 11.10 placa (origen)', gids[0], *fset[0], forces[0])
        t = c.post(f'{T}/', json={'graph_id': src, 'name': 'HITO 11.10 placa a tracción',
                                  'parameters': [{'id': f'{ld_node}:magnitude', 'range': [1, 50]}]}).get_json()
        check(t.get('kind') == 'cad' and len(t['slots']) == 3 and t['parameters'][0]['id'] == 'n3:magnitude',
              f"plantilla: {t.get('n_nodes')} nodos, 3 grupos de caras, parámetro «{t['parameters'][0]['label']}»")
        pid = t['parameters'][0]['id']
        items = [{'label': f'placa {k} · {F:g} kN', 'geometry_id': g, 'values': {pid: F}}
                 for k, (g, F) in enumerate(zip(gids, forces))]
        items.append({'label': 'dos agujeros', 'geometry_id': sym_id})
        t0 = time.perf_counter()
        b = c.post(f"{T}/{t['id']}/batch", json={'name': 'HITO 11.10 lote', 'items': items}).get_json()
        st = [i['status'] for i in b['items']]
        if st[:4] != ['queued'] * 4:
            print('   ', [(i['status'], i.get('error')) for i in b['items']])
        check(st == ['queued'] * 4 + ['mapping_failed'],
              f'lote de 5 variantes: 4 en cola, la pieza simétrica «{STATUS(st[-1])}» (no bloquea a las demás)')
        hand = [study(f'HITO 11.10 a mano {k}', g, *fs, F)[0] for k, (g, fs, F) in enumerate(zip(gids, fset, forces))]
        hand_runs = []
        for gid in hand:
            r = c.post(f'/api/design/solver/{gid}/run', json={})
            assert r.status_code == 202, r.get_json()
            hand_runs.append(r.get_json()['run_id'])
        with app.app_context():
            wait_runs(app, [i['run_id'] for i in b['items'][:4]] + hand_runs)
        b = c.get(f"{T}/batches/{b['id']}").get_json()
        wall = time.perf_counter() - t0
        check(b['status'] == 'done' and all(i['status'] == 'done' for i in b['items'][:4]),
              f'4 runs terminados ({wall:.0f} s con los 4 de referencia)')
        with app.app_context():
            same = []
            for it, hr in zip(b['items'][:4], hand_runs):
                ra = db.session.get(SimulationRun, it['run_id'])
                rb = db.session.get(SimulationRun, hr)
                same.append(ra.result_hash == rb.result_hash and ra.mesh_hash == rb.mesh_hash and ra.hash == rb.hash)
        check(all(same), 'cada variante = el estudio hecho a mano en esa pieza: mismo hash de entrada, de malla y de '
                         'resultado (bit a bit)')
        errs = []
        for it, (L, W, Tt, x, y, d), F in zip(b['items'][:4], fam, forces):
            ref = delta_1d(F * 1e3, L, W, Tt, x, d) * 1e3
            errs.append(it['metrics']['max_u_mm'] / ref - 1)
        check(all(abs(e) < 0.05 for e in errs),
              'alargamiento vs F/E ∫dx/A(x): ' + ', '.join(f'{e * 100:+.2f} %' for e in errs)
              + ' (empotramiento: restricción de Poisson)')
        masses = [i['metrics']['mass_kg'] for i in b['items'][:4]]
        vol = [(L * W * Tt - math.pi * d * d / 4 * Tt) * 1e-9 * RHO for L, W, Tt, x, y, d in fam]
        check(all(abs(m / v - 1) < 2e-3 for m, v in zip(masses, vol)),
              'masa = ρ (L·W·T − π d²/4·T): ' + ', '.join(f'{(m / v - 1) * 100:+.3f} %' for m, v in zip(masses, vol)))
        r = c.post(f"{T}/{t['id']}/instantiate", json={'geometry_id': sym_id})
        r2 = c.post(f"{T}/{t['id']}/instantiate", json={'geometry_id': sym_id, 'name': 'HITO 11.10 elegida',
                                                        'face_map': {'n4:entity_ids': [sym_holes[0]]}})
        if r2.status_code == 201:
            created.append(r2.get_json()['graph_id'])
        check(r.status_code == 422 and r.get_json().get('match') and r2.status_code == 201,
              f'pieza simétrica: instanciar → {r.status_code} con el informe de caras; con face_map del agujero → '
              f'{r2.status_code}')
        bad = c.post(f"{T}/{t['id']}/instantiate", json={'values': {pid: -5}})
        check(bad.status_code == 422 and 'rango' in bad.get_json()['error'],
              f"fuerza −5 kN fuera del rango declarado [1, 50] kN → {bad.status_code}")
        for i in b['items'][:4]:
            created.append(i['graph_id'])
        if not keep:
            c.delete(f"{T}/{t['id']}")
    finally:
        if not keep:
            for gid in created:
                c.delete(f'{G}/{gid}', query_string={'cascade': 1})
            import shutil
            from app.geometry.models import Geometry
            with app.app_context():
                for g in Geometry.query.filter(Geometry.name.like('HITO 11.10 %')).all():
                    shutil.rmtree(Path(app.config['DATA_DIR']) / 'meshes' / str(g.id), ignore_errors=True)
                    db.session.delete(g)
                db.session.commit()


def STATUS(s):
    return {'mapping_failed': 'caras sin asignar'}.get(s, s)


def section_3(server: str, keep: bool):
    print(f'── 3. SDK Python por HTTP ({server}) ──')
    from caeviewer import APIError, Client
    c = Client(server)
    L, B, H, F = 0.5, 0.025, 0.025, 1000.0
    s = c.create_study('HITO 11.10 SDK ménsula', tier=1)
    created = [s]
    try:
        geo = s.add('GEOMETRY', 'Viga', shape='beam', length_mm=L * 1e3, width_mm=B * 1e3, height_mm=H * 1e3,
                    n_div=20, element_order=2)
        mat = s.add('MATERIAL', 'Acero', model_type='linear_elastic_isotropic', E=E, nu=NU, rho=RHO)
        bc = s.add('BC', 'Empotramiento', bc_type='fixed')
        ld = s.add('LOAD', 'Carga', load_type='force', magnitude=F, unit='N', dir_x=0, dir_y=0, dir_z=-1)
        for a, b, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            s.connect(a, b, k)
        pre = s.preflight()
        t0 = time.perf_counter()
        run = s.run().wait(timeout=600)
        I = B * H ** 3 / 12
        G = E / (2 * (1 + NU))

        def timo(Lx):
            return F * Lx ** 3 / (3 * E * I) + F * Lx / (5 / 6 * G * B * H)
        u = run.summary['max_displacement_mm'] / 1e3
        check(pre['ready'] and abs(u / timo(L) - 1) < 0.01,
              f'estudio con el SDK → run → wait ({time.perf_counter() - t0:.1f} s): flecha {u * 1e3:.4f} mm vs '
              f'Timoshenko {(u / timo(L) - 1) * 100:+.2f} %')
        hs = run.hotspots(n=3)
        hdr, arr = run.surface()
        check(len(hs) >= 1 and arr['xyz'].shape[1] == 3 and len(arr['tris']) > 0,
              f"puntos calientes {len(hs)} (pico {hs[0]['value_pa'] / 1e6:.1f} MPa), superficie {len(arr['xyz']):,} "
              f"nodos / {len(arr['tris']):,} triángulos")
        cand = c.get(f'design/explore/{s.id}/setup')['parameters']
        lp = next(p for p in cand if p['key'] == 'length_mm')
        t = s.save_as_template('HITO 11.10 ménsula', [{'id': lp['id']}])
        Ls = [300.0, 500.0, 700.0]
        bt = t.batch([{'label': f'L {Lx:g}', 'values': {t.parameters[0]['id']: Lx}} for Lx in Ls],
                     name='HITO 11.10 lote SDK').wait(timeout=900)
        rows = bt.table()
        errs = [r['max_u_mm'] / 1e3 / timo(Lx / 1e3) - 1 for r, Lx in zip(rows, Ls)]
        check(t.data['kind'] == 'parametric' and all(r['status'] == 'done' for r in rows)
              and all(abs(e) < 0.01 for e in errs),
              'lote de 3 longitudes por el SDK: flecha vs Timoshenko ' + ', '.join(f'{e * 100:+.2f} %' for e in errs))
        ratio = rows[2]['max_u_mm'] / rows[0]['max_u_mm']
        check(abs(ratio / (timo(0.7) / timo(0.3)) - 1) < 0.01, f'δ(700)/δ(300) = {ratio:.3f} vs Timoshenko '
                                                                 f'{timo(0.7) / timo(0.3):.3f}')
        created += [c.study(i['graph_id']) for i in bt.items if i.get('graph_id')]
        try:
            t.instantiate(values={t.parameters[0]['id']: -1})
            check(False, 'longitud negativa aceptada')
        except APIError as e:
            check(e.status == 422, f'longitud −1 mm → APIError {e.status}: {e.message[:70]}…')
        if not keep:
            t.delete()
    finally:
        if not keep:
            for st in created:
                try:
                    st.delete()
                except Exception:                                    # noqa: BLE001
                    pass


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--server', default=None, help='external server for the SDK section (default: in process)')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    from app import create_app
    app = create_app(os.getenv('FLASK_ENV', 'development'))
    import logging
    for name in ('sqlalchemy.engine', 'sqlalchemy.engine.Engine', 'app'):
        logging.getLogger(name).setLevel(logging.WARNING)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        section_1(tmp)
        section_2(app, tmp, a.keep)
    srv = None
    server = a.server
    if server is None:
        from werkzeug.serving import make_server
        srv = make_server('127.0.0.1', 0, app, threaded=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        server = f'http://127.0.0.1:{srv.server_port}'
    try:
        section_3(server, a.keep)
    finally:
        if srv:
            srv.shutdown()
    print(f'{time.perf_counter() - t0:.0f} s')
    print('HITO OK' if not FAILS else f'HITO: {len(FAILS)} comprobación(es) fallan')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
