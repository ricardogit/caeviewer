"""Entry guards (FASE 11.15): what the endpoints and the queue call.

- node save (POST / PUT node): ``node_errors(type, props)`` in mode 'save' → 422 ``input_schema`` with the fields.
- study (preflight, every enqueueing endpoint): ``study_issues(graph_id)`` = all nodes in mode 'complete'.
- workflow: ``compat.check(spec, workflow)``; ``_create_and_enqueue`` calls ``assert_compatible`` once more.
"""
from __future__ import annotations

from app.design.services.inputs import compat, schema


class IncompatibleStudy(ValueError):
    """Raised by the enqueue path when a spec does not satisfy a workflow (→ 422)."""

    def __init__(self, workflow: str, reasons: list[dict]):
        self.workflow, self.reasons = workflow, reasons
        super().__init__('; '.join(r['message'] for r in reasons))

    def to_dict(self) -> dict:
        r0 = self.reasons[0] if self.reasons else {'kind': 'incompatible', 'message': str(self)}
        return {'error': r0['message'], 'kind': r0['kind'], 'workflow': self.workflow, 'reasons': self.reasons}


PURPOSE_WORKFLOW = {'run': 'run', 'reproduce': 'run', 'adaptive': 'adaptive', 'topology': 'topology',
                    'rom': 'rom', 'uncertainty': 'uncertainty', 'explore': 'run', 'explore_point': 'run',
                    'compensation': 'compensation'}


def node_errors(node_type: str, props: dict | None, mode: str = 'save') -> list[dict]:
    return schema.validate((node_type or '').upper(), props or {}, mode)


def node_error_response(node_type: str, label: str, props: dict | None):
    """(body, 422) or None for a node about to be saved."""
    errs = node_errors(node_type, props, 'save')
    if not errs:
        return None
    return {'error': schema.message(errs, label), 'kind': 'input_schema', 'fields': errs}, 422


def study_issues(graph_id: str, mode: str = 'complete') -> list[dict]:
    """Schema errors of every node of the study, as preflight issues."""
    from app.design.models.graph import DesignNode
    out = []
    for n in DesignNode.query.filter_by(graph_id=graph_id).all():
        errs = schema.validate(n.node_type, n.properties or {}, mode)
        if errs:
            out.append({'severity': 'error', 'node_id': str(n.id), 'kind': 'input_schema', 'fields': errs,
                        'message': schema.message(errs, n.label)})
    return out


def study_error_response(graph_id: str):
    issues = study_issues(graph_id)
    if not issues:
        return None
    return {'error': '; '.join(i['message'] for i in issues), 'kind': 'input_schema', 'issues': issues}, 422


def workflow_error_response(spec: dict, workflow: str):
    reasons = compat.check(spec, workflow)
    if not reasons:
        return None
    return IncompatibleStudy(workflow, reasons).to_dict(), 422


def assert_compatible(spec: dict, purpose: str) -> None:
    wf = PURPOSE_WORKFLOW.get(purpose)
    if wf is None:
        return
    reasons = compat.check(spec, wf)
    if reasons:
        raise IncompatibleStudy(wf, reasons)


def audit() -> list[dict]:
    """Every node of every study whose saved properties break the schema (mode 'save': values that are wrong,
    not just unfinished) — `flask inputs audit`. Such studies are blocked by the guards until they are fixed."""
    from app.design.models.graph import DesignGraph, DesignNode
    names = {g.id: g.name for g in DesignGraph.query.all()}
    out = []
    for n in DesignNode.query.order_by(DesignNode.graph_id).all():
        errs = schema.validate(n.node_type, n.properties or {}, 'save')
        if errs:
            out.append({'graph_id': str(n.graph_id), 'graph': names.get(n.graph_id), 'node_id': str(n.id),
                        'node_type': n.node_type, 'message': schema.message(errs, n.label)})
    return out
