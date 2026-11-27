"""Exploration setup, launch checks and promotion of a point to a new study version (FASE 11.3)."""
from __future__ import annotations

import math

from app.design.services.explore.evaluators import METRICS, TARGET_CONSTRAINTS
from app.design.services.explore.params import ParamError, Space, candidates

METHODS = {'doe': ('factorial', 'lhs', 'sobol', 'points'), 'optimize': ('sizing', 'shape', 'pareto', 'ego')}
EXPLORE_METHODS = ('doe', 'sizing', 'shape', 'pareto', 'ego')  # OPTIMIZATION node `method` (topology: simp | levelset)
MAX_POINTS = 50                                              # explicit points (verification of a learned surrogate)
MAX_FULL_EVALS = {0: 200, 1: 500, 2: 1000, 3: 2000}         # full runs per exploration, by tier
MAX_CHEAP_EVALS = 200_000                                    # ROM / surrogate evaluations


class LaunchError(ValueError):
    def __init__(self, message, code=422, **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


def setup(graph_id: str) -> dict:
    """What the exploration panel needs: candidate parameters, metrics, suggested constraints (RESULT targets),
    finished ROMs and DOEs of the study."""
    from app.design.models.simulation import SimulationRun
    from app.design.services.post.service import targets
    t = targets(graph_id)
    cons = [{'metric': m, 'op': op, 'value': t[k], 'from_target': k} for k, (m, op) in TARGET_CONSTRAINTS.items()
            if t.get(k) is not None]
    roms = (SimulationRun.query.filter(SimulationRun.graph_id == graph_id, SimulationRun.purpose == 'rom',
                                       SimulationRun.status == 'done')
            .order_by(SimulationRun.created_at.desc()).limit(20).all())
    does = (SimulationRun.query.filter(SimulationRun.graph_id == graph_id, SimulationRun.purpose == 'explore',
                                       SimulationRun.status == 'done')
            .order_by(SimulationRun.created_at.desc()).limit(50).all())
    does = [r for r in does if ((r.solver_config or {}).get('explore') or {}).get('kind') == 'doe']
    from app.design.services.learn.service import _tree_ids
    models = (SimulationRun.query.filter(SimulationRun.graph_id.in_(_tree_ids(graph_id)),
                                         SimulationRun.purpose == 'learn', SimulationRun.status == 'done')
              .order_by(SimulationRun.created_at.desc()).limit(20).all())
    return {'graph_id': graph_id, 'parameters': candidates(graph_id),
            'metrics': [{'key': k, 'label': v[0], 'unit': v[1]} for k, v in METRICS.items()],
            'suggested_constraints': cons, 'targets': t,
            'roms': [{'rom_id': str(r.id), 'parameter_space': ((r.solver_config or {}).get('rom') or {}).get(
                'parameter_space'), 'created_at': r.created_at.isoformat() if r.created_at else None} for r in roms],
            'does': [{'run_id': str(r.id), 'parameters': [p['id'] for p in (r.summary or {}).get('parameters') or []],
                      'n_points': (r.summary or {}).get('n_ok'),
                      'created_at': r.created_at.isoformat() if r.created_at else None} for r in does],
            'models': [{'model_id': str(r.id), 'parameters': [p['id'] for p in (r.summary or {}).get('parameters') or []],
                        'metrics': sorted((r.summary or {}).get('metrics') or {}),
                        'n_train': (r.summary or {}).get('n_train'),
                        'created_at': r.created_at.isoformat() if r.created_at else None} for r in models],
            'limits': {'max_full_evals': MAX_FULL_EVALS, 'max_cheap_evals': MAX_CHEAP_EVALS}}


def _n_evals(kind: str, method: str, d: int, st: dict, params: list) -> int:
    if kind == 'doe' and method == 'points':
        return len(st.get('points') or [])
    if method == 'ego':
        return int(st.get('max_evals') or 30)
    if kind == 'doe':
        if method == 'factorial':
            lv = [int(p.get('levels') or st.get('levels') or 3) for p in params]
            return int(math.prod(lv))
        return int(st.get('n_samples') or 0) + (1 if st.get('include_nominal') else 0)
    if method == 'pareto':
        return int(st.get('population') or 40) * (int(st.get('generations') or 30) + 1)
    starts = 1 + int(st.get('n_starts') or 0)
    return starts * int(st.get('max_iter') or 60) * (d + 1)


def build_config(graph_id: str, kind: str, body: dict, tier: int) -> dict:
    """Validated ``spec['explore']`` from the request body (LaunchError → 4xx)."""
    method = body.get('method') or ('lhs' if kind == 'doe' else 'sizing')
    if method not in METHODS[kind]:
        raise LaunchError(f"Método «{method}» no válido ({' | '.join(METHODS[kind])}).")
    try:
        space = Space(graph_id, body.get('parameters') or [])
    except ParamError as e:
        raise LaunchError(str(e)) from e
    metrics = set(METRICS)
    objs = [{'metric': o.get('metric'), 'sense': o.get('sense', 'min')} for o in body.get('objectives') or []]
    cons = []
    for c in body.get('constraints') or []:
        try:
            cons.append({'metric': c.get('metric'), 'op': c.get('op', 'le'), 'value': float(c.get('value'))})
        except (TypeError, ValueError) as e:
            raise LaunchError(f"Restricción sobre «{c.get('metric')}»: valor no numérico.") from e
    for o in objs:
        if o['metric'] not in metrics or o['sense'] not in ('min', 'max'):
            raise LaunchError(f"Objetivo no válido: {o}")
    for c in cons:
        if c['metric'] not in metrics or c['op'] not in ('le', 'ge') or not math.isfinite(c['value']):
            raise LaunchError(f"Restricción no válida: {c}")
    if kind == 'optimize':
        if not objs:
            raise LaunchError('La optimización necesita un objetivo.')
        if method == 'pareto' and len(objs) < 2:
            raise LaunchError('El frente de Pareto necesita dos objetivos (p. ej. masa y desplazamiento).')
        if method != 'pareto' and len(objs) != 1:
            raise LaunchError('El dimensionado / la forma optimizan un único objetivo: usa Pareto para varios.')
        if method == 'shape' and not any(p.get('geometric') or p['key'] in ('length_mm', 'width_mm', 'height_mm')
                                         for p in space.params):
            raise LaunchError('La optimización de forma necesita un parámetro geométrico (morph o dimensión).')
    st = {k: v for k, v in (body.get('settings') or {}).items() if v not in (None, '')}
    if kind == 'doe' and method not in ('factorial', 'points') and int(st.get('n_samples') or 0) < 2:
        raise LaunchError('Indica el número de puntos del DOE (≥ 2).')
    if method == 'points':
        pts = st.get('points')
        if not isinstance(pts, list) or not pts or len(pts) > MAX_POINTS:
            raise LaunchError(f'Indica entre 1 y {MAX_POINTS} puntos.')
        for p in pts:
            if not isinstance(p, dict) or any(not isinstance(p.get(i), (int, float)) for i in space.ids):
                raise LaunchError('Cada punto necesita un valor numérico para cada parámetro.')
    ev = body.get('evaluator') or {'kind': 'full'}
    ek = ev.get('kind', 'full')
    if ek not in ('full', 'rom', 'surrogate', 'kriging') or (ek == 'surrogate' and kind == 'doe'):
        raise LaunchError('Evaluador no válido: full | rom | kriging (DOE / optimización) | surrogate (optimización).')
    if ek == 'kriging' and not ev.get('model_id'):
        raise LaunchError('Elige el sustituto aprendido (model_id).')
    if (method in ('ego', 'points')) and ek != 'full':
        raise LaunchError('EGO y los puntos explícitos se calculan con runs completos.')
    if method == 'ego':
        mx = int(st.get('max_evals') or 30)
        n0 = int(st.get('n_initial') or max(2 * space.d + 2, 6))
        if n0 < 3 or mx <= n0:
            raise LaunchError('EGO: el presupuesto de runs debe superar los puntos iniciales (≥ 3).')
    n = _n_evals(kind, method, space.d, st, body.get('parameters') or [])
    cap = MAX_FULL_EVALS.get(int(tier), 500) if ek == 'full' else MAX_CHEAP_EVALS
    if n > cap:
        raise LaunchError(f'La exploración pediría hasta {n} evaluaciones '
                          f"{'con runs completos' if ek == 'full' else ''} (máximo {cap} en el Tier {tier}): reduce "
                          'puntos / generaciones o evalúa sobre un ROM o un sustituto.', 413, n_evals=n, cap=cap)
    return {'kind': kind, 'method': method, 'parameters': space.to_dict(), 'objectives': objs, 'constraints': cons,
            'evaluator': {'kind': ek, **({'rom_id': ev['rom_id']} if ek == 'rom' else {}),
                          **({'doe_id': ev['doe_id']} if ek == 'surrogate' else {}),
                          **({'model_id': ev['model_id']} if ek == 'kriging' else {})},
            'settings': st, 'n_evals_max': n}


def save_node(graph_id: str, cfg: dict):
    """The exploration's setup in the study's OPTIMIZATION node (method doe | sizing | shape | pareto)."""
    from app.extensions import db
    from app.design.models.graph import DesignNode
    from app.design.services.graph_service import DesignGraphService
    method = 'doe' if cfg['kind'] == 'doe' else cfg['method']
    props = {'method': method, 'doe_method': cfg['method'] if cfg['kind'] == 'doe' else None,
             'parameters': [{'id': p['id'], 'label': p['label'], 'range': p['range']} for p in cfg['parameters']],
             'objectives': cfg['objectives'], 'constraints': cfg['constraints'], 'evaluator': cfg['evaluator']['kind']}
    node = next((n for n in DesignNode.query.filter_by(graph_id=graph_id, node_type='OPTIMIZATION')
                 .order_by(DesignNode.created_at) if (n.properties or {}).get('method') in EXPLORE_METHODS), None)
    if node is None:
        geo = (DesignNode.query.filter_by(graph_id=graph_id, node_type='GEOMETRY')
               .order_by(DesignNode.created_at).first())
        svc = DesignGraphService()
        node = svc.add_node(graph_id, 'OPTIMIZATION', 'Exploración de diseño', props,
                            pos_x=(geo.pos_x + 260) if geo else 0.0, pos_y=(geo.pos_y + 140) if geo else 0.0)
        if geo is not None:
            svc.add_edge(graph_id, node.id, geo.id, 'DEPENDS_ON')
    else:
        node.properties = {**(node.properties or {}), **props}
        db.session.commit()
    return node


def promote(run, point_index: int, note: str | None = None):
    """New version of the study with the point's parameter values written into the copied nodes."""
    from app.extensions import db
    from app.design.models.graph import DesignNode
    from app.design.services.graph_service import create_version
    from app.design.services.explore.params import overrides_for
    s = run.summary or {}
    pts = s.get('points') or []
    if not 0 <= point_index < len(pts):
        raise LaunchError('Punto no encontrado en la exploración.', 404)
    p = pts[point_index]
    if p.get('status') != 'ok':
        raise LaunchError('Ese punto no tiene resultado válido.')
    labels = {q['id']: q for q in s.get('parameters') or []}
    desc = ', '.join(f"{labels[k]['label']} = {v:.6g}{(' ' + labels[k]['unit']) if labels[k].get('unit') else ''}"
                     for k, v in p['values'].items() if k in labels)
    g = create_version(str(run.graph_id), note=note or f'Exploración {str(run.id)[:8]} · punto {point_index}: {desc}')
    ov = overrides_for(str(run.graph_id), p['values'])
    inv = {src: new for new, src in ((g.meta or {}).get('version_of') or {}).items()}
    for src_id, props in ov.items():
        new_id = inv.get(src_id)
        n = DesignNode.query.filter_by(id=new_id, graph_id=g.id).first() if new_id else None
        if n is None:
            raise LaunchError(f'El nodo {src_id} no se encontró en la nueva versión.', 409)
        n.properties = {**(n.properties or {}), **props}
    from app.design.services.graph_service import DesignGraphService
    db.session.flush()
    g.hash = DesignGraphService().compute_graph_hash(str(g.id))
    promoted = list(s.get('promoted') or []) + [{'point': point_index, 'graph_id': str(g.id), 'version': g.version}]
    run.summary = {**s, 'promoted': promoted}
    db.session.commit()
    return g
