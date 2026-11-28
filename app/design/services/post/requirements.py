"""REQUIREMENT nodes (FASE 11.2): verifiable requirements of the study and their compliance.

A requirement = one metric of the run (`METRICS`: the dashboard metrics + fatigue life) with a limit, a priority
(must | should) and a verification method (analysis | test | inspection | demonstration). Requirements verified by
analysis also act as **targets**: `post.service.targets` merges them with the RESULT node targets (the strictest
wins), so the dashboard lights, the hot-spot allowable and the exploration's suggested constraints follow them.

DB-free core: `parse`, `evaluate`, `overall`, `strictest`, `issues`; DB glue: `for_graph`, `compliance`.
"""
from __future__ import annotations

# metric → (sense, label, unit, RESULT target key | None, what the run needs)
METRICS = {
    'max_u_mm': ('max', 'Desplazamiento máximo', 'mm', 'target_max_u_mm', None),
    'max_vm_mpa': ('max', 'σvM máxima', 'MPa', 'target_max_vm_mpa', None),
    'max_eq_mpa': ('max', 'σ equivalente del criterio', 'MPa', None, 'criterion'),
    'safety_factor': ('min', 'Factor de seguridad', '', 'target_min_sf', None),
    'mass_kg': ('max', 'Masa', 'kg', 'target_max_mass_kg', None),
    'f1_hz': ('min', '1.ª frecuencia propia', 'Hz', 'target_min_f1_hz', 'modal'),
    'buckling_factor': ('min', 'Factor de pandeo λ₁', '', 'target_min_buckling_factor', 'buckling'),
    'fatigue_life_cycles': ('min', 'Vida a fatiga', 'ciclos', None, 'fatigue'),
    'fatigue_life_h': ('min', 'Vida a fatiga (vibración aleatoria)', 'h', None, 'fatigue_random'),
    'wall_time_s': ('max', 'Tiempo de cálculo', 's', 'target_max_wall_s', None),
}
PRIORITIES = ('must', 'should')
VERIFICATIONS = ('analysis', 'test', 'inspection', 'demonstration')
WARN_BAND = 0.1                   # same band as the dashboard lights


def _num(v):
    from app.design.services.inputs.schema import _as_number
    return _as_number(v)


def parse(node_id: str, label: str, props: dict) -> dict:
    """Normalised requirement of a REQUIREMENT node (`complete` False when metric / limit are missing)."""
    p = props or {}
    metric = p.get('metric')
    sense, mlabel, unit, tkey, needs = METRICS.get(metric, (None, None, None, None, None))
    lim = _num(p.get('limit'))
    return {'node_id': str(node_id), 'req_id': p.get('req_id') or label, 'label': label,
            'statement': p.get('statement') or '', 'metric': metric, 'metric_label': mlabel, 'unit': unit,
            'sense': sense, 'limit': lim, 'target_key': tkey, 'needs': needs,
            'priority': p.get('priority') or 'must', 'verification': p.get('verification') or 'analysis',
            'source': p.get('source') or '', 'rationale': p.get('rationale') or '',
            'complete': sense is not None and lim is not None}


def light(value, limit, sense) -> str:
    if value is None or limit is None:
        return 'none'
    if sense == 'max':
        return 'fail' if value > limit else 'warn' if value > (1 - WARN_BAND) * limit else 'ok'
    return 'fail' if value < limit else 'warn' if value < (1 + WARN_BAND) * limit else 'ok'


def margin(value, limit, sense):
    """Relative margin: > 0 met, < 0 violated (fraction of the limit)."""
    if value is None or not limit:
        return None
    return (limit - value) / abs(limit) if sense == 'max' else (value - limit) / abs(limit)


def evaluate(reqs: list[dict], metrics: dict | None) -> list[dict]:
    """Status of every requirement against the metrics of one run (`post.service.run_metrics`):
    ok | warn | fail | unverified (the run does not give that metric) | other_method (test / inspection…)
    | incomplete."""
    out = []
    for r in reqs:
        e = {**r, 'value': None, 'margin': None}
        if not r['complete']:
            e['status'] = 'incomplete'
        elif r['verification'] != 'analysis':
            e['status'] = 'other_method'
        elif metrics is None:
            e['status'] = 'unverified'
        else:
            v = metrics.get(r['metric'])
            if r['metric'].startswith('fatigue_life') and v is None and metrics.get('criterion') == 'fatigue' \
                    and not metrics.get('criterion_error'):
                v = float('inf')                                      # fatigue evaluated: infinite life
            if v is None:
                e['status'] = 'unverified'
                e['why'] = _why(r, metrics)
            else:
                e['value'] = v
                e['status'] = light(v, r['limit'], r['sense'])
                e['margin'] = margin(v, r['limit'], r['sense']) if v != float('inf') else None
        out.append(e)
    return out


def _why(r, metrics) -> str:
    needs = r['needs']
    if metrics.get('criterion_error'):
        return metrics['criterion_error']
    return {'modal': 'el run no es un análisis modal',
            'buckling': 'el run no es un análisis de pandeo',
            'criterion': 'el nodo RESULT no declara un criterio de fallo distinto de von Mises',
            'fatigue': 'el nodo RESULT no declara el criterio de fatiga (o el run es aleatorio: vida en horas)',
            'fatigue_random': 'hace falta el criterio de fatiga sobre un run de vibración aleatoria'}.get(
        needs, 'el run no da esta magnitud')


def overall(evals: list[dict]) -> str:
    """fail (a must requirement fails) | warn (a should fails or a must is within the band) | unverified (some
    analysis requirement could not be checked) | ok | none (no checkable requirement)."""
    st = [(e['priority'], e['status']) for e in evals if e['status'] not in ('other_method', 'incomplete')]
    if not st:
        return 'none'
    if any(p == 'must' and s == 'fail' for p, s in st):
        return 'fail'
    if any(s == 'fail' or s == 'warn' for _, s in st):
        return 'warn'
    if any(s == 'unverified' for _, s in st):
        return 'unverified'
    return 'ok'


def strictest(reqs: list[dict], base: dict | None = None) -> dict:
    """RESULT-style targets {target_key: value} from the analysis requirements, merged with ``base`` (strictest)."""
    out = dict(base or {})
    for r in reqs:
        k = r['target_key']
        if not (r['complete'] and k and r['verification'] == 'analysis'):
            continue
        cur = out.get(k)
        out[k] = r['limit'] if cur is None else (min(cur, r['limit']) if r['sense'] == 'max' else max(cur, r['limit']))
    return out


def issues(reqs: list[dict], study: dict) -> list[dict]:
    """Warnings for the graph validation. ``study`` {analysis: type | None, criterion, has_density}."""
    out = []
    seen = {}
    for r in reqs:
        if not r['complete']:
            continue
        an = study.get('analysis') or 'static'
        crit = study.get('criterion') or 'von_mises'
        msg = None
        if r['verification'] != 'analysis':
            continue
        if r['needs'] == 'modal' and an != 'modal':
            msg = 'necesita un nodo ANALYSIS modal'
        elif r['needs'] == 'buckling' and an != 'buckling':
            msg = 'necesita un nodo ANALYSIS de pandeo'
        elif r['needs'] == 'criterion' and crit == 'von_mises':
            msg = 'necesita un criterio de fallo en el nodo RESULT'
        elif r['needs'] == 'fatigue' and (crit != 'fatigue' or an == 'random'):
            msg = 'necesita el criterio de fatiga en el nodo RESULT sobre un cálculo estático'
        elif r['needs'] == 'fatigue_random' and (crit != 'fatigue' or an != 'random'):
            msg = 'necesita el criterio de fatiga y un ANALYSIS de vibración aleatoria'
        elif r['metric'] == 'mass_kg' and not study.get('has_density'):
            msg = 'el material no tiene densidad'
        if msg:
            out.append({'severity': 'warning', 'node_id': r['node_id'],
                        'message': f'Requisito {r["req_id"]} ({r["metric_label"]}): {msg}; no se podrá verificar.'})
        prev = seen.get(r['req_id'])
        if prev is not None:
            out.append({'severity': 'warning', 'node_id': r['node_id'],
                        'message': f'El identificador de requisito {r["req_id"]} está repetido.'})
        seen[r['req_id']] = r
    return out


# ── DB glue ──────────────────────────────────────────────────────────────────

def for_graph(graph_id) -> list[dict]:
    from app.design.models.graph import DesignNode
    return [parse(n.id, n.label, n.properties)
            for n in DesignNode.query.filter_by(graph_id=graph_id, node_type='REQUIREMENT').order_by(
                DesignNode.created_at)]


def study_facts(graph_id) -> dict:
    from app.design.models.graph import DesignNode
    nodes = DesignNode.query.filter_by(graph_id=graph_id).all()
    an = next(((n.properties or {}).get('analysis_type') for n in nodes if n.node_type == 'ANALYSIS'), None)
    crit = next(((n.properties or {}).get('failure_criterion') for n in nodes
                 if n.node_type == 'RESULT' and (n.properties or {}).get('failure_criterion')), None)
    rho = any(_num((n.properties or {}).get('rho')) for n in nodes if n.node_type == 'MATERIAL')
    return {'analysis': an, 'criterion': crit, 'has_density': rho}


def compliance(graph_id, run=None) -> dict:
    """Requirements of the study against ``run`` (default: its latest finished run): the verification matrix."""
    from app.design.models.simulation import SimulationRun
    from app.design.services.post.service import RESULT_PURPOSES, run_metrics
    reqs = for_graph(graph_id)
    if run is None:
        run = (SimulationRun.query.filter(SimulationRun.graph_id == graph_id, SimulationRun.status == 'done',
                                          SimulationRun.purpose.in_(RESULT_PURPOSES))
               .order_by(SimulationRun.created_at.desc()).first())
    met = run_metrics(run) if run is not None and reqs else None
    ev = evaluate(reqs, met)
    counts = {}
    for e in ev:
        counts[e['status']] = counts.get(e['status'], 0) + 1
    return {'graph_id': str(graph_id), 'run_id': str(run.id) if run is not None else None,
            'run_hash': run.hash if run is not None else None, 'requirements': ev, 'counts': counts,
            'overall': overall(ev),
            'metrics': [{'key': k, 'sense': v[0], 'label': v[1], 'unit': v[2]} for k, v in METRICS.items()]}
