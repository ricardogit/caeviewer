"""Hito: REQUIREMENT nodes (post/requirements.py) on a real study through the job queue.

    python validate_requirements.py [--keep]

Cantilever 500 × 25 × 25 mm T10, S355, 1 kN at the tip (Timoshenko δ = 6.1 mm, σ = Mc/I = 192 MPa, mass 2.45 kg):
1. schema: unknown metric / negative limit → 422; a requirement needs no edge (no «desconectado» warning), VERIFIES edge.
2. a requirement does not change the run hash (same inputs before / after adding them).
3. verification matrix vs the run: values = run metrics, margins exact, statuses must / should / test / unverified,
   validation warns about the modal requirement of a static study.
4. targets = strictest of RESULT + requirements: dashboard lights, exploration's suggested constraints.
5. HTML report carries the matrix; versions carry their own requirements (v2 relaxed SF + taller beam → complies;
   v3 modal analysis → f1 verified, warning gone); run of another study → 422.
"""
import argparse
import math
import sys
import time

sys.stdout.reconfigure(encoding='utf-8')
OK = [True]
G, V, P, X = '/api/design/graph', '/api/design/solver', '/api/design/post', '/api/design/explore'


def check(cond, msg):
    OK[0] &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    from app import create_app
    app = create_app()
    c = app.test_client()

    def wait(rid, limit=600):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def run(gid):
        r = c.post(f'{V}/{gid}/run', json={})
        assert r.status_code in (200, 202), r.get_json()
        rid = r.get_json()['run_id']
        assert wait(rid) == 'done', rid
        return rid

    gids = []
    gid = c.post(f'{G}/', json={'name': 'HITO requisitos', 'tier': 1}).get_json()['id']
    gids.append(gid)
    try:
        def add(g, t, label, props):
            r = c.post(f'{G}/{g}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']

        def edge(g, s, t, k):
            return c.post(f'{G}/{g}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code

        geo = add(gid, 'GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25,
                                            'n_div': 16, 'element_order': 2})
        mat = add(gid, 'MATERIAL', 'S355', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3,
                                            'rho': 7850, 'yield_strength': 355e6})
        bc = add(gid, 'BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add(gid, 'LOAD', 'Punta', {'load_type': 'force', 'magnitude': 1, 'unit': 'kN', 'dir_x': 0, 'dir_y': 0,
                                        'dir_z': -1})
        res = add(gid, 'RESULT', 'Objetivos', {'target_max_u_mm': 6.0})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO'),
                        (res, geo, 'DEPENDS_ON')):
            assert edge(gid, s, t, k) == 201
        rid0 = run(gid)

        print('1. Esquema y grafo')
        bad = [c.post(f'{G}/{gid}/nodes', json={'node_type': 'REQUIREMENT', 'label': 'x', 'properties': p}).status_code
               for p in ({'metric': 'coste', 'limit': 1}, {'metric': 'max_u_mm', 'limit': -2})]
        check(bad == [422, 422], f'magnitud desconocida / límite negativo → {bad}')
        R = {}
        R['R-1'] = add(gid, 'REQUIREMENT', 'Flecha', {'req_id': 'R-1', 'statement': 'Flecha de punta ≤ 8 mm',
                                                      'metric': 'max_u_mm', 'limit': 8, 'source': 'cliente'})
        R['R-2'] = add(gid, 'REQUIREMENT', 'Seguridad', {'req_id': 'R-2', 'metric': 'safety_factor', 'limit': 3})
        R['R-3'] = add(gid, 'REQUIREMENT', 'Masa', {'req_id': 'R-3', 'metric': 'mass_kg', 'limit': 2.5,
                                                    'priority': 'should'})
        R['R-4'] = add(gid, 'REQUIREMENT', 'Frecuencia', {'req_id': 'R-4', 'metric': 'f1_hz', 'limit': 50})
        R['R-5'] = add(gid, 'REQUIREMENT', 'Masa pesada', {'req_id': 'R-5', 'metric': 'mass_kg', 'limit': 3,
                                                           'verification': 'test'})
        R['R-6'] = add(gid, 'REQUIREMENT', 'Flecha fina', {'req_id': 'R-6', 'metric': 'max_u_mm', 'limit': 5,
                                                           'priority': 'should'})
        check(edge(gid, res, R['R-1'], 'VERIFIES') == 201 and edge(gid, R['R-6'], R['R-1'], 'REFINES') == 201,
              'aristas VERIFIES (RESULT → requisito) y REFINES (requisito → requisito)')
        val = c.get(f'{G}/{gid}/validate').get_json()
        msgs = [e['message'] for e in val.get('errors', val.get('issues', []))]
        check(not any('desconectados' in m for m in msgs), 'requisitos sin aristas: sin aviso de componentes '
                                                           'desconectados')
        check(any('R-4' in m and 'modal' in m for m in msgs), 'aviso: «R-4 … necesita un nodo ANALYSIS modal»')
        pf = c.get(f'{V}/{gid}/preflight').get_json()
        check(pf.get('ready') and any('R-4' in i['message'] for i in pf['issues']), 'preflight listo, con el aviso')

        print('2. Trazabilidad')
        rid = run(gid)
        runs = {r['run_id']: r for r in c.get(f'{V}/runs', query_string={'graph_id': gid}).get_json()['runs']}
        check(runs[rid]['hash'] == runs[rid0]['hash'], f'hash del run igual con y sin requisitos '
                                                       f'({runs[rid]["hash"][:12]})')

        print('3. Matriz de verificación')
        m = c.get(f'{P}/{gid}/requirements').get_json()
        dash = c.get(f'{P}/{gid}/dashboard').get_json()
        met = dash['versions'][0]['run']
        by = {r['req_id']: r for r in m['requirements']}
        u, sf, mass = met['max_u_mm'], met['safety_factor'], met['mass_kg']
        print(f'   run {m["run_id"][:8]}: |u| {u:.4f} mm, FS {sf:.4f}, masa {mass:.4f} kg')
        want = {'R-1': 'ok', 'R-2': 'fail', 'R-3': 'warn', 'R-4': 'unverified', 'R-5': 'other_method', 'R-6': 'fail'}
        check({k: by[k]['status'] for k in want} == want, 'estados: ' + ', '.join(f'{k} {by[k]["status"]}' for k in want))
        check(math.isclose(by['R-1']['margin'], (8 - u) / 8, rel_tol=1e-12)
              and math.isclose(by['R-2']['margin'], (sf - 3) / 3, rel_tol=1e-12)
              and by['R-1']['value'] == u and by['R-3']['value'] == mass,
              f'márgenes exactos: R-1 {100 * by["R-1"]["margin"]:+.1f} %, R-2 {100 * by["R-2"]["margin"]:+.1f} %, '
              f'R-3 {100 * by["R-3"]["margin"]:+.1f} %')
        check(m['overall'] == 'fail' and 'modal' in (by['R-4'].get('why') or ''),
              f'global «{m["overall"]}» (R-2 obligatorio no cumple); R-4: {by["R-4"].get("why")}')
        check(abs(mass / (7850 * 0.5 * 0.025 ** 2) - 1) < 1e-9 and abs(sf / (355 / 192.0) - 1) < 0.02,
              f'masa = ρV exacta, FS {sf:.3f} vs σy/(Mc/I) {355 / 192:.3f}')

        print('4. Objetivos = el más estricto de RESULT y requisitos')
        tg = dash['targets']
        check(tg.get('target_max_u_mm') == 5 and tg.get('target_min_sf') == 3 and tg.get('target_max_mass_kg') == 2.5,
              f'u ≤ {tg.get("target_max_u_mm")} (RESULT 6, R-1 8, R-6 5), FS ≥ {tg.get("target_min_sf")}, masa ≤ '
              f'{tg.get("target_max_mass_kg")} (R-5 por ensayo no cuenta)')
        lights = dash['versions'][0]['lights']
        check(lights['max_u_mm'] == 'fail' and lights['safety_factor'] == 'fail' and lights['mass_kg'] == 'warn'
              and dash['versions'][0]['overall'] == 'fail' and len(dash['requirements']) == 6,
              f'semáforos del tablero: u {lights["max_u_mm"]}, FS {lights["safety_factor"]}, masa {lights["mass_kg"]}')
        st = c.get(f'{X}/{gid}/setup').get_json()
        sc = {(s['metric'], s['op']): s['value'] for s in st['suggested_constraints']}
        check(sc.get(('max_u_mm', 'le')) == 5 and sc.get(('safety_factor', 'ge')) == 3
              and not any(p['node_type'] == 'REQUIREMENT' for p in st['parameters']),
              f'exploración: restricciones sugeridas {sc}; los límites no son parámetros de diseño')

        print('5. Informe, versiones')
        html = c.get(f'{P}/runs/{rid}/report.html').get_data(as_text=True)
        check('<h2>Requisitos</h2>' in html and 'NO CUMPLE' in html and 'Flecha de punta ≤ 8 mm' in html,
              f'informe HTML con la matriz ({len(html) / 1e3:.0f} kB)')
        v2 = c.post(f'{G}/{gid}/versions', json={'note': 'canto 30 mm, FS 1.5'}).get_json()['id']
        gids.append(v2)
        n2 = {n['data']['label']: {'id': n['id'], **n['data']} for n in c.get(f'{G}/{v2}').get_json()['nodes']}
        assert c.put(f'{G}/{v2}/nodes/{n2["Seguridad"]["id"]}', json={'properties': {
            **n2['Seguridad']['properties'], 'limit': 1.5}}).status_code == 200
        assert c.put(f'{G}/{v2}/nodes/{n2["Viga"]["id"]}', json={'properties': {
            **n2['Viga']['properties'], 'height_mm': 30}}).status_code == 200
        run(v2)
        m2 = c.get(f'{P}/{v2}/requirements').get_json()
        b2 = {r['req_id']: r['status'] for r in m2['requirements']}
        d2 = c.get(f'{P}/{v2}/dashboard').get_json()
        rows = {r['version']: r for r in d2['versions']}
        check(b2['R-2'] == 'ok' and b2['R-6'] == 'ok' and rows[1]['requirements']['R-2']['status'] == 'fail'
              and rows[1]['requirements']['R-2']['limit'] == 3 and rows[2]['requirements']['R-2']['limit'] == 1.5,
              f'v2: R-2 {b2["R-2"]} (FS ≥ 1.5), R-6 {b2["R-6"]}, R-3 {b2["R-3"]} (más masa); en el tablero cada versión '
              'con sus propios requisitos')
        v3 = c.post(f'{G}/{gid}/versions', json={'note': 'modal'}).get_json()['id']
        gids.append(v3)
        n3 = {n['data']['label']: {'id': n['id'], **n['data']} for n in c.get(f'{G}/{v3}').get_json()['nodes']}
        an = add(v3, 'ANALYSIS', 'Modal', {'analysis_type': 'modal', 'n_modes': 4})
        assert edge(v3, an, n3['Viga']['id'], 'DEPENDS_ON') == 201
        assert edge(v3, an, n3['Frecuencia']['id'], 'VERIFIES') == 201
        run(v3)
        m3 = c.get(f'{P}/{v3}/requirements').get_json()
        b3 = {r['req_id']: r for r in m3['requirements']}
        f1 = b3['R-4']['value']
        ref = 3.516 / (2 * math.pi * 0.5 ** 2) * math.sqrt(210e9 * 0.025 ** 4 / 12 / (7850 * 0.025 ** 2))
        msgs3 = [e['message'] for e in c.get(f'{G}/{v3}/validate').get_json().get('errors', [])]
        check(b3['R-4']['status'] == 'ok' and abs(f1 / ref - 1) < 0.02 and not any('R-4' in x for x in msgs3)
              and b3['R-1']['status'] == 'unverified',
              f'v3 modal: R-4 f1 = {f1:.2f} Hz vs Euler–Bernoulli {ref:.2f} Hz → {b3["R-4"]["status"]}, aviso '
              f'desaparece; R-1 sin verificar (los modos no dan flecha)')
        x = c.get(f'{P}/{gid}/requirements', query_string={'run_id': m3['run_id']})
        check(x.status_code == 422, f'matriz de un estudio con el run de otro → {x.status_code}')
    finally:
        if not a.keep:
            for g in reversed(gids):
                c.delete(f'{G}/{g}', query_string={'cascade': 1})
    print(f'{"HITO OK" if OK[0] else "HITO FALLA"} ({time.perf_counter() - t0:.0f} s)')
    sys.exit(0 if OK[0] else 1)


if __name__ == '__main__':
    main()
