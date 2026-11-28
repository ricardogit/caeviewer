"""DB side of FASE 11.2: which run, which mesh faces, which limit, which reference, which targets."""
from __future__ import annotations

import numpy as np

from app.design.services.post import hotspots as hsp
from app.design.services.post.data import PostError, RunData, material_limit, run_path

RESULT_PURPOSES = ('run', 'reproduce', 'adaptive')
# canonical input keys that only change the discretisation (a run differing only in these = same physics)
MESH_ONLY = ('mesh_params.mesh_size', 'mesh_params.order', 'mesh_params.n_along_length', 'mesh_params.n_div',
             'mesh_params.mesh_size_mm', 'tier', 'tolerance', 'max_iterations')
PARAMETRIC = ('cantilever', 'beam', 'plate', 'ring', 'grid')


def get_run(run_id):
    import uuid as _u
    from app.design.models.simulation import SimulationRun
    try:
        return SimulationRun.query.filter_by(id=_u.UUID(str(run_id))).first()
    except ValueError:
        return None


def load(run, step=None) -> RunData:
    if run.status != 'done':
        raise PostError(f'El run no ha terminado ({run.status}).')
    return RunData(run_path(run), step)


# ── faces ────────────────────────────────────────────────────────────────────

def face_sets(run, rd: RunData) -> tuple[dict | None, dict]:
    """(face sets of the run's mesh {name: tris} | None, labels {name: {label, entity_id}}). CAD meshes only from
    the cache (never Gmsh in the web process); parametric meshes are rebuilt (cheap); the rebuilt mesh must have the
    run's node count."""
    spec = dict(run.solver_config or {})
    src = spec.get('mesh_source') or ('inline' if 'nodes' in spec else 'cantilever')
    labels = {}
    try:
        if src == 'inline':
            fs = {k: np.asarray(v, np.int64) for k, v in (spec.get('face_sets') or {}).items()}
        elif src == 'geometry':
            from app.design.services.fem.cad_mesh import is_cached, mesh_options
            p = spec.get('mesh_params') or {}
            if not is_cached(spec['geometry_id'], p.get('mesh_size'), int(p.get('order', 2)), **mesh_options(p)):
                return None, {}
            from app.design.services.fem.kernel import FEMKernel
            mesh, _ = FEMKernel()._build_mesh({**spec, 'morph': None})
            fs = dict(mesh.face_sets)
            labels = _cad_labels(spec['geometry_id'], fs)
        elif src in PARAMETRIC:
            from app.design.services.fem.kernel import FEMKernel
            mesh, _ = FEMKernel()._build_mesh({**spec, 'morph': None})
            fs = dict(mesh.face_sets)
        else:
            return None, {}
    except Exception:                                        # faces are a nice-to-have
        return None, {}
    if fs and max(int(np.max(t)) for t in fs.values() if len(t)) >= len(rd.nodes):
        return None, {}
    return fs, labels


def _cad_labels(geometry_id, fs: dict) -> dict:
    from app.geometry.models import GeometryEntity
    idx = {int(n[2:]): n for n in fs if n.startswith('F_') and n[2:].isdigit()}
    if not idx:
        return {}
    rows = GeometryEntity.query.filter(GeometryEntity.geometry_id == geometry_id,
                                       GeometryEntity.entity_type == 'face',
                                       GeometryEntity.entity_index.in_(list(idx))).all()
    out = {}
    for r in rows:
        kind = {'plane': 'plana', 'cylinder': 'cilíndrica', 'cone': 'cónica', 'sphere': 'esférica',
                'torus': 'tórica', 'bspline': 'B-spline'}.get(r.surface_type or '', r.surface_type or '')
        out[idx[r.entity_index]] = {'label': (r.name or f'Cara {r.entity_index}') + (f' ({kind})' if kind else ''),
                                    'entity_id': str(r.id), 'index': r.entity_index}
    return out


# ── limit and targets ────────────────────────────────────────────────────────

def targets(graph_id) -> dict:
    """Objectives declared on the study's RESULT nodes (first value of each key wins), merged with the REQUIREMENT
    nodes verified by analysis (the strictest limit wins)."""
    from app.design.models.graph import DesignNode
    from app.design.services.inputs.schema import TARGET_KEYS, _as_number
    from app.design.services.post import requirements as rq
    out = {}
    for n in DesignNode.query.filter_by(graph_id=graph_id, node_type='RESULT').order_by(DesignNode.created_at):
        for k in TARGET_KEYS:
            v = _as_number((n.properties or {}).get(k))
            if v is not None and k not in out:
                out[k] = v
    return rq.strictest(rq.for_graph(graph_id), out)


def limit(run) -> tuple[float | None, str | None]:
    """(stress limit [Pa], source): the declared allowable, else σy of the run's material, else σy of the study's
    MATERIAL node (linear studies do not carry σy in the spec)."""
    t = targets(run.graph_id)
    if t.get('target_max_vm_mpa'):
        return t['target_max_vm_mpa'] * 1e6, 'σ admisible (objetivo del estudio)'
    sy = material_limit((run.solver_config or {}).get('material'))
    if sy:
        return sy, 'σy del material del run'
    from app.design.models.graph import DesignNode
    n = DesignNode.query.filter_by(graph_id=run.graph_id, node_type='MATERIAL').order_by(DesignNode.created_at).first()
    sy = material_limit(n.properties if n else None)
    return (sy, 'σy del material del estudio') if sy else (None, None)


# ── failure criteria (post/failure.py) ───────────────────────────────────────

FAILURE_KEYS = {'R': 'fatigue_R', 'method': 'fatigue_method', 'surface': 'fatigue_surface', 'load': 'fatigue_load',
                'reliability': 'fatigue_reliability', 'kb': 'fatigue_kb', 'kd': 'fatigue_kd', 'f': 'fatigue_f',
                'duration_h': 'fatigue_duration_h'}


def failure_settings(graph_id) -> dict:
    """Criterion + settings declared on the study's RESULT nodes (first value of each key wins)."""
    from app.design.models.graph import DesignNode
    props = {}
    for n in DesignNode.query.filter_by(graph_id=graph_id, node_type='RESULT').order_by(DesignNode.created_at):
        for k, v in (n.properties or {}).items():
            if (k.startswith('failure_') or k.startswith('fatigue_')) and v not in (None, '') and k not in props:
                props[k] = v
    out = {k: props[pk] for k, pk in FAILURE_KEYS.items() if pk in props}
    if props.get('fatigue_se_prime_mpa') is not None:
        out['se_prime'] = float(props['fatigue_se_prime_mpa']) * 1e6
    return {'criterion': props.get('failure_criterion') or 'von_mises', 'settings': out, 'props': props}


def _num(v):
    try:
        return float(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def strengths(run, props: dict) -> tuple[dict, str | None]:
    """σy / allowable, σut, σuc [Pa] and the material family (RESULT overrides > MATERIAL node)."""
    from app.design.models.graph import DesignNode
    from app.design.services.validation.embedding import material_family
    lim, src = limit(run)
    mn = DesignNode.query.filter_by(graph_id=run.graph_id, node_type='MATERIAL').order_by(DesignNode.created_at).first()
    mp = (mn.properties or {}) if mn else {}
    su = (_num(props.get('failure_sut_mpa')) or 0) * 1e6 or _num(mp.get('ultimate_strength'))
    sc = (_num(props.get('failure_suc_mpa')) or 0) * 1e6 or _num(mp.get('compressive_strength'))
    sy_mat = material_limit((run.solver_config or {}).get('material')) or material_limit(mp)
    family = material_family(mp.get('material_name') or (mn.label if mn else None))
    return {'sy': lim, 'sy_label': src, 'sy_material': sy_mat, 'su': su or None, 'sc': sc or None}, family


def failure(run, rd: RunData | None = None, step=None, criterion: str | None = None,
            settings: dict | None = None) -> tuple[RunData, dict | None]:
    """Evaluate the study's (or the given) failure criterion; None = plain von Mises (nothing to add)."""
    from app.design.services.post import failure as fl
    rd = rd or load(run, step)
    fs = failure_settings(run.graph_id)
    crit = criterion or fs['criterion']
    if crit == 'von_mises' and criterion is None:
        return rd, None
    st = {**fs['settings'], **(settings or {})}
    strength, family = strengths(run, fs['props'])
    if rd.is_mode_shape:
        raise fl.FailureError('Las formas modales están normalizadas: no hay criterio de fallo sobre ellas.')
    if crit == 'von_mises':
        if not strength['sy']:
            raise fl.FailureError('von Mises necesita σy (o la σ admisible del estudio).')
        out = {'eq': rd.vm, 'limit': strength['sy'], 'limit_label': strength['sy_label'], 'criterion': crit,
               'label': fl.LABELS[crit]}
    elif rd.dynamic and not (crit == 'fatigue' and rd.dynamic['kind'] == 'random'):
        raise fl.FailureError(f'El criterio {fl.LABELS.get(crit, crit)} solo se evalúa en runs estáticos (la fatiga '
                              'también en vibración aleatoria, por Dirlik); en este run solo hay σvM.')
    else:
        out = fl.evaluate(crit, strength, st, stress=rd.stress(), moments=rd.psd_moments(), family=family)
    eq = np.asarray(out['eq'], float)
    i = int(np.argmax(eq))
    with np.errstate(divide='ignore'):
        sf = np.where(eq > 0, out['limit'] / np.where(eq > 0, eq, 1.0), np.inf)
    summary = {'criterion': crit, 'label': out['label'], 'limit_mpa': out['limit'] / 1e6,
               'limit_label': out['limit_label'], 'max_eq_mpa': float(eq[i]) / 1e6, 'node': i,
               'point_mm': (rd.nodes[i] * 1000.0).tolist(), 'safety_factor': float(sf[i]),
               'strength_mpa': {k: (v / 1e6 if isinstance(v, float) else v) for k, v in strength.items()
                                if k != 'sy_label'}, 'family': family, 'settings': st}
    if 'fatigue' in out:
        summary['fatigue'] = out['fatigue']
    arrays = {'eq': eq, 'sf': sf}
    for k in ('life', 'life_h', 'damage'):
        if k in out:
            arrays[k] = np.asarray(out[k], float)
    return rd, {'summary': summary, 'arrays': arrays}


# ── local convergence reference ──────────────────────────────────────────────

def reference_run(run):
    """Latest other finished run of the same study tree with the same physics on another mesh."""
    from app.design.models.simulation import SimulationRun
    from app.design.services.graph_service import lineage
    from app.design.services.traceability.hasher import parameter_delta
    ids = [g.id for g in lineage(str(run.graph_id))] or [run.graph_id]
    q = (SimulationRun.query.filter(SimulationRun.graph_id.in_(ids), SimulationRun.status == 'done',
                                    SimulationRun.purpose.in_(RESULT_PURPOSES), SimulationRun.id != run.id)
         .order_by(SimulationRun.created_at.desc()))
    vol = None
    for r in q.limit(50):
        if not r.mesh_hash or r.mesh_hash == run.mesh_hash:
            continue
        delta = parameter_delta(r.inputs or {}, run.inputs or {})
        if all(k in MESH_ONLY for k in delta):
            return r
        # inline meshes: the inputs cannot tell another mesh from another shape → same volume (0.1 %)
        if delta and all(k in MESH_ONLY or k == 'inline_mesh_sha256' or k.startswith('face_sets.') for k in delta):
            try:
                vol = load(run).volume_m3() if vol is None else vol
                if abs(load(r).volume_m3() / vol - 1) < 1e-3:
                    return r
            except PostError:
                continue
    return None


def hotspots(run, step=None, n_max=hsp.N_MAX) -> dict:
    rd = load(run, step)
    rd, fail = failure(run, rd)
    if fail is not None:                       # hot spots of the study's criterion (σ_eq instead of σvM)
        rd.vm = fail['arrays']['eq']
    fs, labels = face_sets(run, rd)
    res = hsp.find(rd, n_max=n_max, face_sets=fs)
    for h in res['hotspots']:
        h['surface_index'] = int(np.searchsorted(rd.surface_nodes, h['node']))   # index in the /surface pack
        if h['face']:
            h['face_label'] = (labels.get(h['face']) or {}).get('label') or h['face']
            h['entity_id'] = (labels.get(h['face']) or {}).get('entity_id')
    lim, src = limit(run)
    if fail is not None:
        lim, src = fail['summary']['limit_mpa'] * 1e6, fail['summary']['limit_label']
        res['criterion'] = fail['summary']
    hsp.assess(res, lim, src, relative=rd.is_mode_shape)
    res['step'] = rd.step
    res['dynamic'] = rd.dynamic
    ref = None if rd.dynamic or fail is not None else reference_run(run)
    if ref is not None:
        try:
            rref = load(ref)
            hsp.convergence(res, rref, {'run_id': str(ref.id), 'n_nodes': len(rref.nodes),
                                        'created_at': ref.created_at.isoformat() if ref.created_at else None})
        except PostError:
            pass
    return res


# ── dashboard and history ────────────────────────────────────────────────────

def run_metrics(run, rd: RunData | None = None) -> dict:
    s = run.summary or {}
    m = {'run_id': str(run.id), 'purpose': run.purpose, 'created_at': run.created_at.isoformat() if run.created_at
         else None, 'hash': run.hash, 'graph_version': run.graph_version, 'n_dof': s.get('n_dof'),
         'wall_time_s': s.get('wall_time_s') or run.wall_time, 'physics': s.get('physics')}
    mat = (run.solver_config or {}).get('material') or {}
    if rd is None:
        try:
            rd = load(run)
        except PostError:
            rd = None
    an_ = s.get('analysis')
    modes = ((rd is not None and bool(rd.dynamic) and rd.dynamic.get('kind') == 'modes')
             or (rd is None and (an_.get('type') if isinstance(an_, dict) else an_) == 'modal'))
    if modes:
        pass                                  # mode shapes are normalised: no displacement / stress / safety factor
    elif rd is not None and not rd.dynamic:
        m['max_u_mm'] = float(np.linalg.norm(rd.u, axis=1).max() * 1000.0)
        m['max_vm_mpa'] = float(rd.vm.max() / 1e6)
    elif (s.get('buckling') or {}).get('prestate'):          # static state of the loads (modes are relative)
        m['max_u_mm'] = s['buckling']['prestate'].get('max_u_mm')
        m['max_vm_mpa'] = s['buckling']['prestate'].get('max_vm_mpa')
    elif s.get('max_displacement_mm') is not None:
        m['max_u_mm'] = s.get('max_displacement_mm')
        m['max_vm_mpa'] = s.get('max_von_mises_nodal_mpa') or s.get('max_von_mises_mpa')
    if rd is not None:
        rho = mat.get('rho')
        m['volume_cm3'] = rd.volume_m3() * 1e6
        if rho:
            m['mass_kg'] = rd.volume_m3() * float(rho)
    lim, src = limit(run)
    if lim and m.get('max_vm_mpa'):
        m['safety_factor'] = lim / (m['max_vm_mpa'] * 1e6)
        m['limit_mpa'], m['limit_source'] = lim / 1e6, src
    if rd is not None and failure_settings(run.graph_id)['criterion'] != 'von_mises':
        try:                                   # the study's criterion decides the safety factor
            _, fail = failure(run, rd)
            fsum = fail['summary']
            m.update({'criterion': fsum['criterion'], 'max_eq_mpa': fsum['max_eq_mpa'],
                      'safety_factor': fsum['safety_factor'], 'limit_mpa': fsum['limit_mpa'],
                      'limit_source': fsum['limit_label']})
            fat = fsum.get('fatigue') or {}
            if fat.get('mode') == 'cycle':
                m['fatigue_life_cycles'] = fat['min_life_cycles']
            elif fat.get('mode') == 'random':
                m['fatigue_life_h'] = fat['min_life_h']
        except PostError as e:
            m['criterion_error'] = str(e)
    modal = s.get('modal') or {}
    el = [md for md in modal.get('modes') or [] if not md.get('rigid')]
    if el:
        m['f1_hz'] = el[0]['f_hz']
    if (s.get('buckling') or {}).get('load_factors'):
        m['buckling_factor'] = s['buckling']['load_factors'][0]
    an = s.get('analysis') or {}
    if an:
        m['analysis'] = an.get('type') if isinstance(an, dict) else an
    return m


METRICS = [  # (metric, target key, sense, label, unit)
    ('max_u_mm', 'target_max_u_mm', 'max', 'Desplazamiento máx.', 'mm'),
    ('max_vm_mpa', 'target_max_vm_mpa', 'max', 'σvM máx.', 'MPa'),
    ('safety_factor', 'target_min_sf', 'min', 'Factor de seguridad', ''),
    ('mass_kg', 'target_max_mass_kg', 'max', 'Masa', 'kg'),
    ('f1_hz', 'target_min_f1_hz', 'min', '1.ª frecuencia', 'Hz'),
    ('buckling_factor', 'target_min_buckling_factor', 'min', 'Factor de pandeo λ₁', ''),
    ('wall_time_s', 'target_max_wall_s', 'max', 'Coste (tiempo de cálculo)', 's'),
]
WARN_BAND = 0.1


def light(value, target, sense) -> str:
    """ok | warn (meets it within 10 %) | fail | none."""
    if value is None or target is None:
        return 'none'
    if sense == 'max':
        return 'fail' if value > target else 'warn' if value > (1 - WARN_BAND) * target else 'ok'
    return 'fail' if value < target else 'warn' if value < (1 + WARN_BAND) * target else 'ok'


def dashboard(graph_id) -> dict:
    from app.design.models.simulation import SimulationRun
    from app.design.services.graph_service import lineage
    tree = lineage(str(graph_id))
    if not tree:
        raise PostError('Estudio no encontrado.')
    from app.design.services.post import requirements as rq
    tg = targets(graph_id)
    reqs = rq.for_graph(graph_id)
    rows = []
    for g in tree:
        run = (SimulationRun.query.filter(SimulationRun.graph_id == g.id, SimulationRun.status == 'done',
                                          SimulationRun.purpose.in_(RESULT_PURPOSES))
               .order_by(SimulationRun.created_at.desc()).first())
        row = {'graph_id': str(g.id), 'name': g.name, 'version': g.version, 'note': (g.meta or {}).get('note'),
               'current': str(g.id) == str(graph_id), 'run': None, 'lights': {}}
        if run is not None:
            met = run_metrics(run)
            row['run'] = met
            for key, tkey, sense, *_ in METRICS:
                row['lights'][key] = light(met.get(key), tg.get(tkey), sense)
            ls = [v for v in row['lights'].values() if v != 'none']
            # requirements of this version (each version carries its own copies, matched by identifier)
            ev = rq.evaluate(rq.for_graph(g.id) if str(g.id) != str(graph_id) else reqs, met)
            row['requirements'] = {e['req_id']: {'status': e['status'], 'value': e['value'], 'margin': e['margin'],
                                                 'limit': e['limit']} for e in ev}
            rov = rq.overall(ev)
            if rov in ('fail', 'warn'):
                ls.append(rov)
            row['overall'] = ('fail' if 'fail' in ls else 'warn' if 'warn' in ls else 'ok') if ls else 'none'
        rows.append(row)
    return {'targets': tg, 'metrics': [{'key': k, 'target_key': t, 'sense': s, 'label': lab, 'unit': u}
                                       for k, t, s, lab, u in METRICS], 'versions': rows,
            'requirements': [{k: r[k] for k in ('node_id', 'req_id', 'statement', 'metric', 'metric_label', 'unit',
                                                 'sense', 'limit', 'priority', 'verification', 'complete')}
                             for r in reqs]}


def history(graph_id, limit_runs: int = 200) -> dict:
    """Runs of the study tree with their numeric inputs (only those that vary) and results, oldest first."""
    from app.design.models.simulation import SimulationRun
    from app.design.services.graph_service import lineage
    from app.design.services.traceability.hasher import parameter_delta
    tree = lineage(str(graph_id))
    versions = {g.id: g.version for g in tree}
    runs = (SimulationRun.query.filter(SimulationRun.graph_id.in_(list(versions)), SimulationRun.status == 'done',
                                       SimulationRun.purpose.in_(RESULT_PURPOSES))
            .order_by(SimulationRun.created_at).limit(limit_runs).all())
    def expand(d):                                   # numeric lists (force [fx, fy, fz]) → key.i
        out = {}
        for k, v in d.items():
            if isinstance(v, list) and v and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
                out.update({f'{k}.{i}': x for i, x in enumerate(v)})
            else:
                out[k] = v
        return out
    flat = [expand({k: v[1] for k, v in parameter_delta({}, r.inputs or {}).items()}) for r in runs]
    keys = sorted({k for f in flat for k, v in f.items() if isinstance(v, (int, float)) and not isinstance(v, bool)})
    varying = [k for k in keys if len({f.get(k) for f in flat}) > 1]
    out = []
    for r, f in zip(runs, flat):
        s = r.summary or {}
        res = {'max_u_mm': s.get('max_displacement_mm'),
               'max_vm_mpa': s.get('max_von_mises_nodal_mpa') or s.get('max_von_mises_mpa'),
               'wall_time_s': s.get('wall_time_s'), 'n_dof': s.get('n_dof')}
        el = [md for md in (s.get('modal') or {}).get('modes') or [] if not md.get('rigid')]
        if el:
            res['f1_hz'] = el[0]['f_hz']
        if (s.get('buckling') or {}).get('load_factors'):
            res['buckling_factor'] = s['buckling']['load_factors'][0]
        out.append({'run_id': str(r.id), 'version': versions.get(r.graph_id), 'purpose': r.purpose,
                    'created_at': r.created_at.isoformat() if r.created_at else None,
                    'inputs': {k: f.get(k) for k in varying}, 'results': {k: v for k, v in res.items() if v is not None}})
    labels = {'max_u_mm': 'Desplazamiento máx. [mm]', 'max_vm_mpa': 'σvM máx. [MPa]', 'wall_time_s': 'Tiempo [s]',
              'n_dof': 'GDL', 'f1_hz': '1.ª frecuencia [Hz]', 'buckling_factor': 'Factor de pandeo λ₁'}
    return {'inputs': varying, 'results': [k for k in labels if any(k in o['results'] for o in out)],
            'result_labels': labels, 'runs': out}
