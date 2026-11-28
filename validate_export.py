"""Hito: export of linear static studies to Abaqus / CalculiX (.inp) and Nastran (.bdf) input decks.

    python validate_export.py [--server http://127.0.0.1:8080] [--keep]

No Abaqus / Nastran here, so every deck is read back by an independent path and solved again:
- mesh through meshio (third-party readers of both formats): node coordinates and connectivity;
- sets, material, supports and loads by the small readers below, which apply each format's own conventions
  (Abaqus *DSLOAD P / Nastran PLOAD4 on a solid face: positive pressure acts into the element; *DLOAD GRAV /
  GRAV: body force ρ·g; *BOUNDARY / SPC1 / SPC; *CLOAD / FORCE; Nastran LOAD combination), not the exporter's code;
- the read-back problem is assembled and solved, and its displacement compared with the kernel's run.
Cases: T10 beam (tip force, pressure, gravity), T4 beam, plate with a hole in tension (face pressure + imposed
displacement + overlapping supports where the later one wins), node-set force.
Assemblies (section 2): a full reader of each deck (couplings *KINEMATIC / *DISTRIBUTING / RBE2 / RBE3 + UM, springs,
bolts as Timoshenko beams, *PRE-TENSION SECTION / BOLTFOR in two steps) solved again with Lagrange multipliers; ties
and contacts: the deck's surfaces, tolerance and μ fed back to the kernel as explicit face sets. Server: beam study →
run → GET /export?format=inp|bdf → same check against the run's surface displacement; a graph study with a remote
moment and a spring to ground likewise.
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



# ── assemblies: full readers (couplings, springs, beams, preload steps, ties, contacts) ─────────────────────────

def _opts(line):
    parts = [s.strip() for s in line[1:].split(',')]
    return parts[0].upper(), {k.strip().upper(): v.strip() for k, _, v in (q.partition('=') for q in parts[1:])}


def read_inp_model(path):
    """Whole deck → model dict (see solve_model). Abaqus semantics: BCs / loads propagate to the next step, OP=NEW
    clears them, *BOUNDARY, FIXED holds a DOF at its value at the end of the previous step."""
    nodes, elements, etypes = {}, {}, {}
    nsets, elsets, surfs, nsurf = {}, {}, {}, {}
    mats, cur_mat = {}, None
    md = {'kinematic': [], 'distributing': [], 'equations': [], 'springs': [], 'beams': [], 'pretension': [],
          'ties': [], 'contacts': [], 'steps': [], 'rho': 0.0, 'inc': 1.0}
    inter, cur_inter = {}, None
    kw, o, buf = None, {}, []
    step = None

    def new_step():
        prev = md['steps'][-1] if md['steps'] else {'presc': {}, 'loads': {}, 'dsload': [], 'grav': []}
        return {'presc': dict(prev['presc']), 'loads': dict(prev['loads']), 'dsload': list(prev['dsload']),
                'grav': list(prev['grav']), 'fixed': []}

    def flush():
        nonlocal cur_mat, cur_inter, step
        if kw is None:
            return
        if kw == 'COUPLING':
            md['_cpl'] = (int(o['REF NODE']), o['SURFACE'])
        elif kw == 'KINEMATIC':
            ref, sname = md.pop('_cpl')
            comps = [d for f in buf for d in range(int(f[0]) - 1, int(f[1]))]
            md['kinematic'].append((ref, [(n, comps) for n, _ in nsurf[sname]]))
        elif kw == 'DISTRIBUTING':                     # facial surface: weights = the kernel's tributary areas
            from app.design.services.fem.connectors import face_weights
            ref, sname = md.pop('_cpl')
            tris = np.array([_tri(np.array(elements[e + 1]) - 1, cr) for e, cr in surfs[sname]])
            X = np.array([nodes.get(i + 1, [0.0] * 3) for i in range(max(nodes))])
            ns, ws = face_weights(X, tris)
            md['distributing'].append((ref, (ns + 1).tolist(), ws.tolist()))
        elif kw == 'EQUATION':                         # count line, then (node, dof, coefficient) triples
            i = 0
            while i < len(buf):
                n, terms = int(buf[i][0]), []
                i += 1
                while len(terms) < n:
                    f = buf[i]
                    terms += [(int(f[j]), int(f[j + 1]), float(f[j + 2])) for j in range(0, len(f), 3)]
                    i += 1
                md['equations'].append(terms)
        elif kw == 'SPRING':
            dofs = [int(x) for x in buf[0]]
            k = float(buf[1][0])
            for e in elsets[o['ELSET']]:
                ns = elements[e]
                md['springs'].append((ns[0], ns[1] if len(ns) > 1 else None, dofs[0], dofs[-1], k))
        elif kw == 'BEAM SECTION':
            E, nu = mats[o['MATERIAL']]
            r = float(buf[0][0])
            md['_beam'] = (o['ELSET'], E, nu, r, [float(x) for x in buf[1]])
        elif kw == 'TRANSVERSE SHEAR STIFFNESS':
            es, E, nu, r, n1 = md.pop('_beam')
            for e in elsets[es]:
                md['beams'].append({'id': e, 'nodes': elements[e], 'E': E, 'nu': nu, 'A': np.pi * r ** 2,
                                    'I': np.pi * r ** 4 / 4, 'J': np.pi * r ** 4 / 2, 'kGA': float(buf[0][0]),
                                    'n1': n1})
        elif kw == 'ELASTIC':
            mats[cur_mat] = (float(buf[0][0]), float(buf[0][1]))
        elif kw == 'FRICTION':
            inter[cur_inter] = float(buf[0][0])
        elif kw == 'TIE':
            md['ties'].append((buf[0][0], buf[0][1], float(o['POSITION TOLERANCE'])))
        elif kw == 'CONTACT PAIR':
            md['contacts'].append((buf[0][0], buf[0][1], o['INTERACTION']))
        elif kw == 'STATIC' and buf:
            md['inc'] = float(buf[0][0])
        elif kw == 'BOUNDARY':
            if o.get('OP') == 'NEW':
                step['presc'] = {}
            for f in buf:
                ids = nsets[f[0]] if f[0] in nsets else [int(f[0])]
                for d in range(int(f[1]), int(f[2]) + 1):
                    for n in ids:
                        if 'FIXED' in o:
                            step['fixed'].append((n, d))
                        else:
                            step['presc'][(n, d)] = float(f[3]) if len(f) > 3 else 0.0
        elif kw == 'CLOAD':
            if o.get('OP') == 'NEW':
                step['loads'] = {}
            for f in buf:
                step['loads'][(int(f[0]), int(f[1]))] = float(f[2])
        elif kw == 'DSLOAD':
            step['dsload'] += [(surfs[f[0]], float(f[2])) for f in buf]
        elif kw == 'DLOAD':
            step['grav'] += [float(f[2]) * np.array([float(x) for x in f[3:6]]) for f in buf]

    for raw in open(path, encoding='utf-8'):
        line = raw.strip()
        if not line or line.startswith('**'):
            continue
        if line.startswith('*'):
            flush()
            kw, o = _opts(line)
            buf = []
            if kw == 'NSET':
                nsets[o['NSET']] = []
            elif kw == 'ELSET':
                elsets[o['ELSET']] = []
            elif kw == 'ELEMENT':
                et = o['TYPE']
                elsets.setdefault(o.get('ELSET', et), [])
            elif kw == 'SURFACE':
                (nsurf if o.get('TYPE') == 'NODE' else surfs)[o['NAME']] = []
            elif kw == 'MATERIAL':
                cur_mat = o['NAME']
            elif kw == 'SURFACE INTERACTION':
                cur_inter = o['NAME']
                inter[cur_inter] = 0.0
            elif kw == 'DENSITY':
                pass
            elif kw == 'PRE-TENSION SECTION':
                md['pretension'].append((int(o['ELEMENT']), int(o['NODE'])))
            elif kw == 'STEP':
                step = new_step()
                md['steps'].append(step)
            continue
        f = [s.strip() for s in line.split(',') if s.strip()]
        if kw == 'NODE':
            nodes[int(f[0])] = [float(x) for x in f[1:4]]
        elif kw == 'ELEMENT':
            e = int(f[0])
            elements[e] = [int(x) for x in f[1:]]
            etypes[e] = o['TYPE']
            elsets[o.get('ELSET', o['TYPE'])].append(e)
        elif kw == 'NSET':
            nsets[o['NSET']] += [int(x) for x in f]
        elif kw == 'ELSET':
            elsets[o['ELSET']] += [int(x) for x in f]
        elif kw == 'SURFACE':
            if o.get('TYPE') == 'NODE':
                nsurf[o['NAME']].append((int(f[0]), float(f[1]) if len(f) > 1 else 1.0))
            else:
                surfs[o['NAME']] += [(e - 1, FACES[int(f[1][1:])]) for e in elsets[f[0]]]
        elif kw == 'DENSITY':
            md['rho'] = float(f[0])
        else:
            buf.append(f)
    flush()
    solid = sorted(e for e, t in etypes.items() if t.startswith('C3D'))
    md['nodes'] = nodes
    md['solid'] = np.array([[n - 1 for n in elements[e]] for e in solid], np.int64)
    md['E'], md['nu'] = mats['MAT1']
    md['ties'] = [(surfs[s], surfs[m], tol) for s, m, tol in md['ties']]
    md['contacts'] = [(surfs[s], surfs[m], inter[i]) for s, m, i in md['contacts']]
    md['pretension'] = [(next(j for j, b in enumerate(md['beams']) if b['id'] == e), pn)
                        for e, pn in md['pretension']]
    return md


def read_bdf_model(path):
    """Whole bulk data → model dict; BOLTFOR preloads → two steps (preload alone with zero SPCs, then the bolts
    locked + the loads), as SOL 101 bolt preload does. MPC (SID 1) → equations; DMIG → extra stiffness (K2GG);
    SUBCOM (solid-bolt preload): subcase 1 = SPC set 2 + LOAD 200, subcase 2 = SPC set 1 + the other loads, summed
    (``combine``)."""
    nodes, elements, mat1, pbar = {}, {}, {}, {}
    md = {'kinematic': [], 'distributing': [], 'springs': [], 'beams': [], 'pretension': [], 'ties': [],
          'contacts': [], 'rho': 0.0, 'inc': 1.0, 'equations': [], 'dmig': {}}
    presc, loads, pload, grav, bsurfs = {}, {}, [], [], {}
    presc2, loads200 = {}, {}
    bars, bolts, boltfor, bgset, bctset, rbe3 = [], {}, [], [], [], []
    num = lambda s: float(s) if s else 0.0  # noqa: E731
    started = False
    for name, f in _nastran_cards(path):
        if name.startswith('BEGIN'):
            started = True
            continue
        if not started:
            continue
        f = f + [''] * 8                                 # trailing blank fields are not written
        if name == 'GRID':
            nodes[int(f[0])] = [num(x) for x in f[2:5]]
        elif name == 'MAT1':
            mat1[int(f[0])] = (num(f[1]), num(f[3]), num(f[4]))
        elif name == 'CTETRA':
            elements[int(f[0])] = [int(x) for x in f[2:] if x]
        elif name == 'SPC1':
            tgt = presc if int(f[0]) == 1 else presc2
            for n in [int(x) for x in f[2:] if x]:
                for d in f[1]:
                    tgt[(n, int(d))] = 0.0
        elif name == 'SPC':
            for d in f[2]:
                (presc if int(f[0]) == 1 else presc2)[(int(f[1]), int(d))] = num(f[3])
        elif name in ('FORCE', 'MOMENT'):
            n, s = int(f[1]), num(f[3])
            tgt = loads200 if int(f[0]) == 200 else loads
            for c in range(3):
                v = s * num(f[4 + c])
                if v:
                    key = (n, c + 1 + (3 if name == 'MOMENT' else 0))
                    tgt[key] = tgt.get(key, 0.0) + v
        elif name == 'MPC':                              # SID G1 C1 A1 G2 C2 A2 / blank G3 C3 A3 G4 C4 A4 …
            pos = [1, 4] + [p for k in range(8, len(f), 8) for p in (k + 1, k + 4)]
            md['equations'].append([(int(f[p]), int(f[p + 1]), num(f[p + 2])) for p in pos
                                    if p + 2 < len(f) and f[p]])
        elif name == 'DMIG':
            if f[1] != '0':                              # column card: NAME GJ CJ - then G C A B quadruples
                j = (int(f[1]), int(f[2]))
                for p in range(4, len(f) - 2, 4):
                    if f[p]:
                        md['dmig'][((int(f[p]), int(f[p + 1])), j)] = num(f[p + 2])
        elif name == 'PLOAD4':
            pload.append((int(f[1]), num(f[2]), int(f[6])))
        elif name == 'GRAV':
            grav.append(num(f[2]) * np.array([num(x) for x in f[3:6]]))
        elif name == 'RBE2':
            vals = [int(x) for x in f if x]
            md['kinematic'].append((vals[1], [(n, [int(c) - 1 for c in str(vals[2])]) for n in vals[3:]]))
        elif name == 'RBE3':
            rbe3.append(f)
        elif name == 'CELAS2':
            g2 = int(f[4]) if f[4] else None
            md['springs'].append((int(f[2]), g2, int(f[3]), int(f[5]) if f[5] else int(f[3]), num(f[1])))
        elif name == 'CBAR':
            bars.append((int(f[0]), int(f[1]), int(f[2]), int(f[3]), [num(x) for x in f[4:7]]))
        elif name == 'PBAR':
            pbar[int(f[0])] = (int(f[1]), num(f[2]), num(f[3]), num(f[4]), num(f[5]), num(f[16]), num(f[17]))
        elif name == 'BOLT':
            for e in [int(x) for x in f[2:] if x]:
                bolts[int(f[0])] = e
        elif name == 'BOLTFOR':
            boltfor += [(int(x), num(f[1])) for x in f[2:] if x]
        elif name == 'BSURFS':
            q = [int(x) for x in f[4:] if x]
            bsurfs[int(f[0])] = [tuple(q[k:k + 4]) for k in range(0, len(q), 4)]
        elif name == 'BGSET':
            for k in range(1, len(f), 8):
                if f[k]:
                    bgset.append((int(f[k]), int(f[k + 1]), num(f[k + 2])))
        elif name == 'BCTSET':
            for k in range(1, len(f), 8):
                if f[k]:
                    bctset.append((int(f[k]), int(f[k + 1]), num(f[k + 2]), num(f[k + 4])))
    for f in rbe3:
        ref = int(f[2])
        ns, ws, k = [], [], 4
        while k < len(f) and f[k] != 'UM':
            if not f[k]:
                k += 1
                continue
            w = float(f[k])
            k += 2                                       # weight, components 123
            while k < len(f) and f[k] and f[k] != 'UM' and '.' not in f[k] and 'E' not in f[k].upper():
                ns.append(int(f[k]))
                ws.append(w)
                k += 1
        md['distributing'].append((ref, ns, ws))
    for eid, pid, ga, gb, x in bars:
        mid, A, I1, I2, J, k1, k2 = pbar[pid]
        E, nu, _ = mat1[mid]
        md['beams'].append({'id': eid, 'nodes': [ga, gb], 'E': E, 'nu': nu, 'A': A, 'I': I1, 'J': J,
                            'kGA': k1 * A * E / (2 * (1 + nu)), 'n1': x})
    els = {e: [n - 1 for n in v] for e, v in elements.items()}
    solid = sorted(els)
    md['nodes'] = nodes
    md['solid'] = np.array([els[e] for e in solid], np.int64)
    md['E'], md['nu'], md['rho'] = mat1[1]
    by_p = {}
    for e, p, g34 in pload:
        el = els[e]
        by_p.setdefault(p, []).append((e - 1, tuple(k for k in range(4) if el[k] != g34 - 1)))

    def faces_of(sid):
        out = []
        for e, *g in bsurfs[sid]:
            el = els[e]
            out.append((e - 1, tuple(k for k in range(4) if el[k] in {x - 1 for x in g})))
        return out
    md['ties'] = [(faces_of(s), faces_of(t), d) for s, t, d in bgset]
    md['contacts'] = [(faces_of(s), faces_of(t), mu) for s, t, mu, _ in bctset] if bctset else []
    md['search'] = [d for *_, d in bctset]
    final = {'presc': presc, 'loads': loads, 'dsload': [(fc, p) for p, fc in by_p.items()], 'grav': grav,
             'fixed': []}
    if 'SUBCOM' in open(path, encoding='utf-8').read().split('BEGIN BULK')[0]:
        md['steps'] = [final]
        md['combine'] = [{'presc': presc2, 'loads': loads200, 'dsload': [], 'grav': [], 'fixed': []}, final]
        return md
    if boltfor:
        bix = {b['id']: j for j, b in enumerate(md['beams'])}
        pn0 = max(nodes) + 1
        md['pretension'] = [(bix[bolts[bid]], pn0 + k) for k, (bid, _) in enumerate(boltfor)]
        pre = {'presc': {key: 0.0 for key in presc}, 'loads': {(pn0 + k, 1): P for k, (_, P) in enumerate(boltfor)},
               'dsload': [], 'grav': [], 'fixed': []}
        final['fixed'] = [(pn0 + k, 1) for k in range(len(boltfor))]
        md['steps'] = [pre, final]
    else:
        md['steps'] = [final]
    return md


def _beam_local(E, nu, A, I, J, kGA, L):
    """Textbook 12×12 Timoshenko beam in local axes (u v w θx θy θz at both ends)."""
    G = E / (2 * (1 + nu))
    k = np.zeros((12, 12))
    for (i, j), v in {(0, 0): E * A / L, (0, 6): -E * A / L, (6, 6): E * A / L,
                      (3, 3): G * J / L, (3, 9): -G * J / L, (9, 9): G * J / L}.items():
        k[i, j] = k[j, i] = v
    ph = 12 * E * I / (kGA * L ** 2)
    c = E * I / ((1 + ph) * L ** 3)
    for (a, b, cc, d), s in (((1, 5, 7, 11), 1), ((2, 4, 8, 10), -1)):
        idx = [a, b, cc, d]
        m = c * np.array([[12, 6 * s * L, -12, 6 * s * L], [6 * s * L, (4 + ph) * L ** 2, -6 * s * L, (2 - ph) * L ** 2],
                          [-12, -6 * s * L, 12, -6 * s * L], [6 * s * L, (2 - ph) * L ** 2, -6 * s * L,
                                                              (4 + ph) * L ** 2]])
        k[np.ix_(idx, idx)] += m
    return k


def solve_model(md):
    """Solids (3 DOF) + extra nodes (6 DOF) + pretension DOFs; Lagrange multipliers for supports and couplings;
    one solve per step (FIXED pretension DOFs keep the previous step's value). → solid displacement (N, 3)."""
    import scipy.sparse as sp
    from scipy.sparse.linalg import spsolve
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.assembler import assemble_K
    from app.design.services.fem.constitutive import LinearElasticIsotropic
    from app.design.services.fem.mesh import FEMMesh
    N = int(md['solid'].max()) + 1
    X = np.array([md['nodes'][i + 1] for i in range(N)])
    mesh = FEMMesh(X, md['solid'])
    assert np.array_equal(mesh.elements, md['solid'])
    extra = sorted(n for n in md['nodes'] if n > N)
    pts = sorted(set(extra) | {pn for _, pn in md['pretension']})
    base = {n: 3 * N + 6 * k for k, n in enumerate(pts)}
    ndof = 3 * N + 6 * len(pts)

    def dof(n, d):                                     # d 1-based
        return 3 * (n - 1) + d - 1 if n <= N else base[n] + d - 1

    def xyz(n):
        return np.asarray(md['nodes'][n], float)
    K = sp.lil_matrix((ndof, ndof))
    Ks = assemble_K(mesh, LinearElasticIsotropic(md['E'], md['nu']).get_D_matrix())
    Kt = sp.block_diag((Ks, sp.csr_matrix((ndof - 3 * N, ndof - 3 * N)))).tocsr()
    for a, b, d1, d2, k in md['springs']:
        i = dof(a, d1)
        K[i, i] += k
        if b is not None:
            j = dof(b, d2)
            K[j, j] += k
            K[i, j] -= k
            K[j, i] -= k
    pre_of = {j: pn for j, pn in md['pretension']}
    for j, bm in enumerate(md['beams']):
        a, b = bm['nodes']
        L = float(np.linalg.norm(xyz(b) - xyz(a)))
        e1 = (xyz(b) - xyz(a)) / L
        e2 = np.asarray(bm['n1'], float) - np.dot(bm['n1'], e1) * e1
        e2 /= np.linalg.norm(e2)
        R = np.vstack([e1, e2, np.cross(e1, e2)])
        T = np.kron(np.eye(4), R)
        kl = _beam_local(bm['E'], bm['nu'], bm['A'], bm['I'], bm['J'], bm['kGA'], L)
        idx = [dof(a, d) for d in range(1, 7)] + [dof(b, d) for d in range(1, 7)]
        if j in pre_of:                                # axial strain (Δu + s): extra column on the cut DOF s
            s = dof(pre_of[j], 1)
            bvec = np.zeros(13)
            bvec[[0, 6, 12]] = [-1, 1, 1]
            Tb = np.zeros((13, 13))
            Tb[:12, :12] = T
            Tb[12, 12] = 1
            kk = np.zeros((13, 13))
            kk[:12, :12] = kl
            kk[:12, :12][np.ix_([0, 6], [0, 6])] -= kl[np.ix_([0, 6], [0, 6])]
            kk += (bm['E'] * bm['A'] / L) * np.outer(bvec, bvec)
            kg = Tb.T @ kk @ Tb
            idx = idx + [s]
        else:
            kg = T.T @ kl @ T
        K[np.ix_(idx, idx)] += kg
    K = (Kt + K.tocsr()).tocsr()
    if md.get('dmig'):                                 # K2GG: symmetric DMIG given as one triangle
        r_, c_, v_ = [], [], []
        for ((ga, ca), (gb, cb)), v in md['dmig'].items():
            i, j = dof(ga, ca), dof(gb, cb)
            r_ += [i] if i == j else [i, j]
            c_ += [j] if i == j else [j, i]
            v_ += [v] if i == j else [v, v]
        K = (K + sp.csr_matrix((v_, (r_, c_)), shape=K.shape)).tocsr()
    rows = []                                          # homogeneous constraints {dof: coefficient}
    for ref, items in md['kinematic']:
        xr = xyz(ref)
        for n, comps in items:
            r = xyz(n) - xr
            for c in comps:                            # u_n,c − u_r,c − (θ × r)_c = 0 (c 0-based)
                a1, a2 = (c + 1) % 3, (c + 2) % 3      # (θ × r)_c = θ_a1 r_a2 − θ_a2 r_a1
                rows.append({dof(n, c + 1): 1.0, dof(ref, c + 1): -1.0, dof(ref, 4 + a1): -r[a2],
                             dof(ref, 4 + a2): r[a1]})
    for terms in md.get('equations', []):
        row = {}
        for n, d, a in terms:
            row[dof(n, d)] = row.get(dof(n, d), 0.0) + a
        rows.append(row)
    for ref, ns, ws in md['distributing']:
        xr = xyz(ref)
        Gs = []
        for n in ns:
            r = xyz(n) - xr
            Gs.append(np.hstack([np.eye(3), -np.array([[0, -r[2], r[1]], [r[2], 0, -r[0]], [-r[1], r[0], 0]])]))
        w = np.asarray(ws)
        M = sum(wi * G.T @ G for wi, G in zip(w, Gs))
        Am = np.linalg.solve(M, np.hstack([wi * G.T for wi, G in zip(w, Gs)]))
        for d in range(6):
            row = {dof(ref, d + 1): 1.0}
            for k, n in enumerate(ns):
                for c in range(3):
                    row[dof(n, c + 1)] = row.get(dof(n, c + 1), 0.0) - Am[d, 3 * k + c]
            rows.append(row)
    used = np.zeros(ndof, bool)
    used[np.flatnonzero(np.abs(K).sum(1).A.ravel())] = True
    for row in rows:
        used[list(row)] = True
    u_prev = np.zeros(ndof)
    if md.get('combine'):                              # SUBCOM: independent subcases summed
        total = np.zeros(3 * N)
        for st in md['combine']:
            _, u = solve_model({**md, 'steps': [st], 'combine': None})
            total += u.ravel()
        return X, total.reshape(-1, 3)
    for st in md['steps']:
        F = np.zeros(ndof)
        for (n, d), v in st['loads'].items():
            F[dof(n, d)] += v
        for faces, p in st['dsload']:
            F[:3 * N] += _pressure_force(X, md['solid'], faces, p, 3 * N)
        for g in st['grav']:
            F[:3 * N] += tb.body_load(X, md['solid'], md['rho'] * g, 3 * N)
        cons = [(row, 0.0) for row in rows]
        cons += [({dof(n, d): 1.0}, v) for (n, d), v in st['presc'].items()]
        cons += [({dof(n, d): 1.0}, u_prev[dof(n, d)]) for n, d in st['fixed']]
        held = {dof(n, d) for n, d in st['presc']} | {dof(n, d) for n, d in st['fixed']}
        cons += [({i: 1.0}, 0.0) for i in np.flatnonzero(~used) if int(i) not in held]
        r_, c_, v_, g = [], [], [], []
        for k, (row, val) in enumerate(cons):
            for i, a in row.items():
                r_.append(k)
                c_.append(i)
                v_.append(a)
            g.append(val)
        sc = float(np.median(np.abs(K.diagonal())[K.diagonal() != 0]))   # scaled multipliers: conditioning
        C = sp.csr_matrix((np.asarray(v_) * sc, (r_, c_)), shape=(len(cons), ndof))
        S = sp.bmat([[K, C.T], [C, None]]).tocsc()
        x = spsolve(S, np.concatenate([F, np.asarray(g) * sc]))
        u_prev = x[:ndof]
    return X, u_prev[:3 * N].reshape(-1, 3)


def _tri_set(md_solid, faces):
    return {tuple(sorted(md_solid[e][list(cr)])) for e, cr in faces}


def check_assembly_case(name, spec, tol_inp=1e-9, tol_bdf=5e-8):
    """Deck → full reader → independent solve (couplings, springs, beams, preload steps) = the kernel; with ties or
    contacts: their surfaces (triangles), tolerance and μ fed back to the kernel as explicit face sets = the run."""
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    u_ref = np.asarray(res['displacement']).reshape(-1, 3)
    scale = np.abs(u_ref).max()
    paired = bool(spec.get('ties') or spec.get('contacts'))
    tol_u = 1e-7 if (mesh.n_dof_structural > 6000 or paired) else None
    ok, msgs = True, []
    with tempfile.TemporaryDirectory() as td:
        for fmt, tol in (('inp', tol_inp), ('bdf', tol_bdf)):
            p = os.path.join(td, f'deck.{fmt}')
            open(p, 'w', encoding='utf-8').write(write_deck(mesh, spec, fmt, name))
            md = (read_inp_model if fmt == 'inp' else read_bdf_model)(p)
            if paired:
                u, extra = _round_trip(spec, mesh, md, fmt, k)
            else:
                _, u = solve_model(md)
                extra = (f'{len(md["kinematic"])} rígidos, '
                         f'{len(md["distributing"]) + len(md.get("equations", [])) // 6} distribuidos, '
                         f'{len(md["springs"])} muelles, {len(md["beams"])} vigas, {len(md["steps"])} pasos')
            eu = np.abs(u - u_ref).max() / scale
            good = eu < (tol_u or tol)
            ok &= good
            msgs.append(f'{fmt}: u {eu:.1e} ({extra}), {os.path.getsize(p) / 1e3:.0f} kB')
    print(f'   {"✓" if ok else "✗"} {name} (|u| máx {scale * 1e3:.4g} mm): ' + ' · '.join(msgs))
    return ok


def _round_trip(spec, mesh, md, fmt, k):
    """The deck's tie / contact surfaces as explicit face sets of an inline copy of the mesh → kernel."""
    from app.design.services.fem.export_deck import _pairs
    el = md['solid']
    assert np.array_equal(el, mesh.elements)
    fs = {kk: np.asarray(v).tolist() for kk, v in mesh.face_sets.items()}
    s2 = {kk: v for kk, v in spec.items() if kk not in ('mesh_params',)}
    s2.update({'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist()})
    notes = []
    for key, deck, kind in (('ties', md['ties'], 'tie'), ('contacts', md['contacts'], 'contacto')):
        if not spec.get(key):
            continue
        ref = _pairs(mesh, spec[key], kind)                    # what the kernel paired (to count only)
        assert len(ref) == len(deck), f'{kind}: {len(deck)} pares en el mazo, {len(ref)} en el kernel'
        out = []
        for j, (sf, mf, val) in enumerate(deck):
            sn, mn = f'DECK_{kind}{j}_S', f'DECK_{kind}{j}_M'
            fs[sn] = [_tri(el[e], cr) for e, cr in sf]
            fs[mn] = [_tri(el[e], cr) for e, cr in mf]
            same = (_tri_set(el, sf) == {tuple(sorted(t[:3])) for t in np.asarray(ref[j]['st'])}
                    and _tri_set(el, mf) == {tuple(sorted(t[:3])) for t in np.asarray(ref[j]['mt'])})
            notes.append(f'{len(sf)}/{len(mf)} caras{"" if same else " ≠"}')
            if kind == 'tie':
                out.append({'master': mn, 'slave': sn, 'tolerance': val})
            else:
                search = md['search'][j] if fmt == 'bdf' else ref[j]['tol']
                out.append({'master': mn, 'slave': sn, 'friction': val, 'search': search})
            if not same:
                raise AssertionError(f'{kind} {j}: superficies distintas de las del kernel')
        s2[key] = out
    s2['face_sets'] = fs
    if fmt == 'inp' and spec.get('contacts'):
        s2['contact_settings'] = {**(spec.get('contact_settings') or {}), 'load_steps': int(round(1 / md['inc']))}
    r2 = k.solve_sync(s2)
    return np.asarray(r2['displacement']).reshape(-1, 3), ', '.join(notes)


def beam(order=2, loads=None, bcs=None, n=12):
    return {'mesh_source': 'cantilever', 'tier': 1,
            'mesh_params': {'length': 0.5, 'width': 0.025, 'height': 0.025, 'n_along_length': n, 'order': order},
            'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
            'bcs': bcs or [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': loads or [{'face_set': 'tip', 'force': [0, 0, -1000]}]}


def assembly_cases():
    """(name, spec) of the assembly cases (inline meshes of fem/connectors.merge_meshes)."""
    from app.design.services.fem import connectors as cn
    from app.design.services.fem.mesh import FEMMesh
    E, NU = 210e9, 0.3

    def grid(x, y, z, n, order=2):
        return FEMMesh.generate_grid(np.linspace(*x, n[0] + 1), np.linspace(*y, n[1] + 1),
                                     np.linspace(*z, n[2] + 1), order=order)

    def inline(mesh, **kw):
        s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
             'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
             'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850.0},
             'bcs': [], 'loads': [], 'tier': 2}
        s.update(kw)
        return s

    out = []
    a = grid((0, .04), (0, .04), (0, .01), (3, 3, 2))
    b = grid((0, .04), (0, .04), (.015, .025), (2, 2, 2))
    m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
    out.append(('tornillo pretensado + muelle a tierra + acoplamientos rígido / distribuidos + giro y desplazamiento '
                'remotos', inline(
                    m, bcs=[{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                            {'reference': 'top', 'dofs': [2, 5], 'values': [-1e-5, 0]}],
                    loads=[{'face_set': 'B_x1', 'force': [200, 0, 0]}, {'reference': 'top', 'moment': [0, 0, 5]}],
                    couplings=[{'ref': 'ha', 'face_set': 'A_z1', 'kind': 'rigid'},
                               {'ref': 'hb', 'face_set': 'B_z0', 'kind': 'distributing'},
                               {'ref': 'top', 'face_set': 'B_z1', 'kind': 'distributing'}],
                    connectors=[{'kind': 'bolt', 'a': 'ha', 'b': 'hb', 'diameter': 0.008, 'preload': 1e4},
                                {'kind': 'spring', 'a': 'top', 'b': None,
                                 'stiffness': [1e7, 1e7, 1e7, 1e4, 1e4, 1e4]}])))
    bm = grid((0, .2), (0, .02), (0, .02), (10, 2, 2))
    out.append(('viga: acoplamiento rígido sobre una cara con apoyo parcial + muelle entre dos puntos', inline(
        bm, bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                 {'face_set': 'y0', 'dofs': [1], 'values': [0]}],
        loads=[{'reference': 'tip', 'force': [0, 0, -300], 'moment': [2, 0, 0]}],
        couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid', 'point': [.21, .01, .01]},
                   {'ref': 'mid', 'face_set': 'z1', 'kind': 'distributing'}],
        connectors=[{'kind': 'spring', 'a': 'tip', 'b': 'mid', 'stiffness': [0, 0, 2e6, 0, 0, 0]}])))
    l1 = grid((0, .1), (0, .02), (0, .02), (5, 2, 2))
    l2 = grid((.1, .2), (0, .02), (0, .02), (4, 3, 3))
    cut = cn.merge_meshes([(l1, 'L_'), (l2, 'R_')])
    for tie, what in (([{'master': 'L_x1', 'slave': 'R_x0'}], 'caras'), ([{'auto': True}], 'automático')):
        out.append((f'viga cortada con mallas distintas: tie {what} + fuerza remota rígida', inline(
            cut, bcs=[{'face_set': 'L_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            loads=[{'reference': 'tip', 'force': [0, 0, -500]}], ties=tie,
            couplings=[{'ref': 'tip', 'face_set': 'R_x1', 'kind': 'rigid'}])))
    lo = grid((0, .05), (0, .05), (0, .02), (4, 4, 2), 1)
    up = grid((0, .05), (0, .05), (.02, .04), (3, 5, 2), 1)
    blk = cn.merge_meshes([(lo, 'A_'), (up, 'B_')])
    out.append(('bloque arrastrado con rozamiento μ 0.3 (desliza)', inline(
        blk, bcs=[{'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
                  {'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                  {'face_set': 'B_z1', 'dofs': [0], 'values': [1e-4]}],
        loads=[{'face_set': 'B_z1', 'pressure': 1e6}],
        contacts=[{'master': 'A_z1', 'slave': 'B_z0', 'friction': 0.3}])))
    top = grid((0, .04), (0, .04), (.01, .02), (3, 3, 2))
    bot = grid((0, .04), (0, .04), (0, .01), (2, 2, 2))
    joint = cn.merge_meshes([(top, 'T_'), (bot, 'B_')])
    out.append(('unión atornillada sin tie: contacto automático μ 0.2 + pretensado + carga separadora', inline(
        joint, bcs=[{'reference': 'nut', 'dofs': list(range(6)), 'values': [0] * 6}],
        loads=[{'face_set': 'T_z1', 'force': [0, 0, 5e3]}],
        contacts=[{'auto': True, 'friction': 0.2}], contact_settings={'load_steps': 2},
        couplings=[{'ref': 'head', 'face_set': 'T_z1', 'kind': 'rigid', 'point': [.02, .02, .02]},
                   {'ref': 'nut', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.02, .02, 0.0]}],
        connectors=[{'kind': 'bolt', 'a': 'head', 'b': 'nut', 'diameter': 0.008, 'preload': 1e4}])))
    return out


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

    print('2. Uniones y contacto: lector completo + resolución independiente (MPC, muelles, vigas, pretensado en dos '
          'pasos); tie / contacto: sus superficies devueltas al kernel')
    for name, spec in assembly_cases():
        ok &= check_assembly_case(name, spec)

    if a.server:
        ok &= server(a.server, a.keep)
    print('HITO OK' if ok else 'HITO FALLA')
    return 0 if ok else 1


def server(S, keep):
    import requests
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    print('3. Servidor: estudio viga → run (cola) → GET /export → releer y resolver')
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

    # graph study with an assembly: parametric beam + remote moment + spring to ground (CONNECTOR)
    gid = requests.post(f'{G}/', json={'name': 'HITO exportación uniones', 'tier': 1}).json()['id']
    add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 12,
                             'element_order': 2})
    add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850})
    add('BC', 'Empotramiento', {'bc_type': 'fixed', 'face_set': 'fixed'})
    add('LOAD', 'Momento remoto', {'load_type': 'remote_force', 'magnitude': 0, 'face_set': 'tip',
                                   'coupling': 'rigid', 'moment_y': 100.0})
    add('CONNECTOR', 'Muelle', {'connector_type': 'spring', 'face_set': 'tip', 'to_ground': True,
                                 'coupling': 'distributing', 'kz': 50.0, 'k_unit': 'N/mm'})
    run_id = requests.post(f'{V}/{gid}/run', json={}).json().get('run_id')
    t0, st = time.perf_counter(), 'queued'
    while time.perf_counter() - t0 < 120 and st not in ('done', 'failed'):
        time.sleep(1)
        st = requests.get(f'{V}/{run_id}/status').json().get('status')
    good = st == 'done'
    if good:
        res = requests.get(f'{V}/{run_id}/results').json()
        umax = next((float(f['data_max']) for f in res['fields'] if f['name'] == 'displacement_magnitude'), 0.0)
        with tempfile.TemporaryDirectory() as td:
            for fmt in ('inp', 'bdf'):
                r = requests.get(f'{V}/{run_id}/export', params={'format': fmt})
                p = os.path.join(td, f'run.{fmt}')
                open(p, 'wb').write(r.content)
                if r.status_code != 200:
                    print(f'   ✗ {fmt} (uniones): HTTP {r.status_code} {r.text[:200]}')
                    good = False
                    continue
                md = (read_inp_model if fmt == 'inp' else read_bdf_model)(p)
                _, u = solve_model(md)
                um = float(np.sqrt((u ** 2).sum(1)).max())
                g = umax > 0 and abs(um / umax - 1) < 1e-8
                good &= g
                print(f'   {"✓" if g else "✗"} {fmt} (estudio con momento remoto + muelle a tierra): '
                      f'{len(md["kinematic"])} rígido, {len(md["distributing"])} distribuido, '
                      f'{len(md["springs"])} muelle(s); |u| máx releído {um * 1e3:.6f} mm vs run {umax * 1e3:.6f} mm')
    else:
        print(f'   ✗ run con uniones {st}')
    ok &= good
    if not keep:
        requests.delete(f'{G}/{gid}', params={'cascade': 1})
    return ok


if __name__ == '__main__':
    sys.exit(main())
