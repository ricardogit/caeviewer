"""Graph → solver spec of frames (FASE 11.9): GEOMETRY ``shape: 'frame'`` and its BC / LOAD nodes.

GEOMETRY properties (mm, display units): ``frame_nodes`` [{id, x, y, z}], ``frame_sections`` [{id, type rect | rhs |
circle | chs | i | catalog | generic, name, b, h, t, d, tw, tf, r (mm), A (cm²), Iy, Iz, J (cm⁴)}], ``frame_members``
[{id, a, b, section (id of frame_sections), orient [x, y, z] (local z of the section), roll_deg, end_a / end_b
rigid | hinge | semi_rigid, k_a / k_b kN·m/rad (semi-rigid, about both bending axes), n_div}], ``n_div`` (default 4),
``frame_superelements`` [{label, graph_id (component study: its geometry / mesh + material), interfaces
[{frame_node, entity_ids | face_set, point [mm]}], n_modes}].
BC: ``frame_nodes`` + ``bc_type`` fixed (6 DOF) | pinned (u) | roller_x/y/z | ``dofs`` 0..5 (+ ``values`` mm / rad).
LOAD: force / remote_force at ``frame_nodes`` (+ moment_x..z N·m), ``line_load`` (magnitude in N/m | kN/m along the
direction, ``members`` [] = all, ``local``), gravity (generic path).
"""
from __future__ import annotations

FRAME_BC_DOFS = {'fixed': [0, 1, 2, 3, 4, 5], 'pinned': [0, 1, 2], 'roller_x': [0], 'roller_y': [1],
                 'roller_z': [2]}
LINE_UNITS = {'N/m': 1.0, 'kN/m': 1e3, 'N/mm': 1e3}
FORCE_UNITS = {'N': 1.0, 'kN': 1e3, 'MN': 1e6, 'lbf': 4.4482216152605}
DIM_KEYS = ('b', 'h', 't', 'd', 'tw', 'tf', 'r')


def _err(msg):
    from app.design.services.graph_to_solver_spec import GraphSpecError
    return GraphSpecError(msg)


def _f(v, what, label, positive=False):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise _err(f'"{label}": {what} no es un número.') from None
    if positive and x <= 0:
        raise _err(f'"{label}": {what} debe ser > 0.')
    return x


def section_spec(s: dict, label: str) -> dict:
    kind = (s.get('type') or ('catalog' if s.get('name') else 'rect')).lower()
    if kind == 'catalog':
        return {'type': 'catalog', 'name': str(s.get('name') or '')}
    if kind == 'generic':
        out = {'type': 'generic', 'A': _f(s.get('A'), 'el área A (cm²)', label, True) * 1e-4}
        for k in ('Iy', 'Iz', 'J'):
            out[k] = _f(s.get(k), f'{k} (cm⁴)', label, True) * 1e-8
        return out
    out = {'type': kind}
    for k in DIM_KEYS:
        if s.get(k) not in (None, ''):
            out[k] = _f(s[k], f'la dimensión {k} (mm)', label, k != 'r') / 1000.0
    return out


def _end(m: dict, e: str, label: str):
    kind = m.get(f'end_{e}') or 'rigid'
    if kind == 'rigid':
        return None
    if kind == 'hinge':
        return {'my': 0.0, 'mz': 0.0}
    if kind == 'semi_rigid':
        k = _f(m.get(f'k_{e}'), f'la rigidez de giro del extremo {e} (kN·m/rad)', label, True) * 1e3
        return {'my': k, 'mz': k}
    raise _err(f'"{label}": extremo «{kind}» desconocido (rigid | hinge | semi_rigid).')


def frame_geometry(node) -> tuple[dict, list]:
    p = node.properties or {}
    lab = node.label
    nodes = p.get('frame_nodes') or []
    if len(nodes) < 2:
        raise _err(f'"{lab}": el pórtico necesita al menos dos nudos.')
    fn = []
    for i, n in enumerate(nodes):
        nid = str(n.get('id') or f'N{i + 1}')
        fn.append({'id': nid, **{c: _f(n.get(c, 0), f'la coordenada {c} del nudo {nid}', lab) / 1000.0
                                 for c in ('x', 'y', 'z')}})
    secs = {str(s.get('id')): section_spec(s, f'{lab} · sección {s.get("id")}') for s in p.get('frame_sections') or []}
    members = []
    for i, m in enumerate(p.get('frame_members') or []):
        mid = str(m.get('id') or f'B{i + 1}')
        sref = m.get('section')
        if isinstance(sref, dict):
            sec = section_spec(sref, f'{lab} · {mid}')
        elif str(sref) in secs:
            sec = secs[str(sref)]
        elif not sref and len(secs) == 1:
            sec = next(iter(secs.values()))
        else:
            raise _err(f'"{lab}": la barra «{mid}» usa la sección «{sref}», que no está definida.')
        mm = {'id': mid, 'a': str(m.get('a')), 'b': str(m.get('b')), 'section': sec}
        if m.get('orient') not in (None, '', []):
            mm['orient'] = [float(v) for v in m['orient']]
        if m.get('roll_deg') not in (None, ''):
            mm['roll'] = _f(m['roll_deg'], 'el giro de la sección', lab)
        for e in ('a', 'b'):
            r = _end(m, e, f'{lab} · {mid}')
            if r:
                mm[f'release_{e}'] = r
        if m.get('n_div') not in (None, ''):
            mm['n_div'] = int(m['n_div'])
        members.append(mm)
    if not members and not p.get('frame_superelements'):
        raise _err(f'"{lab}": el pórtico no tiene barras.')
    frame = {'nodes': fn, 'members': members, 'n_div': int(p.get('n_div') or 4)}
    supers = [_superelement(s, lab, {n['id'] for n in fn}) for s in p.get('frame_superelements') or []]
    return frame, supers


def _superelement(s: dict, lab: str, node_ids: set) -> dict:
    from app.design.services.graph_to_solver_spec import _face_names, graph_to_solver_spec
    name = s.get('label') or 'superelemento'
    if not s.get('graph_id'):
        raise _err(f'"{lab}": el superelemento «{name}» necesita el estudio del componente.')
    comp = graph_to_solver_spec(str(s['graph_id']))
    if comp.get('mesh_source') in ('frame', 'shell', 'domain_2d'):
        raise _err(f'"{lab}": el componente de «{name}» debe ser un sólido (malla de tetraedros).')
    keep = {k: comp[k] for k in ('mesh_source', 'mesh_params', 'geometry_id', 'mesh_id', 'morph', 'material')
            if comp.get(k) is not None}
    its = []
    for j, it in enumerate(s.get('interfaces') or []):
        fnode = str(it.get('frame_node') or '')
        if fnode not in node_ids:
            raise _err(f'"{lab}": la interfaz {j + 1} de «{name}» no está en un nudo del pórtico.')
        if it.get('entity_ids'):
            if not keep.get('geometry_id'):
                raise _err(f'"{lab}": «{name}»: caras CAD en un componente sin geometría CAD.')
            faces = _face_names({'geometry_id': keep['geometry_id']}, it['entity_ids'], f'"{lab}" ({name})')
        elif it.get('face_set'):
            faces = it['face_set']
        else:
            raise _err(f'"{lab}": la interfaz {j + 1} de «{name}» necesita caras.')
        e = {'frame_node': fnode, 'face_set': faces}
        if it.get('point') not in (None, '', []):
            e['point'] = [float(v) / 1000.0 for v in it['point']]
        its.append(e)
    if not its:
        raise _err(f'"{lab}": el superelemento «{name}» no tiene interfaces.')
    out = {'label': name, 'component': keep, 'interfaces': its, 'n_modes': int(s.get('n_modes') or 0),
           'source_graph': str(s['graph_id'])}
    if s.get('roll_deg') not in (None, '', 0):
        out['roll_deg'] = _f(s['roll_deg'], 'el giro del componente', lab)
    return out


def frame_bc(node, bc_type: str) -> dict:
    p = node.properties or {}
    nodes = [str(n) for n in p.get('frame_nodes') or []]
    if not nodes:
        raise _err(f'"{node.label}": el apoyo del pórtico necesita nudos.')
    if p.get('dofs'):
        dofs = sorted({int(d) for d in p['dofs'] if 0 <= int(d) <= 5})
    elif bc_type in FRAME_BC_DOFS:
        dofs = FRAME_BC_DOFS[bc_type]
    else:
        raise _err(f'"{node.label}": apoyo «{bc_type}» no aplica a pórticos (fixed, pinned, roller_x/y/z o GDL).')
    vals = [0.0] * len(dofs)
    if p.get('values'):
        vals = [float(v) / (1000.0 if d < 3 else 1.0) for v, d in zip(p['values'], dofs)]
    return {'frame_nodes': nodes, 'dofs': dofs, 'values': vals, 'label': node.label}


def frame_load(node, load_type: str, mag: float, d: tuple) -> dict:
    p = node.properties or {}
    if load_type == 'line_load':
        q = mag * LINE_UNITS.get(p.get('unit') or 'N/m', 1.0)
        out = {'line_load': [q * c for c in d], 'label': node.label}
        if p.get('members'):
            out['members'] = [str(m) for m in p['members']]
        if p.get('local'):
            out['local'] = True
        return out
    if load_type not in ('force', 'remote_force'):
        raise _err(f'"{node.label}": en un pórtico las cargas son fuerza / momento en nudos, carga lineal o '
                   'gravedad.')
    nodes = [str(n) for n in p.get('frame_nodes') or []]
    if not nodes:
        raise _err(f'"{node.label}": la carga del pórtico necesita nudos.')
    f = mag * FORCE_UNITS.get(p.get('unit') or 'N', 1.0)
    out = {'frame_nodes': nodes, 'force': [f * c for c in d], 'label': node.label}
    mo = [float(p.get(k) or 0) for k in ('moment_x', 'moment_y', 'moment_z')]
    if any(mo):
        out['moment'] = mo
    return out
