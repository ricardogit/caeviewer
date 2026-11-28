"""Export a linear static study to an Abaqus / CalculiX input deck (.inp) or a Nastran bulk-data deck (.bdf, SOL 101).

What is written (SI units: m, N, Pa, kg/m³):
- mesh: T4 → C3D4 / CTETRA(4), T10 → C3D10 / CTETRA(10). The kernel's canonical element (positive volume: face 1-2-3
  seen counter-clockwise from node 4; mids 5:(1,2) 6:(2,3) 7:(3,1) 8:(1,4) 9:(2,4) 10:(3,4)) is the node order of
  both formats, so no permutation.
- material: linear elastic isotropic E, ν, ρ (*ELASTIC + *DENSITY / MAT1).
- supports: the prescribed values of ``assembler.dirichlet`` (later entries win, as in the kernel) grouped by
  (condition, DOF) into node sets → *BOUNDARY / SPC1 (zero) and SPC (non-zero).
- loads: pressure on a face set → element-face loads (*DSLOAD P / PLOAD4; positive = into the body in the kernel,
  Abaqus and Nastran solids alike); total force on a face set, node and node-set forces → the kernel's consistent
  nodal forces (*CLOAD / FORCE), so the deck reproduces the kernel's load vector exactly whatever the target code
  does with tractions; gravity and body forces → *DLOAD GRAV / GRAV (body force b = ρ·g).
- Abaqus only: every named face set of the mesh as an element surface ``FACE_<name>`` (+ node set) for editing.
- assemblies (fem/connectors.py, fem/contact.py), resolved exactly as the kernel resolves them (auto pairs, default
  tolerances, reference points at the area centroid, conflicts):
  * reference points → extra nodes / GRIDs after the mesh nodes (6 DOF); remote displacements / loads on them;
  * tie → *TIE (POSITION TOLERANCE, ADJUST=NO, surface to surface) / BGSET + BSURFS (glued contact);
  * rigid coupling → *COUPLING + *KINEMATIC / RBE2 on a node-based surface: the nodes are those the kernel couples
    (a supported or already tied component is left out, so the nodes are grouped by coupled components);
  * distributing coupling → *COUPLING + *DISTRIBUTING / RBE3 with the kernel's tributary-area weights given per node
    (node-based surface weights / WTi); a prescribed DOF of the reference → RBE3 UM on the face DOF with the largest
    coefficient (Nastran's dependent reference DOFs cannot carry an SPC);
  * spring → SPRING1 / SPRING2 / CELAS2 per non-zero component (global axes);
  * bolt → Timoshenko beam with the circular section, shear stiffness κGA (κ 0.9), the bolt's E, ν: CBAR + PBAR (K1 =
    K2 = κ, exact like the kernel's element) / a chain of ``BOLT_SEGMENTS`` B31 with *TRANSVERSE SHEAR STIFFNESS
    (B31 is linear: bending within ~1 % of the exact beam). Preload: *PRE-TENSION SECTION on the middle segment, step
    PRELOAD (preload alone, supports at zero) then step LOAD with the pretension node FIXED / BOLT + BOLTFOR + BOLTLD
    (Nastran computes the preload state first and locks the bolt the same way) = the kernel's semantics;
  * contact → *SURFACE INTERACTION (hard, *FRICTION μ) + *CONTACT PAIR, SMALL SLIDING, surface to surface, steps
    of 1 / load_steps / BCTSET (FRIC μ, MIND/MAXD ± the search distance) + BSURFS, case control BCSET.
  The surfaces of ties and contacts are written from the triangles the kernel pairs (auto: the slave body's faces
  within the tolerance, the master body's whole boundary; ``pairs`` keep only the chosen body pairs; the two faces of
  a pretension cut are never paired);
  * spot / seam welds (FASE 11.4) → one tie per nugget / seam strip on the kernel's patch of A (``weld_patches``);
  * washer couplings (``radius``) → the coupling on the kernel's faces within the radius (``coupling_faces``);
  * adhesive layer → .bdf: the kernel's exact layer stiffness Bᵀ C B (dual-mortar jump, consistent surface mass) as a
    symmetric DMIG added through K2GG; .inp: CalculiX tied penalty contact (*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=
    TIED with K = kn, *FRICTION stick slope = kt, *CLEARANCE 0) — the same layer, face-to-face integration;
  * solid bolt (meshed bolt cut by ``split_pretension``) → the cut mesh, one shortening node s per section and the
    kernel's rows u⁺ = u⁻ − s n (*EQUATION / MPC; DOFs with a support are left out, as the kernel drops them); s = 0
    without preload; with preload, .inp: step PRELOAD (*CLOAD P on s, supports at zero) then s FIXED + the loads;
    .bdf (linear): SUBCASE 1 = preload alone (s free, force P on s, supports at zero), SUBCASE 2 = the loads with s
    locked at zero, SUBCOM 3 = their sum (exactly the kernel's preload-then-lock state).

Anything else (other physics, non-isotropic or non-linear materials, time, thermal strains) → ExportError: the deck
must solve the same problem as the kernel or not be written. The target codes do not use the kernel's methods
(CalculiX / Abaqus ties are node to surface, contact is penalty or Lagrange): same model, results within their
discretisation differences.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import numpy as np

from app.design.services.fem import assembler as asm
from app.design.services.fem import tet_batch as tb

FORMATS = {'inp': 'Abaqus / CalculiX', 'bdf': 'Nastran (SOL 101)'}
FACE_LOCAL = np.array([[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]])   # Abaqus S1..S4 (corner indices)
OPPOSITE = np.array([3, 2, 0, 1])                                     # corner not on face S1..S4 (Nastran G34)
ISOTROPIC = (None, '', 'linear_elastic_isotropic', 'linear_elastic', 'isotropic')
# keys that make a condition belong to another physics or to a time history (informative keys pass)
FOREIGN_KEYS = {'temperature', 'heat_flux', 'convection', 'heat_source', 'voltage', 'surface_charge', 'velocity',
                'magnetic_potential', 'magnetic_flux', 'coil', 'concentration', 'species_flux', 'exchange',
                'species_source', 'point_source', 'hydraulic_head', 'recharge', 'well', 'leakage', 'sw_bc', 'wind',
                'outfall', 'history', 't_ramp', 'tide', 'discharge'}
LOAD_VALUES = ('force', 'force_per_node', 'pressure', 'gravity', 'body_force', 'moment')
BOLT_SEGMENTS = 10      # Abaqus bolt = chain of B31 (linear Timoshenko): bending error ~1/(4n²)


class ExportError(ValueError):
    pass


# ── spec checks ───────────────────────────────────────────────────────────────

def check_spec(spec: dict) -> None:
    """Raise ExportError unless the spec is a linear static structural study the decks can express."""
    phys = [p for p in (spec.get('physics') or ['structural'])]
    if phys != ['structural']:
        raise ExportError(f'Solo se exportan estudios estructurales estáticos lineales (física: {", ".join(phys)}).')
    mat = spec.get('material') or {}
    if mat.get('type') not in ISOTROPIC:
        raise ExportError(f'Material «{mat.get("type")}»: la exportación solo admite elástico lineal isótropo.')
    if not mat.get('E') or mat.get('nu') is None:
        raise ExportError('El material no tiene E y ν.')
    if spec.get('time'):
        raise ExportError('Los estudios transitorios no se exportan.')
    if spec.get('as_built') or spec.get('compensation'):
        raise ExportError('La geometría tal como se fabricó / compensada (escaneo, FASE 11.6) no se exporta todavía.')
    an = (spec.get('analysis') or {}).get('type')
    if an in ('harmonic', 'transient', 'spectrum', 'random'):
        raise ExportError('Solo se exportan estudios estáticos, modales y de pandeo (armónico, transitorio, espectro '
                          'de respuesta y vibración aleatoria todavía no).')
    if (spec.get('analysis') or {}).get('prestress'):
        raise ExportError('El modal pretensado todavía no se exporta (solo el modal sin pretensado).')
    if an == 'buckling':
        if spec.get('contacts'):
            raise ExportError('El pandeo lineal no admite contacto.')
        if any(c.get('preload') for c in spec.get('connectors') or []):
            raise ExportError('El pandeo con tornillos pretensados no se exporta (el pretensado no entra en σ₀).')
    if an == 'modal':
        if spec.get('contacts'):
            raise ExportError('El análisis modal no admite contacto.')
        if not float(mat.get('rho') or 0) > 0:
            raise ExportError('El análisis modal necesita la densidad ρ > 0.')
    for i, bc in enumerate(spec.get('bcs') or []):
        extra = set(bc) & FOREIGN_KEYS
        if extra or not ({'face_set', 'node_set', 'reference'} & set(bc)):
            raise ExportError(f'Condición {i + 1} ({bc.get("label") or "sin nombre"}): no exportable '
                              f'{sorted(extra)} (solo apoyos y desplazamientos impuestos en caras o nodos).')
    for i, ld in enumerate(spec.get('loads') or []):
        extra = set(ld) & FOREIGN_KEYS
        if extra or not any(k in ld for k in LOAD_VALUES):
            raise ExportError(f'Carga {i + 1} ({ld.get("label") or "sin nombre"}): no exportable '
                              f'{sorted(extra)} (solo fuerzas, presión, gravedad y fuerza volumétrica).')


# ── mesh helpers ─────────────────────────────────────────────────────────────

def face_elements(elements: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Boundary triangles → (element index, local face 0..3 = Abaqus S1..S4)."""
    corners = np.asarray(elements)[:, :4]
    keys = np.sort(corners[:, FACE_LOCAL].reshape(-1, 3), axis=1)
    tk = np.sort(np.asarray(tris)[:, :3], axis=1)
    _, inv = np.unique(np.concatenate([keys, tk]), axis=0, return_inverse=True)
    inv = inv.ravel()
    lookup = np.full(int(inv.max()) + 1, -1, np.int64)
    lookup[inv[:len(keys)]] = np.arange(len(keys))
    idx = lookup[inv[len(keys):]]
    if (idx < 0).any():
        raise ExportError(f'{int((idx < 0).sum())} triángulos de un conjunto de caras no son caras de elementos.')
    return idx // 4, idx % 4


def _name(s: str) -> str:
    s = re.sub(r'[^A-Za-z0-9_]', '_', str(s)).upper()
    return (s if s[:1].isalpha() else 'S' + s)[:60]


def _prescribed_groups(mesh, bcs):
    """[(bc index, dof 0..2, value, nodes)] from the kernel's dirichlet() result (later entries win)."""
    dofs, vals = asm.dirichlet(mesh, bcs)
    owner = {}
    for i, bc in enumerate(bcs):
        nodes = (np.unique(asm._face_tris(mesh, bc['face_set'])) if 'face_set' in bc
                 else asm._node_set(mesh, bc.get('node_set', '')))
        for d in [int(d) for d in bc.get('dofs', [0, 1, 2]) if int(d) in (0, 1, 2)]:
            for n in nodes:
                owner[3 * int(n) + d] = i
    groups: dict = {}
    for dof, v in zip(dofs, vals):
        groups.setdefault((owner[int(dof)], int(dof) % 3, float(v)), []).append(int(dof) // 3)
    return [(i, d, v, np.array(sorted(n), np.int64)) for (i, d, v), n in sorted(groups.items())]


def _loads(mesh, loads, rho):
    """Split the loads: nodal force vector (N, 3), pressures [(label, p, elem, face)], gravity [(label, g vector)]."""
    F = np.zeros((mesh.n_nodes, 3))
    pressures, grav, notes = [], [], []
    for i, ld in enumerate(loads):
        label = ld.get('label') or f'Carga {i + 1}'
        if 'face_set' in ld:
            tris = asm._face_tris(mesh, ld['face_set'])
            if ld.get('pressure') is not None and float(ld['pressure']) != 0:
                el, fc = face_elements(mesh.elements, tris)
                pressures.append((label, float(ld['pressure']), el, fc))
            if ld.get('force') is not None:
                Fi, area = tb.surface_load(mesh.nodes, mesh.elements, tris, mesh.n_dof_structural,
                                           total_force=ld['force'])
                F += Fi.reshape(-1, 3)
                notes.append(f'{label}: fuerza total {list(map(float, ld["force"]))} N repartida por área '
                             f'({area:.6g} m²) → fuerzas nodales consistentes')
        elif 'gravity' in ld or 'body_force' in ld:
            dens = float(ld.get('density', rho) or 0)
            if 'body_force' in ld:
                if dens <= 0:
                    raise ExportError(f'{label}: fuerza volumétrica sin densidad del material (GRAV = b/ρ).')
                g = np.asarray(ld['body_force'], float) / dens
            else:
                g = np.asarray(ld['gravity'], float)
            if abs(dens - rho) > 1e-12 * max(abs(rho), 1.0):
                raise ExportError(f'{label}: densidad de la carga ({dens}) distinta de la del material ({rho}).')
            grav.append((label, g))
        else:
            Fi = asm.assemble_F(mesh, [ld])
            F += Fi.reshape(-1, 3)
    return F, pressures, grav, notes


def _sets_lines(ids, per_line=16):
    return [', '.join(str(int(x)) for x in ids[k:k + per_line]) for k in range(0, len(ids), per_line)]


def _fnum(v: float) -> str:
    """Shortest round-trip repr, cut to the 20-character field CalculiX reads (more → 'more than 20 characters')."""
    s = repr(float(v))
    if len(s) > 20 and '0.' in s[:3]:                  # 0.0033333333333333335 → .0033333333333333335 (exact)
        s = s.replace('0.', '.', 1)
    for digits in range(16, 10, -1):
        if len(s) <= 20:
            break
        s = f'{float(v):.{digits}g}'
    return s


# ── assemblies: resolved like the kernel (fem/connectors.py, fem/contact.py) ─

def _node_entries(entries):
    return [e for e in entries or [] if 'reference' not in e], [e for e in entries or [] if 'reference' in e]


def _pairs(mesh, entries, kind):
    """ties / contacts → [{label, st, mt, tol, mu}] with the kernel's pairing and default distances."""
    from app.design.services.fem import connectors as cn
    from app.design.services.fem import contact as ct
    out, bodies = [], None
    key = 'tolerance' if kind == 'tie' else 'search'
    for i, e in enumerate(entries or []):
        label = e.get('label') or f'{kind} {i + 1}'
        mu = float(e.get('friction') or 0.0)
        if e.get('auto'):
            bf = tb.boundary_faces(mesh.elements)
            tol = float(e[key]) if e.get(key) else ((cn.AUTO_TIE_TOL if kind == 'tie' else ct.AUTO_SEARCH)
                                                    * cn.median_edge(mesh.nodes, bf))
            if bodies is None:
                bodies = cn.ConstrainedSystem.__new__(cn.ConstrainedSystem)
                bodies.mesh = mesh
                bodies.labels, bodies.n_bodies = cn.body_labels(mesh.elements, mesh.n_nodes)
                secs = getattr(mesh, 'pretension', None) or []    # the two faces of a pretension cut never pair
                bodies.cut_nodes = (np.concatenate([np.concatenate([s['minus'], s['plus']]) for s in secs])
                                    if secs else np.zeros(0, np.int64))
            found = bodies.touching_pairs(tol)
            if not found:
                raise ExportError(f'«{label}»: no se encontraron cuerpos en contacto (distancia {tol * 1e3:.3g} mm).')
            found = bodies.select_pairs(e, found, label, tol)         # body pairs chosen in the assembly review
            out += [{'label': f'{label} ({s + 1}↔{m + 1})', 'st': st, 'mt': mt, 'tol': tol, 'mu': mu}
                    for s, m, st, mt in found]
        else:
            if not e.get('master') or not e.get('slave'):
                raise ExportError(f'«{label}»: faltan las caras maestras o esclavas.')
            mt, st = asm._face_tris(mesh, e['master']), asm._face_tris(mesh, e['slave'])
            tol = float(e[key]) if e.get(key) else ((cn.TIE_TOL if kind == 'tie' else ct.SEARCH)
                                                    * cn.median_edge(mesh.nodes, mt))
            out.append({'label': label, 'st': st, 'mt': mt, 'tol': tol, 'mu': mu})
    return out


def _assembly(mesh, spec: dict) -> dict | None:
    """Everything the decks need about ties, couplings, connectors, contacts and remote conditions, or None."""
    from app.design.services.fem import connectors as cn
    if not cn.has_connections(spec):
        return None
    try:
        return _assembly_inner(mesh, spec, cn)
    except cn.ConnectorError as e:
        raise ExportError(str(e))


def _assembly_inner(mesh, spec, cn):
    node_bcs, ref_bcs = _node_entries(spec.get('bcs'))
    _, ref_loads = _node_entries(spec.get('loads'))
    ties = _pairs(mesh, spec.get('ties'), 'tie')
    contacts = _pairs(mesh, spec.get('contacts'), 'contacto')
    dofs, _ = asm.dirichlet(mesh, node_bcs)
    presc_dofs = set(int(d) for d in dofs)
    taken = set(presc_dofs)                         # prescribed or already dependent node DOFs (first one wins)
    sections = []                                   # solid bolts: rows u⁺ = u⁻ − s n come first in the kernel too
    solid = [c for c in spec.get('connectors') or [] if c.get('kind') == 'solid_bolt']
    secs = list(getattr(mesh, 'pretension', None) or [])
    if len(secs) != len(solid):
        raise ExportError('La malla no tiene las secciones de pretensado de los tornillos sólidos '
                          '(connectors.split_pretension).')
    for c, s in zip(solid, secs):
        n = np.asarray(s['axis'], float)
        rows = [(int(jp), int(jm), a) for jm, jp in zip(s['minus'], s['plus']) for a in range(3)
                if 3 * int(jp) + a not in presc_dofs]
        taken.update(3 * jp + a for jp, _, a in rows)
        sections.append({'label': c.get('label') or s['label'], 'axis': n, 'point': np.asarray(s['point'], float),
                         'rows': rows, 'preload': float(c.get('preload') or 0.0), 'n_pairs': len(s['plus'])})
    couplings = list(spec.get('couplings') or [])
    if ties and any(c.get('kind', 'distributing') == 'rigid' for c in couplings):
        for t in ties:                              # the kernel's tied slave nodes take their 3 DOFs first
            W, sl, _ = cn.mortar_operator(mesh.nodes, t['st'], t['mt'], t['tol'])
            master = set(np.unique(t['mt']).tolist())
            for n in (sl if W is not None else []):
                if int(n) not in master:
                    taken.update(3 * int(n) + a for a in range(3))
    refs, cps = {}, []
    for c in couplings:
        ref = c.get('ref') or c.get('label')
        if not ref or ref in refs:
            raise ExportError(f'Acoplamiento sin nombre o repetido: «{ref}».')
        refs[ref] = len(refs)
        kind = c.get('kind', 'distributing')
        label = c.get('label') or ref
        tris = cn.coupling_faces(mesh, c)               # washer / head radius: the kernel's faces
        nodes, w = cn.face_weights(mesh.nodes, tris)
        X = mesh.nodes[nodes]
        xr = np.asarray(c['point'], float) if c.get('point') is not None else (w[:, None] * X).sum(0) / w.sum()
        G = np.concatenate([np.broadcast_to(np.eye(3), (len(nodes), 3, 3)), -cn._cross(X - xr)], axis=2)

        def moment(sel):
            M = np.einsum('m,mai,maj->ij', w[sel], G[sel], G[sel])
            return None if not sel.any() or np.linalg.cond(M) > 1e12 else M

        rec = {'ref': ref, 'r': refs[ref], 'label': label, 'kind': kind, 'point': xr, 'nodes': nodes, 'weights': w,
               'tris': np.asarray(tris), 'radius': float(c.get('radius') or 0.0)}
        if kind == 'rigid':
            busy = np.array([any(3 * int(n) + a in taken for a in range(3)) for n in nodes])
            if busy.any() and moment(~busy) is None:
                raise ExportError(f'Acoplamiento «{label}»: sus caras ya están sujetas por otra unión o apoyo; el '
                                  'kernel hace seguir el punto a esos nodos, algo que los formatos no expresan.')
            groups: dict = {}
            for n in nodes:
                comps = tuple(a for a in range(3) if 3 * int(n) + a not in taken)
                taken.update(3 * int(n) + a for a in comps)
                if comps:
                    groups.setdefault(comps, []).append(int(n))
            rec['groups'] = [(comps, np.array(ns, np.int64)) for comps, ns in sorted(groups.items())]
            rec['n_partial'] = int(len(nodes) - sum(len(ns) for comps, ns in groups.items() if len(comps) == 3))
        elif kind == 'distributing':
            M = moment(np.ones(len(nodes), bool))
            if M is None:
                raise ExportError(f'Acoplamiento «{label}»: las caras no fijan las rotaciones (nodos alineados).')
            rec['A'] = np.linalg.solve(M, np.einsum('m,maj->jma', w, G).reshape(6, -1))   # (6, 3m) u_ref = A u
        else:
            raise ExportError(f'Acoplamiento «{label}»: tipo «{kind}» (rigid | distributing).')
        cps.append(rec)

    def ref_index(name, what):
        if name not in refs:
            raise ExportError(f'{what} usa el punto de referencia «{name}», que no existe.')
        return refs[name]

    rbcs = []
    for b in ref_bcs:
        r = ref_index(b['reference'], f'La condición «{b.get("label", "")}»')
        offs = [int(d) for d in b.get('dofs', range(6))]
        vals = list(b.get('values') or [0.0] * len(offs))
        vals += [0.0] * (len(offs) - len(vals))
        rbcs += [(r, d, float(v)) for d, v in zip(offs, vals)]
    presc_ref = {}
    for r, d, v in rbcs:                            # later entries win, as in the kernel
        presc_ref[(r, d)] = v
    rloads = []
    for ld in ref_loads:
        r = ref_index(ld['reference'], f'La carga «{ld.get("label", "")}»')
        rloads.append((r, np.concatenate([np.asarray(ld.get('force') or [0, 0, 0], float),
                                          np.asarray(ld.get('moment') or [0, 0, 0], float)])))
    for p in cn.weld_patches(mesh, spec.get('welds')):    # after the couplings, as in the kernel
        ties.append({'label': f'soldadura {p["name"]}', 'st': p['st'], 'mt': p['mt'], 'tol': p['tol'], 'mu': 0.0,
                     'weld': p['meta']['kind']})
    adhesives = cn.adhesive_layers(mesh, spec.get('adhesives'))
    mat = spec.get('material') or {}
    springs, bolts, masses = [], [], []
    for i, c in enumerate(spec.get('connectors') or []):
        label = c.get('label') or f'conector {i + 1}'
        if c.get('kind') == 'solid_bolt':
            continue                                # the pretension sections above
        a = ref_index(c.get('a'), f'La unión «{label}»')
        b = ref_index(c['b'], f'La unión «{label}»') if c.get('b') is not None else None
        if c.get('kind') == 'spring':
            k6 = np.asarray(c.get('stiffness') or [], float)
            if k6.shape != (6,) or (k6 < 0).any() or not k6.any():
                raise ExportError(f'«{label}»: el muelle necesita 6 rigideces ≥ 0.')
            springs.append({'label': label, 'a': a, 'b': b, 'k': k6})
        elif c.get('kind') == 'mass':
            masses.append({'label': label, 'a': a, 'm': float(c.get('mass') or 0),
                           'I': [float(x) for x in (c.get('inertia') or [0, 0, 0])]})
            if masses[-1]['m'] <= 0:
                raise ExportError(f'«{label}»: la masa puntual necesita masa > 0.')
        elif c.get('kind') == 'bolt':
            d = float(c.get('diameter') or 0)
            E = float(c.get('E') or mat.get('E') or 0)
            nu = float(c.get('nu') if c.get('nu') is not None else mat.get('nu', 0.3))
            if b is None or d <= 0 or E <= 0:
                raise ExportError(f'«{label}»: el tornillo necesita dos puntos, diámetro y E > 0.')
            xa, xb = cps[a]['point'], cps[b]['point']
            L = float(np.linalg.norm(xb - xa))
            if L <= 0:
                raise ExportError(f'«{label}»: los dos extremos del tornillo coinciden.')
            e1 = (xb - xa) / L
            t = np.eye(3)[np.argmin(np.abs(e1))]
            e2 = np.cross(e1, t)
            e2 /= np.linalg.norm(e2)
            A, I = np.pi * d ** 2 / 4, np.pi * d ** 4 / 64
            bolts.append({'label': label, 'a': a, 'b': b, 'd': d, 'E': E, 'nu': nu, 'A': A, 'I': I, 'J': 2 * I,
                          'kGA': cn.SHEAR_K * E / (2 * (1 + nu)) * A, 'L': L, 'e1': e1, 'e2': e2,
                          'preload': float(c.get('preload') or 0.0)})
        else:
            raise ExportError(f'«{label}»: tipo de unión «{c.get("kind")}» desconocido (spring | bolt | '
                              'solid_bolt | mass).')
    steps = int((spec.get('contact_settings') or {}).get('load_steps') or 1)
    return {'ties': ties, 'contacts': contacts, 'couplings': cps, 'refs': refs, 'ref_bcs': presc_ref,
            'ref_loads': rloads, 'springs': springs, 'bolts': bolts, 'masses': masses, 'load_steps': max(1, steps),
            'adhesives': adhesives, 'sections': sections}


def _prepare(mesh, spec):
    """The solid bolts need the cut mesh (kernel: ``split_pretension`` after the mesh build, FEMKernel.deck_mesh)."""
    if any(c.get('kind') == 'solid_bolt' for c in spec.get('connectors') or []) and \
            not getattr(mesh, 'pretension', None):
        from app.design.services.fem import connectors as cn
        try:
            mesh = cn.split_pretension(mesh, spec['connectors'])
        except cn.ConnectorError as e:
            raise ExportError(str(e))
    return mesh


def adhesive_matrix(A, n_nodes: int):
    """Σ Bᵀ C B of the adhesive layers on the node DOFs (3N × 3N, symmetric) = the kernel's layer stiffness."""
    import scipy.sparse as sp
    K = sp.csr_matrix((3 * n_nodes, 3 * n_nodes))
    for a in A['adhesives']:
        K = K + (a['B'].T @ a['Cb'] @ a['B']).tocsr()
    K = 0.5 * (K + K.T)
    K.eliminate_zeros()
    return K.tocsr()


# ── Abaqus / CalculiX ────────────────────────────────────────────────────────

def write_inp(mesh, spec: dict, title: str = '') -> str:
    check_spec(spec)
    mesh = _prepare(mesh, spec)
    mat = spec['material']
    rho = float(mat.get('rho') or 0.0)
    bcs, _ = _node_entries(spec.get('bcs'))
    loads, _ = _node_entries(spec.get('loads'))
    groups = _prescribed_groups(mesh, bcs)
    F, pressures, grav, notes = _loads(mesh, loads, rho)
    A = _assembly(mesh, spec)
    etype = 'C3D10' if mesh.elements.shape[1] == 10 else 'C3D4'
    N, NE = mesh.n_nodes, len(mesh.elements)
    contact = bool(A and (A['contacts'] or A['adhesives']))
    modal = spec.get('analysis') or {} if (spec.get('analysis') or {}).get('type') == 'modal' else None
    buckle = spec.get('analysis') or {} if (spec.get('analysis') or {}).get('type') == 'buckling' else None
    if A and A['adhesives'] and (modal or buckle):
        raise ExportError('El adhesivo en un análisis modal o de pandeo no se exporta al .inp (CalculiX lo modela '
                          'como contacto TIED, que necesita un paso estático): usa el .bdf (DMIG).')
    kind_txt = (f'Modal ({modal.get("n_modes", 10)} modes).' if modal else
                f'Linear buckling (*BUCKLE, {buckle.get("n_modes", 4)} modes; the loads are the reference '
                'loads).' if buckle else
                'Static with contact.' if contact else 'Linear static.')
    L = ['*HEADING', (title or 'CAE Viewer study')[:80],
         f'** Exported by CAE Viewer {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Units: m, N, Pa, kg/m3.',
         f'** {N} nodes, {NE} {etype} elements. ' + kind_txt]
    L += [f'** {n}' for n in notes]
    L += [f'** CalculiX: {n}' for n in _calculix_limits(A)]
    if A and A['adhesives']:
        L.append('** Abaqus: PRESSURE-OVERCLOSURE=TIED is CalculiX syntax; in Abaqus use *COHESIVE BEHAVIOR '
                 '(uncoupled Knn = K, Kss = Ktt = the stick slope) on the same contact pairs.')
    L.append('*NODE, NSET=NALL')
    L += [f'{k + 1}, {_fnum(x)}, {_fnum(y)}, {_fnum(z)}' for k, (x, y, z) in enumerate(mesh.nodes)]
    model, pre_nodes, zero_nodes = (_inp_assembly(mesh, A, L) if A else ([], [], []))
    L.append(f'*ELEMENT, TYPE={etype}, ELSET=EALL')
    L += [f'{k + 1}, ' + ', '.join(str(int(n) + 1) for n in e) for k, e in enumerate(mesh.elements)]

    for fs in sorted(mesh.face_sets):                                  # named faces, for editing in the target code
        tris = np.asarray(mesh.face_sets[fs])
        if not len(tris):
            continue
        nm = 'FACE_' + _name(fs)
        L += _surface(nm, *face_elements(mesh.elements, tris))
        L.append(f'*NSET, NSET={nm}')
        L += _sets_lines(np.unique(tris) + 1)

    for i, d, v, nodes in groups:
        L.append(f'*NSET, NSET=BC{i + 1}_{"XYZ"[d]}')
        L += _sets_lines(nodes + 1)
    for k, (label, p, el, fc) in enumerate(pressures):
        L.append(f'** pressure: {label}')
        L += _surface(f'PRESS{k + 1}', el, fc)

    L += ['*MATERIAL, NAME=MAT1', '*ELASTIC', f'{_fnum(mat["E"])}, {_fnum(mat["nu"])}']
    if rho > 0:
        L += ['*DENSITY', _fnum(rho)]
    L += ['*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1']
    L += model
    masses = A['masses'] if A else []
    for k, pm in enumerate(masses):                     # point masses on the reference nodes
        L += [f'** point mass {pm["label"]}', f'*ELEMENT, TYPE=MASS, ELSET=PMASS{k + 1}',
              f'{NE + 900001 + k}, {N + 1 + pm["a"]}', f'*MASS, ELSET=PMASS{k + 1}', _fnum(pm['m'])]
        if any(pm['I']):
            L += [f'*ELEMENT, TYPE=ROTARYI, ELSET=PROT{k + 1}', f'{NE + 950001 + k}, {N + 1 + pm["a"]}',
                  f'*ROTARY INERTIA, ELSET=PROT{k + 1}', ', '.join(_fnum(x) for x in pm['I']) + ', 0., 0., 0.']
    L.append('')
    ref_bcs = sorted(A['ref_bcs'].items()) if A else []
    if modal:                                           # *FREQUENCY: supports at zero, no loads, no preload
        L += ['*STEP, NAME=MODES', '*FREQUENCY', str(int(modal.get('n_modes') or 10))]
        L += [ln for ln in boundary_lines(groups, ref_bcs, N, [n for n, _ in pre_nodes] + zero_nodes)]
        L += ['*NODE FILE', 'U', '*END STEP', '']
        return '\n'.join(L)

    def boundary(zero: bool):
        out = []
        if groups or ref_bcs or zero_nodes:
            out.append('*BOUNDARY')
            for i, d, v, _ in groups:
                out.append(f'BC{i + 1}_{"XYZ"[d]}, {d + 1}, {d + 1}' + (f', {_fnum(v)}' if v != 0 and not zero else ''))
            for (r, d), v in ref_bcs:
                out.append(f'{N + 1 + r}, {d + 1}, {d + 1}' + (f', {_fnum(v)}' if v != 0 and not zero else ''))
            out += [f'{n}, 1, 1' for n in zero_nodes]   # solid bolts without preload: no shortening
        return out

    def static(name):
        if buckle:
            return ['*STEP, NAME=BUCKLE', '*BUCKLE', str(int(buckle.get('n_modes') or 4))]
        if contact:
            n = A['load_steps']
            return [f'*STEP, NAME={name}, NLGEOM=NO, INC=1000', '*STATIC', f'{_fnum(1.0 / n)}, 1.0']
        return [f'*STEP, NAME={name}', '*STATIC']

    if pre_nodes:                                                       # preload alone, then the bolts are locked
        L += ['** Step 1: bolt preload alone (supports at zero); step 2: bolt lengths locked + the loads']
        L += static('PRELOAD') + boundary(True) + ['*CLOAD']
        L += [f'{pn}, 1, {_fnum(P)}' for pn, P in pre_nodes]
        L += ['*NODE FILE', 'U, RF', '*EL FILE', 'S, E', '*END STEP']
    L += static('LOAD') + boundary(False)
    if pre_nodes:
        L.append('*BOUNDARY, FIXED')
        L += [f'{pn}, 1, 1' for pn, _ in pre_nodes]
    nz = np.argwhere(F != 0)
    ref_F = [(r, c, v) for r, f6 in (A['ref_loads'] if A else []) for c, v in enumerate(f6) if v != 0]
    if len(nz) or ref_F or pre_nodes:
        L.append('*CLOAD, OP=NEW' if pre_nodes else '*CLOAD')
        L += [f'{n + 1}, {c + 1}, {_fnum(F[n, c])}' for n, c in nz]
        L += [f'{N + 1 + r}, {c + 1}, {_fnum(v)}' for r, c, v in ref_F]
    if pressures:
        L.append('*DSLOAD')
        L += [f'PRESS{k + 1}, P, {_fnum(p)}' for k, (_, p, _, _) in enumerate(pressures)]
    if grav:
        L.append('*DLOAD')
        for label, g in grav:
            gm = float(np.linalg.norm(g))
            if gm > 0:
                for es in ['EALL'] + [f'PMASS{k + 1}' for k in range(len(masses))]:
                    L.append(f'{es}, GRAV, {_fnum(gm)}, ' + ', '.join(_fnum(c / gm) for c in g))
    L += (['*NODE FILE', 'U', '*END STEP', ''] if buckle else
          ['*NODE FILE', 'U, RF', '*EL FILE', 'S, E', '*END STEP', ''])
    return '\n'.join(L)


def boundary_lines(groups, ref_bcs, N, zero_nodes=()):
    """*BOUNDARY with every support at zero (modal step); solid-bolt shortenings at zero (no preload in a modal)."""
    if not (groups or ref_bcs or zero_nodes):
        return []
    return (['*BOUNDARY'] + [f'BC{i + 1}_{"XYZ"[d]}, {d + 1}, {d + 1}' for i, d, v, _ in groups]
            + [f'{N + 1 + r}, {d + 1}, {d + 1}' for (r, d), v in ref_bcs] + [f'{n}, 1, 1' for n in zero_nodes])


def _inp_assembly(mesh, A, L):
    """Reference / bolt / pretension nodes appended to L (inside the *NODE block); → (model-data lines written after
    the sections, [(pretension node, preload)], [shortening nodes held at zero])."""
    N, NE = mesh.n_nodes, len(mesh.elements)
    cps = A['couplings']
    if cps:
        L.append('** reference points (6 DOF), one per coupling')
        L += [f'{N + 1 + c["r"]}, ' + ', '.join(_fnum(x) for x in c['point']) for c in cps]
    nid, eid = N + len(cps), NE
    M, pre = [], []
    for k, t in enumerate(A['ties']):
        M.append(f'** tie {t["label"]}: dual mortar in the kernel; here surface-to-surface, no node adjustment')
        M += _surface(f'TIE{k + 1}_S', *face_elements(mesh.elements, t['st']))
        M += _surface(f'TIE{k + 1}_M', *face_elements(mesh.elements, t['mt']))
        M += [f'*TIE, NAME=TIE{k + 1}, POSITION TOLERANCE={_fnum(t["tol"])}, ADJUST=NO, TYPE=SURFACE TO SURFACE',
              f'TIE{k + 1}_S, TIE{k + 1}_M']
    for c in cps:
        rn = N + 1 + c['r']
        nm = 'CPL' + str(c['r'] + 1)
        M.append(f'** coupling {c["label"]} ({c["kind"]}) → reference node {rn}')
        if c['kind'] == 'rigid':
            for g, (comps, ns) in enumerate(c['groups']):
                sn = f'{nm}_{g + 1}'
                M.append(f'*SURFACE, TYPE=NODE, NAME={sn}')
                M += [f'{int(n) + 1}' for n in ns]
                M += [f'*COUPLING, CONSTRAINT NAME={sn}, REF NODE={rn}, SURFACE={sn}', '*KINEMATIC']
                M += [f'{a + 1}, {a + 1}' for a in comps]
        else:                               # facial surface: CalculiX rejects node-based ones here and reads no
            M += _surface(nm, *face_elements(mesh.elements, c['tris']))   # weights; *EQUATION rows would leave
            M += [f'*COUPLING, CONSTRAINT NAME={nm}, REF NODE={rn}, SURFACE={nm}', '*DISTRIBUTING', '1, 6']
            # the reference without active rotations. Weights = the solver's tributary areas (kernel: lumped area,
            # T6 split in 4): CalculiX differs by ~0.2 % in the response to a remote moment.
    for k, s in enumerate(A['springs']):
        for comp in np.flatnonzero(s['k']):
            eid += 1
            es = f'SPR{k + 1}_{comp + 1}'
            if s['b'] is None:
                M += [f'*ELEMENT, TYPE=SPRING1, ELSET={es}', f'{eid}, {N + 1 + s["a"]}',
                      f'*SPRING, ELSET={es}', f'{comp + 1}', _fnum(s['k'][comp])]
            else:
                M += [f'*ELEMENT, TYPE=SPRING2, ELSET={es}', f'{eid}, {N + 1 + s["a"]}, {N + 1 + s["b"]}',
                      f'*SPRING, ELSET={es}', f'{comp + 1}, {comp + 1}', _fnum(s['k'][comp])]
    for k, b in enumerate(A['bolts']):
        xa, xb = cps[b['a']]['point'], cps[b['b']]['point']
        ids = [N + 1 + b['a']]
        L.append(f'** bolt {b["label"]}: {BOLT_SEGMENTS - 1} interior nodes')
        for j in range(1, BOLT_SEGMENTS):
            nid += 1
            ids.append(nid)
            L.append(f'{nid}, ' + ', '.join(_fnum(x) for x in xa + (xb - xa) * j / BOLT_SEGMENTS))
        ids.append(N + 1 + b['b'])
        es = f'BOLT{k + 1}'
        M.append(f'*ELEMENT, TYPE=B31, ELSET={es}')
        first = eid + 1
        for j in range(BOLT_SEGMENTS):
            eid += 1
            M.append(f'{eid}, {ids[j]}, {ids[j + 1]}')
        M += [f'*MATERIAL, NAME={es}_MAT', '*ELASTIC', f'{_fnum(b["E"])}, {_fnum(b["nu"])}',
              f'*BEAM SECTION, ELSET={es}, MATERIAL={es}_MAT, SECTION=CIRC', _fnum(b['d'] / 2),
              ', '.join(_fnum(x) for x in b['e2']),
              '*TRANSVERSE SHEAR STIFFNESS', f'{_fnum(b["kGA"])}, {_fnum(b["kGA"])}']
        if b['preload']:
            nid += 1
            L.append(f'{nid}, ' + ', '.join(_fnum(x) for x in (xa + xb) / 2))
            M += [f'** preload {b["preload"]:g} N (axial force with the joint assembled)',
                  f'*PRE-TENSION SECTION, ELEMENT={first + BOLT_SEGMENTS // 2}, NODE={nid}']
            pre.append((nid, b['preload']))
    for k, c in enumerate(A['contacts']):
        nm = f'CONT{k + 1}'
        M.append(f'** contact {c["label"]}: μ {c["mu"]:g}, search distance {c["tol"]:.6g} m (small sliding)')
        M += _surface(f'{nm}_S', *face_elements(mesh.elements, c['st']))
        M += _surface(f'{nm}_M', *face_elements(mesh.elements, c['mt']))
        M += [f'*SURFACE INTERACTION, NAME={nm}_INT', '*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=HARD']
        if c['mu'] > 0:
            M += ['*FRICTION', _fnum(c['mu'])]
        M += [f'*CONTACT PAIR, INTERACTION={nm}_INT, SMALL SLIDING, TYPE=SURFACE TO SURFACE', f'{nm}_S, {nm}_M']
    for k, a in enumerate(A['adhesives']):
        nm = f'ADH{k + 1}'
        M.append(f'** adhesive {a["label"]}: kn {a["kn"]:.6g} Pa/m, kt {a["kt"]:.6g} Pa/m (thickness '
                 f'{a["thickness_m"]:.6g} m); slave = the {len(a["st"])} faces of A the kernel joins, projection '
                 f'tolerance {a["tol"]:.6g} m')
        M += _surface(f'{nm}_S', *face_elements(mesh.elements, a['st']))
        M += _surface(f'{nm}_M', *face_elements(mesh.elements, a['mt']))
        M += [f'*SURFACE INTERACTION, NAME={nm}_INT', '*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=TIED', _fnum(a['kn']),
              '*FRICTION', f'1000., {_fnum(a["kt"])}',
              f'*CONTACT PAIR, INTERACTION={nm}_INT, TYPE=SURFACE TO SURFACE', f'{nm}_S, {nm}_M',
              f'*CLEARANCE, MASTER={nm}_M, SLAVE={nm}_S, VALUE=0.']
    zero = []
    for k, s in enumerate(A['sections']):
        nid += 1
        s['node'] = nid
        L.append(f'** solid bolt {s["label"]}: shortening node (DOF 1 = s)')
        L.append(f'{nid}, ' + ', '.join(_fnum(x) for x in s['point']))
        M.append(f'** solid bolt {s["label"]}: pretension cut, {s["n_pairs"]} node pairs, u+ = u- - s n, '
                 f'n = ({", ".join(f"{x:.6g}" for x in s["axis"])})' +
                 (f', preload {s["preload"]:g} N' if s['preload'] else ', no preload (s = 0)'))
        M.append('*EQUATION')
        for jp, jm, c in s['rows']:
            nc = float(s['axis'][c])
            terms = [(jp + 1, c + 1, 1.0), (jm + 1, c + 1, -1.0)] + ([(nid, 1, nc)] if abs(nc) > 1e-15 else [])
            M.append(str(len(terms)))
            M.append(', '.join(f'{n}, {d}, {_fnum(v)}' for n, d, v in terms))
        if s['preload']:
            pre.append((nid, s['preload']))
        else:
            zero.append(nid)
    return M, pre, zero


def _calculix_limits(A) -> list[str]:
    """What CalculiX 2.24 does not reproduce in this deck (measured against the kernel in Docker; Abaqus syntax)."""
    if not A:
        return []
    out = []
    if A['bolts']:
        out.append('rejects B31 with a circular section and its expanded beams do not connect to coupling reference '
                   'nodes (bolt 3.4x too soft axially, singular in shear) - bolts need Abaqus or the .bdf.')
    if any(s['k'][3:].any() for s in A['springs']):
        out.append('ignores SPRING1/SPRING2 on rotations (DOF 4-6) without a warning.')
    dist = {c['r'] for c in A['couplings'] if c['kind'] == 'distributing'}
    if any(r in dist for r, _ in A['ref_bcs']):
        out.append('ignores *BOUNDARY on a *DISTRIBUTING reference node (remote displacement / rotation).')
    if any(r in dist for s in A['springs'] for r in (s['a'], s['b'])) or \
            any(r in dist for b in A['bolts'] for r in (b['a'], b['b'])):
        out.append('elements on a *DISTRIBUTING reference node are ignored (3 DOF springs) or singular (1 DOF).')
    if dist:
        out.append('*DISTRIBUTING weights are its own tributary areas (~0.2 % on a remote moment vs the kernel); '
                   'loads on its reference node are fine.')
    if A['ties'] and A['contacts']:
        out.append('softens a *TIE when the deck also has a *CONTACT PAIR (stack of blocks: the tied interface '
                   'opened 9e-8 m under 1 MPa, 66 % of the displacement; explicit or automatic faces alike) - ties '
                   'together with contact need Abaqus or the .bdf.')
    if A['ties'] or A['contacts']:
        out.append('node-to-surface tie / penalty contact: within ~1e-4 / ~2e-3 of the kernel dual mortar'
                   + ('; a weld nugget of a few triangles ~1 % (every patch node fully tied).'
                      if any(t.get('weld') for t in A['ties']) else '.'))
    if A.get('adhesives'):
        out.append('adhesive = tied penalty contact (K = kn, stick slope = kt), face-to-face integration instead of '
                   'the kernel dual-mortar jump.')
    if any(any(pm['I']) for pm in A.get('masses') or []):
        out.append('has no ROTARYI element (*ROTARY INERTIA of the point masses is fatal): delete those cards '
                   'or use Abaqus / the .bdf (CONM2).')
    return out


def _rbe3_pivots(c, A, presc):
    """{reference DOF d (0-based): face column 3n + comp} for the prescribed DOFs of a distributing reference: the
    face DOF with the largest |A[d]| not prescribed nor already used becomes the eliminated one (RBE3 UM / the first
    term of the *EQUATION), so the reference DOF can carry the SPC / *BOUNDARY."""
    cols = (3 * c['nodes'][:, None] + np.arange(3)).ravel()
    out, used = {}, set()
    for (r, d), _ in sorted(A['ref_bcs'].items()):
        if r != c['r']:
            continue
        a = np.abs(c['A'][d]).copy()
        a[[k for k, col in enumerate(cols) if int(col) in used or int(col) in presc]] = -1
        k = int(np.argmax(a))
        if a[k] <= 0:
            raise ExportError(f'Acoplamiento «{c["label"]}»: un desplazamiento remoto prescrito no deja '
                              'grados de libertad libres en sus caras.')
        used.add(int(cols[k]))
        out[d] = int(cols[k])
    return out


def _surface(name, el, fc):
    out = []
    for f in range(4):
        sel = el[fc == f]
        if len(sel):
            out.append(f'*ELSET, ELSET={name}_S{f + 1}')
            out += _sets_lines(np.sort(sel) + 1)
    out.append(f'*SURFACE, TYPE=ELEMENT, NAME={name}')
    out += [f'{name}_S{f + 1}, S{f + 1}' for f in range(4) if (fc == f).any()]
    return out


# ── Nastran ──────────────────────────────────────────────────────────────────

def _r16(v) -> str:
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    s = f'{float(v):.9E}'                                  # 10 digits fit 16 characters with a 2-digit exponent
    return s if len(s) <= 16 else f'{float(v):.8E}'


def _large(card: str, fields: list) -> list[str]:
    """Large-field card: 4 fields of 16 characters per line, continuation lines start with '*'."""
    fields = list(fields)
    while fields and fields[-1] is None:                   # no all-blank continuation lines
        fields.pop()
    f = [_r16(x) for x in fields]
    lines = []
    for k in range(0, max(len(f), 1), 4):
        head = f'{card}*' if k == 0 else '*'
        lines.append(f'{head:<8}' + ''.join(f'{x:>16}' for x in f[k:k + 4]))
    return lines


def _small(card: str, fields: list) -> list[str]:
    """Small-field card of integers: 8 fields of 8 characters per line, '+' continuations."""
    f = [str(int(x)) for x in fields]
    lines = []
    for k in range(0, max(len(f), 1), 8):
        head = card if k == 0 else '+'
        lines.append(f'{head:<8}' + ''.join(f'{x:>8}' for x in f[k:k + 8]))
    return lines


def write_bdf(mesh, spec: dict, title: str = '') -> str:
    check_spec(spec)
    mesh = _prepare(mesh, spec)
    mat = spec['material']
    rho = float(mat.get('rho') or 0.0)
    bcs, _ = _node_entries(spec.get('bcs'))
    loads, _ = _node_entries(spec.get('loads'))
    groups = _prescribed_groups(mesh, bcs)
    F, pressures, grav, notes = _loads(mesh, loads, rho)
    A = _assembly(mesh, spec)
    N = mesh.n_nodes
    ref_F = [(r, f6) for r, f6 in (A['ref_loads'] if A else []) if np.any(f6 != 0)]
    has_static = bool(np.any(F != 0) or pressures or ref_F)
    grav = [(lb, g) for lb, g in grav if np.linalg.norm(g) > 0]
    load_sid = 2 if (has_static and grav) else (100 if has_static else 101)
    ref_bcs = sorted(A['ref_bcs'].items()) if A else []
    modal = spec.get('analysis') or {} if (spec.get('analysis') or {}).get('type') == 'modal' else None
    buckle = spec.get('analysis') or {} if (spec.get('analysis') or {}).get('type') == 'buckling' else None
    if modal:                                           # SOL 103: no loads, no preload
        has_static, grav, ref_F = False, [], []
    secs = A['sections'] if A else []
    solid_pre = [s for s in secs if s['preload']] if not (modal or buckle) else []
    if solid_pre and (A['contacts'] or any(b['preload'] for b in A['bolts'])):
        raise ExportError('Tornillo sólido pretensado con contacto o con tornillos-viga pretensados: el .bdf lo '
                          'escribe como suma de dos subcasos lineales (SUBCOM), que no vale ahí; usa el .inp.')
    kadh = adhesive_matrix(A, N) if A and A['adhesives'] else None
    L = [f'$ Exported by CAE Viewer {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Units: m, N, Pa, kg/m3.',
         f'$ {N} nodes, {len(mesh.elements)} CTETRA({mesh.elements.shape[1]}). '
         + (f'Normal modes (SOL 103, {modal.get("n_modes", 10)} modes)' if modal else
            f'Linear buckling (SOL 105, {buckle.get("n_modes", 4)} modes)' if buckle else 'Linear static (SOL 101)')
         + (', glued / linear contact (BGSET / BCSET), bolt preload (BOLTLD).' if A and not modal else '.')]
    L += [f'$ {n}' for n in notes]
    L += ['SOL 103' if modal else 'SOL 105' if buckle else 'SOL 101', 'CEND', f'TITLE = {(title or "CAE Viewer study")[:64]}', 'ECHO = NONE']
    if kadh is not None:
        L.append('K2GG = KADH')                         # adhesive layers: the kernel's stiffness (DMIG)
    if secs:
        L.append('MPC = 1')                             # solid bolts: u+ = u- - s n
    if solid_pre:                                       # preload alone (s free), then the loads with s locked
        L += ['SUBCASE 1', '  LABEL = PRELOAD', '  SPC = 2', '  LOAD = 200']
        if A['ties']:
            L.append('  BGSET = 1')
        L += ['  DISPLACEMENT = ALL', '  STRESS = ALL', '  SPCFORCES = ALL']
        L += ['SUBCASE 2', '  LABEL = LOADS, BOLTS LOCKED']
    else:
        L.append('SUBCASE 1')
    if groups or ref_bcs or secs:
        L.append('  SPC = 1')
    if modal:
        L.append('  METHOD = 10')
    if has_static or grav:
        L.append(f'  LOAD = {load_sid}')
    if A and A['ties']:
        L.append('  BGSET = 1')
    if A and A['contacts']:
        L.append('  BCSET = 1')
    if A and not modal and any(b['preload'] for b in A['bolts']):
        L.append('  BOLTLD = 1')
    L += ['  DISPLACEMENT = ALL', '  STRESS = ALL', '  SPCFORCES = ALL']
    if solid_pre:
        L += ['SUBCOM 3', '  LABEL = PRELOAD + LOADS', '  SUBSEQ = 1.0, 1.0', '  DISPLACEMENT = ALL',
              '  STRESS = ALL', '  SPCFORCES = ALL']
    if buckle:
        L += ['SUBCASE 2', '  STATSUB = 1', '  METHOD = 10'] + (['  SPC = 1'] if groups or ref_bcs or secs else []) \
            + ['  DISPLACEMENT = ALL']
    L += ['BEGIN BULK', 'PARAM,POST,-1']
    for k, (x, y, z) in enumerate(mesh.nodes):
        L += _large('GRID', [k + 1, 0, x, y, z, 0])
    L += _small('PSOLID', [1, 1])
    L += _large('MAT1', [1, float(mat['E']), None, float(mat['nu']), rho])
    for k, e in enumerate(mesh.elements):
        L += _small('CTETRA', [k + 1, 1] + [int(n) + 1 for n in e])
    for i, d, v, nodes in groups:
        L.append(f'$ support {bcs[i].get("label") or i + 1}, DOF {d + 1}' + (f' = {v:g} m' if v else ''))
        if v == 0:
            L += _small('SPC1', [1, d + 1] + list(nodes + 1))
        else:
            for n in nodes:
                L += _large('SPC', [1, int(n) + 1, d + 1, v])
    if A:
        L += _bdf_assembly(mesh, A, groups)
        for k, pm in enumerate(A['masses']):
            L.append(f'$ point mass {pm["label"]}')
            I1, I2, I3 = pm['I']
            L += _large('CONM2', [len(mesh.elements) + 900001 + k, N + 1 + pm['a'], 0, pm['m'], 0.0, 0.0, 0.0,
                                  None, I1, 0.0, I2, 0.0, 0.0, I3])
    if modal:
        L += _large('EIGRL', [10, None, None, int(modal.get('n_modes') or 10)])
    if buckle:                                          # positive buckling factors only (V1 = 0)
        L += _large('EIGRL', [10, 0.0, None, int(buckle.get('n_modes') or 4)])
    for (r, d), v in ref_bcs:
        L += _large('SPC', [1, N + 1 + r, d + 1, v])
    if solid_pre:                                       # SPC 2 = every support at zero (the preload subcase)
        for i, d, v, nodes in groups:
            L += _small('SPC1', [2, d + 1] + list(nodes + 1))
        for (r, d), v in ref_bcs:
            L += _small('SPC1', [2, d + 1, N + 1 + r])
    if secs:
        L += _bdf_sections(secs, N + len(A['couplings']), bool(solid_pre))
    if kadh is not None:
        L += _dmig('KADH', kadh, A)
    for n in np.flatnonzero(np.any(F != 0, axis=1)):
        L += _large('FORCE', [100, int(n) + 1, 0, 1.0, F[n, 0], F[n, 1], F[n, 2]])
    for r, f6 in ref_F:
        if np.any(f6[:3] != 0):
            L += _large('FORCE', [100, N + 1 + r, 0, 1.0, f6[0], f6[1], f6[2]])
        if np.any(f6[3:] != 0):
            L += _large('MOMENT', [100, N + 1 + r, 0, 1.0, f6[3], f6[4], f6[5]])
    for label, p, el, fc in pressures:
        L.append(f'$ pressure {label}')
        corners = mesh.elements[el, :4]
        g1 = corners[np.arange(len(el)), FACE_LOCAL[fc, 0]]
        g34 = corners[np.arange(len(el)), OPPOSITE[fc]]
        for e, a, b in zip(el, g1, g34):
            L += _large('PLOAD4', [100, int(e) + 1, p, None, None, None, int(a) + 1, int(b) + 1])
    for label, g in grav:
        gm = float(np.linalg.norm(g))
        L.append(f'$ {label}')
        L += _large('GRAV', [101, 0, gm, g[0] / gm, g[1] / gm, g[2] / gm])
    if has_static and grav:
        L += _large('LOAD', [2, 1.0, 1.0, 100, 1.0, 101])
    L += ['ENDDATA', '']
    return '\n'.join(L)


def _bdf_sections(secs, first, preload: bool) -> list[str]:
    """Solid bolts: one GRID per section (DOF 1 = the shortening s; 2-6 unused → SPC), MPC rows u+ - u- + n s = 0
    (SID 1); s in SPC 1 (zero: no preload / locked in the loads subcase); preload → FORCE on s in LOAD 200."""
    out = []
    for k, s in enumerate(secs):
        g = first + 1 + k
        s['grid'] = g
        out.append(f'$ solid bolt {s["label"]}: shortening GRID {g} (DOF 1), {s["n_pairs"]} node pairs, '
                   f'u+ = u- - s n' + (f', preload {s["preload"]:g} N' if s['preload'] else ''))
        out += _large('GRID', [g, 0, *map(float, s['point']), 0])
        out += _small('SPC1', [1, 123456 if not s['preload'] or not preload else 23456, g])
        if preload:
            out += _small('SPC1', [2, 23456 if s['preload'] else 123456, g])
            if s['preload']:
                out += _small('SPC1', [1, 1, g])        # locked at zero in the loads subcase
                out += _large('FORCE', [200, g, 0, float(s['preload']), 1.0, 0.0, 0.0])
        for jp, jm, c in s['rows']:
            nc = float(s['axis'][c])
            f = [1, jp + 1, c + 1, 1.0, jm + 1, c + 1, -1.0]
            if abs(nc) > 1e-15:
                f = _line_pad(f) + [None, g, 1, nc]
            out += _large('MPC', f)
    return out


def _dmig(name, K, A) -> list[str]:
    """Symmetric DMIG (IFO 6, real double): one column per DOF with its upper-triangle terms (rows ≤ column)."""
    out = [f'$ adhesive layers ({", ".join(a["label"] for a in A["adhesives"])}): the kernel\'s stiffness '
           f'B^T C B, {K.nnz} terms']
    out += _large('DMIG', [name, 0, 6, 2, 0, None, None])
    import scipy.sparse as sp
    U = sp.triu(K).tocsc()
    for j in range(U.shape[1]):
        lo, hi = U.indptr[j], U.indptr[j + 1]
        if lo == hi:
            continue
        f = [name, j // 3 + 1, j % 3 + 1, None]
        for i, v in zip(U.indices[lo:hi], U.data[lo:hi]):
            f += [int(i) // 3 + 1, int(i) % 3 + 1, float(v), None]
        out += _large('DMIG', f)
    return out


def _line_pad(fields: list) -> list:
    """Pad a field list to the end of its logical 8-field line (continuations restart at field 2)."""
    return fields + [None] * (-len(fields) % 8)


def _bsurfs(mesh, sid, tris) -> list[str]:
    el, fc = face_elements(mesh.elements, tris)
    corners = mesh.elements[el[:, None], FACE_LOCAL[fc]]
    f = [sid, None, None, None]
    for e, g in zip(el, corners):
        f += [int(e) + 1] + [int(x) + 1 for x in g]
    return _large('BSURFS', f)


def _bdf_assembly(mesh, A, groups) -> list[str]:
    N, NE = mesh.n_nodes, len(mesh.elements)
    cps = A['couplings']
    out = []
    if cps:
        out.append('$ reference points (6 DOF), one per coupling')
        for c in cps:
            out += _large('GRID', [N + 1 + c['r'], 0, *map(float, c['point']), 0])
    eid, sid = NE, 0
    presc = {3 * int(n) + d for _, d, _, nodes in groups for n in nodes}
    for c in cps:
        rn = N + 1 + c['r']
        out.append(f'$ coupling {c["label"]} ({c["kind"]}) → GRID {rn}')
        if c['kind'] == 'rigid':
            for comps, ns in c['groups']:
                eid += 1
                out += _small('RBE2', [eid, rn, int(''.join(str(a + 1) for a in comps))] + list(ns + 1))
        else:
            eid += 1
            f = [eid, None, rn, 123456]
            for n, w in zip(c['nodes'], c['weights']):
                f += [float(w), 123, int(n) + 1]
            um = [x for col in _rbe3_pivots(c, A, presc).values() for x in (col // 3 + 1, col % 3 + 1)]
            if um:                              # the prescribed reference DOFs become independent (SPC allowed)
                f = _line_pad(f) + ['UM'] + um
            out += _large('RBE3', f)
    for s in A['springs']:
        out.append(f'$ spring {s["label"]}')
        for comp in np.flatnonzero(s['k']):
            eid += 1
            out += _large('CELAS2', [eid, float(s['k'][comp]), N + 1 + s['a'], int(comp) + 1,
                                     None if s['b'] is None else N + 1 + s['b'],
                                     None if s['b'] is None else int(comp) + 1])
    pre = []
    for k, b in enumerate(A['bolts']):
        eid += 1
        pid = mid = 100 + k
        out.append(f'$ bolt {b["label"]}: Timoshenko beam, d {b["d"]:g} m' +
                   (f', preload {b["preload"]:g} N' if b['preload'] else ''))
        out += _large('CBAR', [eid, pid, N + 1 + b['a'], N + 1 + b['b'], *map(float, b['e2'])])
        out += _large('PBAR', _line_pad([pid, mid, b['A'], b['I'], b['I'], b['J'], 0.0])
                      + [None] * 8 + [0.9, 0.9])
        out += _large('MAT1', [mid, b['E'], None, b['nu'], 0.0])
        if b['preload']:
            pre.append((k + 1, eid, b['preload']))
    for bid, e, _ in pre:
        out += _small('BOLT', [bid, 1, e])
    for bid, _, P in pre:
        out += _large('BOLTFOR', [1, float(P), bid])
    if A['ties']:
        f = [1]
        for t in A['ties']:
            out.append(f'$ tie {t["label"]} (glued contact)')
            out += _bsurfs(mesh, sid + 1, t['st']) + _bsurfs(mesh, sid + 2, t['mt'])
            f = _line_pad(f) + [None] if len(f) > 1 else f      # repeated groups under SID1
            f += [sid + 1, sid + 2, float(t['tol'])]
            sid += 2
        out += _large('BGSET', f)
    if A['contacts']:
        f = [1]
        for c in A['contacts']:
            out.append(f'$ contact {c["label"]}: μ {c["mu"]:g}')
            out += _bsurfs(mesh, sid + 1, c['st']) + _bsurfs(mesh, sid + 2, c['mt'])
            f = _line_pad(f) + [None] if len(f) > 1 else f      # repeated groups under SID1
            f += [sid + 1, sid + 2, float(c['mu']), -float(c['tol']), float(c['tol'])]
            sid += 2
        out += _large('BCTSET', f)
    return out


def write_deck(mesh, spec: dict, fmt: str, title: str = '') -> str:
    if fmt not in FORMATS:
        raise ExportError(f'Formato «{fmt}» desconocido (inp | bdf).')
    return (write_inp if fmt == 'inp' else write_bdf)(mesh, spec, title)
