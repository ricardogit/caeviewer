"""Hito: export of linear static studies to Abaqus / CalculiX (.inp) and Nastran (.bdf) input decks.

    python validate_export.py [--server http://127.0.0.1:8080] [--keep]

No Abaqus / Nastran here, so every deck is read back by an independent path and solved again:
- mesh through meshio (third-party readers of both formats): node coordinates and connectivity;
- sets, material, supports and loads by the small readers below, which apply each format's own conventions
  (Abaqus *DSLOAD P / Nastran PLOAD4 on a solid face: positive pressure acts into the element; *DLOAD GRAV /
  GRAV: body force ρ·g; *BOUNDARY / SPC1 / SPC; *CLOAD / FORCE; Nastran LOAD combination), not the exporter's code;
- the read-back problem is assembled and solved, and its displacement compared with the kernel's run.
Cases: T10 beam (tip force, pressure, gravity), T4 beam, plate with a hole in tension (face pressure + imposed
displacement + overlapping supports where the later one wins), node-set force. Server: beam study → run →
GET /export?format=inp|bdf → same check against the run's surface displacement.
"""
import argparse
import os
import sys
import tempfile
import time

import numpy as np

T10_EDGE = {(0, 1): 4, (1, 2): 5, (0, 2): 6, (0, 3): 7, (1, 3): 8, (2, 3): 9}
FACES = {1: (0, 1, 2), 2: (0, 3, 1), 3: (1, 3, 2), 4: (2, 3, 0)}          # Abaqus S1..S4


def _tri(el, corners):
    """Face of element ``el`` with the given local corners → T3 or T6 (a, b, c, ab, bc, ca)."""
    a, b, c = corners
    if len(el) == 4:
        return [el[a], el[b], el[c]]
    m = lambda i, j: el[T10_EDGE[tuple(sorted((i, j)))]]  # noqa: E731
    return [el[a], el[b], el[c], m(a, b), m(b, c), m(c, a)]


def _pressure_force(nodes, elements, faces, p, n_dof):
    """Consistent forces of a pressure p acting INTO the element on each (element, local corners) face."""
    from app.design.services.fem import tet_batch as tb
    tris = np.array([_tri(elements[e], cr) for e, cr in faces])
    _, NndA, _ = tb.surface_integrals(nodes, tris)
    # outward normal: away from the corner not on the face
    opp = np.array([elements[e][[k for k in range(4) if k not in cr][0]] for e, cr in faces])
    n = np.cross(nodes[tris[:, 1]] - nodes[tris[:, 0]], nodes[tris[:, 2]] - nodes[tris[:, 0]])
    sgn = np.where(((nodes[opp] - nodes[tris[:, 0]]) * n).sum(1) < 0, 1.0, -1.0)
    F = np.zeros(n_dof)
    contrib = -p * sgn[:, None, None] * NndA
    for c in range(3):
        np.add.at(F, 3 * tris + c, contrib[:, :, c])
    return F


def read_inp(path):
    """→ dict(E, nu, rho, prescribed {dof: value}, F nodal (N,3), pressures [(faces, p)], grav [vector])."""
    nsets, elsets, surfs = {}, {}, {}
    out = {'prescribed': {}, 'cload': [], 'dsload': [], 'grav': [], 'rho': 0.0}
    kw, opts = None, {}
    for raw in open(path, encoding='utf-8'):
        line = raw.strip()
        if not line or line.startswith('**'):
            continue
        if line.startswith('*'):
            parts = [s.strip() for s in line[1:].split(',')]
            kw = parts[0].upper()
            opts = {k.strip().upper(): v.strip() for k, _, v in (q.partition('=') for q in parts[1:])}
            if kw == 'NSET':
                nsets[opts['NSET']] = []
            elif kw == 'ELSET':
                elsets[opts['ELSET']] = []
            elif kw == 'SURFACE':
                surfs[opts['NAME']] = []
            continue
        f = [s.strip() for s in line.split(',') if s.strip()]
        if kw == 'NSET':
            nsets[opts['NSET']] += [int(x) - 1 for x in f]
        elif kw == 'ELSET':
            elsets[opts['ELSET']] += [int(x) - 1 for x in f]
        elif kw == 'SURFACE':
            surfs[opts['NAME']].append((f[0], int(f[1][1:])))
        elif kw == 'ELASTIC':
            out['E'], out['nu'] = float(f[0]), float(f[1])
        elif kw == 'DENSITY':
            out['rho'] = float(f[0])
        elif kw == 'BOUNDARY':
            nodes = nsets[f[0]] if f[0] in nsets else [int(f[0]) - 1]
            v = float(f[3]) if len(f) > 3 else 0.0
            for d in range(int(f[1]), int(f[2]) + 1):
                for n in nodes:
                    out['prescribed'][3 * n + d - 1] = v
        elif kw == 'CLOAD':
            out['cload'].append((int(f[0]) - 1, int(f[1]) - 1, float(f[2])))
        elif kw == 'DSLOAD':
            assert f[1].upper() == 'P'
            out['dsload'].append(([(e, FACES[s]) for es, s in surfs[f[0]] for e in elsets[es]], float(f[2])))
        elif kw == 'DLOAD':
            assert f[1].upper() == 'GRAV'
            out['grav'].append(float(f[2]) * np.array([float(x) for x in f[3:6]]))
    return out


def _nastran_cards(path):
    """Cards as (name, [fields]) from small-field (8) / large-field (16, '*') lines with '+' / '*' continuations."""
    cards = []
    for raw in open(path, encoding='utf-8'):
        line = raw.rstrip('\n')
        if not line.strip() or line.startswith('$'):
            continue
        head = line[:8].strip()
        large = head.endswith('*') or head == '*'
        w = 16 if large else 8
        fields = [line[8 + k * w: 8 + (k + 1) * w].strip() for k in range(4 if large else 8)]
        if head in ('+', '*'):
            cards[-1][1].extend(fields)
        else:
            cards.append((head.rstrip('*'), fields))
    return cards


def read_bdf(path):
    out = {'prescribed': {}, 'cload': [], 'dsload': [], 'grav': [], 'rho': 0.0}
    elements = {}
    started = False
    pending = []
    for name, f in _nastran_cards(path):
        if name == 'BEGIN BULK' or name.startswith('BEGIN'):
            started = True
            continue
        if not started:
            continue
        num = lambda s: float(s) if s else 0.0  # noqa: E731
        if name == 'MAT1':
            out['E'], out['nu'], out['rho'] = num(f[1]), num(f[3]), num(f[4])
        elif name == 'CTETRA':
            elements[int(f[0]) - 1] = [int(x) - 1 for x in f[2:] if x]
        elif name == 'SPC1':
            d = int(f[1])
            for n in [int(x) for x in f[2:] if x]:
                out['prescribed'][3 * (n - 1) + d - 1] = 0.0
        elif name == 'SPC':
            out['prescribed'][3 * (int(f[1]) - 1) + int(f[2]) - 1] = num(f[3])
        elif name == 'FORCE':
            n, s = int(f[1]) - 1, num(f[3])
            for c in range(3):
                out['cload'].append((n, c, s * num(f[4 + c])))
        elif name == 'PLOAD4':
            pending.append((int(f[1]) - 1, num(f[2]), int(f[6]) - 1, int(f[7]) - 1))
        elif name == 'GRAV':
            out['grav'].append(num(f[2]) * np.array([num(x) for x in f[3:6]]))
    by_p = {}
    for e, p, g1, g34 in pending:                       # face = the 3 corners other than G34
        el = elements[e]
        cr = tuple(k for k in range(4) if el[k] != g34)
        assert el[cr[0]] == g1 or g1 in [el[k] for k in cr]
        a, b, c = cr                                    # orientation does not matter: the reader orients outward
        by_p.setdefault(p, []).append((e, (a, b, c)))
    out['dsload'] = [(faces, p) for p, faces in by_p.items()]
    return out


def solve_deck(path, fmt):
    """Mesh from meshio + loads/supports from the readers above → displacement (N, 3)."""
    import meshio
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.assembler import assemble_K, reduce_system
    from app.design.services.fem.constitutive import LinearElasticIsotropic
    from app.design.services.fem.mesh import FEMMesh
    from scipy.sparse.linalg import spsolve
    m = meshio.read(path)
    nodes = np.asarray(m.points, float)
    elements = np.asarray(m.cells[0].data, np.int64)
    d = (read_inp if fmt == 'inp' else read_bdf)(path)
    mesh = FEMMesh(nodes, elements)
    assert np.array_equal(mesh.elements, elements), 'the deck elements are not in canonical orientation'
    n_dof = 3 * len(nodes)
    F = np.zeros(n_dof)
    for n, c, v in d['cload']:
        F[3 * n + c] += v
    for faces, p in d['dsload']:
        F += _pressure_force(nodes, elements, faces, p, n_dof)
    for g in d['grav']:
        F += tb.body_load(nodes, elements, d['rho'] * g, n_dof)
    K = assemble_K(mesh, LinearElasticIsotropic(d['E'], d['nu']).get_D_matrix())
    dofs = np.array(sorted(d['prescribed']), np.int64)
    vals = np.array([d['prescribed'][k] for k in dofs])
    Kff, rhs, free = reduce_system(K, F, dofs, vals)
    u = np.zeros(n_dof)
    u[dofs] = vals
    u[free] = spsolve(Kff.tocsc(), rhs)
    return nodes, u.reshape(-1, 3), F, d['prescribed']


def check_case(name, spec, tol_inp=1e-10, tol_bdf=5e-8):
    """Load vector and prescribed DOFs of the read-back deck vs the kernel's (exact, solver-independent), then the
    displacement (≤ 1e-7 when the kernel used PCG: above 6000 DOF). The .bdf large field keeps 10 significant
    digits: coordinates move ~1e-10 relative, which shows as ~1e-8 in the forces of the small elements around a hole."""
    from app.design.services.fem import assembler as asm
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    u_ref = np.asarray(res['displacement']).reshape(-1, 3)
    scale = np.abs(u_ref).max()
    rho = spec['material'].get('rho', 0)
    F_ref = asm.assemble_F(mesh, [({**ld, 'density': ld.get('density', rho)} if 'gravity' in ld else ld)
                                  for ld in spec['loads']])
    dofs, vals = asm.dirichlet(mesh, spec['bcs'])
    tol_u = 1e-7 if mesh.n_dof_structural > 6000 else None
    ok = True
    msgs = []
    with tempfile.TemporaryDirectory() as td:
        for fmt, tol in (('inp', tol_inp), ('bdf', tol_bdf)):
            p = os.path.join(td, f'deck.{fmt}')
            open(p, 'w', encoding='utf-8').write(write_deck(mesh, spec, fmt, name))
            nodes, u, F, presc = solve_deck(p, fmt)
            ex = np.abs(nodes - mesh.nodes).max() / np.abs(mesh.nodes).max()
            ef = np.abs(F - F_ref).max() / np.abs(F_ref).max()
            pv = np.array([presc.get(int(k), np.nan) for k in dofs])
            same_bc = len(presc) == len(dofs) and np.allclose(pv, vals, rtol=1e-9, atol=0)
            eu = np.abs(u - u_ref).max() / scale
            good = eu < (tol_u or tol) and ex < tol and ef < tol and same_bc
            ok &= good
            msgs.append(f'{fmt}: F {ef:.1e}, apoyos {"=" if same_bc else "≠"} ({len(dofs)} GDL), u {eu:.1e}, '
                        f'nodos {ex:.1e}, {os.path.getsize(p) / 1e3:.0f} kB')
    print(f'   {"✓" if ok else "✗"} {name} (|u| máx {scale * 1e3:.4g} mm): ' + ' · '.join(msgs))
    return ok


def beam(order=2, loads=None, bcs=None, n=12):
    return {'mesh_source': 'cantilever', 'tier': 1,
            'mesh_params': {'length': 0.5, 'width': 0.025, 'height': 0.025, 'n_along_length': n, 'order': order},
            'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
            'bcs': bcs or [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': loads or [{'face_set': 'tip', 'force': [0, 0, -1000]}]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    ok = True
    print('1. Exportar → releer (meshio + lectores propios) → resolver → comparar con el kernel')
    ok &= check_case('viga T10: fuerza en extremo + presión + gravedad', beam(loads=[
        {'face_set': 'tip', 'force': [0, 300, -1000]}, {'face_set': 'z1', 'pressure': 2e4},
        {'gravity': [0, 0, -9.81]}]))
    ok &= check_case('viga T4: fuerza en extremo', beam(order=1))
    ok &= check_case('viga T10: fuerza en conjunto de nodos + fuerza volumétrica', beam(loads=[
        {'node_set': 'tip', 'force': [0, 0, -500]}, {'body_force': [0, 1000.0, 0]}]))
    plate = {'mesh_source': 'plate', 'tier': 1,
             'mesh_params': {'length': 0.2, 'height': 0.1, 'thickness': 0.01, 'mesh_size': 0.008,
                             'hole_radius': 0.02, 'order': 2},
             'material': {'type': 'linear_elastic_isotropic', 'E': 70e9, 'nu': 0.33, 'rho': 2700},
             'bcs': [{'face_set': 'left', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                     {'face_set': 'right', 'dofs': [0], 'values': [1e-5]},          # imposed displacement
                     {'face_set': 'front', 'dofs': [2], 'values': [0]}],           # overlaps both: later wins
             'loads': [{'face_set': 'hole', 'pressure': 5e6}]}
    ok &= check_case('placa con agujero: desplazamiento impuesto + presión interior + apoyos solapados', plate)
    morph = beam(n=10)
    morph['morph'] = {'handles': [{'label': 'L', 'kind': 'translate', 'face_set': ['tip'], 'direction': [1, 0, 0],
                                   'amount': 0.1}]}
    ok &= check_case('viga con parámetro geométrico (malla morfeada)', morph)

    from app.design.services.fem.export_deck import ExportError, write_deck
    from app.design.services.fem.mesh import FEMMesh
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=4, order=2)
    bad = 0
    for s in ({**beam(), 'physics': ['structural', 'thermal']},
              {**beam(), 'material': {'type': 'elastoplastic_vonmises', 'E': 1, 'nu': 0.3}},
              {**beam(), 'loads': [{'face_set': 'tip', 'heat_flux': 1e3}]}):
        try:
            write_deck(m, s, 'inp')
        except ExportError:
            bad += 1
    ok &= bad == 3
    print(f'   {"✓" if bad == 3 else "✗"} estudios no exportables rechazados con un mensaje ({bad}/3)')

    if a.server:
        ok &= server(a.server, a.keep)
    print('HITO OK' if ok else 'HITO FALLA')
    return 0 if ok else 1


def server(S, keep):
    import requests
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    print('2. Servidor: estudio viga → run (cola) → GET /export → releer y resolver')
    gid = requests.post(f'{G}/', json={'name': 'HITO exportación inp/bdf', 'tier': 1}).json()['id']
    add = lambda t, label, props: requests.post(f'{G}/{gid}/nodes', json={  # noqa: E731
        'node_type': t, 'label': label, 'properties': props, 'pos_x': 0, 'pos_y': 0}).json()['node_id']
    geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 12,
                                   'element_order': 2})
    mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850})
    bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
    ld = add('LOAD', 'Carga', {'load_type': 'force', 'magnitude': 1000, 'unit': 'N', 'dir_x': 0, 'dir_y': 0,
                               'dir_z': -1})
    for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
        requests.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})
    run_id = requests.post(f'{V}/{gid}/run', json={'physics': ['structural']}).json()['run_id']
    t0 = time.perf_counter()
    st = 'queued'
    while time.perf_counter() - t0 < 120 and st not in ('done', 'failed'):
        time.sleep(1)
        st = requests.get(f'{V}/{run_id}/status').json().get('status')
    ok = st == 'done'
    if ok:
        res = requests.get(f'{V}/{run_id}/results').json()
        umax = next((float(f['data_max']) for f in res['fields'] if f['name'] == 'displacement_magnitude'), 0.0)
        with tempfile.TemporaryDirectory() as td:
            for fmt in ('inp', 'bdf'):
                r = requests.get(f'{V}/{run_id}/export', params={'format': fmt})
                p = os.path.join(td, f'run.{fmt}')
                open(p, 'wb').write(r.content)
                good = r.status_code == 200 and 'run_' in r.headers.get('Content-Disposition', '')
                if good:
                    _, u, _, _ = solve_deck(p, fmt)
                    um = float(np.sqrt((u ** 2).sum(1)).max())
                    good = umax > 0 and abs(um / umax - 1) < 1e-8
                    print(f'   {"✓" if good else "✗"} {fmt}: {len(r.content) / 1e3:.0f} kB, |u| máx releído '
                          f'{um * 1e3:.6f} mm vs run {umax * 1e3:.6f} mm')
                else:
                    print(f'   ✗ {fmt}: HTTP {r.status_code} {r.text[:200]}')
                ok &= good
        r = requests.get(f'{V}/{run_id}/export', params={'format': 'xyz'})
        ok &= r.status_code == 422
        print(f'   {"✓" if r.status_code == 422 else "✗"} formato desconocido → {r.status_code}')
    else:
        print(f'   ✗ run {st} (¿worker en marcha?)')
    if not keep:
        requests.delete(f'{G}/{gid}', params={'cascade': 1})
    return ok


if __name__ == '__main__':
    sys.exit(main())
