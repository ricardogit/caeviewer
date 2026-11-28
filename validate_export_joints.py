"""Hito: export of the FASE 11.4 joints to Abaqus / CalculiX (.inp) and Nastran (.bdf) decks.

    python validate_export_joints.py [--no-ccx] [--image caeviewer-ccx] [--server http://127.0.0.1:8080]
                                     [--server-only] [--keep]

1. Every deck is read back by the independent readers of validate_export.py and solved again (no Abaqus / Nastran
   here): spot / seam welds and chosen pairs → the deck's tie / contact surfaces fed back to the kernel as explicit
   face sets (= the run); adhesive .bdf → the DMIG matrix = the kernel's layer stiffness and the deck solved with it;
   adhesive .inp → the TIED surfaces, K and stick slope fed back to the kernel as an adhesive (kn, kt); washer
   couplings, solid bolts (*EQUATION / MPC, preload in two steps / SUBCOM) → solved by the reader. The deck mesh is
   the run's mesh (same hash: the solid bolts' cut).
2. CalculiX (Docker): each .inp runs and is compared with the kernel (ties node to surface, tied penalty contact for
   the adhesive, Coulomb penalty contact: their own tolerances).
3. Server: an inline solid-bolt study through the queue → CalculiX contrast through the queue (the job rebuilds the
   cut mesh: same hash); a parametric beam with a preloaded solid bolt → GET /export?format=inp|bdf → read back = run.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

import numpy as np

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f'   {"✓" if cond else "✗"} {msg}')
    return bool(cond)


def grid(x, y, z, n, order=2):
    from app.design.services.fem.mesh import FEMMesh
    return FEMMesh.generate_grid(np.linspace(*x, n[0] + 1), np.linspace(*y, n[1] + 1), np.linspace(*z, n[2] + 1),
                                 order=order)


def inline(mesh, **kw):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850.0},
         'bcs': [], 'loads': [], 'tier': 2}
    s.update(kw)
    return s


def lap(**kw):
    """Lap joint: plate A (5 mm elements) under plate B (6 mm), 30 mm overlap; A clamped, B pulled + bent."""
    from app.design.services.fem import connectors as cn
    a = grid((0, .06), (0, .03), (0, .004), (12, 6, 1))
    b = grid((.03, .09), (0, .03), (.004, .008), (10, 5, 1))
    m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
    return inline(m, bcs=[{'face_set': 'A_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'B_x1', 'force': [2000, 0, -150]}], **kw)


def cases():
    from app.design.services.fem import connectors as cn
    out = [
        ('dos puntos de soldadura Ø 8 mm (solape)', lap(welds=[{'label': 'P', 'kind': 'spot', 'a': 'B_z0',
                                                               'b': 'A_z1', 'diameter': .008,
                                                               'points': [[.045, .008, .004], [.045, .022, .004]]}]),
         'weld', 1.5e-2),
        ('cordón de 6 mm a lo ancho del solape', lap(welds=[{'label': 'C', 'kind': 'seam', 'a': 'B_z0', 'b': 'A_z1',
                                                             'width': .006,
                                                             'points': [[.045, .001, .004], [.045, .029, .004]]}]),
         'weld', 1.5e-2),
        ('adhesivo 0.2 mm, E 3 GPa (solape)', lap(adhesives=[{'label': 'Epoxi', 'a': 'B_z0', 'b': 'A_z1',
                                                              'thickness': 2e-4, 'E': 3e9, 'nu': 0.35}]),
         'adhesive', 2e-2),
    ]
    blk = grid((0, .04), (0, .04), (0, .01), (8, 8, 2))
    for kind, tol in (('rigid', 1e-6), ('distributing', 1.5e-2)):   # CalculiX: its own distributing weights
        out.append((f'arandela Ø 18 mm ({kind}): fuerza y momento remotos', inline(
            blk, bcs=[{'face_set': 'z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            loads=[{'reference': 'w', 'force': [300, 0, -1000], 'moment': [0, 5, 0]}],
            couplings=[{'ref': 'w', 'face_set': 'z1', 'kind': kind, 'point': [.02, .02, .01], 'radius': .009}]),
            'model', tol))
    s1 = grid((0, .04), (0, .04), (0, .01), (4, 4, 2))
    s2 = grid((0, .04), (0, .04), (.01, .02), (3, 3, 2))
    s3 = grid((0, .04), (0, .04), (.02, .03), (5, 5, 2))
    st = cn.merge_meshes([(s1, 'A_'), (s2, 'B_'), (s3, 'C_')])
    out.append(('tres bloques: tie automático solo A↔B y contacto sin rozamiento solo B↔C (parejas elegidas)', inline(
        st, bcs=[{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                 {'face_set': 'C_x0', 'dofs': [0], 'values': [0]}, {'face_set': 'C_y0', 'dofs': [1], 'values': [0]}],
        loads=[{'face_set': 'C_z1', 'pressure': 1e6}],
        ties=[{'auto': True, 'pairs': [['A_z1', 'B_z0']]}],
        contacts=[{'auto': True, 'pairs': [['B_z1', 'C_z0']]}]), 'weld', None))
    out.append(('tres bloques: dos ties automáticos, cada uno con su pareja elegida (A↔B, B↔C)', inline(
        st, bcs=[{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
        loads=[{'face_set': 'C_z1', 'pressure': 1e6}, {'face_set': 'C_x1', 'force': [400, 0, 0]}],
        ties=[{'auto': True, 'label': 'AB', 'pairs': [['A_z1', 'B_z0']]},
              {'auto': True, 'label': 'BC', 'pairs': [['B_z1', 'C_z0']]}]), 'weld', 3e-2))
    bar = grid((0, .1), (0, .01), (0, .01), (10, 2, 2))
    bolt = {'kind': 'solid_bolt', 'label': 'Tornillo', 'point': [.05, .005, .005], 'axis': [1, 0, 0]}
    ends = [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
            {'face_set': 'x1', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}]
    out.append(('tornillo sólido sin pretensado (barra empotrada en los dos extremos)', inline(
        bar, bcs=ends, loads=[{'face_set': 'z1', 'force': [0, 0, -500]}], connectors=[bolt]), 'model', 1e-6))
    out.append(('tornillo sólido pretensado 5 kN + carga lateral', inline(
        bar, bcs=ends, loads=[{'face_set': 'z1', 'force': [0, 0, -500]}],
        connectors=[dict(bolt, preload=5e3)]), 'model', 1e-6))
    tilt = dict(bolt, axis=[1, .3, 0], preload=5e3)
    out.append(('tornillo sólido pretensado con la sección inclinada (n no alineada con los ejes)', inline(
        bar, bcs=ends + [{'face_set': 'y0', 'dofs': [1], 'values': [0]}],
        loads=[{'face_set': 'z1', 'force': [0, 0, -500]}], connectors=[tilt]), 'model', 1e-6))
    return out


def _tri(el, cr):
    from validate_export import _tri as t
    return t(el, cr)


def adhesive_params(path):
    """{interaction: (K, stick slope)} of the TIED surface interactions of an .inp."""
    out, cur, kw = {}, None, None
    for raw in open(path, encoding='utf-8'):
        line = raw.strip()
        if not line or line.startswith('**'):
            continue
        if line.startswith('*'):
            up = line.upper()
            kw = up.split(',')[0][1:]
            if kw == 'SURFACE INTERACTION':
                cur = line.split('NAME=')[1].strip()
            elif kw == 'SURFACE BEHAVIOR':
                kw = 'TIED' if 'TIED' in up else kw
            continue
        f = [x.strip() for x in line.split(',')]
        if kw == 'TIED':
            out[cur] = [float(f[0]), None]
        elif kw == 'FRICTION' and cur in out:
            out[cur][1] = float(f[1])
    return out


def round_trip(spec, mesh, md, path, fmt):
    """Deck tie / contact / adhesive surfaces → explicit face sets of an inline copy of the mesh → kernel."""
    from app.design.services.fem.export_deck import _assembly
    from app.design.services.fem.kernel import FEMKernel
    el = md['solid']
    assert np.array_equal(el, mesh.elements)
    A = _assembly(mesh, spec)
    fs = {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()}
    s2 = {k: v for k, v in spec.items() if k not in ('welds', 'ties', 'contacts', 'adhesives')}
    s2.update({'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist()})
    tied = [(sf, mf, v) for sf, mf, v in md['ties']]
    adh = adhesive_params(path) if fmt == 'inp' else {}
    isadh = (lambda c: fmt == 'inp' and bool(adh) and np.isclose(c[2], 1000.))  # noqa: E731  TIED: μ 1000
    cont = [c for c in md['contacts'] if not isadh(c)]
    adh_pairs = [c for c in md['contacts'] if isadh(c)]
    notes, same = [], True

    def tset(faces):
        return {tuple(sorted(_tri(el[e], cr)[:3])) for e, cr in faces}

    def kset(tris):
        return {tuple(sorted(t[:3])) for t in np.asarray(tris)}
    for j, (sf, mf, val) in enumerate(tied):
        fs[f'DT{j}_S'], fs[f'DT{j}_M'] = [_tri(el[e], cr) for e, cr in sf], [_tri(el[e], cr) for e, cr in mf]
        same &= tset(sf) == kset(A['ties'][j]['st']) and tset(mf) == kset(A['ties'][j]['mt'])
    if tied:
        s2['ties'] = [{'master': f'DT{j}_M', 'slave': f'DT{j}_S', 'tolerance': v} for j, (_, _, v) in enumerate(tied)]
        notes.append(f'{len(tied)} tie(s) {"/".join(str(len(sf)) for sf, _, _ in tied)} caras esclavas')
    if cont:
        out = []
        for j, (sf, mf, mu) in enumerate(cont):
            fs[f'DC{j}_S'], fs[f'DC{j}_M'] = [_tri(el[e], cr) for e, cr in sf], [_tri(el[e], cr) for e, cr in mf]
            same &= tset(sf) == kset(A['contacts'][j]['st']) and tset(mf) == kset(A['contacts'][j]['mt'])
            out.append({'master': f'DC{j}_M', 'slave': f'DC{j}_S', 'friction': mu,
                        'search': md['search'][j] if fmt == 'bdf' else A['contacts'][j]['tol']})
        s2['contacts'] = out
        notes.append(f'{len(cont)} contacto(s)')
    if adh_pairs:
        out = []
        for j, (sf, mf, _) in enumerate(adh_pairs):
            fs[f'DA{j}_S'], fs[f'DA{j}_M'] = [_tri(el[e], cr) for e, cr in sf], [_tri(el[e], cr) for e, cr in mf]
            lay = A['adhesives'][j]
            same &= tset(sf) == kset(lay['st']) and tset(mf) == kset(lay['mt'])
            kn, kt = adh[f'ADH{j + 1}_INT']
            out.append({'a': f'DA{j}_S', 'b': f'DA{j}_M', 'kn': kn, 'kt': kt, 'tolerance': lay['tol']})
        s2['adhesives'] = out
        notes.append(f'adhesivo TIED K {out[0]["kn"]:.4g}, pendiente {out[0]["kt"]:.4g}')
    s2['face_sets'] = fs
    r2 = FEMKernel().solve_sync(s2)
    return np.asarray(r2['displacement']).reshape(-1, 3), ', '.join(notes), same


def section_decks(items):
    from app.design.services.fem.export_deck import _assembly, adhesive_matrix, write_deck
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import mesh_hash
    from validate_export import read_bdf_model, read_inp_model, solve_model
    print('1. Mazos .inp / .bdf releídos por lectores independientes y resueltos de nuevo')
    results = []
    for name, spec, how, _ in items:
        k = FEMKernel()
        t0 = time.perf_counter()
        res = k.solve_sync(spec)
        mesh, sp2 = k.deck_mesh(spec)
        u_ref = np.asarray(res['displacement']).reshape(-1, 3)
        scale = float(np.abs(u_ref).max())
        msgs, good = [], mesh_hash(mesh.nodes, mesh.elements) == mesh_hash(np.asarray(res['nodes'], float),
                                                                            np.asarray(res['elements'], np.int64))
        conn = (res.get('summary') or {}).get('connections') or {}
        extra = ''
        for c in conn.get('connectors') or []:
            if c.get('kind') == 'solid_bolt':
                T = c.get('axial_force_N', c.get('tension_N'))
                extra = f' · T kernel {T:.6g} N' if T is not None else ''
        with tempfile.TemporaryDirectory() as td:
            for fmt in ('inp', 'bdf'):
                p = os.path.join(td, f'deck.{fmt}')
                text = write_deck(mesh, sp2, fmt, name)
                open(p, 'w', encoding='utf-8').write(text)
                md = (read_inp_model if fmt == 'inp' else read_bdf_model)(p)
                same = True
                if how == 'weld' or (how == 'adhesive' and fmt == 'inp'):
                    u, note, same = round_trip(sp2, mesh, md, p, fmt)
                else:
                    _, u = solve_model(md)
                    note = (f'{len(md["kinematic"])} rígido(s), {len(md["distributing"])} distribuido(s), '
                            f'{len(md.get("equations", []))} ecuaciones, {len(md["steps"])} paso(s)'
                            + (', SUBCOM' if md.get('combine') else ''))
                if how == 'adhesive' and fmt == 'bdf':
                    Kk = adhesive_matrix(_assembly(mesh, sp2), mesh.n_nodes).tocoo()
                    dm = md['dmig']
                    got = np.array([dm.get(((int(i) // 3 + 1, int(i) % 3 + 1), (int(j) // 3 + 1, int(j) % 3 + 1)),
                                           dm.get(((int(j) // 3 + 1, int(j) % 3 + 1),
                                                   (int(i) // 3 + 1, int(i) % 3 + 1)), 0.0))
                                    for i, j in zip(Kk.row, Kk.col)])
                    ek = float(np.abs(got - Kk.data).max() / np.abs(Kk.data).max())
                    note = f'DMIG {len(dm)} términos vs Bᵀ C B del kernel {ek:.1e}; ' + note
                    same &= ek < 1e-9
                eu = float(np.abs(u - u_ref).max() / scale)
                tol = 5e-8 if fmt == 'bdf' else 1e-9
                if how == 'adhesive' and fmt == 'bdf':
                    tol = 5e-7                               # DMIG terms with 10 digits, kn·A ≫ the plates
                if how == 'weld' or (how == 'adhesive' and fmt == 'inp') or mesh.n_dof_structural > 6000:
                    tol = max(tol, 1e-7)
                ok = same and eu < tol
                good &= ok
                msgs.append(f'{fmt}: u {eu:.1e} ({note}{"" if same else "; superficies ≠"})')
                results.append((name, fmt, text))
        check(good, f'{name} (|u| máx {scale * 1e3:.4g} mm{extra}, malla = la del run, '
                    f'{time.perf_counter() - t0:.1f} s): ' + ' · '.join(msgs))
    return results


def read_dat(path):
    from validate_calculix import read_dat as rd
    return rd(path)


def section_ccx(items, image):
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    print(f'2. CalculiX ({image}, Docker): los mazos .inp corren y reproducen el kernel')
    d = tempfile.mkdtemp(prefix='ccxj_')
    for i, (name, spec, how, tol) in enumerate(items):
        k = FEMKernel()
        mesh, sp2 = k.deck_mesh(spec)
        if tol is None:                                  # a model CalculiX does not reproduce: refused
            from app.design.services.ccx.service import CCXError, deck_for
            try:
                deck_for(mesh, sp2, name)
                check(False, f'{name}: el contraste debería rechazarlo')
            except CCXError as ex:
                check(True, f'{name}: rechazado para CalculiX ({str(ex)[:150]}…)')
            continue
        res = k.solve_sync(spec)
        ref = np.asarray(res['displacement']).reshape(-1, 3)
        deck = write_deck(mesh, sp2, 'inp', name).replace('*END STEP', '*NODE PRINT, NSET=NALL\nU\n*END STEP')
        key = f'j{i}'
        open(os.path.join(d, key + '.inp'), 'w', encoding='utf-8', newline='\n').write(deck)
        t0 = time.perf_counter()
        r = subprocess.run(['docker', 'run', '--rm', '-v', f'{os.path.abspath(d)}:/work', '-e', 'OMP_NUM_THREADS=1',
                            image, '/opt/conda/bin/ccx', '-i', key], capture_output=True, text=True,
                           env=dict(os.environ, MSYS_NO_PATHCONV='1'))
        blocks = read_dat(os.path.join(d, key + '.dat')) if r.returncode == 0 else []
        if not blocks:
            errs = [ln.strip() for ln in (r.stdout + r.stderr).splitlines() if 'ERROR' in ln.upper()][:3]
            check(False, f'{name}: ccx exit {r.returncode} {errs}')
            continue
        u = np.array([blocks[-1][n + 1] for n in range(len(ref))])
        e = float(np.abs(u - ref).max() / np.abs(ref).max())
        what = 'u en los nodos'
        dist = [c for c in sp2.get('couplings') or [] if c.get('kind', 'distributing') == 'distributing']
        if dist:        # CalculiX spreads the remote load with its own weights: compare the face's mean motion
            from app.design.services.fem import connectors as cn
            em = 0.0
            for c in dist:
                ns, w = cn.face_weights(mesh.nodes, cn.coupling_faces(mesh, c))
                mk, mc = (w[:, None] * ref[ns]).sum(0) / w.sum(), (w[:, None] * u[ns]).sum(0) / w.sum()
                em = max(em, float(np.abs(mc - mk).max() / np.abs(mk).max()))
            what = (f'el movimiento medio de la cara acoplada (nodo a nodo en la cara cargada {e:.1e}: pesos propios '
                    'de *DISTRIBUTING)')
            e = em
        check(e <= tol, f'{name}: error {e:.1e} en {what} (tolerancia {tol:.0e}), {time.perf_counter() - t0:.1f} s')
    print(f'   (mazos en {d})')


def server(S, keep):
    import requests
    from validate_export import read_bdf_model, read_inp_model, solve_model
    print(f'3. Servidor {S}: cola de trabajos, contraste CalculiX y exportación por la API')
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    gid = requests.post(f'{G}/', json={'name': 'HITO exportación de uniones', 'tier': 2,
                                       'description': 'validate_export_joints.py'}).json()['id']

    def wait(run_id, timeout=600):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            st = requests.get(f'{V}/{run_id}/status').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'
    try:
        name, spec, _, _ = next(c for c in cases() if c[0].startswith('tornillo sólido pretensado 5 kN'))
        r = requests.post(f'{V}/{gid}/run', json=spec)
        run_id = r.json().get('run_id')
        st = wait(run_id)
        check(st == 'done', f'POST /run ({name}, malla en línea) → {r.status_code}, run {str(run_id)[:8]} {st}')
        rc = requests.post(f'{V}/{run_id}/calculix', json={})
        check(rc.status_code == 422, f'POST /calculix de ese run → {rc.status_code} (malla en línea no guardada)')
        ex = requests.get(f'{V}/{run_id}/export', params={'format': 'inp'})
        check(ex.status_code == 422, f'GET /export de un estudio con malla en línea → {ex.status_code} (como antes)')
        beam = {'mesh_source': 'cantilever', 'tier': 1,
                'mesh_params': {'length': 0.2, 'width': 0.02, 'height': 0.02, 'n_along_length': 10, 'order': 2},
                'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
                'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                        {'face_set': 'tip', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                'loads': [{'face_set': 'z1', 'force': [0, 0, -2000]}],
                'connectors': [{'kind': 'solid_bolt', 'label': 'T', 'point': [.1, .01, .01], 'axis': [1, 0, 0],
                                'preload': 2e4}]}
        r = requests.post(f'{V}/{gid}/run', json=beam)
        bid = r.json().get('run_id')
        st = wait(bid)
        res = requests.get(f'{V}/{bid}/results').json()
        umax = next((float(f['data_max']) for f in res.get('fields') or [] if f['name'] == 'displacement_magnitude'),
                    0.0)
        cn_ = ((res.get('summary') or {}).get('connections') or {}).get('connectors') or [{}]
        check(st == 'done', f'viga paramétrica empotrada en los dos extremos + tornillo sólido 20 kN → {st}, '
                            f'|u| máx {umax * 1e3:.6f} mm, tracción {cn_[0].get("axial_force_N")} N')
        rc = requests.post(f'{V}/{bid}/calculix', json={})
        cid = (rc.json() or {}).get('run_id')
        st2 = wait(cid) if cid else 'rejected'
        s = (requests.get(f'{V}/{cid}/results').json().get('summary') or {}) if cid else {}
        ct = s.get('contrast') or {}
        check(st2 == 'done' and ct.get('rel_du') is not None and ct['rel_du'] < 1e-5,
              f'POST /calculix → {rc.status_code}, run ccx {st2}: max |Δu| / max |u| {ct.get("rel_du")}, σvM pico '
              f'{ct.get("rel_peak_vm")} (malla cortada reconstruida en el trabajo: mismo hash)'
              + ('' if st2 == 'done' else f' — {requests.get(f"{V}/{cid}/status").json().get("error")}' if cid
                 else f' — {rc.text[:200]}'))
        with tempfile.TemporaryDirectory() as td:
            for fmt in ('inp', 'bdf'):
                e = requests.get(f'{V}/{bid}/export', params={'format': fmt})
                p = os.path.join(td, f'run.{fmt}')
                open(p, 'wb').write(e.content)
                if e.status_code != 200:
                    check(False, f'GET /export?format={fmt} → {e.status_code} {e.text[:200]}')
                    continue
                md = (read_inp_model if fmt == 'inp' else read_bdf_model)(p)
                _, u = solve_model(md)
                um = float(np.sqrt((u ** 2).sum(1)).max())
                check(umax > 0 and abs(um / umax - 1) < 1e-7,
                      f'GET /export?format={fmt} → 200, releído y resuelto: |u| máx {um * 1e3:.6f} mm vs run '
                      f'{umax * 1e3:.6f} mm ({len(md["equations"])} ecuaciones'
                      f'{", SUBCOM" if md.get("combine") else ", 2 pasos"})')
    finally:
        if not keep:
            requests.delete(f'{G}/{gid}', params={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--no-ccx', action='store_true')
    ap.add_argument('--image', default='caeviewer-ccx')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    t0 = time.perf_counter()
    if not a.server_only:
        items = cases()
        section_decks(items)
        if not a.no_ccx:
            section_ccx(items, a.image)
    if a.server:
        server(a.server.rstrip('/'), a.keep)
    print(f"\n{'HITO OK' if OK else 'HITO CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
