# Plan de Implementación: CAE de Nueva Generación

## Premisa Arquitectónica Central

Todo el sistema se organiza en torno a una primitiva única:

```
DesignGraph = (V, E, L, Λ)
  V  = nodos de ingeniería (concepto, geometría, material, carga, resultado, optimización)
  E  = aristas dirigidas con tipo semántico
  L  = etiquetas multinivel (física, manufactura, dependencia)
  Λ  = función de nivel asociada a nodos geométricos (level-set implícita)
```

Cada simulación, optimización y resultado es una **transformación de este grafo**. Nada ocurre fuera de él.

---

## Límites de Modelo por Nivel (Model Tiers)

Estos límites se aplican en backend y frontend y se comunican al usuario antes de iniciar cualquier operación.

| Tier | Nombre | Nodos (FEM) | Elementos | DOF máx | Modo solver | ROM disponible |
|------|--------|-------------|-----------|---------|-------------|----------------|
| 0 | Nano / Conceptual | ≤ 5 K | ≤ 20 K | ≤ 30 K | directo denso | siempre |
| 1 | Interactivo | ≤ 100 K | ≤ 400 K | ≤ 600 K | iterativo (CG/GMRES) | siempre |
| 2 | Estándar escritorio | ≤ 1 M | ≤ 4 M | ≤ 6 M | sparse iterativo | post-ejecución |
| 3 | HPC local | ≤ 10 M | ≤ 40 M | ≤ 60 M | parallel sparse (SciPy + mpi4py opcional) | no |
| 4 | HPC remoto (futuro) | > 10 M | ilimitado | – | petición externa | no |

Límites de archivo: single file ≤ 500 MB (existente), ZIP assembly ≤ 2 GB, graph export (JSON-LD) ≤ 50 MB.

El backend rechaza con 413 + mensaje descriptivo cualquier operación fuera del tier declarado.

---

## Lo que se reutiliza íntegramente

| Módulo existente | Rol en el nuevo sistema |
|-----------------|------------------------|
| `app/__init__.py` + `create_app` | Fábrica Flask — se amplía con nuevos blueprints |
| `app/extensions.py` (db, migrate, compress) | Sin cambios |
| `app/models/base.py` (BaseModel + UUID) | Base de todos los nuevos modelos |
| `app/cae/api/cae_routes.py` | Pasa a ser el visor de **resultados** del nuevo solver |
| `app/cae/services/mesh_parser.py` | Parser de entrada para geometría inicial |
| `app/cae/services/step_mesher.py` | Generador de malla inicial vía GMSH |
| `app/step_view_pro/` (12 blueprints) | Visor STEP — se convierte en fuente de geometría para el grafo |
| `config/config.py` | Se amplía con parámetros del solver |
| `frontend/src/App.jsx` | Se refactoriza para soportar modo "Design" |
| `frontend/src/stores/viewerStore.js` | Se extiende con estado del grafo y solver |
| `frontend/src/components/CAEViewer.jsx` | Visor de resultados FEM (VTK.js) — se mantiene |
| `frontend/src/components/StepViewer3D.jsx` | Importador de geometría — se mantiene |
| Cytoscape.js (ya instalado) | Editor del grafo de diseño |
| React + MUI dark theme | Sin cambios de stack |
| PostgreSQL + JSONB | Almacén del grafo y resultados |
| GMSH (ya en requirements.txt) | Mallado inicial adaptado al grafo |
| meshio + NumPy | Parser entrada + álgebra lineal del solver |

---

## FASE 0 — Infraestructura Base (semana 1-2)

### 0.1 Nuevas dependencias en `requirements.txt`

```
flask-socketio==5.3.6        # WebSocket para streaming de resultados
scipy>=1.11.0                # Sparse solvers (CG, GMRES, SPSOLVE)
networkx>=3.2                # Algoritmos de grafo en Python
scikit-learn>=1.3.0          # PCA/SVD para ROM
h5py>=3.9.0                  # Almacenamiento eficiente de matrices FEM
python-ariadne>=0.21         # GraphQL (opcional, para queries de grafo)
hashlib (stdlib)             # SHA-256 para trazabilidad
```

Frontend (`frontend/package.json`, nuevas entradas en `dependencies`):
```json
"react-flow-renderer": "^10.x",   // Editor de grafo alternativo a Cytoscape (más limpio para flujos)
"socket.io-client": "^4.6.0",     // WebSocket cliente
"d3-contour": "^4.0.0",           // Visualización de level sets / iso-curvas
"@codemirror/react": "^6.x",      // Editor de modelos constitutivos en alto nivel
```

### 0.2 Nueva estructura de carpetas

```
app/
  design/                     # NUEVO — núcleo del nuevo sistema
    models/
      graph.py                # DesignGraph, DesignNode, DesignEdge
      physics.py              # PhysicsConfig, DomainConfig
      material.py             # MaterialModel (paramétrico + NN)
      simulation.py           # SimulationRun + hash de trazabilidad
      result.py               # FieldResult, ConvergenceLog
      validation.py           # ExperimentalRecord, CorrelationEntry
    api/
      graph_routes.py         # CRUD del grafo de diseño
      solver_routes.py        # Lanzar solver, streaming resultados
      material_routes.py      # CRUD modelos de material
      topology_routes.py      # Optimización topológica
      rom_routes.py           # ROM — construcción y evaluación
      validation_routes.py    # Registro experimental y recalibración
      traceability_routes.py  # Hash, versiones, reproducibilidad
    services/
      graph_service.py        # Lógica del grafo (NetworkX)
      fem/
        kernel.py             # Ensamblaje global K, M, C, F
        elements.py           # Librería de elementos (T4, H8, T10, Q4...)
        constitutive.py       # Registro de modelos constitutivos
        assembler.py          # Ensamblador por física (estructural, térmico, fluido, EM)
        solver.py             # Dispatcher: directo / iterativo / no-lineal
        nonlinear.py          # Newton-Raphson + Arc-length
        error_estimator.py    # ZZ error estimator para refinamiento adaptativo
        adaptive.py           # Bucle de refinamiento adaptativo
      topology/
        simp.py               # Optimización topológica SIMP
        levelset.py           # Level set method
        filter.py             # Filtros de densidad (RAMP, filtro Heaviside)
        am_constraints.py     # Restricciones de manufactura aditiva
      rom/
        pod.py                # Proper Orthogonal Decomposition
        hyperreduction.py     # DEIM para ROM no-lineal
        online_solver.py      # Evaluación del ROM en tiempo real
      material/
        parametric.py         # Modelos paramétricos (polynomial, spline)
        neural.py             # Modelo constitutivo como red neuronal
        uncertainty.py        # Propagación Monte Carlo + interval arithmetic
        calibrator.py         # Ajuste de parámetros a datos experimentales
      traceability/
        hasher.py             # SHA-256 de parámetros de simulación
        reporter.py           # JSON-LD + Markdown auto-report
      validation/
        correlator.py         # Búsqueda de casos similares
        recalibrator.py       # Recalibración de modelos con datos reales
    __init__.py

frontend/src/
  components/
    DesignGraph/              # NUEVO
      GraphEditor.jsx         # Editor Cytoscape/ReactFlow del grafo
      NodePanel.jsx           # Panel de propiedades del nodo seleccionado
      EdgePanel.jsx           # Panel de propiedades de arista
      ConceptToolbar.jsx      # Paleta de tipos de nodo
      LevelSetPreview.jsx     # Preview 2D de level set implícita
    Solver/
      SolverPanel.jsx         # Config de solver + lanzar
      ConvergenceMonitor.jsx  # Gráfica de residuos en tiempo real (WebSocket)
      FieldSelector.jsx       # Selección de campo/tiempo para visualización
    Topology/
      TopologyPanel.jsx       # Config SIMP/level-set
      DensityField.jsx        # Visualización de campo de densidad en VTK.js
    ROM/
      ROMExplorer.jsx         # Sliders para modificar parámetros → respuesta inmediata
      ROMBuilder.jsx          # Panel de construcción del ROM
    Material/
      MaterialEditor.jsx      # Editor de modelos constitutivos
      UncertaintyBand.jsx     # Visualización de intervalos de confianza
    Traceability/
      SimHistory.jsx          # Historial de simulaciones con hash
      ReproduceDialog.jsx     # Reproducir exactamente una simulación anterior
    Validation/
      ExperimentUpload.jsx    # Subida de datos experimentales
      CorrelationView.jsx     # Vista de correlación simulación-ensayo
  stores/
    designStore.js            # Zustand — estado del grafo de diseño
    solverStore.js            # Zustand — estado del solver + streaming
    romStore.js               # Zustand — ROM disponibles y estado
```

### 0.3 Registro de blueprints en `app/__init__.py`

Agregar en `_register_blueprints()`:

```python
from app.design.api import (
    graph_routes, solver_routes, material_routes,
    topology_routes, rom_routes, validation_routes, traceability_routes,
)
app.register_blueprint(graph_routes.bp,        url_prefix='/api/design/graph')
app.register_blueprint(solver_routes.bp,       url_prefix='/api/design/solver')
app.register_blueprint(material_routes.bp,     url_prefix='/api/design/material')
app.register_blueprint(topology_routes.bp,     url_prefix='/api/design/topology')
app.register_blueprint(rom_routes.bp,          url_prefix='/api/design/rom')
app.register_blueprint(validation_routes.bp,   url_prefix='/api/design/validation')
app.register_blueprint(traceability_routes.bp, url_prefix='/api/design/traceability')
```

Agregar `flask-socketio` init:

```python
from flask_socketio import SocketIO
socketio = SocketIO(app, cors_allowed_origins='*', async_mode='threading')
```

---

## FASE 1 — Grafo de Diseño (semana 2-4)

Esta es la columna vertebral. Todo lo demás produce o consume nodos/aristas de este grafo.

### 1.1 Modelos de base de datos (`app/design/models/graph.py`)

```python
class DesignNode(BaseModel):
    __tablename__ = 'design_nodes'

    graph_id    = Column(UUID, ForeignKey('design_graphs.id'))
    node_type   = Column(String(50))   # CONCEPT | GEOMETRY | MATERIAL | BC | LOAD | RESULT | OPTIMIZATION
    label       = Column(String(255))
    level       = Column(Integer)      # nivel del grafo (0=sistema, 1=subsistema, 2=componente, 3=feature)
    properties  = Column(JSONB)        # payload específico por tipo de nodo
    # Para nodos GEOMETRY: level set implícita serializada
    level_set   = Column(JSONB)        # {"sdf_func": "sphere", "params": {...}, "bbox": [...]}
    # Para nodos RESULT: referencia al archivo HDF5 de resultados
    result_ref  = Column(String(1000)) # path al .h5
    tier        = Column(Integer)      # 0-4, límite de modelo asignado


class DesignEdge(BaseModel):
    __tablename__ = 'design_edges'

    graph_id    = Column(UUID, ForeignKey('design_graphs.id'))
    source_id   = Column(UUID, ForeignKey('design_nodes.id'))
    target_id   = Column(UUID, ForeignKey('design_nodes.id'))
    edge_type   = Column(String(50))   # FUNCTIONAL | PHYSICAL | DEPENDS_ON | MANUFACTURED_BY | CONSTRAINS | PRODUCES
    weight      = Column(Float, default=1.0)
    properties  = Column(JSONB)


class DesignGraph(BaseModel):
    __tablename__ = 'design_graphs'

    name        = Column(String(255))
    description = Column(Text)
    version     = Column(Integer, default=1)
    parent_id   = Column(UUID, ForeignKey('design_graphs.id'), nullable=True)  # versionado
    hash        = Column(String(64))   # SHA-256 del estado completo del grafo
    tier        = Column(Integer, default=1)
    status      = Column(String(50))   # draft | simulating | optimizing | validated
    metadata    = Column(JSONB)
```

### 1.2 Servicio de grafo (`app/design/services/graph_service.py`)

Usa NetworkX para operaciones de grafo:

```python
import networkx as nx

class DesignGraphService:
    def to_networkx(self, graph_id) -> nx.DiGraph
    def add_node(self, graph_id, node_type, label, properties, level) -> DesignNode
    def add_edge(self, graph_id, source_id, target_id, edge_type) -> DesignEdge
    def get_subgraph_by_level(self, graph_id, level) -> nx.DiGraph
    def get_physics_domain(self, graph_id) -> dict   # extrae nodos BC + LOAD + MATERIAL
    def compute_dependency_order(self, graph_id) -> list  # orden topológico para simulación
    def validate_completeness(self, graph_id) -> list  # errores de completitud
    def to_jsonld(self, graph_id) -> dict   # exporta JSON-LD para trazabilidad
```

### 1.3 API REST (`app/design/api/graph_routes.py`)

```
POST   /api/design/graph/                    → crear nuevo grafo
GET    /api/design/graph/<id>                → leer grafo completo
PUT    /api/design/graph/<id>                → actualizar metadatos
DELETE /api/design/graph/<id>

POST   /api/design/graph/<id>/nodes          → agregar nodo
PUT    /api/design/graph/<id>/nodes/<nid>    → actualizar nodo
DELETE /api/design/graph/<id>/nodes/<nid>

POST   /api/design/graph/<id>/edges          → agregar arista
DELETE /api/design/graph/<id>/edges/<eid>

GET    /api/design/graph/<id>/validate       → validación de completitud
GET    /api/design/graph/<id>/export/jsonld  → exportar JSON-LD

POST   /api/design/graph/<id>/import/step    → importar geometría de STEP existente como nodo GEOMETRY
POST   /api/design/graph/<id>/import/mesh    → importar malla CAE existente como nodo GEOMETRY
```

### 1.4 UI — `GraphEditor.jsx`

Usa ReactFlow (más limpio que Cytoscape para este caso):

```
Tipos de nodo con color semántico:
  CONCEPT       → azul índigo  (hexágono)
  GEOMETRY      → verde        (cilindro)
  MATERIAL      → naranja      (cubo)
  BC            → rojo         (triángulo invertido)
  LOAD          → amarillo     (flecha)
  RESULT        → verde agua   (diamante)
  OPTIMIZATION  → púrpura      (estrella)

Tipos de arista con trazo semántico:
  FUNCTIONAL    → sólida azul
  PHYSICAL      → sólida gris
  DEPENDS_ON    → punteada
  MANUFACTURED_BY → dash-dot verde
  CONSTRAINS    → roja
  PRODUCES      → sólida verde agua
```

Controles del editor:

- Click en nodo → abre `NodePanel.jsx` en el drawer derecho
- Doble click en lienzo → diálogo "Agregar concepto"
- Drag desde puerto de salida de nodo A a puerto de entrada de nodo B → crea arista con selector de tipo
- Botón "Validar grafo" → muestra errores de completitud en overlay
- Botón "Iniciar simulación" → activo solo cuando el grafo está completo

### 1.5 Cambio en `App.jsx`

La barra superior pasa de dos modos (CAE / STEP) a tres:

```
[ Design Graph ]  [ STEP Viewer ]  [ CAE Results ]
```

Design Graph es el modo por defecto para proyectos nuevos. Los otros dos modos son ahora "sub-herramientas" accesibles desde nodos del grafo.

---

## FASE 2 — Kernel FEM Unificado (semana 3-8)

El solver más importante. Se construye sobre NumPy + SciPy sparse. No requiere compilar nada.

### 2.1 Librería de elementos (`app/design/services/fem/elements.py`)

Implementar en orden de prioridad:

**Tier 0/1 (interactivos):**
- `T3` — triángulo lineal 2D (3 nodos, plano stress/strain)
- `T6` — triángulo cuadrático 2D
- `T4` — tetraedro lineal 3D (4 nodos) ← clave para geometrías complejas
- `T10` — tetraedro cuadrático 3D (10 nodos) ← precisión

**Tier 2 (estándar):**
- `H8` — hexaedro trilineal 3D (8 nodos)
- `H20` — hexaedro cuadrático 3D (20 nodos)
- `Q4` — cuadrilátero 2D
- `B2` — barra (Euler-Bernoulli) 1D
- `B3` — barra cuadrática 1D

Cada elemento implementa:

```python
class BaseElement:
    def shape_functions(xi, eta, zeta) -> np.ndarray      # N(ξ,η,ζ)
    def shape_derivatives(xi, eta, zeta) -> np.ndarray    # dN/dξ
    def jacobian(coords, xi, eta, zeta) -> np.ndarray
    def stiffness_matrix(coords, D) -> np.ndarray         # Ke = ∫ B^T D B dV
    def mass_matrix(coords, rho) -> np.ndarray            # Me = ∫ N^T ρ N dV
    def thermal_load_vector(coords, q) -> np.ndarray
    def surface_load_vector(face_coords, traction) -> np.ndarray
    def gauss_points() -> list[(weight, xi, eta, zeta)]
```

### 2.2 Modelos constitutivos (`app/design/services/fem/constitutive.py`)

Registro centralizado. El usuario declara en alto nivel; el sistema genera D(σ,ε,T,B,...):

```python
CONSTITUTIVE_REGISTRY = {
    # Estructural
    'linear_elastic_isotropic':    LinearElasticIsotropic,
    'linear_elastic_orthotropic':  LinearElasticOrthotropic,
    'elastoplastic_vonmises':      ElastoplasticVonMises,
    'hyperelastic_neohookean':     HyperelasticNeoHookean,
    'viscoelastic_maxwell':        ViscoelasticMaxwell,

    # Térmico
    'fourier_isotropic':           FourierIsotropic,
    'fourier_orthotropic':         FourierOrthotropic,

    # Acoplado
    'thermoelastic':               Thermoelastic,        # ε = C:σ + α ΔT
    'piezoelectric':               Piezoelectric,        # σ = C:ε - e^T E
    'thermopiezoelectric':         ThermoPiezoelectric,

    # Fluido (Stokes / Navier-Stokes linealizado)
    'newtonian_fluid':             NewtonianFluid,

    # Electromagnético (quasi-estático)
    'linear_magnetic':             LinearMagnetic,
}
```

Cada modelo implementa:

```python
class ConstitutiveModel:
    def get_D_matrix(self, state: dict) -> np.ndarray   # estado: σ, ε, T, E, B, etc.
    def get_coupling_terms(self, physics_list: list) -> dict  # acoplamiento automático
    def update_internal_variables(self, strain_inc) -> dict  # para modelos inelásticos
    def is_linear(self) -> bool
```

### 2.3 Ensamblador (`app/design/services/fem/assembler.py`)

```python
class GlobalAssembler:
    """
    Ensambla K, M, C, F para todos los DOF de un grafo de diseño.
    Los DOF disponibles por nodo dependen de la física:
      estructural:    u_x, u_y, u_z
      térmico:        T
      fluido:         p, u_x, u_y, u_z
      electromagnético: φ (potencial), A_x, A_y, A_z

    Los DOF se asignan automáticamente según los modelos constitutivos
    de los nodos MATERIAL del grafo de diseño.
    """
    def assign_dofs(self, mesh, physics_list) -> dict    # node_id → [dof_ids]
    def assemble_K(self, mesh, materials, dof_map) -> scipy.sparse.csr_matrix
    def assemble_M(self, mesh, materials, dof_map) -> scipy.sparse.csr_matrix
    def assemble_F(self, mesh, loads, dof_map) -> np.ndarray
    def apply_boundary_conditions(self, K, F, bcs) -> (K_mod, F_mod, penalty_map)
```

### 2.4 Solver dispatcher (`app/design/services/fem/solver.py`)

```python
class FEMSolver:
    def solve(self, run: SimulationRun) -> FieldResult:
        tier = run.graph.tier
        is_linear = self._detect_linearity(run)

        if tier <= 1 and is_linear:
            return self._solve_direct(run)          # scipy.linalg.spsolve
        elif tier <= 2 and is_linear:
            return self._solve_iterative_cg(run)    # CG con precondicionador ILU
        elif not is_linear:
            return self._solve_nonlinear(run)        # Newton-Raphson + Arc-length
        else:
            return self._solve_parallel(run)         # scipy sparse + opcional mpi4py

    def _detect_linearity(self, run) -> bool:
        # Revisa si todos los modelos constitutivos son lineales
        # y si todas las BCs son independientes de la solución
        ...

    def stream_progress(self, run_id, socketio):
        # Emite eventos por WebSocket:
        # { event: "progress", iter: n, residual: r, time: t }
        ...
```

### 2.5 No-linealidad (`app/design/services/fem/nonlinear.py`)

```python
class NewtonRaphson:
    """
    Formulación Lagrangiana Total para grandes deformaciones.
    Activa automáticamente si cualquier modelo constitutivo reporta is_linear() = False
    o si las cargas superan el umbral de linealización.
    """
    max_iter = 50
    tol_residual = 1e-8
    tol_displacement = 1e-10

    def solve(self, K_tangent_func, F_ext, u0, constraints) -> (u, converged, history)


class ArcLengthContinuation:
    """
    Método de Riks (longitud de arco cilíndrica).
    Activa automáticamente si Newton-Raphson detecta punto límite o bifurcación.
    """
    def solve(self, system, u0, load_factor0, ds0) -> (u_path, lambda_path)
```

### 2.6 API del solver (`app/design/api/solver_routes.py`)

```
POST /api/design/solver/<graph_id>/run       → lanzar simulación (devuelve run_id)
GET  /api/design/solver/<run_id>/status      → estado (queued|running|done|failed)
GET  /api/design/solver/<run_id>/results     → resultados (field data)
POST /api/design/solver/<run_id>/cancel      → cancelar

WebSocket events (via flask-socketio), room = run_id:
  "solver_progress": { iter, residual, wall_time, percent }
  "solver_done":     { run_id, hash, fields, convergence_log }
  "solver_error":    { run_id, message, traceback }
```

### 2.7 UI — `SolverPanel.jsx` + `ConvergenceMonitor.jsx`

```
SolverPanel:
  ┌─────────────────────────────────────┐
  │ Física: [☑ Estructural] [☑ Térmico] │
  │         [ ] Fluido     [ ] EM       │
  │                                     │
  │ Tier detectado: Tier 1 (100K DOF)   │
  │ Tiempo estimado: ~8 s               │
  │                                     │
  │ Tolerancia: 1e-8  Iter máx: 100     │
  │ No-linealidad: AUTO (detectada)     │
  │                                     │
  │ [ INICIAR SIMULACIÓN ]              │
  └─────────────────────────────────────┘

ConvergenceMonitor:
  Residuo vs iteración → gráfica Recharts en tiempo real
  Línea de tolerancia indicada
  Botón "Cancelar" activo durante la corrida
```

---

## FASE 3 — Mallado Adaptativo Automático (semana 5-9)

El mallado **nunca es responsabilidad del usuario**. El sistema decide cuándo y cómo refinar.

### 3.1 Estimador de error (`app/design/services/fem/error_estimator.py`)

Implementar el estimador de Zienkiewicz-Zhu (ZZ) — el más robusto y ampliamente validado:

```python
class ZZErrorEstimator:
    """
    Para cada elemento calcula el error relativo de la solución.
    Compara la solución FEM con un campo suavizado por mínimos cuadrados.
    """
    def compute_element_errors(self, mesh, solution) -> np.ndarray  # error por elemento
    def global_error_norm(self, mesh, solution) -> float
    def mark_elements(self, errors, strategy='fixed_fraction', theta=0.3) -> np.ndarray  # bool mask
    def estimate_refinement_needed(self, errors, tol=0.05) -> bool
```

### 3.2 Refinador adaptativo (`app/design/services/fem/adaptive.py`)

```python
class AdaptiveRefinementLoop:
    """
    Bucle principal: simular → estimar error → refinar malla → re-simular.
    La solución anterior se usa como condición inicial (warm start).
    Se detiene cuando el error global es < tolerancia o se alcanza el tier máximo.
    """
    max_cycles = 5
    error_tolerance = 0.05   # 5% error relativo global
    max_refinement_factor = 4.0  # no puede crecer más de 4× el tamaño inicial

    def run(self, graph_id, initial_mesh, physics_config, socketio) -> SimulationRun:
        mesh = initial_mesh
        for cycle in range(self.max_cycles):
            result = FEMSolver().solve(...)
            errors = ZZErrorEstimator().compute_element_errors(mesh, result)

            socketio.emit('adaptive_progress', {
                'cycle': cycle,
                'nodes': mesh.n_nodes,
                'global_error': global_error,
                'marked_elements': int(marked.sum()),
            })

            if not ZZErrorEstimator().estimate_refinement_needed(errors):
                break

            mesh = GMSHRefiner().refine(mesh, marked_elements, strategy='h')
            # warm start: proyectar solución anterior sobre nueva malla
            warm_start = self._project_solution(result, mesh)

        return result
```

### 3.3 Integración con GMSH

GMSH ya está integrado en el proyecto. Se amplía `step_mesher.py` con:

```python
def refine_mesh(existing_mesh_path: str, marked_elements: np.ndarray,
                strategy: str = 'h') -> str:
    """
    Toma una malla existente y los elementos marcados para refinar.
    Usa GMSH Refine by subdivision (h-refinement) o cambio de orden (p-refinement).
    Devuelve el path de la nueva malla .vtu.
    """
```

### 3.4 API

```
POST /api/design/solver/<graph_id>/run-adaptive
     body: { error_tolerance: 0.05, max_cycles: 5 }
     → ejecuta el bucle adaptativo completo
     → emite eventos WebSocket por cada ciclo
```

### 3.5 UI

En `SolverPanel.jsx` agregar sección colapsable:

```
▶ Mallado Adaptativo
  [☑] Activar refinamiento automático
  Tolerancia de error: [0.05] (5%)
  Ciclos máximos: [5]
  Estrategia: (●) h-refinement  ( ) p-refinement
```

Durante el bucle, `ConvergenceMonitor.jsx` muestra adicionalmente:

```
Ciclo 1/5 | Nodos: 12,450 | Error: 12.3%  →  refinando...
Ciclo 2/5 | Nodos: 28,900 | Error: 6.1%   →  refinando...
Ciclo 3/5 | Nodos: 51,200 | Error: 4.2%   ✓ convergido
```

---

## FASE 4 — Optimización Topológica (semana 7-12)

### 4.1 Método SIMP (`app/design/services/topology/simp.py`)

El método SIMP (Solid Isotropic Material with Penalization) es el estándar industrial. La variable de diseño es la densidad `ρ ∈ [0,1]` en cada elemento:

```
E(ρ) = ρ^p · E₀    (p=3 típico)
Minimize: C = F^T u   (compliance)
Subject to: K(ρ) u = F
            ∑ ρᵢ Vᵢ ≤ V_f · V_total   (fracción de volumen)
            0 ≤ ρᵢ ≤ 1
```

```python
class SIMPOptimizer:
    p_penalization: float = 3.0
    volume_fraction: float = 0.5
    filter_radius: float = None      # None → auto (2× tamaño medio de elemento)
    max_iter: int = 200
    tol: float = 1e-4                # cambio en densidad entre iteraciones

    # Algoritmo de actualización: OC (Optimality Criteria) — rápido y robusto
    def run(self, mesh, loads, bcs, socketio) -> (densities, compliance_history)

    def _compute_sensitivities(self, u, Ke_list, densities) -> np.ndarray
    def _apply_filter(self, sensitivities, mesh) -> np.ndarray    # filtro de sensibilidad
    def _update_densities_oc(self, densities, sensitivities, volume_fraction) -> np.ndarray
    def _threshold(self, densities, beta=8, eta=0.5) -> np.ndarray  # Heaviside projection
```

### 4.2 Level Set Method (`app/design/services/topology/levelset.py`)

Para geometrías con bordes nítidos (necesario para manufactura aditiva de precisión):

```python
class LevelSetOptimizer:
    """
    La función de nivel φ(x) < 0 → material, φ(x) > 0 → vacío.
    Se evoluciona con la ecuación de Hamilton-Jacobi:
      ∂φ/∂t + v_n |∇φ| = 0
    donde v_n = velocidad normal = sensibilidad de la función objetivo.
    """
    def evolve(self, phi, sensitivity, dt) -> np.ndarray
    def reinitialize(self, phi) -> np.ndarray   # re-distancia signed distance function
    def extract_isosurface(self, phi, mesh) -> trimesh.Trimesh
```

### 4.3 Restricciones de manufactura aditiva (`app/design/services/topology/am_constraints.py`)

```python
class AMConstraints:
    """
    Restricciones específicas para manufactura aditiva:
    - Overhang constraint: ángulo ≤ 45° sin soporte
    - Minimum feature size
    - Build direction dependency
    """
    build_direction: np.ndarray = np.array([0, 0, 1])
    max_overhang_angle: float = 45.0   # grados
    min_feature_size: float = None     # None → auto (1/20 de bbox)

    def compute_overhang_violation(self, densities, mesh) -> np.ndarray
    def apply_am_filter(self, sensitivities, densities, mesh) -> np.ndarray
```

### 4.4 API

```
POST /api/design/topology/<graph_id>/run-simp
     body: { volume_fraction, p_penalization, am_constraints: bool, build_dir: [0,0,1] }
     → lanza optimización
     → WebSocket: { iter, compliance, volume, densities_delta_max }

POST /api/design/topology/<graph_id>/run-levelset

GET  /api/design/topology/<run_id>/densities     → campo de densidades actual
GET  /api/design/topology/<run_id>/isosurface    → isosuperficie como GLB (threshold=0.5)
POST /api/design/topology/<run_id>/extract-mesh
     body: { threshold: 0.5 }
     → extrae malla STL/VTU del resultado óptimo → crea nodo GEOMETRY en el grafo
```

### 4.5 UI — `TopologyPanel.jsx` + `DensityField.jsx`

```
TopologyPanel:
  ┌─────────────────────────────────────────┐
  │ Método: (●) SIMP  ( ) Level Set         │
  │                                         │
  │ Fracción de volumen: ──●────  50%        │
  │ Penalización p:      ──●────  3.0        │
  │ Iteraciones máx:     [200]              │
  │                                         │
  │ ☑ Restricciones manufactura aditiva    │
  │   Dirección de impresión: +Z ▼          │
  │   Ángulo máximo overhang: 45°           │
  │                                         │
  │ [ OPTIMIZAR TOPOLOGÍA ]                 │
  │                                         │
  │ Progreso: ████████░░ 83% (iter 166)    │
  │ Compliance: 0.0234 → 0.0089 (−62%)    │
  │                                         │
  │ [ EXTRAER GEOMETRÍA ÓPTIMA ]           │
  └─────────────────────────────────────────┘
```

`DensityField.jsx` usa `CAEViewer.jsx` existente con un colormap de densidad (0=azul→vacío, 1=rojo→sólido). Se actualiza cada N iteraciones vía WebSocket.

---

## FASE 5 — ROM e Interactividad en Tiempo Real (semana 10-15)

### 5.1 Construcción del ROM (`app/design/services/rom/pod.py`)

```python
class PODROMBuilder:
    """
    Proper Orthogonal Decomposition (SVD) para construir una base reducida.

    Flujo:
    1. Correr N_snapshots simulaciones con parámetros variados (muestreo LHS)
    2. Apilar las soluciones como columnas de la snapshot matrix S ∈ ℝ^(N_dof × N_snap)
    3. SVD: S = U Σ V^T → retener los r modos más significativos (Φ ∈ ℝ^(N_dof × r))
    4. Proyectar: K_r = Φ^T K Φ (r×r), F_r = Φ^T F (r×1)
    5. Resolver: K_r u_r = F_r en microsegundos
    6. Reconstruir: u = Φ u_r

    El ROM es válido para cualquier parámetro dentro del rango muestreado.
    Parámetros típicos: magnitude de carga, propiedades de material, geometría paramétrica.
    """
    n_snapshots_default: int = 50
    energy_threshold: float = 0.9999   # retener modos que capturen 99.99% de energía

    def build(self, graph_id, parameter_space: dict, socketio) -> ROMDatabase
    def estimate_error(self, rom, test_params) -> float
    def save_rom(self, rom, graph_id) -> str   # path al .h5 del ROM
```

### 5.2 Evaluación online (`app/design/services/rom/online_solver.py`)

```python
class ROMOnlineSolver:
    """
    Evalúa el ROM en < 100ms para Tier 0/1.
    Se carga una vez en memoria al activar el explorador de ROM.
    """
    def load_rom(self, rom_path: str)
    def evaluate(self, params: dict) -> FieldResult   # < 100ms para r < 50
    def get_parameter_ranges(self) -> dict
```

### 5.3 API

```
POST /api/design/rom/<graph_id>/build
     body: { parameter_space: { load_magnitude: [100, 1000], E: [70e9, 210e9] }, n_snapshots: 50 }

GET  /api/design/rom/<graph_id>/list        → ROMs disponibles para este grafo
POST /api/design/rom/<rom_id>/evaluate
     body: { params: { load_magnitude: 450, E: 140e9 } }
     → respuesta < 100ms con campo completo
```

### 5.4 UI — `ROMExplorer.jsx`

El componente más innovador de la UI:

```
┌────────────────────────────────────────────────────────────────────┐
│ ROM Explorer — Respuesta en tiempo real                            │
│                                                                    │
│ Carga F [N]:   100 ─────────●──────────── 1000        [450 N]    │
│ Módulo E [GPa]:  70 ──────────────●─────── 210        [140 GPa]  │
│ Temperatura [°C]: 20 ─●─────────────────── 200        [25 °C]    │
│                                                                    │
│ ← Mueve el slider → el modelo 3D se actualiza en < 100ms          │
│                                                                    │
│ Tensión máx: 234.5 MPa    Despl. máx: 0.23 mm                    │
│ Factor seguridad: 1.45    [⚠ Cercano al límite]                   │
│                                                                    │
│ Tiempo respuesta: 12 ms   Modos ROM: 24/50   Error est: 0.3%     │
│                                                                    │
│ [ CORRER SIMULACIÓN COMPLETA CON ESTOS PARÁMETROS ]               │
└────────────────────────────────────────────────────────────────────┘
```

El visor 3D VTK.js se conecta directamente al `ROMOnlineSolver` vía WebSocket. Al mover cualquier slider, se emite un evento que el backend procesa y responde con el campo actualizado en < 100ms para Tier 0/1.

### 5.5 Implementación WebSocket de sliders

```javascript
// romStore.js
const useROMStore = create((set, get) => ({
  activeROM: null,
  params: {},
  result: null,
  responseTime: 0,

  setParam: debounce(async (key, value) => {
    const start = performance.now();
    const result = await socket.emitWithAck('rom_evaluate', {
      rom_id: get().activeROM.id,
      params: { ...get().params, [key]: value },
    });
    set({ result, responseTime: performance.now() - start });
  }, 16),  // ~60fps máximo
}));
```

---

## FASE 6 — Modelos de Material Activos (semana 12-17)

### 6.1 Modelos paramétricos (`app/design/services/material/parametric.py`)

```python
class ParametricMaterialModel:
    """
    El usuario sube datos de ensayo (σ-ε, k-T, etc.) y el sistema
    ajusta automáticamente el modelo constitutivo más apropiado.
    """
    def fit(self, experimental_data: dict, model_candidates: list) -> dict:
        # Prueba: linear, polynomial, spline, Ramberg-Osgood, Prony series, etc.
        # Devuelve el mejor ajuste con métricas de calidad
        ...

    def predict(self, strain, temperature=293) -> dict   # σ, dσ/dε
    def get_uncertainty_bounds(self, strain, confidence=0.95) -> (lower, upper)
```

### 6.2 Propagación de incertidumbre (`app/design/services/material/uncertainty.py`)

```python
class UncertaintyPropagator:
    """
    Monte Carlo o Interval Arithmetic para propagar incertidumbre
    de propiedades de material a los campos de resultado.

    Límites de modelo:
    - Tier 0/1: Monte Carlo 100 samples (en paralelo con ThreadPool)
    - Tier 2: Monte Carlo 500 samples
    - Tier 3+: Monte Carlo 2000 samples (o PCE — Polynomial Chaos Expansion)
    """
    def propagate_monte_carlo(self, graph_id, n_samples: int, rom_id=None) -> dict:
        # Si hay ROM disponible, usarlo para velocidad
        # Si no, correr n_samples simulaciones completas
        # Devuelve: mean_field, std_field, confidence_bands
        ...

    def compute_reliability_index(self, result_dist, failure_criterion) -> float
```

### 6.3 Calibración desde datos experimentales

```python
class MaterialCalibrator:
    """
    Ajusta parámetros del modelo constitutivo minimizando el error
    entre la simulación y los datos experimentales subidos por el usuario.

    Optimizador: scipy.optimize.minimize con gradiente numérico.
    """
    def calibrate(self, model, experimental_data, initial_params) -> dict:
        # Devuelve parámetros calibrados + incertidumbre (Hessiana inversa)
        ...
```

### 6.4 API

```
POST /api/design/material/                         → crear modelo de material
POST /api/design/material/<id>/fit                 → ajustar modelo a datos experimentales
POST /api/design/material/<id>/predict             → evaluar modelo en punto dado
POST /api/design/material/<id>/propagate-uncertainty
     body: { graph_id, n_samples, confidence }
GET  /api/design/material/<id>/uncertainty-results  → campos con bandas de confianza
```

### 6.5 UI — `MaterialEditor.jsx`

```
┌──────────────────────────────────────────────────────────┐
│ Material: Aluminio 6061-T6                              │
│                                                          │
│ Modelo constitutivo:                                     │
│ (●) Elastoplástico von Mises  ( ) Neo-Hookean           │
│ ( ) Viscoelástico Maxwell     ( ) Daño continuo         │
│                                                          │
│ Parámetros:                                              │
│ E = 69 ± 2 GPa        ν = 0.33 ± 0.01                  │
│ σ_y = 276 ± 8 MPa     H = 1.2 ± 0.3 GPa               │
│                                                          │
│ [ Subir datos de ensayo (.csv) ]                        │
│ → Ajuste automático: R² = 0.998 (Excelente)            │
│                                                          │
│ Incertidumbre:                                          │
│ [☑] Propagar a resultados   Muestras: [100]            │
│ Nivel confianza: [95%]                                  │
│                                                          │
│ [ Guardar ] [ Asignar a nodo geométrico ]              │
└──────────────────────────────────────────────────────────┘
```

`UncertaintyBand.jsx` muestra en VTK.js una visualización de doble campo: valor medio + semitransparente para la desviación estándar.

---

## FASE 7 — Trazabilidad y Reproducibilidad (semana 15-18)

### 7.1 Hash de simulación (`app/design/services/traceability/hasher.py`)

```python
import hashlib, json

class SimulationHasher:
    """
    SHA-256 de todos los inputs que determinan el resultado.
    Garantiza reproducibilidad: mismo hash = mismo resultado numérico.
    """
    def compute_hash(self, graph_id, solver_config, mesh_stats) -> str:
        payload = {
            'graph_state': self._serialize_graph(graph_id),
            'solver': {
                'type': solver_config.type,
                'tol': solver_config.tol,
                'max_iter': solver_config.max_iter,
                'nonlinear_method': solver_config.nl_method,
            },
            'mesh': {
                'n_nodes': mesh_stats.n_nodes,
                'n_elements': mesh_stats.n_elements,
                'element_types': mesh_stats.element_types,
                'mesh_hash': mesh_stats.geometry_hash,
            },
            'python_versions': {
                'numpy': np.__version__,
                'scipy': scipy.__version__,
            },
            'constitutive_models': self._serialize_constitutive(graph_id),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def check_reproducible(self, hash1, hash2) -> bool:
        return hash1 == hash2
```

### 7.2 Modelo de simulación con versionado (`app/design/models/simulation.py`)

```python
class SimulationRun(BaseModel):
    __tablename__ = 'simulation_runs'

    graph_id        = Column(UUID, ForeignKey('design_graphs.id'))
    graph_version   = Column(Integer)
    hash            = Column(String(64), unique=True)
    status          = Column(String(50))   # queued|running|done|failed
    tier            = Column(Integer)
    physics         = Column(JSONB)        # list of physics activated
    solver_config   = Column(JSONB)
    mesh_stats      = Column(JSONB)
    result_ref      = Column(String(1000)) # path .h5

    wall_time       = Column(Float)        # segundos
    n_iterations    = Column(Integer)
    final_residual  = Column(Float)
    converged       = Column(Boolean)
    convergence_log = Column(JSONB)        # [(iter, residual, time), ...]

    # Trazabilidad
    parent_run_id   = Column(UUID, ForeignKey('simulation_runs.id'), nullable=True)
    parameter_delta = Column(JSONB)        # qué cambió respecto al padre
```

### 7.3 Reportes automáticos (`app/design/services/traceability/reporter.py`)

```python
class AutoReporter:
    def generate_jsonld(self, run: SimulationRun) -> dict:
        """
        JSON-LD compatible con schema.org/Dataset para indexación semántica.
        """
        return {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "identifier": run.hash,
            "name": f"CAE Simulation {run.hash[:12]}",
            "dateCreated": run.created_at.isoformat(),
            "description": "...",
            "hasPart": [
                {"@type": "PropertyValue", "name": "maxVonMises", "value": ...},
                {"@type": "PropertyValue", "name": "maxDisplacement", "value": ...},
            ],
            "softwareVersion": {...},
            "variableMeasured": [...],
        }

    def generate_markdown(self, run: SimulationRun) -> str:
        """
        Reporte legible: inputs, resultados clave, warnings, hash, reproducibility note.
        """
```

### 7.4 UI — `SimHistory.jsx`

```
┌──────────────────────────────────────────────────────────────────────┐
│ Historial de Simulaciones                                          │
│                                                                      │
│  # │ Hash     │ Fecha     │ Tier │ Física     │ Estado │ Acción    │
│  1 │ a3f7c2.. │ 2026-05-30│  1   │ Estructural│ ✓ ok   │ [Ver][Re] │
│  2 │ 8b12e9.. │ 2026-05-30│  1   │ Termo+Est  │ ✓ ok   │ [Ver][Re] │
│  3 │ d44a01.. │ 2026-05-31│  2   │ Estructural│ ✗ div  │ [Ver]     │
│                                                                      │
│  [Re] = Reproducir exactamente esta simulación                      │
└──────────────────────────────────────────────────────────────────────┘
```

`ReproduceDialog.jsx` carga el hash, valida que el entorno de software coincida y lanza exactamente la misma simulación.

---

## FASE 8 — Validación Continua (semana 17-21)

### 8.1 Modelos de base de datos (`app/design/models/validation.py`)

```python
class ExperimentalRecord(BaseModel):
    __tablename__ = 'experimental_records'

    graph_id        = Column(UUID, ForeignKey('design_graphs.id'))
    material_id     = Column(UUID, ForeignKey('material_models.id'), nullable=True)
    test_type       = Column(String(100))  # tensile, fatigue, thermal, vibration, etc.
    conditions      = Column(JSONB)        # temperatura, velocidad de deformación, etc.
    raw_data        = Column(JSONB)        # datos crudos del ensayo
    scalar_summary  = Column(JSONB)        # E, σ_y, σ_uts, etc.
    file_ref        = Column(String(1000)) # CSV/Excel original
    source          = Column(String(255))  # "usuario" | "literatura" | "base_interna"


class SimExperimentCorrelation(BaseModel):
    __tablename__ = 'sim_experiment_correlations'

    run_id             = Column(UUID, ForeignKey('simulation_runs.id'))
    experiment_id      = Column(UUID, ForeignKey('experimental_records.id'))
    correlation_r2     = Column(Float)   # R² entre campo simulado e interpolado experimental
    max_relative_error = Column(Float)
    field_compared     = Column(String(100))  # "displacement", "strain", "stress"
    confidence_factor  = Column(Float)        # 0-1, usado para futuras recomendaciones
```

### 8.2 Servicio de correlación (`app/design/services/validation/correlator.py`)

```python
class SimulationCorrelator:
    """
    Antes de simular, busca en la base de datos casos similares.
    Similitud basada en:
    - Tipo de material (embedding semántico)
    - Tipo de elemento y carga
    - Rango de DOF

    Devuelve un "factor de confianza" basado en el historial:
    0.0 → sin datos históricos
    1.0 → caso idéntico con correlación perfecta
    """
    def find_similar_runs(self, graph_id, top_k=5) -> list[dict]
    def compute_confidence_factor(self, similar_runs) -> float
    def recommend_validation_test(self, graph_id) -> str   # tipo de ensayo recomendado
```

### 8.3 Recalibrador (`app/design/services/validation/recalibrator.py`)

```python
class ModelRecalibrator:
    """
    Después de que el usuario sube datos experimentales post-simulación,
    recalibra automáticamente el modelo constitutivo.
    """
    def recalibrate(self, material_id, experiment_id) -> dict:
        # 1. Carga el modelo constitutivo actual
        # 2. Carga los datos experimentales
        # 3. Minimiza el error con scipy.optimize
        # 4. Guarda los nuevos parámetros + δ (cuánto cambió)
        # 5. Actualiza SimExperimentCorrelation
        ...
```

### 8.4 API

```
POST /api/design/validation/experiments           → subir datos experimentales
GET  /api/design/validation/experiments           → listar
POST /api/design/validation/<graph_id>/correlate  → correlacionar run + experimento
GET  /api/design/validation/<graph_id>/confidence → factor de confianza antes de simular
POST /api/design/validation/<graph_id>/recalibrate → recalibrar modelo con datos nuevos
```

### 8.5 UI — `ExperimentUpload.jsx` + `CorrelationView.jsx`

```
ExperimentUpload:
  ┌──────────────────────────────────────────────────┐
  │ Subir datos experimentales                       │
  │                                                  │
  │ Tipo de ensayo: [Tracción ▼]                    │
  │ Material:       [Aluminio 6061-T6 ▼]            │
  │ Condiciones: T = [25] °C  v_ε = [0.001] s⁻¹   │
  │                                                  │
  │ [ Arrastrar CSV aquí o hacer click ]            │
  │                                                  │
  │ Columnas detectadas: ε (col A), σ (col B)       │
  │ Puntos: 150  Rango ε: 0 – 0.18                 │
  │                                                  │
  │ [ SUBIR Y CALIBRAR ]                            │
  └──────────────────────────────────────────────────┘

CorrelationView:
  Gráfica doble: simulación (línea) vs experimento (puntos)
  Métrica R² prominente
  Lista de casos similares con factor de confianza
```

---

## FASE 9 — UI Final: Nuevo Paradigma (semana 18-24, paralelo con fases anteriores)

### 9.1 Refactorización de `App.jsx`

El layout pasa de "modos" a "espacio de trabajo por proyecto":

```
┌────────────────────────────────────────────────────────────────────────┐
│ [≡] CAE Lab  ·  Project: Bracket_v3           [STEP][DESIGN][RESULTS] │
└────────────────────────────────────────────────────────────────────────┘
│ LEFT PANEL │                    CENTRAL VIEWPORT                       │
│            │                                                            │
│ Proyectos  │   [DESIGN MODE]                                           │
│ ──────────│   ┌───────────────────────────────────────────────────┐   │
│ Concept A  │   │                                                   │   │
│ Concept B  │   │     Graph Editor (ReactFlow)                      │   │
│ ▶ Bracket  │   │                                                   │   │
│   ├─ v1   │   │   [MATERIAL]──FUNCTIONAL──▶[GEOMETRY]             │   │
│   ├─ v2   │   │       │                        │                  │   │
│   └─▶v3  │   │   CONSTRAINS                PRODUCED_BY           │   │
│            │   │       │                        │                  │   │
│ [+ Nuevo] │   │   [BC/LOAD]────DEPENDS_ON──▶[RESULT]             │   │
│            │   │                                                   │   │
│            │   └───────────────────────────────────────────────────┘   │
│            │                                                            │
│ RIGHT PANEL│   [RESULTS MODE]                                          │
│ (context)  │   CAEViewer (VTK.js) ← resultado de la simulación         │
│            │                                                            │
│ Properties │   [STEP MODE]                                             │
│ Solver     │   StepViewer3D (Three.js) ← importar geometría al grafo  │
│ Material   │                                                            │
│ History    │                                                            │
│ Validation │                                                            │
└────────────────────────────────────────────────────────────────────────┘
```

### 9.2 `TopBar.jsx` — nuevo diseño

Tres secciones:
1. Modo de trabajo: `Design` | `STEP Viewer` | `Results`
2. Contexto de proyecto: nombre + versión + estado del grafo
3. Acciones contextuales: `[ Validar grafo ]` `[ Simular ]` `[ Historial ]` `[ Exportar ]`

### 9.3 `designStore.js` — nuevo Zustand store

```javascript
const useDesignStore = create((set, get) => ({
  // Grafo activo
  activeGraphId: null,
  graphData: null,           // { nodes: [], edges: [] } formato ReactFlow
  selectedNodeId: null,
  selectedEdgeId: null,

  // Estado de física
  activePhysics: ['structural'],

  // Estado de solver
  activeRunId: null,
  runStatus: 'idle',         // idle|queued|running|done|failed
  convergenceLog: [],

  // ROM
  activeROMId: null,
  romParams: {},

  // Actions
  loadGraph: async (graphId) => { ... },
  addNode: async (type, label, position) => { ... },
  addEdge: async (sourceId, targetId, edgeType) => { ... },
  validateGraph: async () => { ... },
  runSimulation: async (config) => { ... },
  evaluateROM: debounce(async (params) => { ... }, 16),
}));
```

### 9.4 Sistema de notificaciones de grafo

En el editor, overlay contextual no intrusivo:

```
⚠ El nodo [LOAD: Fuerza_z] no está conectado a ningún nodo GEOMETRY
⚠ No hay nodo MATERIAL asignado a [GEOMETRY: Soporte]
✓ Grafo válido para física: Estructural 3D
✓ Tier estimado: 1 (< 100K DOF)
ℹ Factor de confianza: 0.72 (3 simulaciones similares encontradas)
```

## FASE 10 — Módulo Ambiental: Hidrodinámica y Transporte de Contaminantes (añadida 2026-11-14)

Objetivo: un **módulo completo propio** para contaminación marina y de aguas naturales (vertidos y emisarios en
costa, estuarios, ríos y lagos, plumas en canales, contaminación de acuíferos), dentro del mismo DesignGraph, con
trazabilidad (FASE 7), validación contra muestreos (FASE 8) e incertidumbre (FASE 6). Cubre las cuatro carencias
que hoy impiden el caso marino real:

1. transporte advección–difusión–reacción de un escalar arrastrado por el flujo, con estabilización SUPG;
2. régimen transitorio (hidrodinámica y transporte);
3. turbulencia, superficie libre y mareas (aguas someras 2D y modelo 3D con turbulencia);
4. geometría y datos geográficos (costa, batimetría, viento, corrientes, caudales de ríos) en lugar de un STEP.

Estrategia por escala:

- **Local (m – cientos de m):** tanque, canal, campo cercano de un emisario, acuífero pequeño → transporte 3D sobre
  el campo de velocidad de Stokes / Navier–Stokes (FASE 2), de Navier–Stokes con turbulencia (10.4) o de Darcy (10.6).
- **Costera / estuarina / fluvial (km – decenas de km):** **aguas someras 2D promediadas en profundidad** (10.3)
  + transporte 2D promediado (10.1 en 2D). Navier–Stokes laminar 3D es inviable a esta escala (y no cabe en los tiers).
- **Regional / validación cruzada:** adaptadores a solvers externos (10.8), no como sustituto del módulo propio sino
  para casos fuera de su alcance y para contrastar resultados.

### 10.1 Transporte advección–difusión–reacción (`app/design/services/fem/transport.py`)

```
∂c/∂t + v·∇c − ∇·(D∇c) + λc = S          (3D)
∂(Hc)/∂t + ∇·(Hūc) − ∇·(H D_h ∇c) + λHc = S   (2D promediado en profundidad, H = calado)
```
- c = concentración [kg/m³ o mg/L]; v = velocidad (constante, de un run de fluido del estudio, de 10.3/10.4 o de
  Darcy); D = difusión molecular + turbulenta (ν_t/Sc_t de 10.4) + dispersión (Elder en 2D; Bear–Scheidegger αL, αT
  en medio poroso); λ = decaimiento de primer orden (T90 de bacterias, radioisótopos, biodegradación); S = fuente.
- Varias especies a la vez; reacciones acopladas sencillas (DBO–OD de Streeter–Phelps, decaimiento en cadena).
- Elementos T4/T10 (3D) y triángulos P1/P2 (2D). **Estabilización SUPG** (misma implementación que la SUPG/PSPG de
  Navier–Stokes); limitador / captura de discontinuidades para frentes abruptos (sin concentraciones negativas);
  aviso con Péclet de elemento alto.
- Condiciones: concentración impuesta en entradas, salida libre (∂c/∂n = 0), flujo impuesto, vertido (caudal
  másico puntual / superficial / volumétrico, continuo o por series temporales), intercambio con la atmósfera o el
  fondo (como la convección térmica), deposición/resuspensión de sedimento (extensión).
- Resultados: c(x, t), masa total y balance de masa (entradas, salidas, decaimiento, error), área/volumen sobre un
  umbral normativo, concentración máxima y curvas de llegada en puntos de control, tiempo de residencia / renovación.

### 10.2 Integración temporal (común a todo el módulo)

- θ-método (Euler implícito, Crank–Nicolson) y BDF2; paso fijo o adaptativo por error local / CFL.
- Series temporales como entrada (caudales, mareas, viento, vertidos) y como salida: el resultado de un run es una
  secuencia de pasos en HDF5 (`fields/<f>/step_<n>`, ya previsto en el formato), con submuestreo de salida.
- Arranque en caliente desde un run anterior (spin-up hidrodinámico reutilizado por varios escenarios de vertido).
- El transporte puede ir acoplado paso a paso con la hidrodinámica o leer un campo de velocidad guardado
  (desacoplado: mismo flujo, muchos escenarios de vertido, ideal para Monte Carlo).

### 10.3 Aguas someras 2D (`app/design/services/fem/shallow_water.py`)

```
∂η/∂t + ∇·(H ū) = 0
∂(Hū)/∂t + ∇·(Hū⊗ū) + gH∇η = −τ_b/ρ + τ_w/ρ − f k×(Hū) + ∇·(H ν_t ∇ū) + fuentes
```
- η = elevación de la superficie libre, H = h + η (h = batimetría), ū = velocidad promediada en profundidad.
- Fricción de fondo Manning / Chézy (n por zona), tensión de viento (coeficiente de arrastre, campo o serie
  temporal), Coriolis (latitud del dominio), viscosidad turbulenta horizontal (Smagorinsky o constante).
- Discretización estable para superficie libre: elementos de Galerkin discontinuo o volúmenes finitos sobre
  triángulos con flujo numérico de Riemann (HLL / Roe) — conservan masa y manejan frentes; **secado y mojado**
  (zonas intermareales, H → 0) con umbral de calado y reconstrucción positiva.
- Contornos: costa (impermeable / deslizamiento), mar abierto con **marea** (constituyentes armónicos M2, S2, K1,
  O1… o serie de nivel) y condición radiativa / Flather, ríos (caudal o hidrograma), vertederos y emisarios.
- Resultados: η, ū, H, velocidades máximas, zonas inundadas, prisma de marea, caudales por sección.

### 10.4 Turbulencia y 3D con superficie libre

- Navier–Stokes transitorio (extiende el estacionario de FASE 2) con **RANS k-ε / k-ω SST** y funciones de pared;
  SUPG/PSPG obligatoria. Escala local: chorro de un emisario, mezcla en un canal, recirculación en una dársena.
- 3D hidrostático estratificado (capas σ) para estuarios y bahías con estratificación salina / térmica: densidad
  ρ(T, S), transporte de T y S como escalares activos, mezcla vertical (k-ε 1D o Mellor–Yamada).
- Opcional (más adelante): superficie libre 3D no hidrostática (VOF / level set, reutilizando la experiencia del
  level set de FASE 4) solo para casos locales con oleaje o rompientes.

### 10.5 Datos geográficos y malla

- Importadores: línea de costa (shapefile / GeoJSON / KML), batimetría (GeoTIFF, XYZ, NetCDF tipo GEBCO /
  cartas náuticas), máscaras de zonas (Manning, áreas protegidas, zonas de baño), puntos de vertido y de muestreo.
- Sistemas de coordenadas: reproyección a UTM local (pyproj); el estudio guarda el CRS (trazabilidad).
- Malla 2D no estructurada con Gmsh a partir de la línea de costa, con tamaño de elemento graduado por
  profundidad (√(gh)), pendiente de la batimetría y distancia a puntos de interés (vertido, playas); extrusión en
  capas σ para 3D.
- Forzamientos: series de marea (armónicos o mareógrafo), viento (estación o campo de reanálisis), caudales de ríos
  (estaciones hidrométricas), temperatura / salinidad iniciales. Formatos CSV y NetCDF; versionados como la
  geometría (hash de contenido → hash de la simulación).
- Nuevo modo **Mapa** (o pestaña en Geometría): mapa base (OpenStreetMap / teselas), dibujo de dominio y contornos
  sobre el mapa, selección de contornos de marea / río / costa como hoy se seleccionan caras CAD.

### 10.6 Flujo en medio poroso (`app/design/services/fem/darcy.py`)

- Darcy estacionario/transitorio: S_s ∂h/∂t = ∇·(K∇h) + Q, K tensorial por región (acuífero heterogéneo), carga
  impuesta (ríos, lagos, mar con intrusión salina como extensión), pozos, recarga. q = −K∇h, v = q/n_e → 10.1.
- Material `porous_medium` (K o permeabilidad, porosidad efectiva, almacenamiento específico, αL, αT, retardo por
  adsorción R).

### 10.7 Grafo, resultados e integración con las demás fases

- Nodos: GEOMETRY `domain_2d` (costa + batimetría) o sólido 3D; MATERIAL `water` (ρ, μ, o ρ(T, S)) y
  `porous_medium`; nodo **SPECIES** (nombre, D, λ / T90, umbral normativo, reacciones); BC `tide`, `river_inflow`,
  `coast`, `open_boundary`, `concentration`, `hydraulic_head`; LOAD `wind`, `discharge` (vertido), `source`.
- Un estudio de transporte puede referenciar el run hidrodinámico que provee la velocidad (arista `USES_FLOW`);
  su hash entra en el hash del transporte (FASE 7).
- Visor: mapa 2D con animación temporal (η, |ū| con flechas/líneas de corriente, c con escala logarítmica),
  isolínea / isosuperficie del umbral, series temporales en puntos de control, exportación GeoTIFF / NetCDF / KML.
- FASE 8: correlación con muestreos de campo (CSV/Excel de concentraciones por punto y fecha, mareógrafos,
  correntímetros) y recalibración de Manning, D, λ.
- FASE 6: incertidumbre en caudal de vertido, T90, D, viento → probabilidad de superar el umbral en una playa.
- FASE 5: ROM de escenarios (caudal de vertido, posición del emisario) para exploración rápida.
- Tiers: el 2D de aguas someras cabe en Tier 0–1 para bahías y estuarios típicos; el 3D estratificado en Tier 2–3.

**Estado (2026-11-28): hecho; con 10.8 cierra la FASE 10.** Escenarios de vertido (`app/design/services/env/`, API
`/api/design/env`, panel «Ambiental»): el transporte pasivo es lineal en la masa vertida, así que un run de aguas someras
por escenario de viento con un trazador de respuesta unitaria por posición candidata × nodo de T90 × nodo de D da un ROM
que evalúa cualquier caudal / concentración / posición / T90 / D en 0.3 ms; Monte Carlo sobre él → mapa de probabilidad
de superar el umbral, probabilidad en puntos con intervalo de Wilson, horas sobre el umbral, sensibilidades. Datos de
campo (CSV de mareógrafos, correntímetros y muestras) → correlación con un run y calibración de T90 / D sobre el ROM y de
Manning con reruns. Nodo ESPECIE y arista USA FLUJO; exportación SIG GeoTIFF / NetCDF / KMZ. Encontrado al escribir el
hito: la exportación SIG nunca se ejecutaba (dos rutas en la misma URL que la exportación de mazos: respondía la del
mazo con 422) y el Monte Carlo aceptaba cualquier número de muestras. Hito `validate_env.py`: superposición exacta a la
precisión float32 en orden 1, 9.8e-5 con el limitador MUSCL; T90 entre nodos 2.6e-4 con 5 nodos; probabilidad Monte Carlo
= la exacta dentro de 2 σ en todo el mapa; T90 y Manning recuperados de datos sintéticos (−0.16 % / exacto); caso marino
de punta a punta (10.10) por la cola: bahía con marea, emisario de E. coli con T90, viento → ROM (validación 7.5e-4) →
P(punto de baño) 0.436 [0.415, 0.458] → mapas SIG → datos de campo → T90 calibrado y escrito en el estudio → TELEMAC-2D
sobre la misma malla (η 1e-3 del rango).
**Campo cercano y dispersión de Elder** (2026-12-01, `fem/nearfield.py`): chorro boyante redondo (modelo integral top-hat,
entrada de cizalla de chorro a penacho + entrada forzada por la corriente) que se vuelve a integrar cada 10 min con la
corriente de la celda del emisario (2D, T / S ambiente dados) o los perfiles de la columna (3D): dilución inicial,
nivel de atrapamiento en estratificación, y la fuente pasa a las celdas (y capas) donde termina el chorro; resumen con
dilución mín. / media / máx. y la concentración al final del campo cercano. Elder (2D): tensor D_L = kL·H·u*, D_T = kT·H·u*
según la corriente local. Encontrado: el radio top-hat diverge en la cima de un penacho atrapado (parada al 1e-4 de su
flujo de cantidad de movimiento vertical, capa de reparto con el radio del nivel neutro; sin ello «tocaba» la superficie
desde 27 m en 40). Hito `validate_nearfield.py`: chorro y penacho puros exactos (2e-7), MTT estratificado 2.8e-3 con α
constante y +3.8 % con la ley de entrada, ley de 2/3 de Briggs −0.01 %; Elder vs K0 anisótropa −3.7 → −1.2 % (400 → 200 m),
canal girado = mismo campo 4e-14; acoplamiento 2D = chorro aislado, 3D atrapado a 15.2 m y el máximo del trazador en esa
capa; balances en redondeo. Pendiente: difusores multiboquilla, decaimiento en el campo cercano, la posición del vertido
como parámetro continuo del ROM.

### 10.8 Adaptadores externos (validación cruzada y casos fuera de alcance)

- TELEMAC-2D/3D + WAQTEL, Delft3D FM / D-Water Quality, OpenFOAM (scalarTransportFoam, interFoam), MODFLOW 6 +
  GWT / MT3D-USGS. Plantilla de entrada generada desde el grafo, job en la cola (worker Docker), lectura de
  resultados a campos del visor, entrada en `solver_catalog`. Sirven para contrastar el módulo propio en los hitos.

**Estado (2026-12-01): MODFLOW 6 (flujo DIS / DISV y transporte GWT), OpenFOAM (transporte y flujo laminar), TELEMAC-2D + WAQTEL, TELEMAC-3D y D-Flow FM (Delft3D FM, 2D y capas σ) hechos** (el resto pendiente: interFoam, D-Water Quality). `app/design/services/mf6/`: Resultados → «Contrastar con
MODFLOW 6» (o `POST /api/design/solver/<run>/modflow`) vuelve a resolver un run de flujo subterráneo (10.6) en el worker
(job `mf6.solve`; mf6 local, `MF6_COMMAND` o la imagen Docker `caeviewer-mf6`; la imagen de los workers trae `modflow6`
de conda-forge). Rejilla DIS sobre la caja del estudio (las líneas de la malla estructurada), cargas impuestas y goteo
en la cara como GHB con la conductancia de media celda, recarga y pozos como WEL, zonas de K por centro de celda, S_s
en STO con los mismos pasos geométricos; cargas interpoladas a la malla del kernel (campo «MODFLOW − kernel») y contraste
en los centros de celda. Solo acuíferos confinados y condiciones constantes (dominios que no son una caja: DISV, abajo). Hito
`validate_modflow.py`: zonas de K en serie exactas en ambos (1e-9), recarga 1e-5…3e-5 entre ellos (la parábola de Dupuit
es aproximada para la recarga en la cara), goteo RMS 1.6e-3 (máximo en la arista carga / goteo, singular), pozo puntual
campo lejano 1.9e-3, Theis en losa kernel −0.4…−0.8 % / MODFLOW +0.5…+1.0 %; por la cola acuífero 1000 × 50 × 50 m
con río, lago, lluvia y pozo: |Δh| máx 4.3e-3 del rango.
**OpenFOAM** (`app/design/services/foam/`): Resultados → «Contrastar con OpenFOAM» (`POST /api/design/solver/<run>/openfoam`,
job `foam.solve`) vuelve a resolver un run de transporte de especies (10.1) con `scalarTransportFoam` (OpenFOAM v2406,
imagen Docker opencfd/openfoam-default:2406 o `FOAM_COMMAND`): la malla del estudio como polyMesh (cada tetraedro una
celda), velocidad uniforme, concentración impuesta / flujo / cara libre, fuentes en fvOptions y el decaimiento como
sumidero implícito compilado (`scalarCodedSource`: el semiImplicitSource de ESI lo retrasa y el caso estacionario sin
cara fija quedaba singular), gradientes por mínimos cuadrados (Gauss linear dejaba 1.4e-2 en un perfil lineal), GAMG
(PBiCGStab daba NaN), estacionario por iteraciones con control de residuo; contraste por especie en los centroides
(máx / RMS / masa, sondas). Hito `validate_openfoam.py`: perfil lineal exacto en ambos; advección–difusión–decaimiento
vs la exponencial: OpenFOAM orden 1.8, kernel ↔ OpenFOAM 5.3e-4 → 1.6e-4; fuente puntual en caja cerrada λ∫c dV = q a
1e-12 en ambos; Ogata–Banks kernel ↔ OpenFOAM 2.1e-3 → 1.2e-3; pulso con decaimiento masa e^(−λT) +1.7e-5 en ambos;
por la cola canal con trazador 2.0e-3 del rango. Solo velocidad uniforme (la de un run no es solenoidal en celdas),
sin intercambio / reacciones entre especies / medio poroso / históricos.
**OpenFOAM, flujo laminar** (`foam/flow.py`): el mismo botón sobre un run de Navier–Stokes del kernel (estacionario o
transitorio) → `simpleFoam` (SIMPLEC, residuo 1e-9) / `pimpleFoam` (BDF2 o Euler, hasta 50 correcciones externas con
control de residuo: con 2 el arranque salía un 20 % tarde). Malla: los 8 sub-tetraedros de cada T10 → `polyDualMesh`
= una celda poliédrica por nodo del kernel (sobre los sub-tetraedros el FV era de primer orden: caudal +9.5 %); caras
con velocidad, deslizamiento, presión impuesta o libre, perfiles nodales escritos en las caras duales; convección
`linearUpwind` (la central divergía con Re de celda ~8 en el canal del servidor: FPE); campos de la celda pasados a
los nodos por mínimos cuadrados (exacto para campos lineales); contraste de velocidad / presión (offset quitado si el
dominio es cerrado) en los centroides, también sin las celdas de contorno, caudales y fuerzas por cara y por instante.
Hito `validate_foam_flow.py`: Poiseuille kernel exacto, caudal OpenFOAM +2.61 / +0.72 / +0.07 % (orden ≥ 1.9);
cavidad Re 100 n 16 kernel ≤ 0.21 % / OpenFOAM ≤ 0.50 % vs la referencia 1024²; cilindro Schäfer–Turek 2D-1 c_D
kernel 5.5796 (+0.00 %) / OpenFOAM 5.5168 (−1.12 %); arranque desde el reposo vs la serie kernel ≤ 0.19 %, OpenFOAM
3.2 % → 1.2 % al refinar; por la cola canal de agua 4 × 2 × 1 mm caudal −0.14 % vs teoría, |Δv| RMS 2.3e-2. Sin
turbulencia, gravedad / fuerzas de volumen, campo inicial ni Stokes.
**TELEMAC-2D + WAQTEL** (`app/design/services/telemac/`): Resultados → «Contrastar con TELEMAC-2D»
(`POST /api/design/solver/<run>/telemac`, job `telemac.solve`) vuelve a resolver un run de aguas someras 2D (10.3/10.4)
con TELEMAC-2D v9.1 (imagen Docker `caeviewer-telemac` o `TELEMAC_COMMAND`) sobre los mismos nodos y triángulos del
dominio del modo Mapa: geometría SELAFIN, `.cli` con los códigos de cada lado (marea / nivel, río con perfil de
velocidad, libre, costa), numeración de contornos líquidos de FRONT2 replicada y comprobada contra el listado, señales
del kernel en el fichero de contornos líquidos, Manning por nodo, Coriolis constante, viento constante (fórmula 0 con
el C_d de Wu del kernel), trazadores y decaimiento con WAQTEL (ley 2), vertidos como fuentes; contraste en los nodos
mojados en ambos (η, |u|, volumen, especies con masa P1 exacta, sondas). Hito `validate_telemac.py`: lago en reposo
exacto; onda estacionaria M2 ambos +0.2 % de amplitud, kernel ↔ TELEMAC 5e-3 del rango; calado normal −0.03 % / 0.00 %;
sobreelevación por viento −0.16 % / −0.01 %; pulso con decaimiento L2 0.23 % / 0.71 % (masa TELEMAC +1.2e-3 = su Euler
implícito); llanura intermareal η RMS 2.9e-3, salinidad 8.8e-2 (frente de intrusión); penacho de emisario a 10 km
−1.4 % / +1.5 % vs K0; por la cola bahía con marea, salinidad, E. coli y viento: η 4.7e-3 del rango, masa de E. coli
−1.3e-4. Sin series de viento ni apagado de vertidos.
**TELEMAC-3D** (`telemac/case3d.py`, `telemac/service3d.py`): el mismo botón sobre un run estratificado en capas σ
(10.4) → TELEMAC-3D con L + 1 planos σ (cada capa del kernel = un estrato de prismas), T / S / especies como trazadores,
ley de densidad 4 (lineal, exacta) o 6 (Jackett frente a UNESCO), mezcla vertical constante o k-ε, rugosidad del
fondo k_s = 30 z₀ por nodo, vertidos en el plano del fondo / superficie; contraste de η, ū, velocidad / T / S / especies
en las capas de superficie y fondo, Δρ y perfiles en las sondas. TELEMAC-3D sólo lee el fichero de contornos líquidos
con PRESCRIBED ELEVATIONS / FLOWRATES declarados. Hito `validate_telemac3d.py`: monte submarino |u| espuria kernel 0.15
mm/s / TELEMAC 2.9 mm/s; seiche interno ω/(NH/L) 0.975 / 0.981; compuerta Fr 0.427 / 0.415; estuario con intrusión
salina por la marea η RMS 2.1e-2, S de fondo 4.5e-2, Δρ 1.2e-1, sal kernel 3e-15 / TELEMAC −4e-3; por la cola bahía de
6 capas η 9.7e-3 del rango. Limitación encontrada: TELEMAC-3D 9.1 pierde trazador en un río con valores prescritos
(−18 % de sal con un río dulce, sin depender del esquema): nota en el resumen y fila «Balance de trazadores».
**MODFLOW 6 GWT** (`app/design/services/mf6/gwt.py`): el mismo botón sobre un run de transporte en el acuífero (10.6:
velocidad de un run de Darcy, medio poroso) monta en una simulación el flujo del run de Darcy (GWF) y un modelo GWT por
especie: advección TVD, dispersión de Bear–Scheidegger con XT3D (α_L, α_T como el kernel), porosidad, retardo como
adsorción lineal y decaimiento en las dos fases; concentración en una cara = agua que entra con esa concentración
(condición de flujo; `inlet: 'fixed'` = CNC en las celdas de la cara), fuentes puntuales / volumétricas = SRC. Hito
`validate_mf6_gwt.py`: columna con entrada de agua: MODFLOW vs Ogata–Banks de flujo 2.6e-3 → 1.6e-3, la diferencia entre
códigos sigue a la que hay entre las dos soluciones analíticas (4.0e-2) a 5.6e-4; con CNC kernel ↔ MODFLOW orden 1.2
(7.5e-2 → 1.4e-2); pulso con R = 2 y decaimiento kernel ↔ MODFLOW 1.1e-2 → 2.0e-3, masa e^(−λT) +4.8e-5 en ambos; pluma
2-D de una fuente puntual RMS 1.0e-2 → 4.9e-3, masa inyectada exacta (2e-7); por la cola acuífero 200 × 20 × 10 m con
pozo, nitrato con R y decaimiento: 13.4K celdas 36 s, 3.1e-2 del rango (1.8e-2 con CNC). Encontrado: la cola tardaba
560 s (cierre absoluto 1e-12 sobre c ~ 50 → cierre escalado por la concentración: 36 s), los ajustes del POST nunca
llegaban al job (se leían del run del kernel) y el hash no los incluía; la rejilla de una malla no estructurada tenía
una celda por coordenada distinta (617K celdas para 1.9K tetraedros → tope de 4 celdas por arista media).
**MODFLOW 6 con DISV** (2026-12-01, `mf6/disv.py`): un acuífero que no llena su caja envolvente (paredes curvas, entrantes,
base inclinada, espesor variable, acuñamientos) recibe una rejilla DISV en lugar del rechazo: celdas de Voronoi de una
retícula rectangular recortadas a la planta (en el interior los rectángulos de la retícula, así que la conexión entre
centros es perpendicular a la arista común como supone el CVFD de MODFLOW; una caja da exactamente la rejilla DIS) ×
capas de igual fracción del espesor local, techo / base de cada celda = las superficies en su centroide (volumen
exacto). Condiciones como en DIS (GHB de media celda con la distancia del generador a la pared, K normal a la pared con
la elipse de MODFLOW, recarga sobre el área real del techo); `settings.grid` 'dis' | 'disv' fuerza una de las dos.
Requisito: techo y base de un solo valor sobre la planta (una cavidad o un voladizo → 422). Encontrado: los triángulos
de cuerda de una pared curva T10 no son verticales (|n_z| 0.02 con aristas de 40 m sobre R 500 m): con un umbral 1e-6
contaban como techo / base y la pared quedaba con la mitad del área (isla 6 % fuera de Dupuit) → umbral ~6° y caras de
pared asignadas al triángulo de pared más cercano; `QJ` en la triangulación de interpolación dejaba astillas con
transformada NaN. Hito sección 1e de `validate_modflow.py`: DISV sobre la caja = DIS (|Δh| 2.7e-8 m); corona de Thiem
MODFLOW 7.3e-3 → 5.4e-4 (orden 1.87), kernel ↔ MODFLOW 7.2e-3 → 4.1e-4; base inclinada vs Dupuit 2.7e-3 → 1.9e-4,
kernel ↔ MODFLOW 4.5e-4; acuífero en L (lago, río con goteo, recarga) RMS 1.4e-3 → 6.8e-4; isla circular de Gmsh (pared
curva) kernel ↔ MODFLOW 1e-3, ambos a 2e-3 de Dupuit; losa con cavidad rechazada. El transporte GWT sigue solo sobre DIS.
**D-Flow FM** (`app/design/services/dflowfm/`, Delft3D FM Suite de Deltares, compilado desde sus fuentes oficiales:
`docker/dflowfm.Dockerfile` documenta la cadena oneAPI 2026 → librerías → fm-suite, D-Flow FM 1.2.184): en Resultados un
run de aguas someras 2D tiene un segundo botón, «Contrastar con D-Flow FM» (`POST /api/design/solver/<run>/dflowfm`, job
`dflowfm.solve`), que vuelve a resolver los mismos triángulos: red `net.nc`, fondo por celda = media de sus nodos
(`BedlevType 6`, el mismo que el kernel: con el 3 cada celda toma el mínimo de sus aristas y la llanura intermareal salía un
7 % más honda), polilíneas de contorno desplazadas ¼ de arista hacia fuera (así D-Flow FM abre justo las aristas del lado),
señales del kernel en `.bc` (más allá de TStop), marea / nivel / río / libre, trazadores con decaimiento (Euler implícito),
vertidos como SourceSink, viento constante con el C_d de Wu, Manning medio y una latitud (notas); contraste como el de
TELEMAC (η, |u|, volumen, especies, sondas) + masas exactas por celda y el balance de agua del propio D-Flow FM.
Encontrado: D-Flow FM exige malla **ortogonal** (η en el circuncentro; dos triángulos rectángulos que comparten
circuncentro → «network is not orthogonal»): el adaptador mide |cos φ| como D-Flow FM (centros a 1e-12 m), rechaza > 0.5
y anota > 0.1 (las mallas del modo Mapa dan como mucho 0.27); el hito usa filas de triángulos casi equiláteros
(`sw.tri_grid`) en los dos códigos. Su esquema θ solo limita Δt por la advección: con Δt 710 s la onda M2 salía +0.69 %,
de ahí Δt máx. 60 s por defecto. Hito `validate_dflowfm.py`: lago en reposo exacto; onda M2 kernel +0.17 % / D-Flow FM
+0.17 %, kernel ↔ D-Flow FM 1.2e-3 del rango; calado normal −0.001 % / −0.002 %; sobreelevación por viento +0.02 % /
+0.12 %; pulso con decaimiento L2 0.12 % / 0.55 % (masa +1.2e-3 = su Euler implícito); llanura intermareal η RMS 3.3e-3,
salinidad 7.6e-2, volumen ganado 6.671e5 / 6.667e5 m³; penacho a 10 km −0.16 % / −3.3 % vs K0 (D-Flow FM converge más
despacio: −8.6 % con 400 m); por la cola bahía con marea, salinidad, E. coli y viento: η 5.5e-3 del rango, volumen final
−5.4e-5, masa de E. coli −6.1e-4. Sin series de viento / vertidos.
**D-Flow FM en capas σ** (2026-11-30, `dflowfm/case3d.py` + `service3d.py`): el mismo botón / job sobre un run estratificado (10.4) — `Kmx` L capas σ uniformes (las del kernel exactamente), salinidad / temperatura, UNESCO (`Idensform 2`; sin ley lineal en D-Flow FM → rechazo), cierre constante (`Vicoww`, `Dicoww`) o k-ε (informativo), ley logarítmica del fondo como White–Colebrook con k_s = 30·2z₀/e, vertidos en la capa del fondo / superficie / toda la columna (`zSource`; TELEMAC-3D no hace la columna). Encontrado: D-Flow FM no acepta un mapa UGRID como reinicio (estado inicial del hito = primer run con `MapFormat 1`, editado con h5py, `RestartFile`), tras el reinicio s1 = −999 en t = 0 (se reconstruye como fondo + H), el mapa en precisión simple metía 1e-7 en las capas (`NcMapDataPrecision double`). Contraste = el de TELEMAC-3D + perfiles por celda + contenidos exactos de sal / calor / especies. Hito `validate_dflowfm3d.py`: monte submarino 0.153 mm/s kernel / 4.47 mm/s D-Flow FM; seiche interno ω/(NH/L) 1.003 / 1.021; compuerta Fr fondo / superficie 0.459 / 0.461 vs 0.435 / 0.404; estuario η RMS 2.3e-2 del rango, S fondo 0.12, balance de agua 4e-14 (ū 0.21 informativo: seiche de arranque y remolinos laterales en la boca); vertidos masa = Q c t y el mismo reparto vertical; por la cola bahía 6 capas (k-ε, UNESCO, vertido cálido y dulce con E. coli en el fondo): η 8.7e-3 del rango, contenido de calor / sal +2.9e-3, masa de E. coli −7.8e-4, perfil en el emisario |ΔT| 0.003 °C.
Pendiente: D-Water Quality, OpenFOAM interFoam / RANS / velocidad de un run de fluido en el transporte, MODFLOW DISU
(dominios con voladizos / cavidades) y GWT sobre DISV, acuíferos libres, condiciones variables en el tiempo, reacciones entre especies en GWT.

### 10.9 Orden de implementación

1. 10.1 + 10.2 en 3D sobre velocidad dada (reutiliza el kernel; la SUPG compartida cierra el pendiente de
   Navier–Stokes).
2. 10.6 Darcy + transporte en acuífero.
3. 10.5 datos geográficos y malla 2D; 10.3 aguas someras con marea, fricción, viento, secado/mojado.
4. 10.1 en 2D promediado acoplado a 10.3 (vertidos costeros: el caso marino completo).
5. 10.4 turbulencia RANS y 3D estratificado.
6. 10.7 integración con FASE 5/6/8 y 10.8 adaptadores.

### 10.10 Hitos

- Transporte: Ogata–Banks 1D (entrada continua) y pulso gaussiano con decaimiento, error < 1 % y masa < 1e-6 con
  Péclet de malla > 10 (SUPG); pluma 3D de fuente puntual en flujo uniforme vs solución gaussiana analítica;
  Streeter–Phelps (curva de oxígeno disuelto) exacta.
- Darcy: pozo en acuífero confinado vs Thiem (estacionario) y Theis (transitorio).
- Aguas someras: rotura de presa de Stoker / Ritter (con y sin lecho seco), lago en reposo sobre batimetría
  irregular (*well-balanced*: velocidad ~ 0 a precisión de máquina), onda de marea en canal vs solución lineal,
  oscilación de Thacker en cuenco parabólico (secado y mojado), seiche en un lago rectangular.
- Turbulencia: canal turbulento vs ley de pared y perfil de Reichardt; escalón descendente vs Driver–Seegmiller.
- Caso marino de punta a punta: bahía real con línea de costa y batimetría públicas, marea M2, emisario con T90
  bacteriano → mapa de probabilidad de superar el umbral de baño; contraste con TELEMAC sobre la misma malla.

---

## FASE 11 — Ingeniería de Producto: Dinámica, Exploración de Diseño, Ensamblajes y Gemelo Digital (añadida 2026-11-25)

Origen: comparación con un preprocesador CAE comercial de referencia (DEP MeshWorks: mallado, uniones, morphing,
parametrización, MDO, ROM, IA/ML, gemelo digital, automatización y postproceso; el folleto es comercial y sus cifras
no están verificadas). Se adoptan **capacidades**, no su arquitectura: allí son módulos que editan un modelo FE
suelto; aquí cada capacidad es una **transformación del DesignGraph** con hash (FASE 7), hito verificable con
solución conocida, incertidumbre (FASE 6) y validación contra ensayo (FASE 8). El kernel propio va primero; los
solvers externos sirven para contrastar (11.11). Estado de partida: ya existen el morphing RBF y el ROM geométrico, las
uniones (tie mortar, RBE2/RBE3, muelles, tornillos con pretensado), el contacto con rozamiento, la reparación de
malla, el límite por espesor, el ROM POD, la topología, Monte Carlo, la similitud de estudios y la exportación
.inp / .bdf.

### 11.1 Dinámica estructural (`app/design/services/fem/dynamics.py`)

- **Modal**: K φ = ω² M φ con masa consistente T4/T10 (+ masas puntuales en puntos de referencia), `eigsh` en
  shift-invert con σ por debajo del primer modo, n modos o banda de frecuencias; modos de sólido libre (6 modos
  rígidos detectados y separados). Con uniones: T ᵀ M T igual que T ᵀ K T (connectors.py); con pretensado o carga
  previa, rigidez geométrica (modal pretensado) como extensión. Resultados: frecuencias, formas modales
  normalizadas a masa, masas efectivas y factores de participación por dirección, MAC entre runs / versiones.
- **Respuesta armónica**: superposición modal con amortiguamiento modal / Rayleigh, y directa (K − ω²M + iωC) para
  pocos puntos; FRF en puntos de control, campos complejos (amplitud / fase) en frecuencias elegidas.
- **Transitorio lineal**: Newmark / HHT-α (reutiliza la infraestructura temporal de FASE 10.2 y el HDF5 por pasos).
  Más adelante: respuesta a espectro (sísmica) y vibración aleatoria (PSD).
- Grafo: estudio con `analysis: modal | harmonic | transient`, LOAD con `frequency_range` / historia temporal, BC
  igual que en estática; ROM (FASE 5) modal = base reducida natural; FASE 8: correlación con ensayo modal (MAC,
  frecuencias medidas) y recalibración de E / ρ / rigidez de uniones.
- UI: lista de modos, animación de la forma modal, gráfica de FRF.
- **Estado (2026-11-25)**: hecho modal (masa consistente exacta, shift-invert / LOBPCG, masas efectivas, modos
  rígidos, MAC), armónica (modal + residuo estático y directa, ζ modal / Rayleigh, FRF en puntos), transitorio
  (Newmark / HHT-α, escalón / rampa / pulso / seno / tabla), masas puntuales (CONNECTOR `mass`), nodo ANALYSIS,
  exportación modal (*FREQUENCY / SOL 103), visor (modos, animación, FRF, historias); hito `validate_dynamics.py`
  (CalculiX *FREQUENCY = kernel con su regla de masa de 4 puntos). Pendiente: excitación de base / espectro sísmico /
  PSD, MAC entre runs en el historial, correlación modal FASE 8, ROM modal, armónico / transitorio en la exportación.
- **Estado (2026-11-28): pandeo lineal y modal pretensado hechos** (`fem/buckling.py`): matriz de tensiones iniciales
  del estado estático de las cargas del estudio, factores de carga crítica λ y modos de pandeo (nodo ANÁLISIS
  «Pandeo lineal», sin densidad), modal pretensado (K + f·K_G: la tracción sube las frecuencias, la compresión las
  baja hasta 0 en la carga crítica), métrica «Factor de pandeo λ₁» en el tablero / exploración con su objetivo en el
  nodo RESULT, exportación *BUCKLE / SOL 105 y contraste CalculiX desde la cola. Hito `validate_buckling.py`: voladizo
  de Euler +0.29 % (empotramiento 3-D), columna articulada +0.006 % frente a Euler-Engesser con el término 3-D Ik²/A,
  (f/f₀)² = 1 − P/P_cr a 3e-9, pandeo lateral-torsional = Timoshenko-Gere salvo el alabeo impedido en el empotramiento
  (+0.45 % extrapolado a K → 0), CalculiX = kernel a su precisión impresa. Pendiente: pandeo no lineal (imperfección,
  longitud de arco), pandeo de láminas y pórticos, pretensado térmico / de tornillos.
- **Estado (2026-11-28): excitación de base, espectro de respuesta y vibración aleatoria hechos**
  (`fem/base_excitation.py`): todos los apoyos se mueven con la base (formulación relativa, aceleración absoluta y
  fuerza en la base en los resultados), armónico / transitorio con excitación de base (transmisibilidad,
  acelerograma por tabla), espectro de respuesta (CQC / SRSS, masa omitida a la ZPA, tensiones combinadas por
  componente, cortante en la base; preset EC8 tipo 1 en la UI) y PSD de la base (covarianza modal, RMS y 3σ, von Mises
  RMS exacta, PSD de aceleración en puntos; preset NAVMAT). Hito `validate_base_excitation.py`: armónico = solución
  absoluta 6e-8, transitorio = Newmark absoluto 7e-9, espectro vs historias temporales (punta −0.4 %, CQC recupera la
  suma en fase de dos modos próximos: 0.99 frente a 0.71 de SRSS), PSD vs integración directa sin modos 1e-4 (σvM RMS
  3e-4), estudios de grafo por la cola = local bit a bit. Pendiente: excitación multiapoyo, combinación de
  direcciones 100-40-40, fatiga espectral (Dirlik, con los criterios de fallo).

### 11.2 Postproceso orientado a decisión

- **Puntos calientes**: máximos locales de σvM (o del criterio activo) agrupados por región, con valor, cara CAD,
  margen frente a σy / σadm y convergencia local (¿mejora con el refinado adaptativo de FASE 3?).
- **Comparación de casos**: varias versiones / runs / casos de carga lado a lado, con cámara y escala de color
  sincronizadas, y el campo diferencia cuando la malla coincide (mismo `mesh_hash`) o interpolado si no.
- **Tablero por versión**: masa, desplazamiento máximo, tensión, margen, frecuencias, coste → semáforo frente a
  objetivos declarados en el grafo (nodo REQUIREMENT o propiedades del nodo RESULT).
- **Informe HTML autónomo** con la superficie 3D incrustada (binpack + Three.js en un solo archivo), sumario, hash
  y procedencia; completa los informes Markdown / JSON-LD de FASE 7.
- Gráficas atributo ↔ resultado sobre el historial del estudio (alimentan 11.3 y 11.8).
- **Estado (2026-11-25)**: hecho (`app/design/services/post/`, API `/api/design/post`, modo Resultados). Puntos
  calientes = máximos locales de superficie con supresión por radio, cara (la más pequeña de las que tocan el nodo:
  agujero / redondeo antes que la cara plana; caras CAD por `F_<i>` → `geometry_entities`), FS frente a σadm del nodo
  RESULT, σy del run o del MATERIAL del estudio; convergencia local = pico de otro run del árbol que solo difiere en la
  malla. Comparación exacta (mismo `mesh_hash`) o interpolada con las funciones de forma T4/T10 (localización
  vectorizada), «lado a lado» en la misma escena (una cámara, una escala). Tablero = último run de cada versión
  frente a los objetivos del nodo RESULT (`target_*`, en el esquema de 11.15); historial con las entradas que varían.
  Informe HTML de un archivo con visor WebGL propio (no Three.js: sin red). Hito `validate_post.py`: interpolación
  1e-15, diferencia exacta 0, placa con agujero +1.16 % vs Heywood con los dos picos en la cara del agujero.
  Pendiente: coste económico.
- **Estado (2026-11-28): criterios de fallo hechos** (`post/failure.py`): Tresca, tensión principal máxima (Rankine),
  Coulomb–Mohr para frágiles y fatiga — ciclo proporcional con R, Goodman / Gerber / Soderberg / ASME, Se estimado
  (aceros) con factores de Marin, vida S–N y fluencia del primer ciclo; en vibración aleatoria, daño de Dirlik sobre la
  PSD de σvM con exposición en horas. El criterio se declara en el nodo RESULT y decide el FS de puntos calientes,
  tablero y objetivos; el visor muestra σ equivalente, FS y vida. El kernel guarda ahora el tensor nodal y los momentos
  espectrales. Hito `validate_failure.py`: cilindro de Lamé ≤ 0.12 %, Goodman / Gerber / ASME −0.04 % frente a Mc/I,
  Dirlik = rainflow en banda estrecha (−11 % en bimodal separado: error propio del método), momentos de la PSD
  4e-4 frente a la FRF directa, estudios por la cola. Pendiente: fatiga por rainflow de transitorios, criterios
  multiaxiales no proporcionales (plano crítico), sensibilidad a la entalla.
- **Estado (2026-11-28): nodo REQUIREMENT hecho** (`post/requirements.py`): requisito verificable = magnitud
  (desplazamiento, σvM, σ del criterio, FS, masa, f1, λ₁ de pandeo, vida a fatiga en ciclos u horas, tiempo de cálculo)
  + límite, prioridad (debe / debería) y método de verificación (análisis, ensayo, inspección, demostración). Los
  verificados por análisis son objetivos del estudio (gana el más estricto frente al nodo RESULT): semáforos del
  tablero, límite de los puntos calientes y restricciones sugeridas de la exploración. Matriz de verificación por run
  (cumple / al límite / no cumple / sin verificar con el motivo / otro método) en el tablero, la API y el informe HTML;
  cada versión evalúa sus propios requisitos; avisos de validación cuando el estudio no puede verificarlos (f1 sin
  modal…). No entran en el hash. Hito `validate_requirements.py`: márgenes exactos, objetivos fusionados, versión
  modal que verifica f1 (83.80 Hz frente a 83.55 de Euler–Bernoulli).

### 11.3 Exploración y optimización de diseño (`app/design/services/explore/`)

- Parámetros = los del grafo: material, cargas, morphs `geo_<i>`, diámetro y pretensado de tornillos, rigideces
  de unión, y espesores cuando lleguen las láminas (11.7). Un único marco de parámetros para todas las físicas.
- **DOE**: factorial, LHS, Sobol; índices de sensibilidad (Spearman ya existe en FASE 6; Sobol con el sustituto).
- **Optimización**: con restricciones (SLSQP / COBYLA) y multiobjetivo (NSGA-II, frente de Pareto: masa frente a
  rigidez o tensión); evaluación sobre ROM (FASE 5) o sustituto (11.8) con **verificación final por run completo**
  del óptimo y de los puntos del frente.
- Trazabilidad: cada punto evaluado completo es un run con `parameter_delta`; el óptimo se guarda como **nueva
  versión** del estudio (árbol de versiones de FASE 9). Job `explore.doe` / `explore.optimize` en la cola.
- Nodo OPTIMIZATION (hoy topología) ampliado: `method: doe | sizing | shape | pareto`, objetivos, restricciones,
  rangos. La topología (FASE 4) produce la forma inicial y la optimización de forma (morph) la afina.
- **Estado (2026-11-26)**: hecho (`app/design/services/explore/`, API `/api/design/explore`, jobs `explore.doe` /
  `explore.optimize`, panel «Exploración» del solver). Parámetros = todo campo numérico con valor de los nodos según el
  esquema de 11.15 (+ morphs), aplicados en memoria (`graph_to_solver_spec(graph_id, overrides)`); cada punto válido se
  comprueba con el esquema y la matriz de compatibilidad. DOE factorial / LHS / Sobol con Spearman, SRC e índices de
  Sobol sobre el sustituto; dimensionado / forma con SLSQP o COBYLA; Pareto con NSGA-II. Evaluación con runs completos
  (cada punto un run `explore_point` con `parameter_delta`, reutilizado si su hash ya existe), ROM (comprobado en los
  extremos del rango) o sustituto RBF del DOE (entradas en coordenadas log: leyes de potencia exactas), con
  verificación final por run completo; el óptimo pasa a nueva versión y su run reproduce el del óptimo bit a bit.
  Hito `validate_explore.py`: Ishigami, ZDT1, canto óptimo −0.31 % vs Timoshenko, frente masa / flecha sobre los bordes
  exactos verificado ≤ 0.24 %, E mínimo sobre el ROM exacto. Kriging / sustitutos aprendidos y relleno adaptativo
  (EGO): hechos en 11.8. Pendiente: parámetros enteros con gradiente, espesores de lámina (11.7).

### 11.4 Ensamblajes: uniones ampliadas (`fem/connectors.py`)

- **Soldadura por puntos** (viga corta o bloque entre dos RBE3, diámetro de pepita), **cordón de soldadura**
  (cadena de puntos a lo largo de una arista común) y **adhesivo** (capa de rigidez normal / tangencial por área
  entre dos caras), con resultados de fuerza por unión.
- **Tornillos automáticos**: agujeros coaxiales entre sólidos detectados en `geometry_entities` (caras
  cilíndricas, eje, radio) → propuesta de tornillos (cabeza / tuerca = caras planas anulares), editable en el grafo.
- **Tornillo sólido con pretensado** (sección de pretensado en el vástago mallado: pendiente en FASE 2).
- **Contacto automático de ensamblaje** completo (todas las parejas de cuerpos, ya en `touching_pairs`) con
  revisión en UI; parámetros de unión como parámetros de 11.3.
- **Estado (2026-11-26)**: hecho. Soldadura por puntos / cordón = tie mortar dual restringido a la pepita o a la
  franja del cordón (fuerza normal / cortante por punto, carga por unidad de longitud y perfil del cordón); adhesivo =
  capa elástica kn = E/t, kt = G/t integrada con la masa de superficie consistente (σn de pelado, τ, campos adh_sn /
  adh_tau); tornillo sólido = malla cortada por la sección de pretensado (copias de nodos) + un GDL de acortamiento por
  sección, mezclado con los tornillos viga en el mismo sistema de pretensado; arandela (`washer_d_mm`) en los
  acoplamientos del tornillo viga. Detección de tornillos (`app/design/services/assembly/`) sobre la teselación por
  cara del GLB: cilindros cóncavos coaxiales en sólidos distintos, asientos de cabeza / tuerca, agujero ciego = roscado,
  métrica ISO 273 y pretensado 0.7·Rp0.2·As (8.8) → nodos CONNECTOR; revisión de parejas de cuerpos (área, holgura)
  → tie / contacto / nada por pareja (`pairs`). API `/api/design/assembly`, diálogo «Revisión del ensamblaje». Los
  campos numéricos de las uniones son parámetros de 11.3 por el esquema. Hito `validate_joints.py`: adhesivo, puntos
  y cordón exactos, tornillo sólido T = P exacto, placas Gmsh con detección pasante / roscado y unión atornillada
  sólido vs viga (tornillo − contacto = F en ambos). **Exportación (hecho 2026-11-28)**: soldaduras → *TIE / BGSET
  sobre los triángulos del parche, adhesivo → DMIG exacto (.bdf) / contacto TIED de penalización (.inp), tornillo
  sólido → nodo de acortamiento + *EQUATION / MPC, pretensado en dos pasos / SUBCOM, arandelas y parejas como en el
  kernel; malla del mazo = la del run (corte incluido). Hito `validate_export_joints.py`: mazos releídos = kernel
  1e-11…2e-7; CalculiX tornillos 4e-7, adhesivo 7e-5, soldaduras 6–8e-3; tie + contacto en el mismo mazo → CalculiX
  ablanda el tie (rechazado en el contraste). Pendiente: soldaduras que salvan holgura (CWELD / ACM), rozamiento bajo pretensado (el punto fijo no converge: Newton
  semisuave), cordón a lo largo de aristas detectadas automáticamente.

### 11.5 Morphing ampliado (`fem/morph.py`)

- Deformación libre por **caja de control** (FFD, Bernstein) y por curvas de rasgo, además de normal / traslación.
- **Restricciones de rasgo**: conservar diámetros de agujero, rectitud, planitud, holguras entre piezas;
  las uniones (puntos de referencia, tornillos, soldaduras) siguen al morph.
- Morphing de ensamblajes con preservación de holguras de apilado; escritura de vuelta a CAD (hecha: ver abajo).
- **Estado (2026-11-26)**: hecho. Parámetros `ffd` (caja de control de Bernstein, grado ≤ 6, puntos de control
  desplazados; grado 1 = aplicación afín exacta; caja parcial → solo puntos interiores) y `curve` (nervio / pliegue a
  lo largo de una polilínea sobre unas caras, perfil (1 − ρ²)³). Restricciones de rasgo agujero (giro rígido
  transversal al eje + movimiento axial libre: el radio se conserva), planitud, rectitud (afín) y forma rígida,
  proyecciones por mínimos cuadrados ponderados por área y alternadas cuando comparten aristas, extendidas al
  interior con un segundo RBF; todo lineal en las amplitudes (el ROM geométrico y la exploración siguen valiendo).
  Ensamblajes (`keep_clearances`): las piezas apoyadas siguen rígidamente a la que se mueve (apilado), las ancladas
  se deforman con su cara de contacto, el resto queda; sin la opción, caras coincidentes con anclajes de otro cuerpo
  dan un error claro. Las uniones (punto de referencia de acoplamientos, puntos de soldadura, sección del tornillo
  sólido) siguen al morph (`FEM_KERNEL_VERSION` 6). El run informa de la desviación medida de cada restricción. Hito
  `validate_morph_features.py`: FFD afín exacto, viga estirada por FFD = malla directa −1.4e-5, nervio orden 4 en
  volumen, agujero conservado 2.6e-10 m y σ máx. −1.1 % vs referencia (agujero elíptico −10.8 %), pila de tres
  bloques con holguras exactas y flexibilidad p·Σt/E 9e-10, ROM con FFD + restricción 5e-6. Pendiente: conservación
  exacta (no linealizada) con giros grandes, curvas tomadas de aristas CAD, morph en topología level set.
- **Escritura de vuelta a CAD — Estado (2026-11-28)**: hecho (`app/geometry/occ_morph.py`, `morph_field.py`,
  `app/design/services/writeback.py`). La forma de un run con morphing, «tal como se fabricó» o compensada se escribe
  como **nueva versión de la geometría** (STEP, misma topología: las caras enlazan por índice con la de origen y las
  CC / cargas siguen valiendo) y una **versión del estudio** que la usa con el morph a 0. El B-rep se deforma en su
  sitio, cara a cara: sin tocar, movimiento rígido, desplazamiento normal uniforme de plano / cilindro / esfera / toro
  (radio ± δ exacto), deslizamiento dentro de su plano o cilindro, o superficie B-spline ajustada en el espacio de
  splines de la propia cara (sus nudos y multiplicidades + refinamiento por tramo, puntos de Greville: las aristas
  vivas de una B-spline se conservan) con los mismos (u, v), de modo que las curvas de recorte siguen valiendo; aristas
  y vértices siguen a la cara exacta vecina o al campo; tolerancias de vértices que cubren el ajuste y los contactos
  tangentes entre contornos. Botón «Devolver al CAD» en Resultados (STEP descargable, abrir la nueva versión). Hito
  `validate_cad_writeback.py`: placa con agujero Ø20 → Ø26 por morph a través de la cola → cilindro R 13,000002 mm,
  volumen −1,7e-8 vs la placa exacta, nodos sobre el CAD 1,6e-3 mm (ruido de las normales del morph), 7/7 caras
  enlazadas, run sobre el CAD nuevo |u| +3e-4 / σ máx +0,4 % vs la malla con morphing; campos analíticos (rígido,
  agujero, estiramiento, bulto) exactos a 1e-14…5e-6; las 7 piezas de ejemplo (B-splines, redondeos, agujeros
  tangentes, polos de esfera; 46–435 caras) flexionadas un 1 %: B-rep válido, nodos sobre el CAD ≤ 0,9e-3 de |d|,
  volumen ≤ 1,4e-6, 1–11 s. Pendiente: cambios de topología (caras que desaparecen o aparecen), escritura del
  historial de operaciones del CAD paramétrico (solo B-rep / STEP), piezas con instancias repetidas de una cara.

### 11.6 Gemelo digital de fabricación (`app/design/services/twin/`)

- Escaneo (STL / nube de puntos) → **alineación** con la pieza nominal (rasgos + ICP robusto) → **mapa de
  desviación nominal / real** sobre las caras CAD → **morph de la malla al escaneo** (RBF hacia la nube, con
  restricciones de 11.5) → simulación «tal como se fabricó» y comparación de resultados con la nominal.
- **Compensación de deformación** (alabeo, recuperación elástica): forma inversa iterativa con el morph.
- Entra como un nodo GEOMETRY derivado (escaneo hasheado por contenido) y se cruza con FASE 8 (los sensores de
  ensayo y el escaneo son datos medidos del mismo gemelo).
- **Estado (2026-11-26)**: hecho. Lectores STL / PLY / nubes XYZ-CSV; alineación por puntos de referencia o
  automática (ejes principales + ICP punto-plano robusto, recortado y con Huber; caras de referencia «datum»; en
  piezas simétricas, el giro más pequeño entre las poses empatadas); mapa de desviación con signo por cara (media, σ,
  p95, cobertura, tolerancia, histograma) con las etiquetas de las caras CAD; la malla del estudio se lleva al
  escaneo con el morph de 11.5 (campo prescrito en los nodos de contorno, componentes tangenciales completadas desde
  aristas y esquinas, restricciones de rasgo) → versión del estudio «tal como se fabricó» con el campo `dev` en
  Resultados, o forma compensada en espejo (nominal − desviación). Compensación por simulación: punto fijo
  X ← X − ω(X + u(X) − X_nom) con reducción del paso, también con material hiperelástico, y STL de la forma
  compensada. Escaneo en la tabla `twin_scans` (hash por contenido), job `twin.deviation`, API `/api/design/twin`,
  panel «Gemelo». Hito `validate_twin.py`: pose recuperada a 0,2 µm (ruido 5 µm), +0,5 mm medido +0,4995, viga
  fabricada 1 mm más alta = malla con la forma real (+1,2e-4; nominal +12,5 %), sensores FASE 8: error 12,8 % nominal
  → 0,35 % tal como se fabricó, compensación lineal exacta (6e-10 m) y Neo-Hookean con flecha del 12 % en 9
  iteraciones. La forma «tal como se fabricó» y la compensada se escriben de vuelta a CAD (STEP, ver 11.5).
  Pendiente: visor 3-D de la nube alineada, alineación por rasgos (ajuste de cilindros y planos), modelos de proceso
  propios (térmico / tensiones residuales de
  fabricación aditiva) como fuente de la deformación a compensar.

### 11.7 Malla de nueva generación

- Eliminación de **slivers** (pendiente conocido); **plantillas de tamaño por tipo de rasgo** (redondeos,
  agujeros, chaflanes) a partir de las caras CAD; mallado por lotes de ensamblajes completos.
- **Láminas**: elemento MITC (triángulo de 3 / 6 nodos, 6 GDL), **superficie media** de piezas de pared delgada y
  **espesor como parámetro** (gauge) — chapa, plásticos, fundición fina; acople lámina–sólido por RBE / tie.
- Hexaedros: no prioritario (T10 + adaptatividad cubren la precisión); revisar si llegan casos de contacto o
  plasticidad que lo pidan.
- **Estado (2026-11-26)**: hecho (malla, láminas MITC3, superficie media y acoplamiento lámina–sólido; ver abajo). Eliminación de slivers propia (intercambios 2-3,
  retirada de aristas con anillos de 3 a 7 tets, recolocación de nodos interiores, aceptados solo si sube el diedro
  mínimo local): tets < 5° en las piezas de ejemplo 1291 → 680 (Cuerpo 418 → 178, impelente y árbol → 0), sin tocar el
  contorno; lo que queda descansa sobre triángulos aguja de caras CAD más estrechas que el elemento, que se listan
  («caras estrechas»). Plantillas de tamaño por rasgo (agujeros, redondeos, chaflanes / escalones) clasificados desde
  la geometría en Gmsh: placa con agujero a h 10 mm, pico −8,5 % → +1,35 % frente a una malla uniforme h 2 con 14×
  menos tets. Ensamblajes mallados sólido a sólido con tamaño y caché por sólido. Hito `validate_mesh_ng.py`.
  Pendiente: reparación de slivers de contorno (topología virtual de caras estrechas), mallado de sólidos en paralelo.
- **Láminas (2026-11-26)**: triángulo MITC3 plano, 6 GDL por nodo (membrana CST, flexión Reissner–Mindlin, cortante
  MITC3, rotación de taladro penalizada respecto a la rotación de membrana). Placa y panel cilíndrico paramétricos en el
  grafo con el espesor como parámetro (aparece en la exploración); apoyos de lámina (empotrado, articulado, simetría,
  diafragma), fuerza en un borde o en un punto, presión, gravedad. Hito `validate_shells.py`: patch tests exactos,
  placa de Kirchhoff −0,11 % (apoyada) / −0,25 % (empotrada) a 64 × 64 sin bloqueo, Scordelis–Lo 0,989 a 32 × 32,
  cilindro pellizcado 0,996 a 64 × 64, estudio del grafo por la cola = local bit a bit.
- **Superficie media y acoplamiento lámina–sólido (2026-11-26)**: en una geometría CAD se eligen las caras de un lado
  de la pared; la lámina se coloca a medio espesor con el espesor medido por rayos (o dado), en caché. Los demás sólidos
  del ensamblaje se mallan con tetraedros y se unen automáticamente a los bordes de la lámina que los tocan (enlace
  rígido por nodo interpolado a lo largo del borde). Hito: placa CAD en voladizo +0,01 % frente a T10, tubo con presión
  interior −0,89 % / +0,76 % frente a la membrana, patch test de la interfaz exacto, bloque T10 + chapa como lámina
  −0,19 % frente a la pieza entera en T10. **FASE 11.7 cerrada.** Pendiente (fuera de 11.7): láminas en dinámica y
  exportación, láminas no lineales / compuestas.
- **MITC6 y uniones entre paredes (2026-11-28)**: triángulo curvo de 6 nodos (continuo degenerado, directores por
  elemento y nodo, cortante MITC6a), elegible en el nodo GEOMETRY (`shell_element`) para placa, cilindro y superficie
  media CAD. Superficie media de piezas con varias paredes: cada pared con su espesor, los bordes que tocan otra pared se
  llevan a su plano medio (prolongación o recorte repartido en una banda), nodos coincidentes fusionados y el resto atado
  a la superficie vecina. Hito: patch tests exactos, Kirchhoff +0,04 / +0,07 %, Scordelis–Lo 0,995 con 16 × 16 (MITC3
  0,989 con los mismos nodos), cilindro pellizcado 1,003 del valor con cortante; viga en T y angular en L CAD frente a la
  pieza en T10: −1,0…−0,5 % (T) y +2,1…+3,2 % (L, idealización de un angular grueso, igual que una L estructurada).

### 11.8 Modelos sustitutos con aprendizaje (`app/design/services/learn/`)

- Entrenados con el **historial de runs** del estudio y de estudios similares (embedding de FASE 8): procesos
  gaussianos / kriging sobre resultados escalares con su incertidumbre; POD + regresión de campos (ROM **no
  intrusivo**, válido también para física no lineal, donde el POD-Galerkin de FASE 5 no llega).
- Generación de datos por DOE (11.3) cuando faltan; el sustituto declara su dominio de validez y error de
  validación cruzada, y **nunca sustituye al run** sin verificación (mismo principio que el ROM).
- Más adelante: redes sobre la malla (GNN) para campos en geometrías distintas.

**Estado (2026-11-26): hecho** (`learn/gp.py`, `field.py`, `ego.py`, `service.py`, API `/api/design/learn`, job
`learn.train`, panel «Aprendizaje», evaluador `kriging` y método `ego` en Exploración).
- Datos = los puntos con run completo de las exploraciones del árbol del estudio con exactamente el conjunto de
  parámetros elegido (DOE, optimizaciones con runs completos, puntos de verificación); los puntos de ROM / sustituto
  nunca entrenan. Modelo = SimulationRun `purpose='learn'` (hash = valores + `result_hash` de los runs + ajustes +
  `LEARN_VERSION`; los ids de run no cuentan).
- Kriging universal (Matérn 5/2 ARD o gaussiano, tendencia lineal con datos suficientes, nugget relativo, REML con
  β y σ² perfilados, multiarranque), respuesta en log cuando es positiva, entradas en las coordenadas log de 11.3;
  error declarado = LOO en forma cerrada (rms / máx relativo, NRMSE, cobertura del 95 %, MSSE); relevancia =
  |∂μ/∂z| × rango (incluye la tendencia: 1/ℓ no dice nada de una ley de potencia en log).
- Campo = POD (energía 1 − 1e-8, ≤ 20 modos) + un kriging por modo, std puntual, error LOO de campo (por run, agregado
  y del máximo); nodos que se mueven (morph) = campo `coords`. Misma conectividad obligatoria: si no, solo métricas
  con aviso. Paquete de superficie del campo predicho con su incertidumbre (`x_u_std`, `x_vm_std`) en Resultados.
- Dominio de validez = caja de entrenamiento: fuera → `in_domain` false + distancia relativa. Verificación = runs
  completos en los puntos (exploración `doe/points` con la predicción guardada): error relativo, z-score, dentro
  del 95 %. El evaluador kriging en una optimización verifica el óptimo con run completo como el ROM / RBF.
- EGO (Jones 1998) con runs completos: LHS inicial + nominal, mejora esperada × probabilidad de factibilidad,
  Sobol 2048 + L-BFGS-B; respuestas sin log (con log, Branin al 1 % en 2 de 5 semillas; sin log 5 de 5).
- Hito `validate_learn.py [--server] [--quick]` (~5 min): Branin NRMSE declarado / real 0.26 / 0.09 (n 15), 0.022 /
  0.014 (30), 0.0043 / 0.0026 (60), cobertura real 1.00; 1/(b h³) exacto 1e-13; EGO Branin al 1 % en 18 / 21 / 27
  evaluaciones; cilindro grueso J2 (p, σy), 24 + 8 runs: εp L2 declarado 2.1 % vs real 1.9 %, |u| 0.06 / 0.06 %,
  97 % de los nodos dentro de ±2σ. Servidor: DOE 20 → sustituto (flecha LOO máx 0.34 %, relevancia canto 0.75),
  predicción −0.9 % vs Timoshenko (= error del núcleo), masa exacta, fuera de dominio marcado, campos (E, F) en el
  visor, verificación 0.02 %; EGO h = 36.185 mm en 8 runs (SLSQP 26 runs); SLSQP sobre el kriging verificado.
- No hecho: estudios *similares* (embedding de FASE 8) como datos, GNN, sustitutos de series temporales / modos,
  infill por lotes (q-EI), EGO con evaluador barato, modos POD con respuesta en log (el campo ∝ F/E queda al 4 % LOO
  con 8 runs).

### 11.9 Reducción estructural y modelos conceptuales

- **Superelementos**: condensación estática (Guyan) y Craig-Bampton de componentes repetidos o fijos, con
  interfaz en puntos de referencia / caras de unión; reutilizables entre estudios (hash del componente).
- **Modelos conceptuales sin CAD**: pórticos de vigas Timoshenko (elemento de los tornillos) con biblioteca de
  secciones, uniones rígidas / flexibles y paso a sólido cuando el concepto madura (GEOMETRY `shape: 'frame'`).

**Estado (2026-11-26): hecho.** `fem/frame.py` (biblioteca de secciones rect / rhs / circle / chs / I / genérica +
IPE 100…600, HEA / HEB 100…300 con redondeos de raíz; elemento Timoshenko 12×12 con Iy ≠ Iz y áreas de cortante
propias, ejes locales por `orient` + `roll`; extremos rígido / articulado / semirrígido por condensación estática;
cargas en nudos, lineales y peso propio exactas; diagramas, tensión de fibra en el contorno, superficie 3-D extruida;
modal con masa consistente), `fem/superelement.py` (Guyan / Craig–Bampton de un componente sólido con interfaces de
acoplamiento rígido, carga interior, recuperación del campo, colocación por ajuste rígido + giro alrededor del eje de
dos interfaces, caché por hash del componente), `fem/frame_run.py` (kernel `mesh_source 'frame'`), `fem/frame_solid.py`
(paso a sólido: STEP por extrusión + fusión con Gmsh OCC → nueva versión del estudio con la geometría CAD).
Hito `validate_frames.py`: vigas exactas (1e-16), pórtico vs pendiente-deflexión 2e-7, modal Euler orden 3.9, Guyan =
modelo sólido completo 3e-12, CB 30 modos 1.1e-4, barra conceptual vs sólido T10 1.3 %, servidor bit a bit.
Pendiente: superelementos en armónico / transitorio, cargas en el interior del superelemento distintas del peso,
pandeo / P-Δ, interfaces de superelemento elegidas con caras CAD en la UI (hoy conjunto de caras / ids), el paso a
sólido no traslada apoyos y cargas a caras (hay que elegirlas en la nueva versión).

### 11.10 Automatización de procesos

- **Plantillas de estudio**: subgrafo parametrizado reutilizable («viga atornillada», «soporte con modal»),
  instanciable sobre otra geometría con mapeo de caras; ejecución en lote sobre varias geometrías / variantes.
- SDK Python ligero sobre la API REST (crear estudio, lanzar, esperar, leer resultados) para usuarios avanzados.

**Estado (2026-11-26): hecho.** Plantillas (`app/design/services/templates/`, tablas `study_templates` /
`study_batches`): copia del estudio con parámetros declarados (los candidatos de la exploración, con rango) y los grupos
de caras CAD de sus condiciones con sus firmas; al aplicarla a otra pieza cada grupo se empareja por posición relativa a
la caja envolvente, normal, tipo de superficie, área y radio (asignación húngara; grupo ambiguo o con cambio de tipo →
no se asigna y hay que elegir las caras, `face_map`). Lotes = un estudio + un run por variante (pieza y / o valores),
con las comprobaciones de siempre; métricas al terminar. SDK `sdk/caeviewer.py` (solo biblioteca estándar). UI
SolverPanel → «Plantillas». Hito `validate_templates.py`: 5 piezas de una familia (L 150…400 mm) con todas las caras en
su sitio, piezas simétricas detectadas como ambiguas, cada variante del lote = el estudio hecho a mano bit a bit,
alargamiento vs 1-D ≤ 2.4 %, SDK por HTTP con lote de longitudes vs Timoshenko ≤ 0.63 %.
Pendiente: emparejado por topología (adyacencia de caras) además de geometría, plantillas de subgrafo (insertar una
parte de una plantilla en un estudio existente), lotes que reutilizan runs con el mismo hash, elección manual de caras
ambiguas en la UI (hoy API / SDK).

### 11.11 Adaptadores externos (contraste)

- **CalculiX** como solver ejecutable desde la cola (worker Docker, conda-forge): mazo .inp de la exportación,
  lectura de `.frd` a campos del visor, entrada en `solver_catalog`; contraste automático kernel ↔ CalculiX en los
  hitos. Después Code_Aster / Nastran (si hay licencia del usuario).

**Estado (2026-11-27): CalculiX hecho.** `app/design/services/ccx/`: desde Resultados («Contrastar con CalculiX», o
`POST /api/design/solver/<run>/calculix`) un run del kernel se vuelve a resolver con CalculiX en el worker (job
`ccx.solve`, cola solve; ccx local, `CCX_COMMAND` o la imagen Docker `caeviewer-ccx`; la imagen de los workers trae
`calculix` de conda-forge): misma malla (hash comprobado), mismo mazo que «Exportar», `.frd` leído a campos del visor
(desplazamientos, tensiones nodales de ccx, modos) → run `purpose ccx` hijo del run del kernel, comparable nodo a nodo
con «Comparar con» y con filas «Solver externo / Contraste con el kernel». Estático lineal y modal; los modelos que
CalculiX no reproduce (tornillos B31, muelles de giro, apoyos sobre referencias distribuidas) se rechazan con el
motivo. Ficha `calculix` del catálogo → disponible. Hito `validate_ccx_adapter.py`: 7 casos estáticos (vigas T10 / T4,
acoplamientos rígidos, muelles, distribuido, tie) |Δu|/|u| ≤ 2.7e-6 (exactos a los 6 dígitos del `.frd`; distribuido y
tie 1.6e-4 / 1.3e-4, formulaciones distintas), modal 6 modos Δf 6e-6 y MAC 1.000000, por la cola viga estática /
modal y placa CAD con agujero (Gmsh en el worker) σvM pico −7e-6.
**Estado (2026-11-29): Code_Aster hecho.** `app/design/services/aster/`: «Contrastar con Code_Aster» (o `POST
/api/design/solver/<run>/code_aster`) vuelve a resolver un run del kernel con Code_Aster 18.1 en el worker (job
`aster.solve`; `run_aster` local, `ASTER_COMMAND` o la imagen Docker `caeviewer-aster` de conda-forge): malla .mail
con el orden de nodos del kernel, fichero de comandos .comm (apoyos, presión, tracción de caras, fuerzas nodales,
gravedad, fuerza volumétrica; estático, modal y pandeo lineal), resultados MED → run `purpose aster` comparable nodo a
nodo, con las mismas filas que CalculiX. Solo modelos de un sólido (los ensamblajes siguen con CalculiX). Hito
`validate_code_aster.py`: misma discretización que el kernel — estático |Δu|/|u| ≤ 1.8e-10 (T10, T4, desplazamiento
impuesto, 19K GDL en 3.7 s), modal Δf 2e-10 y MAC 1.000000000 (misma masa consistente; CalculiX 1e-4), libre-libre con
6 modos rígidos, pandeo Δλ 1e-10; placa con agujero en T10 1.9e-5 por los elementos curvos (en T4 2.7e-11); por la cola
viga estática / modal exactas y modelo con muelle rechazado (422).
**Estado (2026-11-29): contraste térmico y no lineal con CalculiX hecho.** `ccx/nonlinear.py`: el mismo botón
«Contrastar con CalculiX» en runs de conducción estacionaria (*HEAT TRANSFER), termomecánicos (*COUPLED TEMPERATURE-
DISPLACEMENT), plasticidad J2 con carga y descarga (*PLASTIC, un paso por tramo), Neo-Hookean (NLGEOM) y ortótropos
(constantes de ingeniería + orientación), de un sólido: cargas como el vector nodal del kernel, campo ΔT en el visor.
Hito `validate_ccx_nonlinear.py`: conducción con flujo y fuente 4e-6 del rango (los 6 dígitos del .frd), convección
1.4e-5, barra calentada empotrada σ igual en ambos (−256.57 MPa), flexión térmica 6.0817 mm en ambos (teoría 6.0000), J2
uniaxial exacto, voladizo con descarga |Δεp| ≤ 7.5e-6 con endurecimiento lineal / Voce / tabla, cilindro grueso a 0.9
del colapso 2.8e-6, Neo-Hookean con gran flecha 1.8e-4 (la ley volumétrica de CalculiX es otra: uniaxial +30 % −7 % a
ν 0.3, −0.7 % a ν 0.49; cada código = su solución cerrada); CalculiX lee como mucho 200 filas de *PLASTIC (más → 422);
por la cola aleta y voladizo J2.
Pendiente: Nastran (licencia del usuario), térmico transitorio y ensamblajes térmicos en el contraste, ensamblajes y
ortótropos en Code_Aster, contraste automático en cada hito (hoy `validate_calculix.py` + estos
hitos).

### 11.15 Validación unificada de entradas (añadida 2026-11-25)

Todo dato que introduce el usuario (formularios de nodos, importadores CSV / Excel / geodatos, API, parámetros de
herramientas) pasa por un único mecanismo, para que ningún flujo reciba datos que no puede tratar:
- **Esquema declarativo por tipo de nodo** (backend, servido por API al frontend): tipo, unidad, rango, obligatorio,
  dependencias entre campos («α solo con térmica», «ζ ∈ [0, 1)», «f final > f inicial»), mensajes en español. El
  formulario valida al teclear con las mismas reglas; `graph_to_solver_spec` deja de repetirlas a mano.
- **Matriz de compatibilidad de flujos** física × material × análisis × herramienta (Simular, adaptativo, topología,
  ROM, incertidumbre, exportación, CalculiX): el preflight la evalúa en cada cambio del grafo, la franja de estado
  dice qué herramientas quedan disponibles y por qué, y los botones se desactivan antes de lanzar (hoy son 422 /
  errores del worker dispersos en `prepare_spec`, `check_supported`, `check_spec`, el kernel).
- **Guardia de entrada** en cada endpoint y en la cola (mismo esquema + matriz): nada llega al worker sin pasar por
  ella, venga de la UI, de un script o de una versión antigua del grafo; migración que marca los grafos existentes
  con datos ya inválidos.
- Hito: recorrer el esquema generando valores fuera de rango / combinaciones incompatibles para cada nodo y
  herramienta → todos rechazados en la UI y en la API con el mismo mensaje, ninguno llega al kernel.

**Estado (2026-11-25): hecho** (`app/design/services/inputs/`, `utils/inputRules.js`, `validate_inputs.py`). Esquema
por nodo servido en `/api/design/graph/input-schema` y evaluado al teclear (Guardar desactivado con la lista de
errores); matriz de compatibilidad en el preflight (`workflows`) que desactiva Simular / h-Refinar / Topología / ROM /
Incertidumbre con el motivo; guardia en el guardado de nodos, en `prepare_spec` y en `_create_and_enqueue`. Hito:
~1080 valores inválidos generados rechazados en su campo (UI = API, fixture de paridad), cada regla de la matriz
replica el error real de su herramienta, 1025 nodos inválidos → 422 por la API y ningún trabajo encolado. En vez de
una migración, `flask inputs audit` y el preflight señalan los nodos guardados con datos inválidos (0 en la base
actual). Pendiente: llevar las mismas reglas a los importadores (CSV / Excel / geodatos) y a los ajustes de
herramienta, y que `graph_to_solver_spec` deje de repetir a mano las comprobaciones de rango que ya cubre el esquema.

### 11.12 Fuera de alcance

Choque explícito, zona afectada térmicamente en soldaduras, chapas soldadas a medida, conversión ICE → EV,
electroquímica de celdas de batería. Solo como adaptador externo si aparece la necesidad (térmica transitoria sí
entra, como extensión de la FASE 2 térmica, si se aborda la batería).

### 11.13 Orden de implementación

1. 11.1 modal (+ masas efectivas, MAC) → armónica → transitorio lineal.
2. 11.15 validación unificada de entradas (esquema por nodo + matriz de compatibilidad + guardia de entrada).
3. 11.2 postproceso: puntos calientes, comparación sincronizada, informe HTML 3D, tablero.
4. 11.11 CalculiX ejecutable (contraste de todas las fases estructurales).
5. 11.3 DOE + optimización sobre ROM / runs, óptimo como versión.
6. 11.4 uniones ampliadas y tornillos automáticos; 11.5 morphing ampliado.
7. 11.6 gemelo digital (escaneo → desviación → as-built).
8. 11.7 slivers y plantillas de tamaño; láminas y superficie media.
9. 11.8 sustitutos con aprendizaje; 11.9 superelementos y pórticos; 11.10 plantillas de estudio y SDK.

### 11.14 Hitos

- Modal: viga en voladizo y biapoyada vs Euler–Bernoulli / Timoshenko (primeros 5 modos < 1 % con T10), placa
  apoyada vs Navier, sólido libre con 6 modos rígidos ~0, suma de masas efectivas → masa total; MAC = 1 en
  reproducción; contraste con CalculiX `*FREQUENCY`.
- Armónica: oscilador de 1 GDL y viga con amortiguamiento exactos frente a la FRF analítica; transitorio:
  Newmark de segundo orden en una viga con carga escalón.
- Exploración: dimensionado de una viga a masa mínima con límite de flecha = óptimo analítico; frente de Pareto de
  un problema de referencia (ZDT1) y de una viga (masa / flecha) verificado con runs completos.
- Uniones: soldadura por puntos / adhesivo vs solución de junta solapada; tornillos automáticos detectan todos los
  pares coaxiales de un ensamblaje de prueba.
- Gemelo: pieza deformada sintéticamente con un campo conocido → desviación recuperada y resultado as-built igual
  al de la malla deformada directamente.
- Láminas: placa de Kirchhoff, techo de Scordelis–Lo y cilindro pinzado (benchmarks MacNeal–Harder).
- Sustitutos: error de validación cruzada declarado frente al error real en puntos nuevos.
- Superelementos: condensación estática = solución completa a precisión de máquina; Craig-Bampton frecuencias
  < 1 % con los modos de interfaz.

---

## Secuencia de implementación y dependencias entre fases

```
Semana  1-2:   FASE 0  → Infraestructura, dependencias, estructura carpetas
Semana  2-4:   FASE 1  → Grafo de diseño (DB + API + GraphEditor básico)
Semana  3-8:   FASE 2  → Kernel FEM (paralelo con FASE 1 desde semana 3)
Semana  5-9:   FASE 3  → Mallado adaptativo (requiere FASE 2 base)
Semana  7-12:  FASE 4  → Optimización topológica (requiere FASE 2 + FASE 3)
Semana 10-15:  FASE 5  → ROM (requiere FASE 2 operativa + WebSocket)
Semana 12-17:  FASE 6  → Materiales activos (paralelo con FASE 5)
Semana 15-18:  FASE 7  → Trazabilidad (puede ir en paralelo con cualquier fase)
Semana 17-21:  FASE 8  → Validación (requiere FASE 6 + FASE 7)
Semana 18-24:  FASE 9  → UI final (integración continua desde FASE 1)
Tras FASE 9:   FASE 10 → Módulo ambiental: transporte, aguas someras, turbulencia, datos geográficos (orden en §10.9)
Tras FASE 10:  FASE 11 → Ingeniería de producto: dinámica, exploración de diseño, uniones, gemelo digital (§11.13)
```

---

## Hitos verificables por fase

| Fase | Hito de verificación |
|------|---------------------|
| FASE 0 | `python run.py` arranca sin errores con los 7 nuevos blueprints registrados |
| FASE 1 | Crear un grafo con 3 nodos y 2 aristas vía API + verlo en GraphEditor |
| FASE 2 | Simular una viga en voladizo T4 con carga puntual y obtener desplazamiento correcto comparado con solución analítica (±1%) |
| FASE 3 | La viga anterior con refinamiento adaptativo converge en ≤ 3 ciclos |
| FASE 4 | Optimización topológica de una placa con agujero produce resultado tipo "puente" (forma clásica de validación SIMP) |
| FASE 5 | Mover el slider de carga en ROMExplorer actualiza el campo en < 100ms |
| FASE 6 | Ajustar un modelo elastoplástico a datos CSV de ensayo tracción con R² > 0.99 |
| FASE 7 | Dos ejecuciones con los mismos parámetros producen el mismo hash SHA-256 |
| FASE 8 | Subir datos de un ensayo de tracción simple recalibra el módulo E con error < 2% |
| FASE 9 | Flujo completo conceptual → grafo → simulación → resultado en UI unificada |
| FASE 10 | Ogata–Banks < 1 % con masa < 1e-6; Thiem/Theis; rotura de presa y Thacker (secado/mojado); bahía con marea y emisario de punta a punta |
| FASE 11 | Modos de viga/placa < 1 % vs teoría y = CalculiX; óptimo de dimensionado = analítico; as-built de pieza deformada sintética recuperado; Scordelis–Lo con láminas |

---

## Criterios de límite de modelo aplicados en código

En `app/design/services/fem/solver.py`, antes de cualquier ejecución:

```python
TIER_LIMITS = {
    0: {'max_dof': 30_000,    'max_nodes': 5_000,     'max_elements': 20_000},
    1: {'max_dof': 600_000,   'max_nodes': 100_000,   'max_elements': 400_000},
    2: {'max_dof': 6_000_000, 'max_nodes': 1_000_000, 'max_elements': 4_000_000},
    3: {'max_dof': 60_000_000,'max_nodes': 10_000_000,'max_elements': 40_000_000},
}

def check_tier_limits(n_nodes, n_elements, n_dof, declared_tier):
    limits = TIER_LIMITS[declared_tier]
    violations = []
    if n_dof > limits['max_dof']:
        violations.append(
            f"DOF {n_dof:,} excede límite Tier {declared_tier}: {limits['max_dof']:,}"
        )
    if n_nodes > limits['max_nodes']:
        violations.append(
            f"Nodos {n_nodes:,} excede límite Tier {declared_tier}: {limits['max_nodes']:,}"
        )
    if n_elements > limits['max_elements']:
        violations.append(
            f"Elementos {n_elements:,} excede límite Tier {declared_tier}: {limits['max_elements']:,}"
        )
    if violations:
        raise TierLimitExceeded(violations, suggested_tier=declared_tier + 1)
```

En frontend, `SolverPanel.jsx` muestra el tier estimado antes de lanzar y bloquea el botón si el modelo excede el tier seleccionado por el usuario.

---

## Resumen de carencias que resuelve cada fase

| Carencia original | Fase que la resuelve |
|-------------------|---------------------|
| CAE posterior a CAD — simulación desacoplada del diseño conceptual | FASE 1 (grafo) + FASE 4 (topología integrada) |
| Multifísica débilmente acoplada | FASE 2 (kernel FEM unificado con DOF mixtos) |
| Mallado manual independiente | FASE 3 (mallado adaptativo automático ZZ) |
| Linealidad por defecto con convergencia frágil | FASE 2 §2.5 (Newton-Raphson + Arc-length por defecto) |
| Simulación batch sin exploración | FASE 5 (ROM + explorador interactivo < 100ms) |
| Materiales como tabla de valores fijos | FASE 6 (modelos paramétricos + incertidumbre propagada) |
| No trazabilidad ni reproducibilidad | FASE 7 (hash SHA-256 + versionado + JSON-LD) |
| Sin aprendizaje de ensayos experimentales | FASE 8 (validación continua + recalibración automática) |
| Sin simulación ambiental (contaminación marina, fluvial y de acuíferos) | FASE 10 (transporte ADR + aguas someras + turbulencia + datos geográficos) |
| Solo estática: sin vibraciones ni respuesta dinámica | FASE 11.1 (modal, armónica, transitorio lineal) |
| Variantes evaluadas a mano, sin DOE ni optimización paramétrica | FASE 11.3 (DOE, Pareto, óptimo como versión del estudio) |
| Ensamblajes con uniones definidas a mano; sin láminas | FASE 11.4 + 11.7 (soldaduras, adhesivo, tornillos automáticos, láminas) |
| Simulación de la pieza nominal, no de la fabricada | FASE 11.6 (gemelo digital: escaneo → desviación → as-built) |
