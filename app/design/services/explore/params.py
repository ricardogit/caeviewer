"""One parameter framework for every physics (FASE 11.3): a parameter is a numeric property of a DesignGraph node.

Candidates come from the input schema (FASE 11.15): every number / integer field of the node's variant that holds a
value, with the schema bounds as hard limits, plus the GEOMETRY morph amounts (``morphs.<i>.amount_mm``). A point =
{parameter id: value} → overrides {node_id: {property: value}} → ``graph_to_solver_spec(graph_id, overrides)``.
Ids are ``<node_id>:<path>`` so they survive in the exploration record and map onto a new version (version_of).
"""
from __future__ import annotations

import copy
import math

# keys that are not design parameters (tolerances, output counts, uncertainty, solver controls)
EXCLUDED = {'tier', 'E_std', 'nu_std', 'rho_std', 'yield_std', 'n_output', 'time_steps', 'n_steps', 'load_steps',
            'inner_iterations', 'current_steps', 'steady_tol', 'max_iterations', 'n_modes', 'n_freq', 'species',
            'element_order', 'dir_x', 'dir_y', 'dir_z', 'hht_alpha', 'order', 'cfl', 'morph_clearance_tol_mm', 'as_built_factor', 'as_built_trim', 'as_built_tolerance_mm',
            'as_built_max_distance_mm', 'as_built_radius_mm', 'mesh_fillet_per_90', 'mesh_hole_per_360',
            'mesh_chamfer_across'}
SKIP_TYPES = {'RESULT', 'OPTIMIZATION', 'CONCEPT', 'REQUIREMENT'}
CATEGORY = {'MATERIAL': 'material', 'GEOMETRY': 'geometry', 'LOAD': 'load', 'BC': 'bc', 'CONNECTOR': 'connector',
            'ANALYSIS': 'analysis', 'SPECIES': 'species'}


class ParamError(ValueError):
    pass


def _number(v):
    from app.design.services.inputs.schema import _as_number
    x = _as_number(v)
    return x if x is not None and math.isfinite(x) else None


def _display(unit: str | None, nominal: float) -> tuple[str, float]:
    """(display unit, scale) — Pa shown in GPa / MPa."""
    if unit == 'Pa':
        a = abs(nominal)
        if a >= 1e8:
            return 'GPa', 1e-9
        if a >= 1e5:
            return 'MPa', 1e-6
    return unit or '', 1.0


def default_range(nominal: float, rule: dict, integer: bool = False) -> list:
    """±20 % of the nominal (±1 for 0), clipped inside the schema bounds."""
    d = 0.2 * abs(nominal) if nominal else 1.0
    lo, hi = nominal - d, nominal + d
    lo, hi = clip_bounds(lo, rule), clip_bounds(hi, rule)
    if integer:
        lo, hi = math.floor(lo), math.ceil(hi)
        if lo == hi:
            hi = lo + 1
    return [lo, hi]


def clip_bounds(x: float, rule: dict) -> float:
    span = max(abs(x), 1.0) * 1e-6
    if rule.get('ge') is not None:
        x = max(x, float(rule['ge']))
    if rule.get('gt') is not None:
        x = max(x, float(rule['gt']) + span)
    if rule.get('le') is not None:
        x = min(x, float(rule['le']))
    if rule.get('lt') is not None:
        x = min(x, float(rule['lt']) - span)
    return x


def bounds_violation(x: float, rule: dict) -> str | None:
    from app.design.services.inputs.schema import check_field
    return check_field(rule, x)


def candidates(graph_id: str) -> list[dict]:
    """Every numeric node property of the study that has a value, in graph order."""
    from app.design.models.graph import DesignNode
    from app.design.services.inputs.schema import rules_for
    out = []
    nodes = DesignNode.query.filter_by(graph_id=graph_id).order_by(DesignNode.created_at, DesignNode.id).all()
    for n in nodes:
        if n.node_type in SKIP_TYPES:
            continue
        props = n.properties or {}
        fields, _, _ = rules_for(n.node_type, props)
        for key, rule in fields.items():
            if rule.get('type') not in ('number', 'integer') or key in EXCLUDED:
                continue
            x = _number(props.get(key))
            if x is None:
                continue
            out.append(_describe(n, key, rule, x))
        if n.node_type == 'GEOMETRY':
            for i, m in enumerate(props.get('morphs') or []):
                if not isinstance(m, dict) or m.get('enabled') is False:
                    continue
                if not (m.get('entity_ids') or m.get('face_set')):
                    continue
                x = _number(m.get('amount_mm')) or 0.0
                rule = {'type': 'number', 'label': f"Morph «{m.get('label') or i + 1}»", 'unit': 'mm'}
                p = _describe(n, f'morphs.{i}.amount_mm', rule, x)
                p['default_range'] = [x - max(0.5 * abs(x), 1.0), x + max(0.5 * abs(x), 1.0)]
                p['geometric'] = True
                out.append(p)
            for i, s in enumerate(props.get('frame_sections') or []):     # FASE 11.9: section dimensions
                if not isinstance(s, dict):
                    continue
                for k, unit in FRAME_DIMS:
                    x = _number(s.get(k))
                    if x is None or x <= 0:
                        continue
                    rule = {'type': 'number', 'label': f"Sección «{s.get('id') or i + 1}» · {k}", 'unit': unit,
                            'gt': 0}
                    out.append(_describe(n, f'frame_sections.{i}.{k}', rule, x))
    return out


FRAME_DIMS = (('b', 'mm'), ('h', 'mm'), ('t', 'mm'), ('d', 'mm'), ('tw', 'mm'), ('tf', 'mm'),
              ('A', 'cm²'), ('Iy', 'cm⁴'), ('Iz', 'cm⁴'), ('J', 'cm⁴'))


def _describe(n, key: str, rule: dict, x: float) -> dict:
    integer = rule.get('type') == 'integer'
    du, ds = _display(rule.get('unit'), x)
    return {'id': f'{n.id}:{key}', 'node_id': str(n.id), 'node_type': n.node_type, 'node_label': n.label,
            'category': CATEGORY.get(n.node_type, 'other'), 'key': key, 'label': rule.get('label', key),
            'unit': rule.get('unit') or '', 'display_unit': du, 'display_scale': ds, 'nominal': x,
            'integer': integer, 'bounds': {k: rule[k] for k in ('gt', 'ge', 'lt', 'le') if k in rule},
            'default_range': default_range(x, rule, integer)}


class Space:
    """The parameters of one exploration: ids, ranges [lo, hi], integer flags, optional factorial levels.

    Unit-cube coordinates u ∈ [0, 1]^d ↔ values x = lo + u (hi − lo) (integers rounded)."""

    def __init__(self, graph_id: str, chosen: list[dict], available: list[dict] | None = None):
        if not chosen:
            raise ParamError('Elige al menos un parámetro.')
        avail = {p['id']: p for p in (available if available is not None else candidates(graph_id))}
        self.graph_id = str(graph_id)
        self.params = []
        seen = set()
        for c in chosen:
            pid = c.get('id')
            if pid in seen:
                raise ParamError(f'Parámetro repetido: {pid}')
            seen.add(pid)
            base = avail.get(pid)
            if base is None:
                raise ParamError(f'Parámetro desconocido o sin valor en el estudio: {pid}')
            lo, hi = (float(v) for v in (c.get('range') or base['default_range']))
            if not (math.isfinite(lo) and math.isfinite(hi)) or not hi > lo:
                raise ParamError(f"«{base['label']}»: el rango debe cumplir mín < máx.")
            rule = {'type': 'integer' if base['integer'] else 'number', **base['bounds']}
            for v in (lo, hi):
                msg = bounds_violation(v, rule)
                if msg:
                    raise ParamError(f"«{base['label']}» ({base['node_label']}): el extremo {v:g} {msg}.")
            p = {**base, 'range': [lo, hi]}
            if c.get('levels') is not None:
                p['levels'] = max(2, min(int(c['levels']), 11))
            self.params.append(p)
        self.d = len(self.params)
        self.lo = [p['range'][0] for p in self.params]
        self.hi = [p['range'][1] for p in self.params]

    @property
    def ids(self) -> list:
        return [p['id'] for p in self.params]

    def to_dict(self) -> list:
        return [{k: p[k] for k in ('id', 'node_id', 'node_type', 'node_label', 'key', 'label', 'unit', 'display_unit',
                                   'display_scale', 'nominal', 'integer', 'range', 'category', 'levels')
                 if k in p} for p in self.params]

    def value(self, i: int, u: float) -> float:
        lo, hi = self.lo[i], self.hi[i]
        x = lo + min(max(float(u), 0.0), 1.0) * (hi - lo)
        return float(round(x)) if self.params[i]['integer'] else float(x)

    def values(self, u) -> dict:
        return {p['id']: self.value(i, u[i]) for i, p in enumerate(self.params)}

    def unit(self, values: dict) -> list:
        return [(float(values[p['id']]) - self.lo[i]) / (self.hi[i] - self.lo[i]) for i, p in enumerate(self.params)]

    def nominal_unit(self) -> list:
        return [min(max((p['nominal'] - self.lo[i]) / (self.hi[i] - self.lo[i]), 0.0), 1.0)
                for i, p in enumerate(self.params)]

    def overrides(self, values: dict, graph_id: str | None = None) -> dict:
        """{node_id: {property: value}} — morph amounts are written into a copy of the morph list."""
        return overrides_for(graph_id or self.graph_id, {p['id']: values[p['id']] for p in self.params})


def overrides_for(graph_id: str, values: dict, node_props: dict | None = None) -> dict:
    """``values`` {"<node_id>:<path>": x} → {node_id: {top-level property: new value}}. ``node_props`` {node_id:
    properties} (default: read the nodes)."""
    from app.design.models.graph import DesignNode
    out: dict = {}
    for pid, x in values.items():
        node_id, path = pid.split(':', 1)
        if node_props is not None and node_id in node_props:
            props = node_props[node_id]
        else:
            n = DesignNode.query.filter_by(id=node_id, graph_id=graph_id).first()
            if n is None:
                raise ParamError(f'Nodo {node_id} no encontrado en el estudio.')
            props = n.properties or {}
        cur = out.setdefault(node_id, {})
        parts = path.split('.')
        if len(parts) == 1:
            cur[path] = x
            continue
        top = parts[0]
        if top not in cur:
            cur[top] = copy.deepcopy(props.get(top))
        obj = cur[top]
        for p in parts[1:-1]:
            obj = obj[int(p)] if isinstance(obj, list) else obj[p]
        obj[parts[-1]] = x
    return out


def validate_overrides(graph_id: str, overrides: dict) -> list[str]:
    """Input-schema errors (mode complete) of the overridden nodes: an invalid point is not solved."""
    from app.design.models.graph import DesignNode
    from app.design.services.inputs.schema import validate, message
    errs = []
    for node_id, props in overrides.items():
        n = DesignNode.query.filter_by(id=node_id, graph_id=graph_id).first()
        if n is None:
            continue
        e = validate(n.node_type, {**(n.properties or {}), **props}, mode='complete')
        if e:
            errs.append(message(e, n.label))
    return errs
