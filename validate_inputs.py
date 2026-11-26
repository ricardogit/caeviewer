"""Hito FASE 11.15 — unified input validation.

    python validate_inputs.py [--server http://127.0.0.1:8080]

1. Node schema: every invalid value of every field of every variant (wrong type, out of range, unknown enum, null
   vector, …), every missing required field and every broken cross rule is rejected on exactly that field; the
   parity fixture the frontend evaluates (utils/inputRules.test.js) is current.
2. Workflow matrix: every rule fires on its study, and the rule mirrors a real failure — the downstream tool
   (kernel, SIMP, POD builder, export) given the same study raises; the compatible study passes every tool's rule.
3. --server: every generated invalid node → 422 ``input_schema`` naming the field; studies that break a workflow
   rule → 422 with the matrix kind at the endpoint, and no job is enqueued.
"""
import argparse
import json
import sys
import time

import numpy as np

from app.design.services.fem.mesh import FEMMesh
from app.design.services.inputs import compat, fixture, schema

FAILS = []


def check(ok, msg):
    print(('  OK   ' if ok else '  FAIL ') + msg)
    if not ok:
        FAILS.append(msg)


# ── 1. schema ────────────────────────────────────────────────────────────────

def section_schema():
    print('── 1. Esquema por nodo ────────────────────────────────────────────────')
    gen = fixture.generated()
    per = {}
    bad = []
    for t, p, m, k in gen:
        keys = [e['key'] for e in schema.validate(t, p, m)]
        ok = (k in keys) if m == 'complete' else keys == [k]
        per.setdefault(t, [0, 0])[0 if ok else 1] += 1
        if not ok:
            bad.append((t, p, m, k, keys))
    for t, (ok, ko) in per.items():
        check(ko == 0, f'{t:<12} {ok} valores inválidos rechazados en su campo')
    for b in bad[:5]:
        print('       ', b)
    with open(fixture.PATH, encoding='utf-8') as f:
        current = json.load(f) == json.loads(json.dumps(fixture.build()))
    check(current, f'fixture de paridad con el frontend al día ({len(fixture.build()["cases"])} casos)')
    return gen


# ── 2. compatibility matrix vs the real tools ────────────────────────────────

E, NU, RHO = 210e9, 0.3, 7850.0


def beam_spec(order=2, **kw):
    m = FEMMesh.generate_grid(np.linspace(0, .2, 9), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=order)
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()},
         'mesh_params': {'order': order}, 'physics': ['structural'],
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO},
         'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'x1', 'force': [0, 0, -100.0]}], 'tier': 2}
    s.update(kw)
    return s


def _raises(fn):
    try:
        fn()
    except Exception as e:                                         # noqa: BLE001 - any failure counts
        return f'{type(e).__name__}: {str(e)[:90]}'
    return None


def kernel(spec):
    from app.design.services.fem.kernel import FEMKernel
    return lambda: FEMKernel().solve_sync(spec)


def simp(spec):
    def go():
        from app.design.services.fem.constitutive import build_material
        from app.design.services.fem.kernel import FEMKernel
        from app.design.services.topology.simp import SIMPOptimizer
        mesh, _ = FEMKernel()._build_mesh(spec)
        SIMPOptimizer(mesh, build_material(spec['material']).get_D_matrix(), spec['loads'], spec['bcs'],
                      {'max_iter': 1})
    return go


def pod(spec):
    def go():
        from app.design.services.fem.kernel import FEMKernel
        from app.design.services.rom.pod import PODROMBuilder
        mesh, _ = FEMKernel()._build_mesh(spec)
        b = PODROMBuilder(mesh, spec, {'E': [1e11, 3e11]}, {'n_snapshots': 2, 'n_validation': 0})
        b._setup()
    return go


def export(spec):
    from app.design.services.fem.export_deck import check_spec
    return lambda: check_spec(spec)


def section_compat():
    print('── 2. Matriz de compatibilidad = errores reales de cada herramienta ───')
    base = beam_spec()
    m = compat.matrix(base)
    check(all(m[w]['ok'] for w in ('run', 'adaptive', 'topology', 'rom', 'uncertainty', 'export')),
          'viga estática isótropa: compatible con Simular, h-Refinar, topología, ROM, incertidumbre, exportar')
    for name, fn in (('kernel', kernel(base)), ('SIMP', simp(base)), ('POD', pod(base)), ('export', export(base))):
        err = _raises(fn)
        check(err is None, f'… y {name} la acepta' + (f' ({err})' if err else ''))

    pres = beam_spec(bcs=base['bcs'] + [{'face_set': 'x1', 'dofs': [2], 'values': [1e-4]}], loads=[])
    pres['loads'] = [{'face_set': 'x1', 'force': [0, 100.0, 0]}]
    grav = beam_spec(loads=[{'gravity': [0, 0, -9.81]}])
    fluid = beam_spec(order=1, material={'type': 'newtonian_fluid', 'mu': 1e-3, 'rho': 1000}, physics=['fluid'],
                      bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0.01, 0, 0]}], loads=[])
    dyn_thermal = beam_spec(analysis={'type': 'modal', 'n_modes': 3}, physics=['structural', 'thermal'],
                            material={'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO,
                                      'k': 50, 'alpha': 1.2e-5, 'T_ref': 20},
                            bcs=base['bcs'] + [{'face_set': 'x0', 'temperature': 20}],
                            loads=[{'face_set': 'x1', 'heat_flux': 1e3}])
    dyn_plastic = beam_spec(analysis={'type': 'modal', 'n_modes': 3},
                            material={'type': 'elastoplastic_vonmises', 'E': E, 'nu': NU, 'rho': RHO,
                                      'sigma_y': 250e6, 'hardening': {'type': 'perfect'}})
    dyn_rho = beam_spec(analysis={'type': 'modal', 'n_modes': 3},
                        material={'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 0.0})
    timed = beam_spec(time={'t_end': 1, 'n_steps': 2})
    ortho = beam_spec(material={'type': 'linear_elastic_orthotropic', 'rho': RHO, 'E1': 1e11, 'E2': 1e10, 'E3': 1e10,
                                'G12': 5e9, 'G13': 5e9, 'G23': 4e9, 'nu12': 0.3, 'nu13': 0.3, 'nu23': 0.4})
    cases = [  # (label, spec, workflow, kind, downstream that must fail)
        ('desplazamiento prescrito → topología', pres, 'topology', 'prescribed_unsupported', simp(pres)),
        ('desplazamiento prescrito → ROM', pres, 'rom', 'prescribed_unsupported', pod(pres)),
        ('gravedad → topología', grav, 'topology', 'body_load_unsupported', simp(grav)),
        ('sin cargas → topología', beam_spec(loads=[]), 'topology', 'loads_missing', simp(beam_spec(loads=[]))),
        ('fluido en T4 → Simular', fluid, 'run', 'element_order', kernel(fluid)),
        ('modal + térmica → Simular', dyn_thermal, 'run', 'dynamic_unsupported', kernel(dyn_thermal)),
        ('modal + J2 → Simular', dyn_plastic, 'run', 'dynamic_unsupported', kernel(dyn_plastic)),
        ('modal con ρ = 0 → Simular', dyn_rho, 'run', 'density_missing', kernel(dyn_rho)),
        ('transitorio → exportar', timed, 'export', 'export_unsupported', export(timed)),
        ('ortótropo → ROM', ortho, 'rom', 'anisotropic_unsupported', pod(ortho)),
    ]
    for label, spec, wf, kind, downstream in cases:
        kinds = [r['kind'] for r in compat.check(spec, wf)]
        err = _raises(downstream)
        check(kind in kinds and err is not None,
              f'{label}: matriz «{kind}»' + (f'; la herramienta también falla ({err})' if err else
                                             '; ¡la herramienta NO falla: regla demasiado estricta!'))
    # rules against a silently wrong model: the tool would run, ignoring part of the study
    j2 = {**dyn_plastic, 'analysis': None}
    err = _raises(simp(j2))
    check('nonlinear_unsupported' in [r['kind'] for r in compat.check(j2, 'topology')] and err is None,
          'J2 → topología: matriz «nonlinear_unsupported»; SIMP correría con la D elástica e ignoraría la '
          'plasticidad (resultado silenciosamente incorrecto)')
    # rules that keep their tool working: the plain run accepts what the tools refuse
    for label, spec in (('prescrito', pres), ('gravedad', grav), ('ortótropo', ortho)):
        err = _raises(kernel(spec))
        check(not compat.check(spec, 'run') and err is None, f'{label}: Simular sigue disponible y resuelve')


# ── 3. server ────────────────────────────────────────────────────────────────

def section_server(S, gen):
    import requests
    print('── 3. Servidor: guardia en la API y en la cola ────────────────────────')
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    sch = requests.get(f'{G}/input-schema').json()
    check(sch.get('nodes', {}).keys() == schema.SCHEMA.keys(), f'/input-schema sirve {len(sch["nodes"])} tipos de nodo')
    gid = requests.post(f'{G}/', json={'name': 'HITO 11.15 entradas', 'tier': 1}).json()['id']
    try:
        t0 = time.perf_counter()
        wrong = []
        sess = requests.Session()
        for t, p, m, k in gen:
            if m != 'save':
                continue
            r = sess.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': 'x', 'properties': p})
            d = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
            if r.status_code != 422 or d.get('kind') != 'input_schema' or k not in [f['key'] for f in d.get('fields', [])]:
                wrong.append((t, p, r.status_code))
        n = sum(1 for g in gen if g[2] == 'save')
        check(not wrong, f'{n} nodos inválidos → 422 input_schema con su campo ({time.perf_counter() - t0:.1f} s)')
        for w in wrong[:5]:
            print('       ', w)
        nodes = requests.get(f'{G}/{gid}').json().get('nodes', [])
        check(not nodes, 'ninguno se guardó')

        def add(t, label, props):
            r = requests.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            return r.json()['node_id']
        add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 4,
                                 'element_order': 2})
        mat = add('MATERIAL', 'Acero', {'E': E, 'nu': NU, 'rho': RHO})
        add('BC', 'Empotre', {'bc_type': 'fixed', 'face_set': 'fixed'})
        add('LOAD', 'Peso', {'load_type': 'gravity'})
        jobs0 = requests.get(f'{S}/api/jobs', params={'limit': 1}).json()
        p = requests.get(f'{V}/{gid}/preflight').json()
        w = p.get('workflows') or {}
        check(w.get('topology', {}).get('ok') is False and w.get('run', {}).get('ok'),
              'preflight: topología no disponible (gravedad), Simular sí')
        r = requests.post(f'{S}/api/design/topology/{gid}/run-simp', json={})
        check(r.status_code == 422 and r.json().get('kind') == 'body_load_unsupported',
              f'topología → {r.status_code} {r.json().get("kind")}')
        r = requests.put(f'{G}/{gid}/nodes/{mat}', json={'properties': {'E': E, 'nu': NU, 'rho': RHO,
                                                                        'model_type': 'newtonian_fluid'}})
        check(r.status_code == 200, 'material cambiado a fluido (se guarda: μ se pide al simular)')
        r = requests.post(f'{V}/{gid}/run', json={})
        check(r.status_code == 422 and r.json().get('kind') == 'input_schema' and 'μ' in r.json().get('error', ''),
              f'Simular sin μ → {r.status_code} {r.json().get("error", "")[:70]}')
        r = requests.post(f'{V}/{gid}/run-adaptive', json={})
        check(r.status_code == 422, f'h-Refinar → {r.status_code} {r.json().get("kind")}')
        jobs1 = requests.get(f'{S}/api/jobs', params={'limit': 1}).json()
        check(json.dumps(jobs0) == json.dumps(jobs1), 'ningún trabajo encolado')
    finally:
        requests.delete(f'{G}/{gid}', params={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    a = ap.parse_args()
    gen = section_schema()
    section_compat()
    if a.server:
        section_server(a.server.rstrip('/'), gen)
    print('HITO OK' if not FAILS else f'HITO FALLA: {len(FAILS)}')
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    main()
