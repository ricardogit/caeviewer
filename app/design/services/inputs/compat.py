"""Workflow compatibility matrix (FASE 11.15).

Which workflow (tool) can take a study, decided on the solver spec that ``graph_to_solver_spec`` builds — before
anything is enqueued. One place for the rules that used to live in ``prepare_spec`` and in each tool's worker:
the preflight shows the whole matrix (the UI disables what does not apply, with the reason), every endpoint asks
``check(spec, workflow)`` before enqueueing, and ``_create_and_enqueue`` asks again (defence in depth: nothing
reaches the worker without passing these rules).

A rule must mirror an error the workflow would raise later (kernel, topology / ROM builders, export): it never
rejects a study the workflow solves. Reasons are {kind, message}; the kinds are the ones the API already returned.
"""
from __future__ import annotations

WORKFLOWS = {
    'run': 'Simular',
    'adaptive': 'h-Refinar',
    'topology': 'Optimización topológica',
    'rom': 'ROM',
    'uncertainty': 'Incertidumbre',
    'export': 'Exportar a Abaqus / CalculiX / Nastran',
    'env_scenarios': 'Escenarios de vertido',
    'compensation': 'Compensación de forma',
}

LINEAR_TYPES = ('linear_elastic_isotropic', 'linear_elastic_orthotropic')
ISOTROPIC_TYPES = ('linear_elastic_isotropic', 'thermoelastic')
STRUCTURAL_TOOLS = ('adaptive', 'topology', 'rom', 'uncertainty')
# materials that only the plain kernel run solves (same list as solver_routes.NONLINEAR_MATERIALS)
FULL_KERNEL_MATERIALS = ('elastoplastic_vonmises', 'hyperelastic_neohookean', 'viscoelastic_maxwell',
                         'piezoelectric', 'thermopiezoelectric', 'newtonian_fluid', 'linear_magnetic',
                         'scalar_transport', 'porous_medium', 'shallow_water')
FIELD_MATERIALS = {'newtonian_fluid': 'un fluido', 'linear_magnetic': 'un material magnético',
                   'scalar_transport': 'transporte de especies', 'porous_medium': 'agua subterránea (Darcy)',
                   'shallow_water': 'aguas someras', 'piezoelectric': 'un material piezoeléctrico',
                   'thermopiezoelectric': 'un material termo-piezoeléctrico'}
DYNAMIC = ('modal', 'harmonic', 'transient', 'buckling', 'spectrum', 'random')


def _r(kind: str, message: str) -> dict:
    return {'kind': kind, 'message': message}


def _mtype(spec: dict) -> str:
    return (spec.get('material') or {}).get('type') or 'linear_elastic_isotropic'


def _physics(spec: dict) -> list:
    return sorted(spec.get('physics') or ['structural'])


def _analysis(spec: dict):
    a = (spec.get('analysis') or {}).get('type')
    return a if a in DYNAMIC else None


def has_connections(spec: dict) -> bool:
    return bool(spec.get('ties') or spec.get('couplings') or spec.get('connectors') or spec.get('contacts')
                or spec.get('welds') or spec.get('adhesives')
                or any('reference' in e for e in (spec.get('bcs') or []) + (spec.get('loads') or [])))


def _prescribed_nonzero(spec: dict) -> bool:
    for b in spec.get('bcs') or []:
        if 'dofs' in b and 'reference' not in b and any(abs(float(v or 0)) > 0 for v in b.get('values') or []):
            return True
    return False


def _mechanical_loads(spec: dict) -> list:
    keys = ('force', 'pressure', 'gravity', 'body_force')
    return [ld for ld in spec.get('loads') or [] if any(k in ld for k in keys)]


def _supports(spec: dict) -> list:
    return [b for b in spec.get('bcs') or [] if 'dofs' in b]


def _structural_tool(spec: dict) -> list:
    """The common rules of the static linear-elastic tools (order = the old prepare_spec order)."""
    out = []
    mt = _mtype(spec)
    if 'thermal' in _physics(spec):
        out.append(_r('physics_unsupported', 'Esta herramienta solo admite estudios estructurales; el estudio '
                                             'tiene condiciones térmicas (usa Simular).'))
    if mt in FULL_KERNEL_MATERIALS:
        if mt in FIELD_MATERIALS:
            out.append(_r('nonlinear_unsupported', f'Esta herramienta es estructural (elástica lineal); el estudio '
                                                   f'es de {FIELD_MATERIALS[mt]} (usa Simular).'))
        else:
            out.append(_r('nonlinear_unsupported', 'Esta herramienta solo admite material elástico lineal; el '
                                                   'estudio usa un material no lineal (usa Simular).'))
    if has_connections(spec):
        out.append(_r('connections_unsupported', 'Esta herramienta aún no admite uniones (tie, acoplamientos, '
                                                 'muelles, tornillos): usa Simular.'))
    if _analysis(spec):
        out.append(_r('dynamic_unsupported', 'Esta herramienta trabaja sobre el estudio estático: el análisis '
                                             'dinámico (modal / armónico / transitorio) solo se ejecuta con Simular.'))
    return out


def _needs_loads_and_supports(spec: dict) -> list:
    if not _mechanical_loads(spec) or not _supports(spec):
        return [_r('loads_missing', 'El estudio necesita al menos una restricción y una carga.')]
    return []


def _shell(spec: dict, workflow: str) -> list:
    """Shell studies (FASE 11.7): linear static isotropic, plain run only (and exploration through it)."""
    out = []
    if workflow != 'run':
        return [_r('shell_unsupported', f'{WORKFLOWS.get(workflow, workflow)} aún no admite láminas: usa Simular.')]
    if _mtype(spec) != 'linear_elastic_isotropic':
        out.append(_r('shell_unsupported', 'Las láminas admiten solo material elástico lineal isótropo.'))
    if _physics(spec) != ['structural']:
        out.append(_r('shell_unsupported', 'Las láminas son estructurales: quita las condiciones de otra física.'))
    if _analysis(spec) or has_connections(spec):
        out.append(_r('shell_unsupported', 'Las láminas aún no admiten análisis dinámico ni uniones.'))
    return out


def _frame(spec: dict, workflow: str) -> list:
    """Frames + superelements (FASE 11.9): linear static or modal, plain run only (and exploration through it)."""
    out = []
    if workflow != 'run':
        return [_r('frame_unsupported', f'{WORKFLOWS.get(workflow, workflow)} aún no admite pórticos: usa Simular.')]
    if _mtype(spec) != 'linear_elastic_isotropic':
        out.append(_r('frame_unsupported', 'Los pórticos admiten solo material elástico lineal isótropo.'))
    if _physics(spec) != ['structural']:
        out.append(_r('frame_unsupported', 'Los pórticos son estructurales: quita las condiciones de otra física.'))
    an = _analysis(spec)
    if an and an != 'modal':
        out.append(_r('frame_unsupported', 'Pórticos: análisis estático o modal (armónico / transitorio aún no).'))
    if has_connections(spec):
        out.append(_r('frame_unsupported', 'Los pórticos no admiten uniones de sólidos (usa extremos articulados / '
                                           'semirrígidos o superelementos).'))
    if an == 'modal' and float((spec.get('material') or {}).get('rho') or 0) <= 0:
        out.append(_r('frame_unsupported', 'El análisis modal necesita la densidad del material.'))
    if not _supports(spec) and an != 'modal':
        out.append(_r('loads_missing', 'El pórtico necesita apoyos.'))
    if an != 'modal' and not _mechanical_loads(spec) and not any('line_load' in ld for ld in spec.get('loads') or []):
        out.append(_r('loads_missing', 'El pórtico necesita al menos una carga.'))
    return out


def check(spec: dict, workflow: str) -> list[dict]:
    """Reasons why ``workflow`` cannot take ``spec`` ([] = compatible)."""
    spec = spec or {}
    if spec.get('mesh_source') == 'shell' and workflow != 'env_scenarios':
        return _shell(spec, workflow)
    if spec.get('mesh_source') == 'frame' and workflow != 'env_scenarios':
        return _frame(spec, workflow)
    mt = _mtype(spec)
    phys = _physics(spec)
    an = _analysis(spec)
    out = []
    if workflow == 'run':
        mp = spec.get('mesh_params') or {}
        if mt == 'newtonian_fluid' and str(mp.get('order', 2)) == '1':
            out.append(_r('element_order', 'El fluido necesita elementos cuadráticos T10 (Taylor-Hood P2-P1): '
                                           'pon el orden de elemento en 2.'))
        if an:
            if phys != ['structural']:
                out.append(_r('dynamic_unsupported', 'El análisis dinámico es estructural: quita las condiciones '
                                                     'térmicas / de otra física.'))
            if mt not in LINEAR_TYPES:
                out.append(_r('dynamic_unsupported', 'El análisis dinámico necesita un material elástico lineal '
                                                     '(isótropo u ortótropo).'))
            elif an != 'buckling' and not float((spec.get('material') or {}).get('rho') or 0) > 0:
                out.append(_r('density_missing', 'El análisis dinámico necesita la densidad ρ > 0 del material.'))
            if (an == 'buckling' or (spec.get('analysis') or {}).get('prestress')) and not _mechanical_loads(spec):
                out.append(_r('loads_missing', 'El pandeo y el modal pretensado parten del estado estático de las '
                                               'cargas del estudio: agrega al menos una carga.'))
        if has_connections(spec) and (phys != ['structural'] or mt not in LINEAR_TYPES or spec.get('time')):
            out.append(_r('connections_unsupported', 'Las uniones (tie, contacto, acoplamientos, muelles, '
                                                     'tornillos) solo están disponibles en estudios estructurales '
                                                     'lineales: material elástico lineal, sin física térmica ni '
                                                     'pasos de tiempo.'))
        if mt == 'hyperelastic_neohookean' and 'thermal' in phys:
            out.append(_r('physics_unsupported', 'El material Neo-Hookean no admite el acoplamiento térmico '
                                                 'todavía: quita las condiciones térmicas.'))
        return out
    if workflow in STRUCTURAL_TOOLS:
        out = _structural_tool(spec)
        if workflow in ('rom', 'uncertainty') and mt not in ISOTROPIC_TYPES and mt not in FULL_KERNEL_MATERIALS:
            out.append(_r('anisotropic_unsupported', 'Esta herramienta (ROM / incertidumbre) parametriza E y ν: '
                                                     'solo admite material elástico isótropo.'))
        if workflow in ('topology', 'rom', 'uncertainty'):
            out += _needs_loads_and_supports(spec)
            if _prescribed_nonzero(spec):
                out.append(_r('prescribed_unsupported', 'Desplazamientos prescritos distintos de cero no están '
                                                        f'soportados en {WORKFLOWS[workflow].lower()}.'))
        if workflow == 'topology' and any('gravity' in ld or 'body_force' in ld for ld in spec.get('loads') or []):
            out.append(_r('body_load_unsupported', 'Quita la carga de gravedad: depende de la densidad y no está '
                                                   'soportada en optimización topológica.'))
        return out
    if workflow == 'export':
        from app.design.services.fem.export_deck import ExportError, check_spec
        try:
            check_spec(spec)
        except ExportError as e:
            out.append(_r('export_unsupported', str(e)))
        except Exception:                                          # export checks are best effort here
            pass
        return out
    if workflow == 'compensation':          # FASE 11.6: inverse manufacturing shape (twin/compensate.py)
        if 'structural' not in phys or mt in FIELD_MATERIALS or spec.get('mesh_source') == 'domain_2d':
            out.append(_r('physics_unsupported', 'La compensación de forma necesita un estudio estructural (la '
                                                 'deformación del proceso es el desplazamiento).'))
        if an:
            out.append(_r('dynamic_unsupported', 'La compensación de forma es para estudios estáticos (quita el '
                                                 'análisis modal / armónico / transitorio).'))
        if any(c.get('kind') == 'solid_bolt' for c in spec.get('connectors') or []):
            out.append(_r('connections_unsupported', 'La compensación necesita una malla fija: el tornillo sólido '
                                                     'divide la malla (usa un tornillo viga).'))
        out += _needs_loads_and_supports(spec)
        return out
    if workflow == 'env_scenarios':
        if mt != 'shallow_water':
            out.append(_r('physics_unsupported', 'Los escenarios de vertido necesitan un estudio de aguas someras.'))
        if any((ld.get('outfall') or {}).get('near_field') for ld in spec.get('loads') or []):
            out.append(_r('physics_unsupported', 'Los escenarios de vertido (respuestas unitarias en posiciones '
                                                 'candidatas) no incluyen el modelo de campo cercano.'))
        return out
    raise KeyError(workflow)


def matrix(spec: dict) -> dict:
    """{workflow: {label, ok, reasons}} for the preflight."""
    out = {}
    for wf, label in WORKFLOWS.items():
        reasons = check(spec, wf)
        out[wf] = {'label': label, 'ok': not reasons, 'reasons': reasons}
    return out
