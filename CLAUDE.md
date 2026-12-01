# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

CAE Viewer is a full-stack engineering platform with three integrated modes:

- **Results mode** (FASE 9): 3D field viewer of the active study's finished runs (Design → Simular → Resultados).
- **Design mode** (FASE 1-3): Engineering concept graph editor + FEM solver. Build design graphs (GEOMETRY, MATERIAL, BC, LOAD, RESULT nodes), run structural simulations with adaptive meshing, stream solver progress via WebSocket.
- **STEP mode**: Upload/view STEP files (.stp/.step/.p21), measure, section-cut, markup and export. There is
  **no STEP entity graph** (entity tree, manufacturing features, PMI, analysis): the Part 21 → relational storage
  lives in CAPP and was never ported; its UI, blueprints, parsers and extractors were deleted on 2026-11-14 (not
  needed for simulation — CAD faces come from `app/geometry`). The `step_entities`/`step_entity_edges`/… tables and
  models stay (schema unchanged). Files found in the upload folder without a Part row are registered when listed
  (`register_step_file`).
- **CAE mode**: Upload FEA mesh files (VTK, Abaqus .inp, Nastran .bdf, GMSH .msh, LS-DYNA .k/.zip, Exodus, XDMF, MED), visualize with field coloring, animate time steps, section-cut, and quality metrics.

**Roadmap:** `PLAN_CAE_NUEVA_GENERACION.md` is the master plan (phases FASE 0-10, FASE 10 = own environmental module: pollutant transport, shallow water, turbulence, GIS data; "nothing happens outside
the DesignGraph"). The Engineering Hub work (job queue, versioned geometry, catalog) is numbered H0-H1d to
avoid clashing; it is infrastructure for that plan. The own FEM kernel comes before external solver adapters.

## Running the Application

**Backend (Flask, port 8080):**
```
python run.py
# or with env override:
FLASK_ENV=development python run.py
```

**Frontend dev server (Vite, port 3000):**
```
cd frontend
npm run dev
```

**Frontend production build** (output goes to `frontend/dist/`, served by Flask at `/step-view/`):
```
cd frontend
npm run build
```

**Job worker (required for solver runs):** solvers never run in the web process. Jobs live in the
`jobs` table (Postgres queue, `SELECT … FOR UPDATE SKIP LOCKED`) and are executed by:
```
python -m app.jobs.worker --queues default,solve
```
Progress flows worker → `NOTIFY job_events` → web listener (started in `run.py`) → socket.io
(`job_update` broadcast, plus wrapped events like `solver_progress` to their room).

**Geometry (Hub H1b):** `app/geometry/` — STEP files are stored content-addressed under `data/geometry/files/`;
the `geometry.import` job (queue `geometry`, needs pythonOCC → run the worker in the Docker image) fills
`geometry_entities` with one row per face/solid (TopExp index + signature). Re-import keeps entity UUIDs;
a new version (`parent_id`) links faces to the previous version by signature (`parent_entity_id`,
`match_kind`). The import also writes `geometry/<id>/view.glb` (H1c): uncompressed, one vertex block
per CAD face, vertex attribute `_FACE_ID` = 1-based face index (Three.js reads it as `_face_id`). Never
Draco-compress it (Draco reorders vertices). Frontend: **Geometría** mode → `components/Geometry/*` +
`stores/geometryStore.js` (picking/highlight via per-vertex colors). DB file URIs are relative to `DATA_DIR`. `occ_import`/`gmsh_bridge` must never be
imported at module level from web code.

**Geographic data + Mapa mode (FASE 10.5):** `app/geodata/` (no GDAL: pyproj, shapely, pyshp, tifffile, h5py/scipy for
NetCDF, Pillow). Table `geo_datasets` (migration `b5e7d9f1a3c6`), kinds coastline | bathymetry | zones | points | forcing;
source file content-addressed under `DATA_DIR/geodata/files/`, normalised data (lon/lat GeoJSON, npz, json) + bathymetry
preview PNG under `geodata/<id>/`; same sha + kind + import params → deduplicated. Readers (`readers.py`): GeoJSON
(legacy `crs` member), KML, zipped shapefile (.prj → CRS), GeoTIFF (geokeys, PixelIsArea/Point, no rotation), NetCDF-4
(h5py) / classic (scipy) with 1-D lon/lat axes, XYZ soundings, points CSV, forcing CSV = time series (seconds or ISO
dates) or tidal constants (`forcing.py`: η = Z0 + Σ A cos(ωt − g), no nodal corrections). Depth stored positive down;
`convention` auto picks elevation (GEBCO) when most values are negative. Vectors are reprojected to WGS84 on import;
grids keep their CRS and are sampled through pyproj (`DepthSampler`: priority list, bilinear / Delaunay, nearest only
for the last dataset). `crs.py`: `utm_epsg` (Norway/Svalbard), `LocalFrame` (UTM − origin rounded to 1 km).
`mesh2d.py`: water = drawn lon/lat polygon − land (islands → holes), Gmsh 2-D (Frontal-Delaunay, `NumThreads=1`) with
a background size field on a grid (PostView, no Python callback): min(h_max, √(g·d)·T/N, β·d/|∇d|, size + growth·r
around points), clamped, gradation-limited (|∇h| ≤ growth). Boundary ids `edge<i>` (part of drawn edge i left in the
water, kind open|river|coast per edge, label) and `coast` (land contact) — the "faces" of 2-D BCs. Node depth from the
bathymetry, zone index per triangle, stats. Cached by content key (`mesh_key`: spec + dataset sha + params +
`MESHER2D_VERSION` + gmsh version) in `DATA_DIR/geodata/meshes/<key>.npz`; job `geo.mesh2d` (queue default). API
`/api/geodata`: upload (multipart file, kind, crs, convention, time_unit), list/get/delete (409 if a study node uses
it), `/geojson`, `/preview.png`, `/series` (harmonics synthesised), `/depth`, `POST /mesh` (200 cached | 202 job),
`GET /mesh/<key>[?format=npz]`, `/utm`. Study: GEOMETRY `shape: 'domain_2d'` (domain, segments, segment_labels,
mesh, points, *_datasets, mesh_key) → `mesh_source: 'domain_2d'` solved by the shallow-water solver (FASE 10.3, below);
the hasher replaces dataset ids by sha256 + params (`domain_2d_identity`).
Frontend **Mapa** mode (TopBar chip `map`): `components/Map/` — `GeoDataList` (sidebar: upload, show/hide, use in the
domain, forcing chart), lazy `MapMode` = `MapView` (react-leaflet 4, OSM tiles, `VITE_MAP_TILES`/`VITE_MAP_ATTRIBUTION`
override; draw / drag / right-click remove / Alt+click insert vertex; edge colour by kind; mesh drawn on a canvas
layer, `MeshCanvasLayer`) + `DomainPanel` (edge kinds, points, mesh params, generate, stats, save to the study GEOMETRY
node); `stores/geoMapStore.js`, `utils/geoDomain.js` (+ tests). Hito `python validate_geodata.py [--server …]`: UTM round
trip 2e-14°, k0 = 0.9996, all readers vs the synthetic truth (1e-8), bay mesh area / hole / coast length exact, depth at
nodes 1e-11, min angle 37°, size / target median 0.93, wavelength criterion 2018 vs 2000 elements per λ, tide constants
recovered 2e-15, deterministic. Tests `tests/test_geodata.py`.

**Hub catalog (H1d):** the Hub (Catálogo mode; Design stays the default mode) renders cards from the `solver_catalog` table. Add or
edit tools in `app/catalog/seed_data.py`, then run `flask catalog seed` (idempotent upsert by slug;
`--prune` disables removed slugs). Run it once after `flask db upgrade` on a fresh database.

**Material catalog:** `app/design/services/material/seed_data.py` = 40 typical-value materials (steels, stainless,
cast irons, Al, Ti, Ni, Cu, Mg, polymers, elastomers, concrete, glass, alumina; mechanical E ν ρ σy σu σc elongation +
thermal k α cp, SI, ± std from a CV per category, `source_ref` per entry). `flask materials seed [--prune]` upserts by
`seed_key` (idempotent; run after `flask db upgrade`). `material_models` columns `category`, `source`
(seed|user|test|import|capp), `source_ref`, `seed_key` (migration `a1f3c5e7b9d2`). **Catalog rows are read-only**
(`is_locked`: PUT / DELETE / fit / tensile recalibration → 409); `POST /api/design/material/<id>/duplicate` makes an
editable user copy (UI "Duplicar para editar"). A fit sets `source = 'test'`. Assigning to a MATERIAL node also
copies k and α (used only by thermal studies; hashes unchanged) and drops a stale σy for brittle materials.
**Import:** `POST /api/design/material/import/preview|import` (multipart `file` .csv/.xlsx, `on_duplicate`
skip|update|new; `importer.py`: Spanish/English header aliases, unit in the header or guessed from the magnitude with a
note, `<prop> std` columns, per-row errors; name + E + ν required), `GET /import/template?format=csv|xlsx`; rows →
`source = 'import'`; catalog rows are never matched. UI `Material/MaterialImportDialog.jsx`. Needs `openpyxl`.
**CAPP:** `flask materials import-capp --url <cappdb> | --csv <COPY of materials>` [`--prune`] (`capp_import.py`): read-only
session, one SELECT on CAPP's `materials` (units GPa, g/cm³, MPa, %, µm/m·K); CAPP lacks E/ν/k/α/cp, so missing ones are
completed from the equivalent seed material (`match_seed`: code/name/grade first, then standard number; what came from
where in `calibration.capp` and `source_ref`); rows still without E/ν are reported, not imported. Rows: `source = 'capp'`,
`seed_key = 'capp:<code>'`, read-only like the seed catalog (edit in CAPP, import again).

**Docker:** `docker/geometry.Dockerfile` (micromamba + pythonocc-core 7.7.2 + Gmsh wheel) is the
image for workers and geometry tools; `docker compose` runs `worker-solve` and `worker-geometry`.
From Git Bash, prefix `docker run -e VAR=/path` with `MSYS_NO_PATHCONV=1`.

The Flask app serves the built SPA from `frontend/dist/` at `/step-view/`. In development, the Vite dev server proxies API calls to Flask on port 8080.

**Database**: PostgreSQL. Default URI: `postgresql://postgres:postgres@localhost:5432/caedb`. **Alembic is the only schema mechanism** — run `flask db upgrade` (startup only warns if the DB is behind head).
`flask db upgrade` builds an empty database (root `9f0e1d2c3b4a` creates the pre-Alembic tables; `downgrade base`
works too). `tests/test_migrations.py` checks upgrade head = models (no autogenerate diff) on a scratch DB: declare
every index/constraint a migration adds in the model too. `.env.local` overrides `DATABASE_URL`/`FLASK_ENV`, so
`DATABASE_URL=… flask db …` from the shell still targets `caedb`. SQLAlchemy is pinned `<2.1` (2.1 defaults `postgresql://` to psycopg 3).

**Environment**: Copy `.env.example` (in `frontend/`) or create `.env` / `.env.local` at the repo root. Key variables: `DATABASE_URL`, `FLASK_ENV`, `API_PORT`, `MAX_UPLOAD_SIZE_MB`, `CORS_ORIGINS`.

## Frontend Commands

```
cd frontend
npm run lint          # ESLint (0 warnings threshold)
npm run lint:fix      # auto-fix
npm run test          # Vitest
npm run test:coverage # coverage report
npm run format        # Prettier
npm run analyze       # bundle visualizer
```

## Architecture

### Backend (`app/`)

```
app/
  __init__.py             # Flask factory (create_app), registers blueprints + models
  extensions.py           # db, migrate, compress singletons
  models/                 # Core SQLAlchemy models (Part, STEPFileHeader, STEPEntity, etc.)
  cae/
    models/mesh.py        # CAEMesh + CAEField (PostgreSQL + JSONB)
    api/cae_routes.py     # REST: upload/list/get/delete meshes, field data, download
    api/ai_routes.py      # AI analysis endpoints
    api/mesh_from_step_routes.py  # STEP→FEA mesh generation trigger
    services/mesh_parser.py       # Parses VTK/INP/BDF/MSH/EXO/MED/XDMF/LS-DYNA via meshio + native parsers
    services/step_mesher.py       # STEP→mesh via GMSH (tetra/hexa/hybrid strategies)
  design/                 # FASE 1-3: Design Graph + FEM Solver
    models/
      graph.py            # DesignGraph, DesignNode, DesignEdge (SQLAlchemy)
      simulation.py       # SimulationRun (solver state, convergence log, results ref)
      material.py         # MaterialModel (E, nu, rho, model_type)
      physics.py          # PhysicsConfig (solver type, tolerance, adaptive_meshing flag)
      validation.py       # ExperimentalRecord, SimExperimentCorrelation
    services/
      graph_service.py    # DesignGraphService (CRUD, topological sort, validation, hash)
      fem/
        mesh.py           # FEMMesh (nodes, elements, node_sets); generate_cantilever()
        elements.py       # T4 stiffness matrix, B matrix, von Mises stress
        constitutive.py   # LinearElasticIsotropic, Fourier, stubs for FASE 2+
        assembler.py      # assemble K (COO→CSR), F, apply_bcs (penalty method)
        solver.py         # FEMSolverDispatcher (direct spsolve, CG-ILU, tier enforcement)
        nonlinear.py      # NewtonRaphson (NR iteration for material non-linearity)
        kernel.py         # FEMKernel (orchestrates mesh→assembly→solve→postprocess→HDF5)
      traceability/
        hasher.py         # SHA-256 graph/simulation hashing for reproducibility
    api/
      graph_routes.py     # POST/GET/PUT/DELETE graph/nodes/edges; validate; import
      solver_routes.py    # POST /<graph_id>/run (async), /test/cantilever (validation)
  step_view_pro/
    __init__.py           # register_step_view_blueprints() — 8 blueprints at /api/step-view/*
    backend/api/          # viewer, upload, files, geometry, measurement, export, comparison,
                          # performance, markup routes
    backend/step_processor.py     # STEP parsing pipeline
    backend/geometry_processor.py # Geometry extraction → GLB via trimesh
    backend/step_to_glb_converter.py
    backend/cache_manager.py      # In-process mesh cache (capacity 8, keyed by path+mtime)
config/config.py          # DevelopmentConfig / ProductionConfig / TestingConfig
              # DESIGN_DATA_DIR, SOLVER_DATA_DIR, TIER_LIMITS, SOLVER_* params
```

**Key backend patterns:**
- Each `app/cae/api/` and `app/step_view_pro/backend/api/` file exports a Flask `Blueprint` named `bp`.
- `cae_routes.py` has a per-process in-memory mesh cache (`_mesh_cache`, capacity 8) keyed by `(file_path, mtime)` to avoid re-parsing on every GET.
- STEP geometry is converted to GLB via `trimesh`; full pythonocc-core support requires `conda install -c conda-forge pythonocc-core=7.7.2` (not available via pip).
- LS-DYNA multi-file assemblies are uploaded as ZIP; the backend extracts them, identifies the master `.k`/`.key` file via `*INCLUDE` analysis, then parses normally.
- GMSH mesh generation is protected by a process-level `threading.Lock()` (`_gmsh_lock` in `step_mesher.py`) because GMSH is not thread-safe.

### Frontend (`frontend/src/`)

```
src/
  App.jsx              # Root: appMode (designStore) design|results|geometry|map|step|cae|hub, drawers
  main.jsx
  components/
    DesignGraph/
      GraphEditor.jsx  # ReactFlow canvas with drag-drop nodes, connections (FASE 1)
      GraphProjectList.jsx  # Sidebar: list design graphs, create new
      NodePanel.jsx    # Right drawer: edit selected node properties
      EdgePanel.jsx    # Right drawer: edit selected edge properties
      EdgeTypeDialog.jsx  # Select semantic type when connecting nodes
      ConceptToolbar.jsx  # Draggable node type palette
      DesignNodeComponent.jsx  # Custom ReactFlow node renderer (color by type)
      DesignEdgeComponent.jsx  # Custom ReactFlow edge renderer
      ValidationOverlay.jsx  # Graph completeness errors + warnings
    Solver/
      SolverPanel.jsx  # FEM solver config + launcher; toggle: graph mode | cantilever test
      ConvergenceMonitor.jsx  # Recharts: residual log10 vs iteration
    CAEViewer.jsx      # VTK.js-based FEA mesh viewer (field coloring, animation, section cut)
    StepViewer3D.jsx   # Three.js/R3F-based STEP GLB viewer (measurement picking, section cut, markup)
    CAEFileList.jsx    # Left sidebar for CAE mode
    FileList.jsx       # Left sidebar for STEP mode
    MeasurementTools.jsx
    SectionCutPanel.jsx
    MarkupPanel.jsx    # 2D SVG markup overlay
    MeshFromStepDialog.jsx  # Triggers STEP→FEA mesh generation
    ...
  stores/
    designStore.js     # Zustand: THE study store (plan §9.3) = graph slice (CRUD, selection, validation)
    design/runSlice.js        # + run slice: simulation launch, WebSocket streaming (ex solverStore)
    design/workspaceSlice.js  # + workspace slice: appMode, solver panel, history, preflight (ex workspaceStore)
  utils/               # colormap, romPack (ROM surface pack decoder)
```

**Key frontend patterns:**
- **Single study store** (`stores/designStore.js`, plan §9.3): graph + run + workspace slices in one Zustand store.
  `appMode`, the solver context panel, the history dialog and the preflight live there so TopBar actions can drive
  other modes. Opening another study (`loadGraph` with a different id, deleting the active one) calls `_leaveStudy`:
  run state reset, socket listeners off + `leave_run`, preflight/history cleared; socket handlers also check
  `activeRunId`, so a late event of an old run never lands. The graph's `error`/`clearError` and the run's
  `runError`/`clearRunError` are separate. **Subscribe with selectors**: `useDesignStore(s => s.x)` or
  `useStudy('a', 'b')` (shallow) — never `useDesignStore()` whole, run progress would re-render the graph editor.
  Tool stores (topology, ROM, uncertainty, validation, results, material, geometry, hub, jobs) stay separate.
  The STEP-viewer panels are still local state in `App.jsx`. `caeMode` switches between `CAEViewer` (vtk.js) and `StepViewer3D` (Three.js/R3F).
- `CAEViewer.jsx` uses `@kitware/vtk.js` directly (not R3F) — requires `import '@kitware/vtk.js/Rendering/Profiles/Geometry'` as the first VTK import to register rendering classes.
- `StepViewer3D.jsx` uses `@react-three/fiber` + `three`. STEP files are served as Draco-compressed GLB from `/api/step-view/geometry/<header_id>/glb`. The Draco decoder WASM files live in `public/draco/` and `dist/draco/`.
- State management: Zustand stores (`designStore` = the study, per-tool stores) + local `useState`
  in `App.jsx` for the STEP-viewer panels. Draco decoder path is set in `StepViewer3D.jsx` (`/step-view/draco/`).
- Lint: ESLint 9 flat config `frontend/eslint.config.js` (R3F props are allow-listed in `react/no-unknown-property`).
- API calls use `axios` with relative URLs (e.g., `/api/cae/meshes`).

### API Routes Summary

| Prefix | Module | Purpose |
|--------|--------|---------|
| `/api/jobs` | `app/jobs/api.py` | Job list/get/log/cancel/stats; POST only for `dummy` |
| `/api/catalog` | `app/catalog/api.py` | Hub tool catalog (`solver_catalog`) + filter facets |
| `/api/geodata` | `app/geodata/api.py` | Geographic datasets, 2-D water-domain mesh (FASE 10.5) |
| `/api/geometry` | `app/geometry/api.py` | Versioned STEP upload → `geometry.import` job (OCC worker); entities, versions, remap |
| `/api/auth` | `app/auth/api.py` | Login/logout/me, projects (`AUTH_REQUIRED` env gates `/api/*`, default off) |
| `/api/design/graph` | `graph_routes.py` | Design graph CRUD, validation, topological sort |
| `/api/design/validation` | `validation_routes.py` | Experiments, correlation, recalibration (FASE 8) |
| `/api/design/solver` | `solver_routes.py` | Launch FEM simulations (async), stream progress, results, `/surface`, `/preflight` |
| `/api/design/env` | `env_routes.py` | Outfall scenario ROM, exceedance Monte Carlo, field data, calibration (FASE 10.7) |
| `/api/design/post` | `post_routes.py` | Hot spots, run comparison, dashboard, history, HTML report (FASE 11.2) |
| `/api/design/explore` | `explore_routes.py` | DOE, sensitivities, sizing / shape / Pareto optimization, promotion (FASE 11.3) |
| `/api/design/frame` | `frame_routes.py` | Frames: section catalog / properties, «paso a sólido» (FASE 11.9) |
| `/api/design/templates` | `template_routes.py` | Study templates, face mapping, batches (FASE 11.10) |
| `/api/design/twin` | `twin_routes.py` | Scans, deviation, as-built / compensated versions, shape compensation (FASE 11.6) |
| `/api/cae` | `cae_routes.py` | Mesh CRUD, field data, download |
| `/api/cae` | `ai_routes.py` | AI analysis |
| `/api/cae` | `mesh_from_step_routes.py` | STEP→mesh trigger |
| `/api/step-view` | `viewer_routes.py` | STEP file listing, GLB serving |
| `/api/step-view/upload` | `upload_routes.py` | STEP file upload + parsing |
| `/api/step-view/geometry` | `geometry_routes.py` | Geometry queries |
| `/api/step-view/measurement` | `measurement_routes.py` | Measurement storage |
| `/api/step-view/export` | `export_routes.py` | Export |
| `/api/step-view/comparison` | `comparison_routes.py` | File comparison |
| `/api/step-view/performance` | `performance_routes.py` | Perf metrics |
| `/api/step-view/markup` | `markup_routes.py` | Markup/annotations |

## FEM Solver (FASE 2+)

**Mesh & Elements:**
- `FEMMesh(nodes, elements, node_sets, face_sets)`: element type inferred from columns (4 → T4, 10 → T10).
  Elements are canonicalized on construction (positive orientation; T10 mids in VTK order
  4:(0,1) 5:(1,2) 6:(0,2) 7:(0,3) 8:(1,3) 9:(2,3); Gmsh tet10 swaps 8/9 → `GMSH_TET10_TO_INTERNAL`).
  `face_sets` = boundary triangles (T4: 3 nodes, T10: 6) and also create matching `node_sets`.
- `tet_batch.py`: vectorized T4/T10 kernels (stiffness, volumes, Gauss-point strains, consistent
  surface/body loads, outward-normal orientation). T10 nodal stress = Gauss-point extrapolation (vertex
  Jacobians of curved elements may be negative, never evaluate there).
- `T4` locks in bending (−58 % at L/h=20). **T10 is the default** for CAD geometry.

**CAD meshing (`cad_mesh.py`):** `mesh_geometry(geometry_id, mesh_size_mm, order)` meshes the stored BREP
with Gmsh, maps Gmsh surfaces to persistent CAD faces through the H1a bridge (DB signatures, no pythonOCC),
converts mm → m and caches the result in `DATA_DIR/meshes/<geometry_id>/<key>.npz` (key includes Gmsh
version and `MESHER_VERSION`; bump it when options change). `NumThreads=1` (multithreaded Gmsh is not
deterministic). Mesh options per order in `MESH_OPTS`. `estimate_size()` is only an estimate (observed
−25 %…+140 %); exact size once cached. **Repair loop** (`mesh_brep`, DB-free, `MESHER_VERSION 6`, helpers in
`fem/mesh_repair.py`): rounds in fresh Gmsh sessions (a failed 3-D pass corrupts the session), HXT first
(`ALGORITHMS_3D` 10, 1, 4; deterministic with 1 thread), no Gmsh healing. After the 2-D pass: (a) triangle-triangle
intersections (grid-hashed Möller–Trumbore) → local size h/2 … h/8 (Distance + Threshold) on the curves the
colliding faces share, while per-face Constant curvature fields replace MeshSizeFromCurvature (lowering MeshSizeMin
globally refined every fillet: 14.7 GB on "tapa"); a pair still colliding after 2 refinements → `setCompound`
(absorbed faces get no face set; a BC/LOAD on one → clear error in the kernel); 3-D errors naming two surfaces →
compound too, other 3-D errors → next algorithm. (b) `surface_fidelity`: a face whose triangle centroids are
> h/2 from the CAD surface (or area × 2) → MeshAdapt on that face (bad B-spline pcurves: Frontal/Delaunay spanned a
90° arc on "Cuerpo", +0.7 % volume); still unfaithful → CADMeshError naming the faces. Cap
`MAX_SURFACE_TRIANGLES` 400K. T10: only invalid elements (det J ≤ 0 at 4 Gauss + 14 degree-5 points; almost all
tets with 4 boundary corners) get straight mids (`straighten_invalid_t10`), not the whole mesh. Report `repair`
{rounds, local_size_curves, meshadapt_faces, compounds}, `straightened_t10`, `quality` (min dihedral, mean ratio)
→ run summary `mesh` → Results rows «Calidad / Reparación de malla». CAE-mode STEP→mesh tetra
(`step_mesher._mesh_tetra_unified`) uses the same loop. Hito `python validate_cad_mesh.py [--part …]` (example
BREPs in `data/face_bridge_spike/`): 6/7 parts mesh (before 4, all straight T10), volume −0.03…+0.02 %, deterministic;
"tapa entredos" is reported (faces 20/34 coincide with cylinder 63: a double sheet in the B-rep — OCC fuse /
removeAllDuplicates / healShapes do not fix it). **Wall-thickness limit** (`mesh_repair.surface_thickness`, `cad_mesh.thin_wall_sizes`): after the first 2-D pass,
rays from every triangle centroid along the inward normal give each face its wall thickness (q25 of the rays, up to
layers·h; hits on the same CAD face — chord sagitta on concave faces — and grazing hits n_out·d ≤ 0.3 — corners — are
ignored; inward from the mesh winding, faces oriented by shared-edge directions + signed volume: Gmsh's oriented
boundary signs do not follow the winding and isInside votes took 170 s). Faces coarser than t/layers (T10 2, T4 3;
floor h/8) get a Constant size field and the part is re-meshed; budget `THIN_BUDGET` 3 × the uniform tet count, else
all wall sizes are scaled by one factor (report `thickness` {faces, min_thickness, min_size, layers_min, scale,
budget_limited, estimated_tets, thin_faces}). Hito (`--no-thin` = reference): tets ×1.4–1.8 (árbol unchanged), walls
1.4–2.0 layers (Cuerpo 3.8 mm walls at h 9.7: 0.4 → 1.4 layers; impeller 1.6 mm blades 1.5 layers), measurement 1–6 s.
Slivers: see the 11.7 block below. Tests `tests/test_cad_mesh.py`.

**Next-generation mesh (FASE 11.7, `MESHER_VERSION 8`):**
- **Sliver removal** (`fem/sliver.py`, DB-free, after the T10 straightening in `cad_mesh._attempt`, every CAD / CAE
  tetra mesh): tets with min dihedral < 10° are candidates; 2-3 flips, **edge removal** (interior edge with a closed
  ring of 3…7 tets → best fan triangulation of the ring), relocation of interior corner nodes (batched pattern search);
  each accepted only when the local **min dihedral** grows ≥ 0.25° and no new T10 is invalid (a mean-ratio criterion
  made the count worse: 418 → 433; Gmsh Relocate3D 418 → 403, Netgen 652). Boundary nodes / faces never change (face
  sets identical, new edges straight, orphan mids dropped); memo of failed flips per (key, tets), cleared on
  relocation; `np.cross` replaced by explicit products (5× faster on the tiny arrays). Report `slivers` {before,
  after (lt_5, lt_10, min_deg), flips_23, edge_removals, relocated, seconds}; `narrow_faces` [{face, width_m (2A/P),
  needles}] = CAD faces narrower than h meshed with needle triangles (what is left stands on those, or is a cap on a CAD
  edge between two almost coplanar faces: not removable without moving the edge). Example parts, < 5°: Cuerpo
  418 → 178 (24 s on 82K tets; 105 left on needles of 0.26 mm × 500 mm strips #119/#43/#118), Cuerpo con soporte
  429 → 184, Pedestal 350 → 277 (0.003 mm face #253), Pedestalx 85 → 41, impeller 4 → 0, árbol 5 → 0.
- **Feature size templates** (`fem/mesh_templates.py`, inside the Gmsh session): hole = concave cylinder (centre of
  curvature outside the solid, `isInside`) spanning ≥ 180° → 2πr / `hole_per_360`; fillet = cylinder / torus spanning
  ≤ 100° → r·π/2 / `fillet_per_90`; chamfer = plane / cone with 2·area / perimeter < h (chamfers, shaft shoulders —
  annulus = R − r —, strips) → width / `chamfer_across`. Defaults T4 3 / 16 / 2, T10 2 / 12 / 1; 0 = off; clamped to
  [h/8, h]; Constant fields per face combined with curvature and wall thickness (smallest wins; global curvature
  stays on when there is no repair plan). B-spline blends are not classified. Report `templates` {hole, fillet,
  chamfer, refined, min_size, faces}.
- **Assemblies meshed solid by solid** (`cad_mesh._parts` / `mesh_geometry`): one batch item per solid
  (`_isolate_solid` removes the other Gmsh volumes; bridge on that solid's faces), own repair loop, size
  (`solid_sizes` {index: mm}) and cache entry (key + solid index + templates) → changing one size re-meshes one solid;
  every failing solid reported at once; `_merge_parts` (global face numbers kept) → report `solids` [{solid,
  mesh_size, n_elements, cache_hit, …}] + aggregated repair / slivers / quality. `estimate_size` per solid size.
- Spec `mesh_params.templates` (normalised counts, hashed) / `solid_sizes`; `cad_mesh.mesh_options(p)` passes them
  at every call site (kernel, sizing, export / assembly / post `is_cached`). Graph GEOMETRY `mesh_templates`,
  `mesh_fillet_per_90`, `mesh_hole_per_360`, `mesh_chamfer_across`, `solid_mesh_sizes` [{solid, mesh_size_mm}]
  (`graph_to_solver_spec._mesh_options`; schema; not exploration parameters). UI `CadGeometryFields.jsx`
  (`MeshTemplateFields`, `SolidSizeFields` when the geometry has > 1 solid), Results rows «Eliminación de slivers /
  Plantillas por rasgo / Caras estrechas / Mallado por sólido» (`meshNgRows`). Tests `tests/test_mesh_ng.py`,
  `MeshNg.test.jsx`.
- Hito `python validate_mesh_ng.py [--quick] [--server …] [--server-only]` (~4 min): jiggled cube T4 / T10 tets < 10°
  22 → 0, volume 3e-16, boundary identical, deterministic; jiggled T10 cantilever 122 → 0, deflection −0.81 / −0.82 %
  vs Timoshenko (unchanged); CAD plate 200 × 100 × 10 mm with a Ø 20 hole, h 10: peak σ vs a uniform h 2 mesh −8.5 %
  without templates → +1.35 % with 48 per turn, 7.9K tets vs 109K (Heywood is +1.6 % off that reference: 3-D plate);
  two stacked blocks at 5 / 2.5 mm, one size changed → only that solid re-meshed, same sizes → all from the cache and
  identical, auto-tied = one block −0.16 %; server: GEOMETRY node 201 / out-of-range count 422 on its field.
  `validate_cad_mesh.py` prints the sliver line per part. Not done: boundary sliver repair (surface edge flips /
  virtual topology for narrow faces), parallel meshing of the solids, hexahedra. Shells: next block.

**Shells (FASE 11.7, `fem/shell.py` + `fem/shell_run.py`):** flat **MITC3** triangle, 6 DOF per node (u v w θx θy θz),
DB-free. Per triangle a local frame (e1 = edge 1→2, e3 = normal): CST membrane, Reissner–Mindlin bending (β = (θy', −θx'),
constant curvature), transverse shear **MITC3** (Lee & Bathe 2004: covariant shear tied at the edge mid-points, c =
(e_r^C − e_s^C) − e_r^A + e_s^B, 3-point rule), drilling = penalty `DRILL` 1e-3·G t A on θz' − ω (ω = membrane rotation)
at each node — a plain spring on θz' was not rigid-body invariant. Stresses N, M in the element frame (e1 = first edge:
rotate before comparing components), σvM = max of the two faces (N/t ∓ 6M/t²), nodal = area average. Loads: pressure
along −e3 (on the plate −z; on the cylinder towards the axis), gravity ρ t A g / 3, body force, force / moment on a node
set split by **tributary edge length** (consistent line load; equal shares were not), at a point = nearest node. Direct
sparse solve; nodes outside the triangles are fixed. Parametric meshes `plate(L, B, nx, ny)` (sets x0 x1 y0 y1 all
center) and `cylinder(R, L, φ0, φ1, nφ, nl)` (x = R sin φ, z = R cos φ, axis y; sets phi0 phi1 y0 y1; normal outward),
alternating diagonals. Kernel: `mesh_source 'shell'` → `shell_run.run` before any 3-D meshing; spec `shell` {shape
plate|cylinder | inline nodes/tris/node_sets, thickness m, dims, divisions}; BCs `shell_dofs` (0..5) or `dofs`, target
`node_set` / `face_set` = an edge; summary element_type MITC3, n_dof 6N, `shell` {thickness_m, area_m2, mass_kg,
max_rotation_rad, max_membrane_N_m, max_moment_N, applied_force_N, reaction_N, edges, points}; fields displacement,
σvM nodal / per element, extra rot [mrad], nmem [N/mm], mbend [N·mm/mm]; `SHELL_KERNEL_VERSION` hashed
(`canonical_inputs` adds `shell_kernel`). Sizing exact. `RunData.volume_m3` = area × thickness (mass / dashboard /
exploration). Matrix: run only, linear isotropic structural static, no connections / dynamics (`shell_unsupported` for
topology / ROM / uncertainty / adaptive / export / compensation). Graph: GEOMETRY `shape: 'shell_plate' |
'shell_cylinder'` (`length_mm`, `width_mm` | `radius_mm`, `angle_deg`; `thickness_mm` = the gauge, an exploration
parameter; `n_div`, `n_div_y`), BC `shell_support` clamped | hinged | symmetry_x/y/z | diaphragm_x/y/z (fixed = clamped,
pinned = hinged) + `face_set` edge, LOAD force on an edge (`face_set`, default x1) or `at_point` + x, y, z mm, pressure
on the whole shell, gravity (`_shell_geometry`, `_shell_bc`, `ctx['shell']`). UI `DesignGraph/ShellFields.jsx`
(`ShellGeometryFields`, `ShellSupportFields`, `ShellLoadFields`, `useShellShape`), Results rows «Lámina MITC3 / Esfuerzos
de lámina / Fuerza puntual» (`shellRows`). Hito `python validate_shells.py [--quick] [--server] [--keep]` (~30 s):
membrane and pure-bending patch tests on a ±30 % distorted mesh exact (1e-14 / 7e-11, anticlastic −νκ); Kirchhoff plate
a/t 1000 at n 64: simply supported −0.11 %, clamped −0.25 % (orders 2.1 / 2.5), no shear locking (a/t 1000 = 10 000 to
1e-6); Scordelis–Lo 0.989 at 32 × 32 (monotone); pinched cylinder 0.996 at 64 × 64 (5.8 s); deflection ∝ t⁻³, mass =
ρAt; server (app in process + worker): graph Scordelis–Lo study through the queue = local bit for bit, thickness listed
as an exploration parameter, topology → 422. Tests `tests/test_shell.py`, `ShellFields.test.jsx`.
**CAD mid-surface** (`fem/midsurface.py`, DB-free, caller holds `_gmsh_lock`): the user picks the CAD faces of **one
side** of the wall; Gmsh meshes the whole solid in 2-D (reference faces share their boundary nodes with the side faces;
assemblies: `isolate` keeps that solid), reference triangles oriented outward (`_face_orientation`), thickness per
triangle by a ray along −n_out (`_ray_hits` on **all** the solid's triangles, then the reference subset; < 50 % hits →
MidSurfaceError) unless given, nodes moved by −t/2 along the area-weighted normal, triangles wound with the normal
towards the reference side (positive pressure pushes on that side into the wall). Node sets `F_<i>` = every CAD face
touching the patch (side faces = the edges: supports / edge loads go there as on a solid). Spec `shell` {shape
midsurface, faces, mesh_size (model units), thickness m | None} + `geometry_id` → `shell_run._midsurface` (cache
`DATA_DIR/meshes/<geo>/shell_<key>.npz`, key = digest, sha256, faces, h, t, gmsh, `MIDSURFACE_VERSION`); per-triangle
thickness everywhere (mass = Σ A t, summary `shell.volume_m3`, thickness min / median / max). **Shell–solid coupling**
(`fem/shell_solid.py`): the **other solids** of the geometry are meshed with tets (`mesh_geometry(only_solids=…)`,
`mesh_params`) and tied automatically: solid boundary nodes (T10 mids too) within ½ t_local (1 + 2 %) of the shell's
boundary polyline → u_s = Σ w_k(u_k + θ_k × (x_s − p)), w linear along the segment, p = the edge point (a lever
x_s − x_k along the edge put drilling moments on the end nodes: patch test 3 % off); elimination z = Tq, Kq = TᵀKT,
supported solid DOFs keep their support, no interface → error. BC / load names (str or list) go to the part that has
them (shell sets win; several → union `@a+b`); gravity on both; moments only on shell edges. Results: nodes = solid +
shell (`shell.node_offset`), surface = solid boundary + shell triangles, element_type `MITC3 + T10`, reactions only at
prescribed DOFs, `shell.coupling` {solid_nodes, solid_n_elements, solid_volume_m3}; inline `shell.solid` {nodes,
elements, face_sets} for tests. `SHELL_KERNEL_VERSION` 2; hasher: geometry identity + `midsurface`; sizing None (known
once meshed). Graph: CAD GEOMETRY + `shell_face_ids` (entity ids of the reference side) + optional `thickness_mm`
(empty = measured), `mesh_size_mm` → `_cad_shell`; shell BC / LOAD on CAD faces via `entity_ids` (`_faces`). UI
`CadShellFields` (switch «Modelar como lámina», FaceSelector, thickness) in `CadGeometryFields`, `useShellShape` →
'shell_cad' (support kind without edge selector, load faces from the FaceSelector), Results rows «Superficie media /
Acoplamiento lámina–sólido». Hito sections 7–8 of `validate_shells.py`: plate 200 × 40 × 4 mid-surface at z 2 mm,
thickness measured 4.0000, cantilever +0.01 % vs T10 (21.5K tets); tube Ø100 × 3 internal pressure (R 48.505, t
2.995 measured on a 6 mm faceted mesh) u −0.73 %, σvM +0.89 % vs membrane theory; coupling patch test (ν = 0) exact
6e-10 / σ 2e-11; CAD block (T10, 2.5K tets) + 4 mm plate as shell (616 triangles), 61 coupled nodes: tip −0.19 % vs
the fused part all T10 (34K tets), 4 s, repeated from the cache bit for bit.
**MITC6** (`fem/shell6.py`, DB-free; spec `shell.element` 'MITC6', absent / MITC3 = the old path, hashes unchanged):
continuum-degenerated curved 6-node triangle (corners 0 1 2, mids 3 (0-1) 4 (1-2) 5 (2-0)), u = Σh u + ζt/2 Σh θ × V;
**directors per (element, node)** = averaged normals of the elements within `FOLD_DEG` 20° (folds / junctions keep one
director per wall); covariant strains → local Cartesian frame, plane-stress D + κ G shear, 7 × 2 points; transverse
shear = MITC6a assumed field (Nédélec 2nd-order, 8 terms, tied tangentially at 2 Gauss points per edge + both
components at the centroid, tying matrix inverted once); drilling penalty `DRILL` G t on (θ·e3 − ω)² (rigid motions
exact). `shell.assemble / loads / stresses / edge_weights` dispatch on 6 columns (edge weights L/6, 2L/3, L/6;
pressure / gravity consistent on the curved surface); `plate` / `cylinder(order=2)` (mids on the cylinder); drawn as 4
sub-triangles (`draw_triangles`), σvM nodal from the 6 node values (`vm_nodal`). Graph GEOMETRY `shell_element`
MITC3 | MITC6 (schema enum; plate, cylinder and CAD mid-surface), UI `ShellElementSelect`, summary `shell.element`.
**Wall junctions** (`midsurface.build`, DB-free, `MIDSURFACE_VERSION` 2, T6 with `order=2`): walls = connected
reference triangles across edges turning < `WALL_DEG` 30°, each offset by its own t/2; thickness rays > `OUTLIER` 2 × the
CAD face median → the median (rays from an outer face cross into the other leg of an L). A wall's boundary node within
0.55 (t_V + t_W) of another wall's mid-plane moves inside its own tangent plane onto that plane, along a direction across
the wall's end (|d·n_boundary| > 0.5: extend or trim; edge normals of the true boundary edges — one element's centroid
moved a free-edge mid node 4 mm); **trims are spread over `TRIM_BAND` 3 × their length** (a 2 mm trim folded 1.25 mm
elements: −7.5 %); coincident nodes merged (1e-3 h), the rest **tied** to the other wall's surface (node MPC u, θ =
interpolation of the V element, `ties` {nodes, masters, weights}). `shell.tie_matrix` eliminates them (chains by
repeated products, cycle → ShellError; Kq = TᵀKT, tie forces internal), composed with the shell–solid coupling
(`shell_solid.compose_ties`); inline spec `shell.ties`; cached with the mid-surface. Report `midsurface.junction` {walls,
moved, merged, tied, max_extension_m}, `thickness_outliers` → Results row «Uniones entre paredes». Hito sections 9–10:
MITC6 6 rigid modes, patch tests on a ±30 % distorted mesh 8.5e-14 / 1.7e-10, Kirchhoff a/t 1000 n 32 simply supported
+0.04 % / clamped +0.07 %, Scordelis–Lo n 4 / 8 / 16 0.747 / 0.974 / 0.995 (MITC3 with the same nodes 0.870 / 0.960 /
0.989), pinched cylinder n 32 1.0187 of 1.8248e-5 = 1.0026 of the shear-deformable 1.8541e-5; CAD T beam 200 mm (plate +
rib 3 mm) and L angle 40 × 40 × 4 in cantilever vs the all-T10 part (76K / 41K tets), deflection conjugate to the load (Σ
F·u / P — a mean of tip nodes depends on how the mesh shares the load): plate below + one rib side (2 walls, 158 tied)
MITC3 −1.00 % / MITC6 −0.61 %, plate above (3 walls, gap under the rib closed, 483 merged) −0.86 / −0.49 %, L outer faces
(trim) +2.54 / +3.16 %, inner (extension) +2.10 / +2.75 % (a structured L shell with matching legs: +2.6 %: idealisation
of a t/b 0.1 angle). Tests `tests/test_shell6.py`. Not done: MITC6 in shell–solid coupling of curved edges beyond the
chord, shells in dynamics / export, non-linear shells, offsets / composites, walls meeting at < 30° (one wall).

**Geometric parameters / RBF mesh morphing (`fem/morph.py`):** change the geometry without re-meshing. GEOMETRY node
`morphs` [{label, kind normal|translate, entity_ids (CAD) | face_set (parametric beam), dx dy dz, amount_mm}] +
optional `morph_anchor_ids` / `morph_anchors` → `spec['morph']` {handles [{label, kind, face_set, direction, amount m}],
anchors} (`graph_to_solver_spec._morph`; UI `DesignGraph/MorphFields.jsx`, CAD beams and parametric beams). `normal`:
offset along the outward normal, **positive adds material** (a face moves out, a hole shrinks); `translate`: rigid
shift of the faces. Per handle: its nodes prescribed, its anchors (default: face sets sharing no node with it) zero,
**other handles free** (so two parameters superpose exactly on affine changes); interior + free boundary = cubic
polyharmonic RBF r³ with a linear tail (reproduces linear fields → stretching/thickening a beam is an exact affine map,
1e-16), ≤ `MAX_CENTERS` 2500 voxel-subsampled corner nodes, distances by GEMM, then exact values on handles/anchors.
Normal offset per node: least squares of n_k·d = 1 over the handle faces through it and n_f·d = 0 over the other
non-tangent faces (edge nodes slide along adjacent faces: a hole's rim stays on the plate face); T10 faces use the
quadratic triangle normals (flat chord normals tilt by O(h/R) and lifted the plate face: +1.9 % volume). Fields are
linear in the amounts (`unit_fields`). Corner volume ratio ≤ 0.02 → `MorphError`; T10 mids that fold are straightened.
Kernel: `_build_mesh` applies `spec['morph']` after any mesh source (run, topology, adaptive inherit it); handles at 0
stay in the spec for the ROM, are skipped by the kernel and dropped by the hasher (`canonical_inputs`: hash unchanged;
`label` is not hashed). Summary `mesh.morph` {labels, amounts_m, volume_change, min/max_volume_ratio, quality} →
Results row «Morphing». **ROM** with geometric parameters: see FASE 5. Hito `python validate_morph.py [--quick]`
(~4 min): beam L/h morph = direct mesh 1e-4 (different discretizations), Timoshenko −0.6 %; plate hole r 20 → 15 /
25 / 30 mm peak σvM −0.84 / −0.05 / −0.16 % vs a 2.5 mm reference (direct 6 mm mesh −2.9 / −0.5 / −1.5 %: the morph
keeps the elements around the hole), volume 1e-6; geometric ROM (E, L, h) validation 1e-4, 0.9 ms. CAD part
(árbol, 29K nodes, cylinder face ±0.5 mm): 2.5 s. Tests `tests/test_morph.py`. Not done: morphing in level-set
topology, sliding of free curved faces (they deform with the RBF). CAD write-back of the morphed shape: below.

**Extended morphing (FASE 11.5, `fem/morph.py`):** two more handle kinds and constraints, all **linear in the
amounts** (ROM / exploration keep working: unit fields superpose).
- `ffd` = free-form deformation (Bernstein volume): `box` [[lo], [hi]] m (None = mesh box + 0.1 %), `degree` l |
  [l, m, n] ≤ 6, `moves` [{index [i, j, k], direction}] per unit amount; no RBF. Nodes outside the box stay, so with a
  partial box only interior control points may move (else MorphError). Degree 1 reproduces affine maps exactly.
- `curve` = feature curve: the nodes of `face_set` within `radius` of the polyline `points` move along `direction`
  (none = face normal) by w(s)·(1 − ρ²)³ (`weights` per point); the rest of those faces stay; RBF for the interior.
- `constraints` [{kind hole | flat | straight | rigid, face_set, label}] (`feature`, `project_feature`): after the
  first-pass field the feature nodes take the closest motion that keeps the feature **to first order** — rigid =
  best small rigid motion; hole = rigid motion across the axis (axis = null direction of Σnnᵀ) + any motion along it
  (radius kept, the hole may lengthen); flat = normal component affine; straight = best affine map — as **area-weighted**
  least squares (node sums picked up a spurious tilt from the non-uniform sampling: hole radius 1e-5 → 5e-13
  relative); constraints sharing nodes are cycled (alternating projections, ≤ `MAX_SWEEPS`, `feature_sweeps` /
  `feature_conflict` in the report). The correction is spread by a second RBF (`_constrained`; zero on the handle, the
  anchors and the faces touching no feature). Priority handle > anchors > bodies > contact faces > features. A face
  that is both a handle and a constraint → error.
- `keep_clearances` (+ `clearance_tol`, default the auto-tie tolerance): assemblies — auto anchors only on the moved
  bodies; breadth-first over touching bodies, a body resting on a moved one follows its contact motion **rigidly**
  (stack-up), a body with an anchor face deforms with its contact face following, unreached bodies stay. Without it, a
  moved face coincident with another body's anchored face → MorphError (that RBF system was singular: inverted elements
  ×1e14 before).
- `apply` reports `constraints` = measured deviations on the morphed mesh (`measure_features`: hole radius change per
  node with the axis refitted, flatness, affine / rigid residual, max gap change). Joints follow the morph
  (`follow_points`, kernel after `_build_mesh`): coupling `point`, weld `points`, solid-bolt `point` get the mesh
  displacement at their location (`post.compare.locate`, clipped barycentric); summary `mesh.morph.followed_points`.
  `FEM_KERNEL_VERSION` 6 (studies with explicit joint points and a morph change).
- Graph GEOMETRY: morph kinds `ffd` (`box_x0..box_z1` mm — all six or none, `ffd_degree`, `ffd_points` [{i, j, k, dx,
  dy, dz}]), `curve` (`curve_points` [{x, y, z}] mm, `radius_mm`, dx/dy/dz optional, faces); `morph_constraints`
  [{label, kind, entity_ids | face_set}], `morph_keep_clearances`, `morph_clearance_tol_mm` (schema; the tolerance is
  not an exploration parameter). UI `MorphFields.jsx` (`FFDFields`, `MorphConstraints`), Results rows «Agujero /
  Planitud / Rectitud / Forma rígida / Holguras / Uniones que siguen al morph» (`morphConstraintRow`). Tests
  `tests/test_morph_features.py`, `MorphFields.test.jsx`.
- Hito `python validate_morph_features.py [--server …] [--server-only] [--keep]` (~7 min, ROM 4 min): FFD degree 1 =
  affine 2e-17, beam 500 → 600 mm by FFD = translate 3e-10 = direct mesh −1.4e-5, local bump zero outside its box and
  linear; bead profile exact at the face nodes, volume under the face vs ∫ profile −1.9e-4 / −1.1e-5 / −6.3e-7 (8 / 16
  / 32 elements across the band: order 4); plate with a hole stretched 25 %: radius change 2.6e-10 m with the
  constraint (ellipse without), peak σvM −1.12 % vs a 2.5 mm reference (direct 4 mm mesh −1.16 %, elliptic hole −10.8
  %); flat + straight on faces sharing an edge 1e-17 (26 sweeps), rigid tip under an FFD bend 5e-18; three tied blocks,
  bottom one +2 mm: the others follow rigidly (gap change 1e-17), stack compliance p·Σt/E +8.8e-10, a spot weld
  between the upper blocks follows (z 20 → 22 mm) and carries p·A; remote force with an offset reference on a
  stretched beam = direct mesh −1.0e-5; geometric ROM with an FFD parameter + hole constraint: error u 5e-6. Server:
  graph beam with an FFD parameter + rigid-tip constraint through the queue = local, unknown constraint → 422.
  Not done: constraints in level-set topology, exact (non-linearised) feature preservation for large rotations, curves
  detected from CAD edges.

**CAD write-back** (`app/geometry/occ_morph.py` (OCC), `app/geometry/morph_field.py` (numpy), `app/design/services/
writeback.py`): the deformed shape of a run (morph, as built, compensation; purposes run | reproduce | compensation |
explore_point) → a new **geometry version** (STEP, same topology) + a **study version** that uses it with the morph
amounts at 0 and the `as_built_*` keys dropped. `POST /api/design/solver/<run>/cad-writeback` (422 not CAD / shell /
frame / nothing deformed; 409 mesh not cached or geometry without BREP) → job `writeback.prepare` (queue solve: nominal
mesh = spec without morph / as_built / compensation, deformed = `_build_mesh(spec)` or the compensation run's stored
nodes; per CAD face F_<i> the nodes P and displacements D in mm → `DATA_DIR/writeback/<run>/fields.npz`) → child job
`geometry.writeback` (queue geometry, OCC worker): `deform_checked` → STEP content-addressed under
`geometry/files/` (written, not renamed: a Docker Desktop bind mount did not see a renamed file) → Geometry (parent =
source, version + 1, `meta.writeback`; same sha in the lineage → reused), faces linked to the source by nearest centroid
(`parent_entity_id`, `match_kind 'morph'` — the column is varchar(8)), study version. `GET /cad-writeback/<job>`
follows the chain {stage prepare|cad, status, result {geometry_id, version, face_kinds, edge_kinds, deviation_max_mm,
volume_mm3, study}}; `GET /api/geometry/<id>/step`. Run list rows carry `cad_writeback` (what) → Results button
«Devolver al CAD» (`Results/WritebackTools.jsx`: STEP download, open the new version).
- **Deformation in place** (`deform`): mesh face sets matched to OCC faces (field index first, else search; projection
  + 2-D classifier in every period of a periodic surface, points the classifier rejects measured against the trimmed
  face — a sphere-pole node projects to any u). Per face (`classify`, exact tolerance max(1e-6 diag, `EXACT_REL` 1e-3 ×
  the face's max |d|): the morph's normals are ~4e-4 δ off the radial): `zero`, `rigid` (Kabsch), `offset` (rigid +
  uniform normal δ of plane / cylinder / sphere / torus → radius ± δ, same (u, v); alternating fit iterated until δ
  settles — 6 steps left 0.4979 for 0.5), `slide` (nodes still on the original plane, or on a refitted plane /
  cylinder: surface rebuilt, pcurves re-projected with `ShapeFix_Edge.FixAddPCurve`; the new cylinder's seam is put
  opposite the face's mid point and the frame keeps its handedness — a face straddling the seam got 0…2π pcurves:
  unorientable), else `general` = B-spline of S(u, v) + d interpolated at the Greville points of the **source's own
  spline space** (its knots + multiplicities, raised for degree 3, + uniform knots per span, doubled until the
  midpoint error ≤ tol_fit = max(1e-5 dmax, 1e-7 diag), ≤ `GRID_MAX_POLES` 260): pcurves kept. A uniform C2 grid rang at
  the C1 knots of fillet strips (1.4 % of d, 0.023 mm on Cuerpo). Full-period faces: no margin + `SetUPeriodic`. Fields
  `FaceField` = cubic RBF with a PCA-rank linear tail (coplanar nodes made the full tail singular), greedy ≤ 1500
  centres, **nodes shared with other faces always centres** (neighbours agree exactly at edges). Edges / vertices follow
  the exact neighbour (zero > rigid > offset) or the mean field; new curves rigid / circle r + δ / line / B-spline on
  the edge's parameter. Pcurves: recorded with their **range** (a degenerated edge has no 3-D range: ±2e100 after
  `UpdateEdge`), removed, surface updated, re-added; `SameParameter`; `_close_gaps` (vertex / degenerated-edge
  tolerance = 1.5 × the gap to curve and pcurve ends — vertices at the curve's own first / last parameter, `CumOri
  False`); ShapeFix_Shape; `_fix_touching_wires` (holes tangent to the outline at a shared vertex: edge tolerances
  ~5e-5 widen the tangency zone past the vertex → IntersectingWires; vertex tolerance ×2 until the face checks).
  Invalid faces are redone once as general (`deform_checked`). `deviation` re-measures projection outliers against the
  trimmed face (GeomAPI_ProjectPointOnSurf stopped at a wrong minimum on a B-spline: 0.026 vs 0.0013 mm). `volume`
  uses adaptive integration (eps 1e-9: the default Gauss order moved a translated part by 4.5e-6).
- Hito `python validate_cad_writeback.py --occ [--quick]` (in the geometry image) + `python validate_cad_writeback.py`
  (app + host worker + OCC worker): plate 200 × 100 × 20 with Ø 30: rigid 7e-14 mm, hole + 3 mm offset cylinder volume
  1e-14, stretch −1.1e-7, bump 7.8e-7; the 7 example parts bent by 1 % of their length (46–435 faces, kinds mostly
  general / slide): valid, nodes on the new faces ≤ 0.9e-3 of |d| (the exact-shape snapping), volume ≤ 1.4e-6, 1–11 s;
  server: sample plate Ø 20 → Ø 26 by a morph handle through the queue → offset cylinder R 13.000002, volume −1.7e-8,
  nodes 1.6e-3 mm, v2 with 7/7 faces linked, STEP, study v2 (morph 0) run |u| +3e-4 / σvM +0.4 % vs the morphed mesh,
  v2 run → 422. Tests `tests/test_writeback.py`, `WritebackTools.test.jsx`. Not done: topology changes (faces that
  vanish / appear), the parametric CAD's feature history (B-rep / STEP only), shapes repeating one face instance.

**Manufacturing digital twin (FASE 11.6, `app/design/services/twin/`):** scan of the real part → alignment → deviation
→ the study «as built» / compensated.
- `readers.py` (DB-free): STL ASCII / binary (vertices merged), PLY ASCII / binary LE / BE (+ normals, polygon
  faces), XYZ / CSV / TXT (any separator, header lines skipped); units mm|cm|m|in|um → m; ≤ 5M points; `write_stl`.
- `asbuilt.py` (DB-free): `Surface` = boundary triangles of the study mesh (T3 / curved T6, outward), each tagged with
  the **smallest** face set containing it. `align`: landmarks (Kabsch, ≥ 3 pairs) or candidates identity / centroids /
  4 proper principal-axis frames, each refined by 12 ICP steps on 4K points; among the equally good ones (symmetric
  part) the **smallest rotation** (`ambiguous_poses` = distinct ties: a square beam found a 180° flip before); then
  robust point-to-plane ICP (closest point on the curved face, trimmed `trim` 0.9 + Huber at 1.5 × MAD, ≤ 40K
  points); `datum_faces` = only scan points whose closest face is a datum (without datums the fit shares an excess
  between opposite faces: +0.26 / +0.24 mm instead of +0.5 / 0). `deviations`: signed distance along the outward
  normal (+ = material outside), outliers > `max_distance` (default 5 % of the diagonal), points whose PCA normal (12
  neighbours) is > 30° from their face's normal are left out (the side strip beyond an edge biased an offset face
  −1.4 %); per face n, mean, std, min, max, RMS, p95 |d|, coverage, `ok` vs `tolerance`; histogram. `nodal_field`: per
  boundary node and face through it, the value at the node of a Gaussian-weighted (R = 1.5 h) **linear fit** in the
  tangent plane (a plain mean was 5 % low at face edges), n_f·u = d_f solved per node in least squares, then the
  components a node cannot see (face interior: tangential; edge: along the edge) completed from a cubic RBF of the
  nodes that see more (corners → edges → faces; without it a sideways-shifted end face stayed put: 400 µm error).
  `build` → `morph.field_fields` (prescribed nodal field, no auto anchors, `nominal_faces` held, 11.5
  `constraints`) + `morph.apply`; `factor` 1 = as built, −1 = mirror compensation. `TWIN_VERSION` is hashed.
- Kernel: `spec['as_built']` {scan {id, path (relative to DATA_DIR), sha256, units} | points, datum_faces,
  nominal_faces, landmarks [{scan, nominal}] m, trim, tolerance, max_distance, radius, factor, constraints} applied in
  `_build_mesh` after the morph (every tool sees it); joints follow (`follow_points`, base = the nominal nodes);
  summary `mesh.as_built` (alignment, faces, node_coverage, morph report); extra field `dev` [mm] (nodal measured
  deviation, 0 where uncovered) added in `_solve` (a wrapper around `_solve_physics`). Hasher: scan → sha256 + units
  (inline points → their bytes), label dropped. Export → ExportError.
- **Compensation** (`compensate.py`): spec `compensation` {max_iter 8, tol 1e-3 (max residual / max |u|), relax 1}
  → fixed point X ← X − ω(X + u(X) − X_nom) through `morph.apply` (fold checks); the step is halved from the last
  accepted shape when the residual grows or the solve fails (≤ 6), then grows 1.5×; result = the last solve on the
  compensated mesh, summary `compensation` {iterations, history, converged, max_offset_m, residual_ratio,
  one_step_residual_ratio}, fields `comp` (normal offset, + = add material) / `comp_mag` [mm]. Workflow
  `compensation` in the matrix (structural static, no field physics / dynamics / solid bolts, needs loads and
  supports); run purpose `compensation`.
- DB `twin_scans` (`app/design/models/twin.py`, migration `c3e5a7b9d1f2`): file content-addressed
  `DATA_DIR/twin/files/<sha[:2]>/<sha>.<ext>`, points `twin/<id>/points.npz`, `summary.deviation` (last measurement:
  alignment, faces with CAD labels, histogram, settings, mesh_hash) + `twin/<id>/deviation.npz` (≤ 20K aligned points
  + d). Same sha + units + study → deduplicated. Job `twin.deviation` (queue solve: the nominal mesh may need Gmsh).
- API `/api/design/twin` (`twin_routes.py`): `POST /scans` (multipart file, graph_id, units, name; 201 | 200 dup |
  422), `GET /scans[?graph_id]`, `GET|DELETE /scans/<id>` (409 when a GEOMETRY uses it), `GET /scans/<id>/points`,
  `POST /scans/<id>/deviation` (202 job), `POST /<graph>/as-built {scan_id, as_built_factor, as_built_*}` (201 = new
  study version: `create_version` + GEOMETRY props), `POST /<graph>/compensate {max_iter, tol, relax}` (202 run),
  `GET /run/<id>/stl` (surface of the run in mm). Graph GEOMETRY: `as_built_scan_id`, `as_built_factor` 1|-1,
  `as_built_datum_entity_ids | _faces`, `as_built_nominal_entity_ids | _faces`, `as_built_landmarks` [{sx..nz}] mm,
  `as_built_trim`, `as_built_tolerance_mm`, `as_built_max_distance_mm`, `as_built_radius_mm`, `as_built_constraints`
  (`graph_to_solver_spec._as_built`; schema; excluded from the exploration parameters).
- UI: SolverPanel → «Gemelo» (`Solver/TwinPanel.jsx`, `stores/twinStore.js`: upload, scan chips, datum / nominal
  faces, measure, histogram + per-face table, versions «Tal como se fabricó» / «Forma compensada (espejo)»,
  compensation run + STL); Results rows «Geometría tal como se fabricó / Alineación del escaneo / Fuera de
  tolerancia / Compensación de forma» (`twinRows`); compensation runs are listed in Results. Tests
  `tests/test_twin.py`, `TwinPanel.test.jsx`.
- Hito `python validate_twin.py [--server …] [--server-only] [--keep]` (~2.5 min local): readers identical; pose
  8° + 5°, 32 mm recovered to 0.22 µm (noise 5 µm), landmarks idem, 5 % fixture points trimmed; +0.5 mm top face
  measured +0.4995 (σ 12 µm) with datums; as built (beam 1 mm higher) deflection +1.2e-4 vs the beam meshed at 26 mm,
  tapered +5.7e-5 (nominal +12.5 % / +3.0 %); FASE 8 sensors: max error nominal 12.8 % → as built 0.35 %; compensation:
  linear sag deformed = nominal 6.4e-10 m in 4 iterations, Neo-Hookean 60 mm tip (12 % of L) 9 iterations (rate
  0.19), mirror from a scan 2.5 µm at every node; deterministic. Server: STL upload / dedupe / 422, deviation job
  +1.0000 mm, as-built version through the queue with `dev` in the pack, delete in use → 409, compensation run = local
  + STL, relax 3 → 422. Not done: a 3-D viewer of the raw aligned cloud (the map is the `dev` field of the as-built
  run), feature-based alignment (cylinder / plane fits), compensation from a process model other than the study's own
  loads (AM thermal / residual stress). As built / compensated shapes go back to the CAD: «CAD write-back» above.

**Export to other solvers (`fem/export_deck.py`):** `GET /api/design/solver/<run_id>/export?format=inp|bdf` → Abaqus /
CalculiX deck or Nastran SOL 101 bulk data of a linear static isotropic structural run (other physics / materials /
time / non-exportable keys → 422 `ExportError`; adaptive runs → 422). The mesh is rebuilt from `solver_config`
(morph included; CAD only from the mesh cache, `cad_mesh.is_cached`, else 409 — no Gmsh in the web process) and must
match `run.mesh_hash` (409). SI units; C3D4/C3D10 = CTETRA(4/10) in the kernel's canonical order (no permutation);
supports = the `dirichlet()` result grouped by (condition, DOF) → *BOUNDARY / SPC1 / SPC (later entries win as in the
kernel); pressure → *DSLOAD P / PLOAD4 (positive into the element everywhere); face total force, node and node-set
forces → the kernel's consistent nodal forces (*CLOAD / FORCE: exact whatever the target does with tractions);
gravity / body force → GRAV (ρ from the material; a load density ≠ ρ → error). .inp also carries every mesh face set
as surface + node set `FACE_<name>`. .bdf: GRID*/MAT1*/FORCE*/PLOAD4* large field (10 significant digits), CTETRA
small field with `+` continuations, LOAD combines FORCE/PLOAD4 (SID 100) and GRAV (101). UI: TopBar Exportar → «Modelo
para Abaqus / CalculiX» / «Nastran» (latest run, error shown in the menu). Hito `python validate_export.py [--server …]`:
each deck read back by meshio + independent readers applying the formats' conventions, solved: load vector .inp
1e-15 / .bdf ≤ 1.3e-8 (10 digits), supports identical, displacement = kernel (1e-15 direct, 7e-9 vs the kernel's PCG).
**Assemblies** (`_assembly`: resolved like the kernel — auto pairs, default tolerances, centroid reference points,
first-constraint-wins): reference points = extra nodes / GRIDs after the mesh (6 DOF) with remote *BOUNDARY / SPC and
*CLOAD / FORCE + MOMENT; tie → *TIE (POSITION TOLERANCE, ADJUST=NO, surface to surface) / BGSET + BSURFS; rigid
coupling → *COUPLING + *KINEMATIC / RBE2 on node-based surfaces **grouped by coupled components** (a supported or
already tied component is left out, as the kernel drops that row; Nastran forbids an SPC on a dependent DOF);
distributing → *COUPLING + *DISTRIBUTING on the **element-based** surface of the face (CalculiX rejects node-based
ones and reads no weights; `*EQUATION` rows leave the reference without active rotations: a moment gave u = 0) / RBE3
with the kernel's tributary-area weights per node, a prescribed DOF of its reference → RBE3 `UM` on the face DOF with
the largest coefficient; spring → SPRING1/2 / CELAS2 per component; bolt →
CBAR + PBAR (K1 = K2 = 0.9: exact like the kernel's beam) / chain of `BOLT_SEGMENTS` 10 B31 + *TRANSVERSE SHEAR
STIFFNESS (linear beam: bending ~1 %); preload → *PRE-TENSION SECTION, step PRELOAD (preload alone, supports at 0) +
step LOAD (*BOUNDARY, FIXED pretension node, *CLOAD OP=NEW) / BOLT + BOLTFOR + BOLTLD; contact → *SURFACE INTERACTION
(hard, *FRICTION μ) + *CONTACT PAIR SMALL SLIDING, increments 1/load_steps / BCTSET (μ, MIND/MAXD ± search) + BSURFS,
BCSET. Repeated BGSET/BCTSET groups start under SID1 (field 3). The rigid-coupling fallback that follows already
constrained nodes (`follows_shared_nodes`) is not expressible → ExportError. Hito section 2: a full reader of each
deck (couplings, springs, beams as textbook Timoshenko segments, pretension DOF in two steps, Lagrange multipliers
scaled by the median stiffness — unscaled they cost 1e-7) solved independently = kernel 1e-12 (.inp) / 3e-11 (.bdf);
tie / contact decks: their surfaces (= the kernel's triangles) fed back to the kernel as explicit face sets = the run
(1e-12…1e-15); server: graph study with a remote moment + spring to ground exported and re-solved = the run.
meshio cannot read the assembly .inp (SPRING1); the CAE-mode Abaqus parser now reads flat decks without *PART (it
found no nodes in any exported deck).
**CalculiX** (`python validate_calculix.py`, image `docker build -t caeviewer-ccx -f docker/calculix.Dockerfile .`,
ccx 2.24 from conda-forge): the decks run and match the kernel to the .dat print precision (≤ 3e-7) for T10 / T4
beams, rigid couplings with remote force / moment / displacement + rotation, springs to ground and between rigid
references; rigid coupling on a partially supported face 7.8e-5; distributing (CalculiX's own tributary weights)
1.3e-4 force / 1.8e-3 moment; tie (node to surface) 1.3e-4; contact μ 0.3 2.1e-3. Running it found: fields > 20
characters are fatal («more than 20 characters»: `_fnum` keeps the shortest repr, drops the leading 0 of 0.xxx, then
fewer digits), weights on node-based surfaces are fatal. **Not reproduced by CalculiX** (listed as `** CalculiX:`
lines in the deck header, `_calculix_limits`): bolts (B31 with a circular section is rejected, *PRE-TENSION SECTION
needs a B31; B32 runs but expanded beams do not connect to coupling reference nodes: 3.4× too soft axially, singular
in shear, with *KINEMATIC or *RIGID BODY), SPRING1/2 on rotations (silently ignored), *BOUNDARY and elements on a
*DISTRIBUTING reference (ignored / spooles crash); bolted decks need Abaqus or the .bdf. No Abaqus / Nastran run
here: Abaqus pretension on a B31 chain, RBE3 UM and BGSET/BCTSET continuations follow the manuals, unverified.
**FASE 11.4 joints** (`_assembly_inner`, mesh = `FEMKernel.deck_mesh(spec)`: `_build_mesh` + `follow_points` + the
solid-bolt cut = the mesh the run hashed; the export route and the ccx job use it): spot / seam welds → *TIE / BGSET on
the kernel's patch triangles (`cn.weld_patches`); washer couplings (`radius`) → the faces of `cn.coupling_faces`; tie /
contact `pairs` → `select_pairs` (solid-bolt cut faces excluded); adhesive (`cn.adhesive_layers`) → .bdf: the exact
layer stiffness Σ BᵀC B as a symmetric DMIG KADH (`adhesive_matrix`, case control `K2GG = KADH`), .inp: CalculiX
tied penalty contact (*SURFACE BEHAVIOR PRESSURE-OVERCLOSURE=TIED, K = kn, *FRICTION 1000., kt = stick slope,
*CLEARANCE 0; header note with the Abaqus *COHESIVE BEHAVIOR equivalent; modal / buckling with adhesive → ExportError);
solid bolt → one shortening node s per section (DOF 1) and rows u⁺ − u⁻ + n s = 0 (*EQUATION / MPC SID 1; prescribed
+ DOFs skipped like the kernel), s fixed at 0 without preload; preload .inp = step PRELOAD (*CLOAD P on s, supports at
0) + step LOAD (s *BOUNDARY, FIXED), .bdf = SUBCASE 1 (SPC 2 = supports at 0 + s free, LOAD 200 = P on s) + SUBCASE 2
(SPC 1, s locked) + SUBCOM 3 (solid preload with contact or with beam-bolt preload → ExportError in .bdf). Readers in
`validate_export.py` read MPC / DMIG / SUBCOM. Hito `python validate_export_joints.py [--no-ccx] [--server …]
[--server-only]` (~30 s + 12 s): decks read back = kernel — two spot welds 5e-12 / 3e-11, seam 5e-11 / 4e-12 (deck
surfaces = the kernel's), adhesive .inp (TIED fed back as kn, kt) 2e-11, .bdf DMIG = BᵀCB 5e-11, solved 1.7e-7 (10
digits), rigid / distributing washers 1e-14 / 3e-11, chosen pairs 3e-15, solid bolt without / with preload / tilted
section 1e-13 (.inp) / 1e-11 (.bdf, SUBCOM); CalculiX: solid bolts 6e-8 / 4e-7 / 6e-8, rigid washer 1e-7, adhesive
6.8e-5, spot welds 8.3e-3 / seam 5.7e-3 (node-to-surface tie of a nugget of a few triangles), two chosen-pair ties
1.3e-2, distributing washer: face mean motion 8.8e-3 (CalculiX's own weights; node by node 0.21); **CalculiX softens a
*TIE in a deck that also has a *CONTACT PAIR** (tied interface opened, 66 % of u, explicit faces too) → `softens` line
= refusal in the ccx contrast; server: solid-bolt beam through the queue → CalculiX contrast through the queue 2.3e-6
(cut mesh rebuilt, same hash), /export inp / bdf read back = the run 1e-7; inline meshes are not stored with the run →
ccx `check` 422 (it failed in the job before). Tests `tests/test_export_deck.py`.

**CalculiX from the job queue (FASE 11.11, `app/design/services/ccx/`):** contrast of a kernel run. `POST
/api/design/solver/<run>/calculix` (run | reproduce, done; `ccx.check` → 422 `calculix_unsupported`: export check +
static / modal only, no graph / domain_2d / frame / shell meshes) → SimulationRun `purpose='ccx'` (parent = the kernel
run, same inputs, hash = sha256(parent hash + adapter version)) + job `ccx.solve` (queue solve). The job rebuilds the
mesh (`_build_mesh`; mesh hash must equal the parent's → else error), `deck_for` = `write_deck(…, 'inp')` (+ `*EL FILE
S` in the modal step) after `limits`: the `_calculix_limits` lines starting with rejects / ignores / elements on / has
no ROTARYI are **refusals** (bolts, rotational springs, BCs / elements on *DISTRIBUTING references, rotary inertia),
the others are notes kept in `summary.calculix.notes`. `command()`: `CCX_COMMAND` (config / env) → `ccx` on PATH →
`docker run caeviewer-ccx` (`CCX_DOCKER_IMAGE`), `OMP_NUM_THREADS=1`, `CCX_TIMEOUT_S` 3600; `CCX_KEEP_WORKDIR` keeps
the temp dir. `frd.py` (DB-free): fixed-width ASCII reader (node id cols 3–13, 12-char fields: negative values run
together), DISP / STRESS per step, `100CL` value = frequency on `MODAL` steps; reference nodes beyond the mesh dropped.
`build_result` → the kernel's result dict (`_save_results` + `_update_run`): static u, ccx's nodal σvM (ccx
extrapolates / averages itself), summary `calculix` {version, wall_s, command, deck_lines, warnings (benign *STEP NAME
ones filtered), notes} + `contrast` {kind static: rel_du = max |Δu| / max |u|, rel_peak_vm, rel_vm_top1pct | kind
modal: modes [f_kernel, f_ccx, rel_f, mac, mac_cluster (subspace MAC over frequencies within `CLUSTER_TOL` 1e-3:
repeated bending pairs come out in any rotation), cluster], max_rel_f, min_mac}; modal shapes normalised like the
kernel (max |u| = 1 mm, largest component positive). Same mesh hash → `/surface?against=` exact. `GET
/api/design/solver/calculix/status` = what the web process sees. UI: Results toolbar `Results/CalculixTools.jsx`
(«Contrastar con CalculiX» polls the ccx run then opens it against the kernel run; on a ccx run «Comparar con el
kernel»; rows «Solver externo / Contraste con el kernel», `calculixRows`); `FIELD_RUN_PURPOSES` includes `ccx`. Worker
image `docker/geometry.Dockerfile` installs conda-forge `calculix`. Catalog card `calculix` → available. Hito `python
validate_ccx_adapter.py [--no-server] [--no-cad]` (~35 s, worker needed for 2): static cases ≤ 2.7e-6 (the `.frd`
prints 6 digits), distributing 1.6e-4, tie 1.3e-4; modal 6 modes Δf 6.2e-6, cluster MAC 1.000000 (coarse 6-element
beam: 3e-5 = ccx's 4-point C3D10 mass); bolt refused; through the queue beam static 1.1e-6 / modal / CAD plate with a
hole σvM peak −7e-6, comparison exact, a ccx run cannot be contrasted again (422). Tests `tests/test_ccx.py`,
`CalculixTools.test.jsx`. Not done: Nastran adapter.
**Thermal / non-linear CalculiX contrast** (`ccx/nonlinear.py`, DB-free; `service.check` / `solve` dispatch on
`kind_of(spec)`, the linear path is unchanged): **one body only** (ties, couplings, connectors, contact, welds, adhesives
→ 422), static, no time / as-built. Kinds: `thermal` → *HEAT TRANSFER, STEADY STATE (temperatures *BOUNDARY DOF 11 grouped
by value; heat flux and sources as the kernel's consistent nodal heat loads on *CFLUX; convection → *FILM per element
face with h, T∞ — CalculiX's face rule, the one non-identical term; *CONDUCTIVITY, TYPE=ORTHO for k lists; *SPECIFIC HEAT
1 because ccx asks for it); `thermo_mechanical` → *COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE (= the one-way problem),
*EXPANSION ZERO = T_ref (+ ORTHO) + *INITIAL CONDITIONS TEMPERATURE = T_ref; `plastic` (J2) → *PLASTIC table (perfect 1
row, linear 2 rows to εp `EP_FAR` 10, Voce `VOCE_POINTS` 150 rows, table as is) and one *STEP per `load_path` segment
(*CLOAD OP=NEW λ_k F, prescribed λ_k v, increments 1/n_load_steps, geometrically linear) — **CalculiX 2.24 reads only
the first 200 *PLASTIC rows and ignores the rest silently** (401 rows: εp 6.4e-3 off) → `MAX_PLASTIC_ROWS` 200, longer
tables → 422; a kernel run stopped at the limit load → error; `hyperelastic` (Neo-Hookean) → *HYPERELASTIC, NEO HOOKE
C10 = μ/2, D1 = 2/K + NLGEOM: same isochoric law and moduli, **another volumetric function** ((J − 1)²/D1 vs −μ ln J +
λ/2 (ln J)²: uniaxial +30 % at ν 0.3 σ −7.2 %, at ν 0.49 −0.67 %; each code = its own closed form to 1e-5) — note;
`orthotropic` → *ELASTIC, TYPE=ENGINEERING CONSTANTS + *ORIENTATION (axis_1, axis_2). All mechanical loads go in as
the kernel's `assemble_F` vector on *CLOAD (dead loads: *DSLOAD would follow the surface under NLGEOM); `@free` resolved
first. Steps get explicit `1., 1.` / min increment 1e-5 (ccx warnings otherwise). `frd.WANT` reads NDTEMP, FLUX, PE too.
`build_result` (last step): temperature / heat_flux_nodal / u / σ / εp fields, summary `calculix.procedure`, `kind`,
`contrast` {kind, max_abs_dT, rel_dT (of the kernel's range), rel_peak_q, rel_q_top1pct, rel_du, rel_peak_vm,
rel_vm_top1pct, max_ep_kernel / _ccx, rel_max_ep, rel_dep}; extra field `dT` (CalculiX − kernel); kernel fields read
from its HDF5 (`kernel_fields`: thermal runs have no u for RunData). Run list `material_type`; UI `solversFor`: thermal
/ thermo-mechanical and J2 / Neo-Hookean / orthotropic → CalculiX only; a thermal-only contrast opens without
`against` (no u); rows «Procedimiento / Nota / Contraste térmico / Deformación plástica». Hito `python
validate_ccx_nonlinear.py [--no-server] [--server-only]` (~40 s local + 15 s server): parabolic conduction (flux + source)
kernel 1e-11 °C vs closed form, CalculiX 4e-6 of the range (6 .frd digits), fin with *FILM 1.4e-5, orthotropic k 1e-6;
bar clamped at both ends +100 K σ −256.57 MPa in both (−EαΔT −252, +1.7 % clamp), linear T through the height tip
6.0817 mm in both (αΔT L²/2h 6.0000), orthotropic CFRP heated 2.4e-6; J2 uniaxial εp = (σ − σy)/H 2.5e-2 and permanent
elongation exact, cantilever loaded + unloaded with linear / Voce / 40-point table |Δεp| ≤ 7.5e-6, thick cylinder at 0.9
of collapse 2.8e-6; Neo-Hookean large-deflection cantilever (51 % of L) 1.8e-4; orthotropic 1.3e-6; refusals. Server:
graph fin (temperature + convection) through the queue 1.4e-5, ΔT in the pack, J2 cantilever 8.5e-5, `/surface?against=`
exact, Code_Aster on both → 422. Tests `tests/test_ccx_nonlinear.py`, `CalculixTools.test.jsx`. Not done: thermal
assemblies, transient heat, J2 / Neo-Hookean with thermal strains, contrast of thermal runs in Code_Aster.
**Code_Aster** (`app/design/services/aster/`, same pattern): `POST /api/design/solver/<run>/code_aster` → run
`purpose='aster'` + job `aster.solve` (queue solve; `GET /code_aster/status`), 422 `code_aster_unsupported` (`deck.check`:
export check + static / modal / buckling, **one body only** — ties, couplings, connectors, contact, references → use
CalculiX —, no shell / frame / 2-D meshes). `deck.write_case` (DB-free): mesh in Aster's native **.mail** (TETRA4 /
TETRA10 in the kernel's canonical order = Aster's, no permutation; GROUP_MA VOLUME; skin TRIA3 / TRIA6 built from the
elements' faces for loaded faces, `skin`, oriented by MODI_MAILLAGE ORIE_PEAU; GROUP_NO per (BC, DOF, value) from
`dirichlet`) + **.comm**: DDL_IMPO, PRES_REP (positive into the body), face force → FORCE_FACE with the uniform traction
F / A (= the kernel's area split), node / node-set forces → FORCE_NODALE on one GROUP_NO per distinct vector, gravity →
PESANTEUR, body force → FORCE_INTERNE; MECA_STATIQUE + CALC_CHAMP SIGM_NOEU; modal = ASSEMBLAGE RIGI / MASS + CALC_MODES
**CENTRE at a negative shift** −0.05 √(E/ρ) / diagonal (PLUS_PETITE shifts at 0: free bodies stop with ALGELINE3_81);
buckling = static → SIEF_ELGA → RIGI_GEOM, CALC_MODES MODE_FLAMB PLUS_PETITE for 2n modes, **CHAR_CRIT = the kernel's λ**
(positive = the loads buckle it), only λ > 0 kept (`to_res`). IMPR_RESU MED (DEPL, SIGM_NOEU); `med.read_fields` (h5py:
`CHA/<result><field>/<NDT><NOR>/NOE/<profile>/CO`, component by component, PDT = frequency / λ at full precision).
`command()`: `ASTER_COMMAND` → `run_aster` on PATH → `docker run caeviewer-aster run_aster job.export`
(`docker/code_aster.Dockerfile`: conda-forge code-aster 18.1.11, sequential MUMPS; **not in the worker image**),
`ASTER_TIMEOUT_S`, `ASTER_KEEP_WORKDIR`; errors = the first <EXCEPTION> / <F> / <S> box of the .mess, `<A>` alarms →
warnings. Result through `ccx.service.build_result(solver='code_aster')` (generalised: summary key, `solver_method`,
contrast keys `*_aster`, `res['static_first']`; rigid modes now relative: |f| < max(1e-3, 1e-4 f_max) — Code_Aster's
rigid modes come out at 1.8e-3 Hz). UI: structural runs show **two buttons** (`solversFor` → calculix, code_aster;
`ccx-btn-code_aster`), `calculixRows` reads `code_aster` too, run list «Code_Aster (contraste)», `FIELD_RUN_PURPOSES`
+ aster; catalog card `code-aster` → available. Hito `python validate_code_aster.py [--no-server] [--server-only]
[--keep]` (~65 s local + 20 s server): **same discretisation as the kernel** — T10 beam (face force + pressure + gravity
+ body force + node-set force) |Δu|/|u| 1.7e-10, σvM peak 1.8e-10, prescribed displacement 5.7e-11, T4 2.6e-11, 6306-node
beam 1.8e-10 in 3.7 s; plate with a Ø 40 hole T10 1.9e-5 / peak +7.3e-4 (curved T10 at the hole: the two Gauss rules
differ — the kernel's direct solve gives the same difference, its T4 version 2.7e-11 / 9e-12); modal 6 modes Δf 2.2e-10,
MAC 1.000000000 (Aster's TETRA10 mass = the kernel's exact one; CalculiX 1e-4); free-free 6 rigid modes, first elastic
−1.2e-8; column buckling Δλ 9.6e-11; tie / harmonic / shell refused. Server: graph beam static (|Δu| 4.4e-11, `/surface?
against=` exact) and modal through the queue, aster run → 422, spring study → 422. Tests `tests/test_aster.py`,
`CalculixTools.test.jsx`. Not done: assemblies (LIAISON_MAIL / RBE), orthotropic (ELAS_ORTH + ANGL_REP), thermal /
non-linear (THER_LINEAIRE, STAT_NON_LINE) contrast, MITC shells (DKT / COQUE_3D).

**Assemblies: ties, couplings, springs, bolts (`fem/connectors.py`):** several solids in one mesh (CAD with more than
one solid — `cad_mesh` meshes each on its own, non-matching interfaces, `MESHER_VERSION 7`: contact faces of two solids
are not reported as intersections, wall thickness is measured per solid, report `n_bodies`; or inline meshes,
`connectors.merge_meshes`). Spec: `ties` [{master, slave (face sets) | auto: true, tolerance m (default 0.1 × median
master edge)}], `couplings` [{ref, face_set, kind rigid|distributing, point m (default area centroid)}] = reference
points with 6 DOF (u, θ), `connectors` [{kind spring, a, b|None (ground), stiffness [kx ky kz krx kry krz] global} |
{kind bolt, a, b, diameter, E (default material), preload N}]; BCs / loads with `reference` (dofs 0..5 + values; force +
moment). **Constraint elimination**: extended DOFs (3N + 6 per reference + a constant column), dependent rows resolved
by repeated squaring (cycle → error), u = Tq + g, Kq = TᵀKT; reactions through Sᵀ. A support on a node wins over a
tie/rigid row, the first constraint on a node wins (`dropped_by_bc`, `duplicates`). A rigid coupling whose free nodes
cannot fix its 6 DOF (two rigid couplings on the same faces, a coupling on a supported face) follows the rigid fit of
the taken nodes (exact when they move rigidly; `follows_shared_nodes`) — before, that reference was singular (NaN).
**Tie = dual mortar** (Wohlmuth biorthogonal multipliers; T6 slaves with the Popp 2012 modified basis α = 0.2),
Dunavant-7 on 4^level sub-triangles (level 2 ≤ 4000 slave faces, else 1), only slave triangles whose points all project
within tol; projection candidates = k-nearest centroids + the triangles around the 2 nearest vertices (thin triangles'
centroids are far away: the auto tie missed faces, 4 % patch-test error). A node-to-surface tie failed the patch test
(+6 % tip, +1.4 % refined): do not go back. Auto: slave = the body side with more contact nodes, master = all faces of
the other body. Rigid RBE2 u_i = u_r + θ × r_i; distributing RBE3 [u_r; θ] = M⁻¹Σw_iG_iᵀu_i (lumped area weights); a
prescribed DOF of a dependent reference → a pivot face DOF (reaction recovered). Bolt = 12×12 Timoshenko beam (circular,
κ 0.9); **preload** (Abaqus semantics: axial force with the joint assembled) = one extra solve per preloaded bolt
(≤ `MAX_PRELOADED` 24) and a small C δ = P system (C_ii/(EA/L) < 1e-7 = the bolt clamps nothing — no contact /
tie between the parts — → ConnectorError; before, |u| ~ 1e12 mm without a warning). Union-find over bodies / references / ground → an unsupported body
is an error, a non-finite solution too. Kernel: linear static structural only (iso / ortho, no thermal, no time:
`check_supported`), `summary.connections` {ties [force_N, n_tied, max_gap_m], couplings [displacement_m, rotation_rad,
reaction], connectors [spring force/moment; bolt axial/shear/torque/bending, stresses, shortening], n_bodies,
n_constraints}; equilibrium scaled by the load path (`scale_N`: a pure remote moment has no net force). Topology / ROM /
uncertainty / adaptive → 422 `connections_unsupported` (`prepare_spec` when not full_kernel); export → .inp / .bdf
(see Export).
Graph: node type **CONNECTOR** (`connector_type` tie | spring | bolt; `tie_mode` auto | faces, master `entity_ids` /
`face_set` + `slave_entity_ids` / `slave_face_set`, `tolerance_mm`; side A `entity_ids` / `face_set`, side B
`entity_ids_b` / `face_set_b` or `to_ground`, `coupling`, points `point_x..` / `b_point_x..` mm, kx ky kz + `k_unit`
N/mm, krx.. N·m/rad, `diameter_mm`, `E_GPa`, `preload` + `preload_unit`), BC `bc_type: 'remote_displacement'`
(`remote_dofs`, ux_mm.., rx_deg..; rigid by default), LOAD `load_type: 'remote_force'` (magnitude / unit / direction +
moment_x..z N·m; distributing by default). References are named rp1, rp2… in graph order (labels are not hashed). UI
`DesignGraph/ConnectorFields.jsx` (+ test), Results rows «Uniones / Tie / Punto / Muelle / Tornillo». Hito `python
validate_connectors.py [--server …] [--no-cad]` (~1 min): mortar patch test T4/T10 (either slave, auto) ≤ 6.9e-5;
cantilever cut at mid-span with different meshes = monolithic −0.002 % (Timoshenko −0.51 %); remote moment rigid /
distributing −0.34 / −0.33 %, offset force = force + F×e exact; remote rotation reaction +0.34 / +0.10 %; spring exact
8e-11; bolt axial / transverse / torsion exact 1e-12; preload N = P to 1e-10, self-equilibrated, separating load Φ 0.018;
CAD stepped bar of two solids (partial contact) + auto tie vs one solid −0.009 %, deterministic. Server: inline tied
assembly = local; graph study with a remote moment and a spring on the same face. Tests `tests/test_connectors.py`. Not
done: bolt pretension inside the solid (beam only), ties in topology / ROM, sliding couplings.

**Contact with separation and Coulomb friction (`fem/contact.py`):** spec `contacts` [{label, master, slave (face sets)
| auto: true, friction μ (0 = frictionless), search m}], `contact_settings` {load_steps 1, max_iter 100}; small sliding,
linear elastic bodies, on the tie's dual-mortar operator. **Dual variables**: v̂ = A u, A = G⁻¹ − D⁻¹M (slave rows), gap
ĝ = ĝ0 − n·v̂, contact force p̂ = −n·(GᵀR) with R = Ku − F (the physical nodal force of a T6 corner under uniform
pressure is ~0 and opened the corners: do not go back), pressure p̂/D. States per slave node: open; slip = one
elimination row n·v̂ = ĝ0 (pivot = the node's free DOF with the largest |n|) + friction load Aᵀf̂; stick = v̂ = ĝ0 n +
P v̂_prev on the node's free components (supported components keep their BC). Primal-dual active set for the normal part
(open → closed g < 0, closed → open p ≤ 0); friction updated **only after the normal set settled** (stick → slip |t| >
μp; slip → stick when it slips back along its force — at most `MAX_RETURNS` 3 per step, then it keeps slipping at μp:
locking it stuck violated Coulomb ×26 at an edge node; slip direction −s with a per-node relaxation halved on every
zig-zag and doubled when monotone — plain −s 2-cycled); convergence = no state change and slip-force change ≤ 1e-5 μ
p_max. Closed nodes **start slipping without force** (a stuck start tipped a dragged block onto an edge, then a
slipping knife edge is a mechanism); a body grounded only through friction (`join_frictional`, after the supports)
starts stuck — otherwise the singular first solve made PCG crawl to its cap (334 s). Each iteration = one linear solve
with the states frozen (`ConstrainedSystem.assemble(extra_rows, extra_F, factor)`), PCG capped at 10× the first solve's
iterations: a non-converged / non-finite solve → ConnectorError «singular … el contacto se abrió …» (a moment with the
resultant outside the bearing face has no equilibrium without tension). Load steps scale loads and prescribed values;
**preloaded bolts**: step 0 = preload alone, then the bolt shortening is locked (`csys.locked`). Support check: a
frictionless pair joins its bodies only if rank [n, x × n] = 6. Report `connections.contacts` [n_closed, n_stick, n_slip,
normal_force_N, force_on_slave_N (incl. stick tractions), max_pressure_Pa, contact_area_m2, max_penetration_m,
max_open_gap_m, max_slip_m, max_stick_utilisation, …], `contact_solution` {iterations, load_steps, converged, history,
stuck_start}; extra fields `cpress` [MPa], `cstatus` (1 slip, 2 stick); non-convergence → warning. Graph: CONNECTOR
`connector_type: 'contact'` (`tie_mode` auto | faces like the tie, `friction`, `search_mm`, `load_steps` → the largest
in `contact_settings`); topology / ROM / uncertainty / adaptive → 422 (`has_connections`), export → *CONTACT PAIR /
BCTSET. UI
`ConnectorFields.jsx` (contact option), Results rows «Contacto». Hito `python validate_contact.py [--server …]
[--quick] [--no-cad]` (~3 min): patch test with non-matching T4/T10 meshes (either slave, auto) = the tie's error
(≤ 3.4e-4, mortar quadrature), N exact; dragged block slip force = μN (1e-7), small drag sticks = tie (1e-15); lift-off
= beam alone (7e-12), pressed cantilever 19 closed (5 stick / 14 slip, 59 it.); bolted joint without tie: preload = bolt
= contact force (1e-12), separating load bolt − contact = F, beyond separation bolt = F, transverse Q > μP slips with
friction = μN and the bolt takes the rest in shear; Hertz quarter sphere R 10 mm T10 (displacement controlled) contact
radius / p0 +0.60 / −1.31 % at h 0.3 mm, −0.08 / −0.13 % at 0.14 mm (18.7K nodes, 31 s); CAD stepped bar (two solids,
auto contact μ 0.5): small lateral load = tied bar (1e-11, stuck start), eccentricity 7.2 mm opens part of the face (27
it.), 14 mm > h/2 → the singular error. Server: T10 blocks through the queue = local, cpress/cstatus in the surface
pack. Tests `tests/test_contact.py`. Not done: finite sliding (the mortar operator is built once on the reference
configuration), semi-smooth Newton (fixed point: tens of iterations on mixed stick/slip), contact in topology / ROM,
contact with thermal / non-linear materials.

**Joints and assembly review (FASE 11.4, `fem/connectors.py`, `app/design/services/assembly/`):**
- **Spot / seam welds** (spec `welds` [{label, kind spot|seam, a, b (face sets; A = the slave, its faces follow B),
  points m, diameter | width, tolerance}]) = the tie's dual mortar on a **patch** of A: spot = the A triangles whose
  centroid is within d/2 of the foot of each point (+ the foot's triangle; a point farther than d/2 + tol from A →
  error), seam = the A triangles within width/2 of the polyline. Faces must touch (no gap-bridging CWELD/ACM). Report
  `connections.welds` per point: force on A, normal (+ = A pulled off B) / shear, nugget stresses, patch / nugget area
  (warning outside [0.25, 4]: refine the mesh to the nugget); seam: `line_load_N_m` = |F|/L, `max_line_load_N_m`,
  binned `profile`.
- **Adhesive** (`adhesives` [{label, a, b, thickness, E, nu 0.35 | kn, kt}]): energy ∫jᵀCj dA, jump j = u_A − W u_B
  (W = mortar projection), C = kn nnᵀ + kt (I − nnᵀ), kn = E/t, kt = G/t, integrated with the **consistent** surface
  mass (lumped areas: +0.3 % and a non-uniform stress); projection tolerance max(1.5 t, tie tol). Report σn (+ = peel),
  τ, force, area; nodal fields `adh_sn` / `adh_tau` [MPa] (merged into `extra_fields`).
- **Solid bolt** (`connectors` {kind solid_bolt, shank (cylindrical face set) | point + axis, preload}): `split_pretension`
  (kernel, after the mesh build) cuts the bolt body at the plane (mid-shank or `point`) along element faces: elements
  with centroid on the + side get copies of the shared nodes → `mesh.pretension`. One shortening DOF s per section
  (after the reference points), rows u⁺ = u⁻ − s·n, s prescribed 0 (locked); preload = the beam bolts' C δ = P system
  (unit-s responses), tension = generalised reaction of s. Report = the bolt record + section shear / torque / bending
  (`_solid_report`). Cut faces are excluded from `touching_pairs`; head / nut are joined to the parts with ties or
  contact. Coupling `radius` (graph `washer_d_mm`, `washer_side` both|a|b): only faces within the radius of the point
  (washer seat of a beam bolt).
- **Pair review**: tie / contact auto `pairs` [[faces of body a, faces of body b]] → `select_pairs` keeps only those
  body pairs (a requested pair that does not touch → error). `assembly.service.mesh_pairs(mesh)` (DB-free): touching
  body pairs with area, centroid, max gap and the face sets on each side.
- **Bolt detection** (`assembly/holes.py`, DB-free `propose_bolts(faces)` on per-face triangles = the H1c `view.glb`
  tessellation): cylinders by the null direction of their normals + circle fit, concave = hole (≥ 90° arc, r ≤ 40 mm),
  halves merged; coaxial holes of different solids with contiguous extents stack; end seats = planar faces of the end
  solid normal to the axis at the stack end touching the rim; no seat at one end = tapped hole (B = the thread
  cylinder). Size = largest ISO bolt whose ISO 273 medium clearance (or tap drill) fits, washer ISO 7089, preload
  0.7·640 MPa·A_s (8.8). `connector_props` → CONNECTOR bolt (rigid washer couplings, points, faces).
- API `/api/design/assembly` (`assembly_routes.py`): `GET /<g>/bolts` (CAD only; 409 without tessellation), `POST
  /<g>/bolts {proposals}` → CONNECTOR nodes, `GET /<g>/pairs` (mesh from the cache only, else 409; adds one persistent
  face id + solid index per side). Graph CONNECTOR types `spot_weld` (`diameter_mm`, `weld_points` [{x,y,z} mm]),
  `seam_weld` (`width_mm`, `path_points`), `adhesive` (`thickness_mm`, `E_GPa`, `nu`), `solid_bolt` (shank faces,
  optional section point, preload), tie / contact `pairs`, bolt `washer_d_mm` / `washer_side`. UI `ConnectorFields.jsx`
  (`PointList`, `JointFields`), `AssemblyReviewDialog.jsx` (from any CONNECTOR panel: bolt proposals with editable
  preload, pairs → tie / contact (μ) / nothing written as `review: true` nodes), Results rows «Punto de soldadura /
  Cordón / Adhesivo / Tornillo sólido». Export → .inp / .bdf (see Export, FASE 11.4 joints); topology / ROM / uncertainty / adaptive →
  422 like the other connections. `assembly/samples.py` = Gmsh OCC bolted plates (tests / hito only).
- Contact: an open node that closes now starts **sliding without force** (it closed stuck before: pinned to its old
  tangential position, a contact-edge node 2-cycled open ↔ stick under a bolt preload); `FEM_KERNEL_VERSION` 5.
  **Friction under a bolt preload still does not converge** (fixed-point slip directions wander at the edge of the
  clamped ring: beam and solid bolts alike, 100 it. per step) — use μ = 0 or a tie there until semi-smooth Newton.
- Hito `python validate_joints.py [--server …] [--no-gmsh]` (~5 min): adhesive butt joint (non-matching T10) tip
  1.2e-9, σn 2.4999–2.5003 MPa vs 2.5, rigid-block shear kt·δ·A −8e-5; one spot weld carries 500 N exactly, two
  share 253.3 / 252.8 N, seam q = F/L exact (edges 2.2×), full-overlap seam = tie 0; solid bolt in a clamped bar T = P,
  σ = P/A exact; Gmsh plates: M10 through (grip 16 mm, seats z 0 / 16) and tapped detected, pair area 2309 vs 2305 mm²
  (tessellation); bolted joint P 20 kN + F 2 kN, frictionless contact: bolt − contact = F in both, beam T 19903.4 N vs
  solid 19892.9 N (−0.05 %, 9.8K nodes, 165 s), preload alone T = P. Server: inline adhesive through the queue = local, adh fields in
  the pack, assembly API on a study without CAD, schema 422. Tests `tests/test_joints.py`, `Joints.test.jsx`.

**BC/LOAD on CAD faces:** BC/LOAD nodes store `entity_ids` (persistent face UUIDs from `geometry_entities`).
`app/geometry/resolve.py` resolves them to the study geometry version (following `parent_entity_id`);
`graph_to_solver_spec.py` turns them into `face_set` entries and raises `GraphSpecError` (→ 422) for
missing faces. Loads: `force` (total force spread by area; units N/kN/MN/lbf), `pressure` (normal,
positive pushes inward), `gravity` (uses material rho). Solid elements have translational DOFs only.

**Constitutive Models:**
- `LinearElasticIsotropic`: 6×6 D matrix; E, nu, rho. Fully implemented. `Thermoelastic` = isotropic + α, T_ref
  (the kernel's one-way coupling uses them).
- `LinearElasticOrthotropic`: E1..E3, G12/G13/G23 [Pa], ν12/ν13/ν23 (νij = −εj/εi, tension along i) along the
  material axes `axis_1`/`axis_2` (global/CAD frame; axis 2 re-orthogonalised, 3 = 1 × 2; default global axes).
  Compliance → D in the material axes → `rotate_D` (Tᵀ D T, engineering-shear Voigt xx yy zz xy yz xz);
  non-positive-definite constants raise. Thermal: material `k` and `alpha` may be lists [v1, v2, v3] along the
  material axes → `conductivity(mat)` (3×3 tensor, `FourierOrthotropic`) / `thermal_expansion(mat)` (Voigt
  6-vector); scalars keep the isotropic code path (hashes unchanged). Graph: MATERIAL `model_type:
  'linear_elastic_orthotropic'` + those keys, `axis_1`/`axis_2` [x,y,z], optional `k1..k3`, `alpha1..3`
  (`graph_to_solver_spec._orthotropic_material`); UI `DesignGraph/OrthotropicFields.jsx`. Adaptive and topology
  use D as is; ROM and uncertainty parametrise E/ν → 422 (`prepare_spec(isotropic_only=True)`); structural
  recalibration (effective E) → 422. Hito `python validate_orthotropic.py [--server …]`: isotropic equivalence,
  off-axis tension exact (Ex(θ), γxy coupling), CFRP cantilever L/h = 40 −0.09 % / −0.21 % vs Timoshenko
  (fibres along / across), rotated conduction patch and free expansion exact. Tests `tests/test_orthotropic.py`.
- `HyperelasticNeoHookean` (`fem/hyperelastic.py`): compressible Neo-Hookean W = μ/2(I₁−3) − μ ln J + λ/2(ln J)²,
  μ/λ from the small-strain E, ν; total Lagrangian (B_NL = sym(Fᵀ∇₀N), material + geometric tangent, checked
  against finite differences), Newton with load steps (`n_load_steps`, node `load_steps`), tangent predictor for
  prescribed displacements, cut-backs (a trial J ≤ 0 is a failed iteration). **Dead loads** (pressure keeps the
  reference normal/area). Thermal coupling → ValueError. Summary `hyperelastic` {min_J, max_green_strain,
  load_factor, curve}; nodal σvM from the Cauchy stress. Hito `python validate_hyperelastic.py [--server …]`:
  uniaxial ±50 %/−30 % and simple shear exact, small-load = linear, large-deflection cantilever α = PL²/EI = 2
  vs Euler elastica +0.03 % (deflection) / +0.02 % (shortening), Newton order ≈ 2. Tests `tests/test_hyperelastic.py`.
- `ViscoelasticMaxwell` (`fem/viscoelastic.py`): generalized Maxwell, E(t) = E₀[g∞ + Σgᵢe^{−t/τᵢ}] with ν
  constant (the whole D relaxes), small strain, quasi-static. Exact recursion of the internal stresses for
  strain linear in the step → each step is (c K₀)Δu = …: K₀ factorised once (splu ≤ 60K free DOF, else AMG-PCG
  per step). Spec: material `prony` [{g, tau}] (Σg < 1), top-level `time` {t_end, n_steps, history [[t, λ]…]}
  (a repeated time = jump, solved instantaneously); graph node `prony_terms`, `t_end`, `time_steps`,
  `load_history` creep|ramp (`t_ramp`)|recovery (`t_unload`). Results = final time; summary `viscoelastic`
  {E0, E_inf, curve (t, λ, max |u|, reactions), creep_ratio}. Hito `python validate_viscoelastic.py [--server …]`:
  relaxation exact (1e-15), SLS creep O(Δt²) (rates 2.00), creep + recovery, cantilever = u_el·E₀J(t) (0.005 %).
  Tests `tests/test_viscoelastic.py`.
- Non-linear / history models (`NONLINEAR_MATERIALS` in solver_routes: J2, Neo-Hookean, Maxwell) run only through
  the plain kernel run: topology / ROM / uncertainty / adaptive get 422. Preflight labels in `MATERIAL_LABELS`.
  UI: `HyperelasticFields.jsx`, `ViscoelasticFields.jsx`; test `MaterialModelFields.test.jsx`.
- `Piezoelectric` (`fem/piezo.py`): linear, stress-charge form σ = cᴱε − eᵀE, D = eε + εˢE, hexagonal 6mm class
  (keys c11 c12 c13 c33 c44 c66 [Pa], e31 e33 e15 [C/m²], eps11 eps33 relative at constant strain; poling = material
  axis 3, optional `axis_1`/`axis_2` like orthotropic: e_g = Rᵀe_mT, κ_g = Rᵀκ_mR). Coupled u + φ (4 DOF/node), one
  symmetric indefinite system [[Kuu, Kuφ], [Kuφᵀ, −Kφφ]] solved directly with symmetric diagonal scaling (without it
  the residual stalls at ~1e-6; `PIEZO_MAX_DOF` 400K). Spec: `physics ['piezoelectric']`, BC `{'voltage': V,
  face_set}` (electrode; the face's φ is fixed), load `{'surface_charge': C/m², face_set}`; electrode charge =
  −reaction of the φ equations. Graph: MATERIAL `model_type: 'piezoelectric'`, BC `bc_type: 'voltage'` (default face
  z0), LOAD `load_type: 'surface_charge'` (C/m², mC/m², µC/m²; default z1); thermal + piezo → 422, electrodes without
  a piezo material → 422. `generate_cantilever` also tags the side faces `y0 y1 z0 z1`. Summary `piezo`
  {electrodes [{voltage_V, charge_C}], min/max potential, max_field_V_m, d_pC_N}. UI `DesignGraph/PiezoFields.jsx`
  (PZT-5H preset). Hito `python validate_piezo.py [--server …]`: datasheet d31/d33/d15/ε33ᵀ within 0.5 %, converse
  effect + free capacitance, open-circuit sensor voltage, d15 shear, blocked stress, poling along x — all exact
  (1e-13); server: graph → run → φ field → |u| exact. Tests `tests/test_piezo.py`.
- **Generic extra result fields** (newer physics): the kernel result may carry `extra_fields {key: nodal array}`
  + summary `extra_fields [{key, label, unit}]` → HDF5 `fields/x_<key>/step_0` → `/surface` packs `x_<key>` with
  header `extra_fields` (min/max) → Results viewer lists them (`resultsField.availableFields/fieldMeta`).
- Mechanical BC nodes honour `face_set` on parametric meshes (before, only `node_set` was read, default `fixed`).
- `NewtonianFluid` (`fem/stokes.py`): steady incompressible **Stokes** flow (creeping, inertia neglected),
  Taylor-Hood P2-P1 (velocity on all T10 nodes, pressure on corners; T4 → ValueError), Laplacian form μ∫∇w:∇v, so
  a face without velocity BCs is a "do nothing" outlet (μ∂v/∂n − p n = 0, i.e. p = 0) or carries a `pressure` load
  (inlet pressure, positive pushes into the fluid). Velocity BCs reuse `dofs`/`values` (no-slip = fixed, slip =
  roller, inlet = values [m/s]); `gravity` uses ρ. Saddle system solved directly (μ-normalised, `FLUID_MAX_DOF` 400K);
  if every boundary node has its normal velocity prescribed the first corner pressure is pinned to 0
  (`stokes.is_enclosed`). Summary `fluid` {mu, rho, max_velocity_m_s, min/max pressure, flow_rates per referenced
  face set (outward ∫v·n dA), mass_balance_error, reynolds (ρ·vmax·smallest bbox extent/μ; `warnings` when > 1),
  wall_force_N, max_shear_rate_1_s}; extra fields vmag/vx/vy/vz [mm/s] and p [Pa]; no displacement field.
  Graph: MATERIAL `model_type: 'newtonian_fluid'` + `mu` (rho default 1000), BC `bc_type: 'velocity'` (vx, vy, vz,
  `unit` m/s|mm/s), pressure LOAD on the parametric beam via `face_set`; thermal / electrodes → 422. Topology / ROM /
  uncertainty / adaptive → 422. UI `DesignGraph/FluidFields.jsx` (presets). Hito `python validate_fluid.py
  [--server …]`: plane Poiseuille (profile, Q, linear p, wall force Δp·A), Couette (wall shear μU/H·A) and
  hydrostatics in a closed box exact (1e-10); square duct vs Fourier series −0.125 % at h = a/3, order 3.9; mass
  balance 1e-12. Tests `tests/test_fluid.py`.
- **Steady laminar Navier–Stokes** (`stokes.solve_ns`): material `inertia: true` (graph MATERIAL `flow_model:
  'navier_stokes'`, needs ρ > 0; absent → Stokes, hashes unchanged). Galerkin convection ∫w·ρ(v·∇)v (degree-5 rule,
  geometry cached on the mesh), Stokes start → Picard (Oseen) until the step < 2 % (max 8) → Newton (C + J, exact
  Jacobian, checked vs finite differences) with backtracking; on failure ρ is ramped (2, 4, 8, 16 steps), then
  ValueError. Warning when element Re ρ|v|h/μ > 100 without SUPG, and when Re > 2000 (turbulent, not modelled).
  Summary `fluid.model` stokes|navier_stokes, `fluid.navier_stokes` {iterations, picard/newton, continuation_steps,
  newton_residuals, element_reynolds_max, curve}. UI toggle in `FluidFields.jsx`. Hito `python validate_navier_stokes.py
  [--server …]` (~1 min): Kovasznay Re 40 (velocity order 3.16, pressure 2.11, Newton quadratic), Poiseuille with
  inertia exact, Stokes limit, lid-driven cavity Re 100 within 0.21 % of the 1024² reference (Ghia 129²: 1.4–3.4 %).
  Tests `tests/test_navier_stokes.py`. Still steady and laminar only (no turbulence, no transient).
- **SUPG** (`stokes.supg`, opt-in: material `stabilization: 'supg'`, graph MATERIAL `stabilization` with
  `flow_model: 'navier_stokes'`, UI switch in `FluidFields.jsx`; absent → unchanged results and hashes; on Stokes →
  ValueError). Residual-based ∫τ(v·∇w)·r, r = ρ(v·∇)v + ∇p − μΔv − f (body force = gravity / body_force loads),
  τ = ((2|v|/h̃)² + (12ν/h̃²)²)^(-1/2), h̃ = h/2; Δv and ∇p from the straight corner geometry (exact on straight T10).
  No PSPG (Taylor-Hood is inf-sup stable). Exact Jacobian incl. ∂τ/∂v (checked vs finite differences), Picard uses
  the frozen Oseen form. Summary `fluid.navier_stokes.stabilization`. Hito case 5 of `validate_navier_stokes.py`:
  Poiseuille stays exact; cavity Re 1000, n = 20: SUPG 0.04–0.18 % vs Marchi Table 6 (Galerkin 0.4–0.8 %); n = 28
  0.4–0.55 % vs 1.4–1.6 %; n ≤ 12 neither is accurate. Costs accuracy on well-resolved flows (Kovasznay Re 40
  velocity order 3.16 → 2.37): recommend it only for high element Re.
- **RANS k-ε** (FASE 10.4, `fem/rans.py`): steady turbulent flow, material `turbulence` {model k_epsilon, wall_distance
  m (empty = ½ wall-element height), inlet_intensity, inlet_length_scale, max_iter 400, tol 1e-6, relax 0.3, cfl 5,
  cfl_max 1e4} with `inertia: true` (graph MATERIAL `flow_model: 'rans_k_epsilon'` + `wall_distance_mm`,
  `inlet_intensity` %, `inlet_length_mm`; velocity BC `turbulence_intensity` %, `turbulence_length_mm`; absent →
  laminar paths and hashes unchanged). Standard Launder–Spalding k-ε, ν_t = C_μkT with Durbin's realizability bound,
  production ≤ 10ε, p* = p + ⅔ρk. **Wall functions** (Mohammadi–Pironneau): no-slip BCs become walls whose mesh
  boundary sits at δ from the real wall; u_τ from |v_t| by inverse Reichardt, friction β = ρu_τ/u⁺ (Robin, P2 face mass,
  Newton-linearised: the lagged secant 2-cycles at δ⁺ 200), wall k = u_τ²/√C_μ, ε = u_τ³/(κ_ε δ) with κ_ε = 0.433 (the model's own log constant). No
  penetration via per-node projectors on the wall-face normals (exact DOFs on axis-aligned nodes, penalty otherwise):
  concave edges constrain every normal (k, ε free there), **convex edges are left free** (the averaged normal made a
  jet down the face of a backward step); wall nodes on the rim of an inlet (sharing a *non-wall* face with inlet nodes)
  take no slip + inlet k, ε (counting wall faces blocked a 5 mm band behind every inlet → separation, divergence). k, ε
  are P1 on the 8 sub-tets of each T10 (`IsoP1`), Galerkin + SUPG; momentum = symmetric viscous form with μ + ρν_t
  at the degree-5 points + Picard SUPG incl. the ∇μ_t term. Segregated pseudo-time Picard (local Δτ, CFL ×1.3 per
  iteration, halved when the residual doubles — a "shrink when not falling" rule stalled the channel at CFL 1).
  Kernel `_solve_fluid` → summary `fluid.model 'rans_k_epsilon'`, `fluid.turbulence` {converged, iterations,
  wall_distance_m, y_plus min/mean/max, u_tau_max, nut_ratio_max, inlet k/ε, curve}, warnings (not converged, mean
  y⁺ < 15 or > 300); extra fields k, eps, nut_ratio. UI `FluidFields.jsx` (`TurbulenceFields`, `InletTurbulenceFields`
  in the velocity BC), Results rows. Hito `python validate_rans.py [--server …] [--no-step]` (~10 min local): channel
  Re_τ 2000 equilibrium 2e-7, u_τ 5e-4, Reichardt 1.1 % (50 < y⁺ < 400), wall k⁺ = 1/√C_μ, c_f −3.3 % vs Dean, U_b⁺
  spread 1.2 % for δ⁺ 30–200 (all converged); backward step (Driver–Seegmiller) **informative**: x_r/H 5.45 (exp. 6.26, k-ε band
  5–5.5) but no strict convergence (2-cycle at a step-face node: residual 1e-4…1e-3 at mesh 0.4, 0.2 at 0.6, x_r
  unchanged; not cured by friction / wall-value / velocity relaxation (friction relaxation broke δ⁺ ≥ 100) or CFL — next step: true
  BDF2 time marching). Server: Gmsh duct 100×20×20 mm, water 1 m/s, converged in 53 it, y⁺ 133. Gmsh slab / duct
  meshes converge in 36–61 it. Tests `tests/test_rans.py`. Stratified σ-layer model: see «3-D stratified» below.
- **k-ω SST** (`turbulence.model 'k_omega_sst'`, graph `flow_model: 'rans_k_omega_sst'`, UI toggle «RANS k-ω SST»):
  Menter–Kuntz–Langtry 2003 (F1/F2 blending, ν_t = a₁k/max(a₁ω, S F2), P̃ ≤ 10β*kω), same discretisation, wall
  functions, URANS and outputs as k-ε (internally the `eps` slot holds ω; summary/fields give ε = β*kω plus field
  `omega` [1/s]). F1/F2 need the distance to the physical wall: `rans.wall_distance_field` (KD-tree on subdivided
  wall faces) + δ. Wall ω = u_τ/(√β* κ_ω δ), κ_ω = √((β₁/β* − α₁)√β*/σ_ω1) = 0.408 (own log layer; Menter's
  automatic √(ω_log² + ω_vis²) made the step worse, 7.68). Cross diffusion **implicit in ω** as an advection with
  −2(1 − F1)σ_ω2∇k/ω (explicit: k 2-cycles in the channel's outer layer). Steady iteration: SST only, the CFL cap ÷ 5
  when the residual is not halved within `CFL_WINDOW` 25 it (step-face limit cycle at CFL 1000, gone at ≲ 20; a fixed
  CFL 20 never ends the channel start-up, which goes through v ~ 500 from the Stokes start). Hito sections 4–5 of
  `validate_rans.py [--sst-only]`: channel c_f −1.4 % vs Dean (k-ε −3.3 %), Reichardt 1.4 %, ω log law 4.3 %, U_b⁺
  spread 0.9 % δ⁺ 30–200; backward step converges strictly (181 it, k-ε never does) but x_r/H 7.50 on the 4K mesh,
  6.93 on 9.4K (URANS; steady 2-cycles there) vs 6.26: SST + wall functions overpredicts and improves with the
  mesh. Server: duct with both models. Tests in `tests/test_rans.py`.
- **Transient Navier–Stokes / URANS** (FASE 10.4, `fem/ns_transient.py` + `rans.solve_rans(time=)`): spec `time`
  {t_end, n_steps | dt, scheme bdf2 (BE first step) | be, n_output} on a Navier–Stokes material (Stokes + time → 422).
  Laminar: semi-implicit BDF2, convection linearised about v* = 2vⁿ − vⁿ⁻¹ (one saddle solve per step, 2nd order;
  `iterations` > 1 adds Picard sweeps), consistent P2 mass; linear solves = GMRES preconditioned with the LU of an
  earlier step, refactorised past `REUSE_MAX_IT` 25 iterations (TG 16² 27 s → 10 s). BC / load `history` [[t, f]]
  (cached as arrays: per-node BCs with long series were 70 % of the time); `initial` rest | (3,) | (N,3) |
  'steady'; no SUPG (→ 422). Outputs: snapshots, probe curves (v, p every step), force history on every face-set BC
  prescribing all 3 components (consistent reactions incl. inertia), kinetic energy, Courant. URANS: global Δt, BDF2
  on momentum (consistent mass, SUPG residual with ρ(a0v − v_hist)/Δt and the (2a0/Δt)² τ term) and k, ε (lumped),
  Picard sweeps per step (`inner_iterations` 8, `inner_tol` 1e-4), `steady_tol` stops at a steady state, `initial`
  rest (default; the old Stokes start gave v 20× too large and took forever to decay) | steady (pseudo-time first),
  `average_from` → time-mean fields; constant BCs only (histories → 422). Kernel: `_fluid_transient_summary` →
  `fluid.transient` {scheme, dt, times, courant_max, kinetic_energy, forces [{label, curve, final_N}], probes
  {columns t vx vy vz p [k]}, URANS steps_done, inner_converged, steady_reached, curve, mean}; series fields vmag/vx/
  vy/vz/p (+ k, eps), URANS mean fields vmean, vxmean…, pmean, kmean. Graph: MATERIAL `transient` + `t_end`,
  `time_unit` s|min|h, `time_steps`, `scheme`, `n_output`, `probes`; URANS `inner_iterations`, `steady_tol`,
  `urans_initial`, `average_from`; velocity BC `t_ramp` (ramp 0 → 1) or `history` (steady studies drop them: hash
  unchanged). UI `FluidFields.jsx` (`FluidTransientFields`, `InletRampField`), Results rows. Hito `python
  validate_ns_transient.py [--server …] [--no-cylinder] [--no-step]` (~85 min local): start-up Poiseuille orders
  BDF2 2.03 / BE 0.99, 1.4 % vs the series (4 P2 across); Taylor–Green Re 100 4.2 % → 0.58 %, order 2.85 (P2);
  Schäfer–Turek 2D-2 cylinder (15.8K nodes, Δt 0.01, 8 s, ~43 min): c_D,max 3.2456 (ref 3.22–3.24), c_L,max 1.0203
  (0.99–1.01), St 0.3065 (0.295–0.305) — checked within 3 % (coarse: 24 P2 edges on the cylinder); backward step
  URANS from the steady iterate (Δt 2.5e-4, U Δt/H 0.87): reattachment moves 5.45 → **6.23** within ~40 steps (exp.
  6.26; plausible with the Durbin bound) and stays (means over 0.01–0.02 / 0.02–0.06 s and the field at 0.1 s
  agree), but ~1e-3 change per step remains, wandering along the lower wall downstream and at the outlet (not
  shedding: shear-layer σ(v_x) 0.01 % U) — no strict steady convergence still; BE with Δt 1e-3 does not converge
  the sub-iterations. Server: duct + 0.5 s ramp, 40 steps, probe, wall forces, `/surface?step=`. Tests
  `tests/test_ns_transient.py`, URANS in `tests/test_rans.py`.
- `LinearMagnetic` (`fem/magnetic.py`): linear **magnetostatics in current-free regions** with the total scalar
  potential ψ [A]: H = −∇ψ, B = μ₀μr H + Br, ∇·B = 0 → the conduction operators of `thermal` (scaled by 1/μ₀) with
  the magnet source ∫∇w·Br/μ₀. One material region (scalar μr, uniform remanence Br [T] in global axes); coils (MMF
  across a core cut) and saturation below. BC `{'magnetic_potential': ψ, face_set}` = equipotential pole face against ideal iron
  (B normal); the ψ difference between two faces is the MMF (a coil's N·I enters as the jump across a cut, e.g. the
  toroid hito); load `{'magnetic_flux': Bn [T], face_set}` (positive enters); free faces are flux walls (Bn = 0).
  No potential BC → node 0 pinned (imposed fluxes must balance, else ValueError). Mechanical/thermal conditions →
  error. Summary `magnetic` {mu_r, Br_T, max_B_T, max_H_A_m, min/max potential, poles [{potential_A, flux_in_Wb}]
  (flux = reaction ×μ₀), flux_loads, field_energy_J = ½∫μ|H|², and with two potential levels, no magnet and no
  flux load: mmf_A, flux_Wb, permeance_H (= inductance for 1 turn), reluctance}; extra fields Bmag/Bx/By/Bz [T],
  Hmag [kA/m], psi [A]. Graph: MATERIAL `model_type: 'linear_magnetic'` + `mu_r`, `Br_x/Br_y/Br_z`; BC `bc_type:
  'magnetic_potential'` (default face `fixed`), LOAD `load_type: 'magnetic_flux'` (T | mT, default `tip`); magnetic
  conditions without the material → 422. Topology / ROM / uncertainty / adaptive → 422. UI
  `DesignGraph/MagneticFields.jsx` (presets steel, NdFeB, ferrite, air). Hito `python validate_magnetic.py
  [--server …]`: bar circuit (B, permeance μA/L, energy), magnet short / open circuit (tilted Br), imposed flux,
  harmonic quadratic ψ — all exact (1e-13); quarter toroidal core permeance μt·ln(b/a)/(π/2) to 1e-6, order 3.7.
  Tests `tests/test_magnetic.py`.
- **Saturation and coils** (`magnetic.py`): material `bh_curve` = `{'model': 'tanh', 'mu_r', 'Js'}` (B = μ₀H +
  Js·tanh(μ₀(μr−1)H/Js)) or `{'model': 'table', 'points': [[H, B]…]}` (PCHIP through (0,0), slope μ₀ after the last
  point; H, B strictly increasing, B/H ≥ μ₀); saturation + Br → error. `solve_nonlinear`: Newton on
  Fint = ∫∇Nᵀ(−B)/μ₀ with the exact tangent (b/h)I + (b′ − b/h)ĥĥᵀ (checked vs finite differences), backtracking,
  linear start at μr initial or tangent predictor from the previous sweep point, excitation sub-steps on failure.
  Coil = BC `{'magnetic_potential': N·I, 'coil': {turns, current, steps}, face_set}` relative to the other pole
  faces (MMF across the core cut; needs a reference BC). Any coil or curve → `FEMKernel._solve_magnetic_sweep`:
  coil potentials swept in `steps` (default 10 with saturation, else 1); summary `magnetic.coils` / `curve`
  (current, λ = NΦ, L secant, L incremental = N²·`differential_permeance` (tangent solve, exact), max B, energy,
  co-energy), `saturation` {model, mu_r_initial, min_mu_r, newton_iterations}; extra field `mur`; material_model
  `saturable_magnetic`. Linear studies without coils keep the old path (hashes unchanged). Graph: MATERIAL
  `saturation` none|tanh|table + `Js` / `bh_points`; BC `bc_type: 'coil'` (turns, current, current_steps, default face
  `tip`). UI `MagneticFields.jsx` (saturation selector, B-H table, saturable presets — typical values, not datasheets)
  and `CoilFields`. Hito cases 7–10 of `validate_magnetic.py`: saturating bar with coil exact (λ, both inductances,
  λI = W + W′, 1e-12), saturated quarter toroid vs ∫b(H(r)) dr 1e-6, order 3.1–3.3, Newton quadratic (3 it). Still one
  material region: no air gaps or coils in air.
- `ThermoPiezoelectric` (`constitutive.py`, `fem/piezo.py`): piezo + one-way thermal coupling, σ = Cᴱ(ε − αΔT) − eᵀE,
  D = eε + κˢE + pΔT with p = Rᵀ[0, 0, p3] (pyroelectric, poling axis). Keys = piezo + `alpha` (scalar or [α1..α3]
  along the material axes), `p3` [C/(m²·K)], `T_ref`, `k` (scalar or list). Spec physics ['thermal', 'piezoelectric']:
  steady conduction first, then the u + φ system with ∫BᵀCᴱαΔT on u and `pz.pyro_vector` (∫∇Nᵀ pΔT) on the φ rows;
  extra field T, summary `thermal` + `piezo.p3_C_m2K`. Plain piezo + thermal → ValueError / 422 (use thermo-piezo).
  Graph: MATERIAL `model_type: 'thermopiezoelectric'` (`_piezo_material` + `_set_physics` thermal keys); without
  thermal conditions it becomes plain piezoelectric (ΔT = 0). `_finalize_physics(spec)` holds the special-material
  physics checks (testable without DB). UI: `PiezoFields thermal` (p3), α/k in «Propiedades térmicas». Hito
  `python validate_thermopiezo.py [--server …]`: clamped σ = −CᴱαΔT and charges ∓p3ΔTA, open-circuit voltage
  (7×7 homogeneous system), linear T → quadratic φ, ΔT = 0 = piezo — all exact (1e-15). Tests `tests/test_thermopiezo.py`.

- **Species transport** (FASE 10.1 + 10.2, `fem/transport.py`): advection–diffusion–reaction of ns species on T4/T10,
  ∂c/∂t + v·∇c − DΔc + Rc = S, given velocity (uniform, or the nodal field of a finished fluid run on the **same mesh**:
  material `velocity: {run_id}`, `FEMKernel._run_velocity`, mesh checked; the hash uses that run's `result_hash`).
  R = decay λ + conversions (`reactions` [{from, to, rate, yield}]) or `reaction: {model: streeter_phelps, kd, ka,
  do_sat}` (BOD → oxygen deficit, extra field DO). SUPG on by default (`stabilization: 'none'` opts out): τ = ((2|v|/h̃)²
  + (12D/h̃²)² + λ²)^-½, h = streamline length h_UGN, h̃ = h/2 on T10, no 1/Δt term; −DΔc exact on straight T10;
  point sources get their SUPG term too (consistency). Conditions by key: BC `concentration` (+ `species`, `history`
  [[t, f]]), loads `species_flux`, `exchange` {k, c_ext}, `species_source`, `point_source` {point, rate}; free faces =
  ∂c/∂n = 0. Top-level `time` {t_end, n_steps, scheme bdf2 (default, BE start) | cn | be | theta, n_output}; without it
  steady. The **initial field is kept at fixed-concentration nodes at t = 0** (BC switches on at 0⁺): overwriting adds
  O(h) interpolant mass. Mass budget (sources, Dirichlet reactions, net advective outflow 1ᵀAc, exchange, reaction)
  integrated with the scheme's own weights → balance error is round-off (1e-15). Matrix factorised once (splu ≤ 300K
  unknowns, else ILU-GMRES). Kernel `_solve_transport` (physics ['transport'], dispatched before thermal): summary
  `transport` {species (max, mass, budget, volume above threshold), peclet_max / courant_max (equal-volume tet size),
  probes (arrival curves, ≤ 500 rows), streeter_phelps, undershoot, times}, fields `x_c<i>`, `x_cmax<i>`, `x_DO`.
  **Transient HDF5**: `fields/x_<key>/step_<n>` in time order + attrs `times`, `final_step`; `/surface?step=n` (default
  last) adds header `times`, `step`, and per series field `min_all`/`max_all` (fixed colour range); ResultsViewer
  `TimeBar` (slider + play). Graph: MATERIAL `model_type: 'scalar_transport'` (`_transport_material`: species list
  with D, decay + `decay_unit` 1/s|1/h|1/d|T90_h, unit, threshold, c0 or Gaussian pulse in mm; `reaction_model`;
  `velocity_source` uniform|run; `transient` + `time_unit`; `probes` mm), BC `bc_type: 'concentration'`, LOAD types
  `point_source` (x, y, z mm), `species_flux`, `exchange`, `species_source`; `t_off` / `history` in the study time unit;
  mixing with other physics → 422. UI `DesignGraph/TransportFields.jsx` (+ test). Topology/ROM/uncertainty/adaptive → 422.
  Hito `python validate_transport.py [--server …]` (~70 s): Ogata–Banks Pe_h 21 SUPG 0.24 % (Galerkin 0.47 %),
  Gaussian pulse + decay 0.24 %, m(T)/m0 = e^(−λT) to 1e-7; 3-D point-source plume 1.4 % SUPG / 1.0 % Galerkin at
  0.3–0.7 m; Streeter–Phelps reactor orders BE 1 / CN 2 / BDF2 2, plug-flow river 0.02 % BOD, critical deficit 0.006 %;
  flux + exchange exact. Server: slip-wall Stokes run → transport on its velocity → probes 0.15 % vs Ogata–Banks.
  Caveats: SUPG costs accuracy on well-resolved flows; on transient T4 fronts it is not better than Galerkin (use T10);
  no discontinuity capturing yet (undershoot reported + warning), fixed Δt only, no warm start from a previous run.
  Ogata–Banks reference must use erfcx (exp(vx/D) overflows; capping it drops a 1 % term). Tests `tests/test_transport.py`.

- **Groundwater flow** (FASE 10.6, `fem/darcy.py`): confined Darcy S_s ∂h/∂t = ∇·(K∇h) + Q on T4/T10, head h [m].
  Material `porous_medium` {K m/s scalar | [K1, K2, K3] along `axis_1`/`axis_2`, `K_zones` [{box [[x0,y0,z0],[x1,y1,z1]] m,
  K}] (element centroid in box, last wins), `Ss` 1/m, `porosity` (pore velocity only), `initial_head`}. BC
  `hydraulic_head` (+ history); loads `recharge` m/s (face), `well` {rate m³/s, + = extraction} on screen faces (spread
  by area) or at a `point`, `leakage` {conductance 1/s, head} (river bed / aquitard, like convection); free faces
  impermeable. `time` {t_end, n_steps, scheme bdf2 (variable-step, BE start) | cn | be, **dt_growth** (geometric
  steps for pumping tests), n_output}; transient needs Ss > 0; steady needs a head BC or leakage. Water budget with the
  scheme's own weights (variable BDF2: a δ_{n+1} − c δ_n = Δt q), balance scaled by gross fixed-head inflow (net ≈ 0
  between two head faces) → 1e-13. Kernel `_solve_darcy` (physics ['darcy']): summary `darcy` {K, zones, heads, max
  |q| / |v| m/d, wells (head, drawdown = area mean on the screen), probes, budget, storage_history}; fields `x_h`
  (+ `x_s` drawdown, series in transient), `qmag`, `vmag`, `vx/vy/vz` **pore velocity in m/d**. `_run_velocity` reads
  the vx unit from the run's `summary_json` (mm/s fluid, m/d Darcy) and the Darcy porosity. `FEMMesh.generate_grid
  (xs, ys, zs, order, transform)`: structured Kuhn-split tets with any grading, faces x0..z1 in parameter space (log
  radial sector for wells; T10 mids at mapped parameter midpoints follow the circle). Thiem needs angular resolution
  too (n_θ 3 → error stalls at 0.3 %; 12 per 90° gives order 2).
  **Aquifer transport**: transport material `porous` {porosity (empty → the Darcy run's), alpha_L, alpha_T} + species
  `retardation` R ≥ 1: n_e R ∂c/∂t + n_e v·∇c − ∇·(n_e 𝔻∇c) + n_e R λc = S, Bear–Scheidegger 𝔻 = (D + α_T|v|)I + (α_L −
  α_T)vvᵀ/|v| (Galerkin at quadrature points, SUPG residual 𝔻_e:∇∇N with the centroid tensor), τ with 𝔻_L = D + α_L|v|
  and Rλ; decay / conversions on dissolved + sorbed mass, masses total. Without `porous` the old operators are used
  (results unchanged). Graph: MATERIAL `model_type: 'porous_medium'` (`_porous_material`: K + `K_unit` m/s|cm/s|m/d,
  `Kz_ratio`, `K_zones` mm, Ss, porosity, initial_head, transient + dt_growth, probes), BC `bc_type: 'hydraulic_head'`
  (`head`), LOAD `well` (unit m³/s|L/s|m³/h|m³/d, `at_point` + x/y/z mm, default face `tip`), `recharge` (mm/d|mm/año|m/s,
  default `z1`), `leakage` (`conductance` + 1/d|1/s, `head`); transport MATERIAL `porous`, `alpha_L`, `alpha_T`,
  `porosity`, species `retardation`; `velocity_source: run` accepts Darcy runs. UI `DesignGraph/DarcyFields.jsx`
  (aquifer presets, zones, piezometers) + `ProbeList` shared from TransportFields (+ tests). Hito `python
  validate_darcy.py [--server …]` (~50 s): Thiem 0.078 % order 1.99; Theis (R 10 km, Δt 15 s → 6400 s) 0.11 % at
  1/10/50 m, budget 7e-13; recharge→leakage and K zones in series exact; Ogata–Banks with R = 2 + α_L 0.06 %; 3-D
  anisotropic pulse 0.50 % (320 steps; 80 steps give 1.1 %: time error of the scheme, identical to molecular D);
  Darcy → transport coupling 0.04 %; server: Darcy run → transport run (porosity from the run) 0.023 %. Tests
  `tests/test_darcy.py`. Not done: unconfined (water-table) aquifers, seawater intrusion, multiple materials.
- **MODFLOW 6 contrast** (FASE 10.8, `app/design/services/mf6/`): `POST /api/design/solver/<run>/modflow` [{settings:
  {cells [nx, ny, nz], refine}}] on a done Darcy run → SimulationRun `purpose='mf6'` (parent = the kernel run) + job
  `mf6.solve` (queue solve); shared route helper `_external_contrast` with CalculiX (`/calculix`), 422
  `modflow_unsupported` (`service.check`: porous medium + darcy physics, no history, scalar initial head). `model.py`
  (DB-free): `box_of` (mesh volume = its bbox, else ModelError), `grid_lines` = the unique corner coordinates when they
  form a tensor grid (generate_grid), else per axis max(distinct corner coordinates − 1, extent / mean edge) uniform
  (the parametric cantilever is not a tensor grid: the mean edge alone gave 23 × 1 × 1), `refine`, ≤ `MAX_CELLS` 2M;
  `Grid` (index along x, y, z; MODFLOW layer 1 on top, row 1 at max y). Head BC on a face → **GHB with the half-cell
  conductance** K_n A / (Δ/2) (a CHD would sit Δ/2 inside), leakage → GHB 1 / (1/(C A) + Δ/(2 K_n A)), recharge / face
  wells → WEL per cell face (A share), point well → WEL in its cell; a cell face belongs to a face set when its centre
  lies on one of the set's triangles. K diagonal only (rotated axes → ModelError), zones by cell centre (last wins), S_s
  → STO (`iconvert` 0), TDIS one period, `n_steps`, TSMULT = `dt_growth` (MODFLOW: backward Euler only), IMS CG
  (dvclose 1e-10, rclose 1e-11 — tighter fails to converge). `read_heads` (binary, double, header `<iidd16siii`, one
  record per layer), `read_budget_discrepancy` (list file), `interpolate` (trilinear on the cell centres, linear
  extrapolation in the outer half cells). `service.build_result` → the kernel's Darcy result dict: `h` (+ `s`, series
  at the kernel's output times) on the kernel mesh, field `dh` = MODFLOW − kernel (interpolation smears K jumps: read
  the contrast, not `dh`, there), summary `modflow` {version, wall_s, command, cells, grid, n_ghb, n_wel,
  budget_discrepancy_pct, scheme} + `contrast` {kind darcy, head_range_m, max_abs_dh_m, rms_dh_m, rel_max, rel_rms at the
  cell centres (kernel field by its shape functions), cells within `WELL_EXCLUSION` 2 cells of a point well left out
  (`excluded_near_wells`: cell sink vs point sink), probes [head kernel / mf6, max |Δh| along the curve, drawdowns]}.
  `command()`: `MF6_COMMAND` → `mf6` on PATH → `docker run caeviewer-mf6` (`MF6_DOCKER_IMAGE`, `docker/modflow.Dockerfile`,
  conda-forge modflow6 6.8.1); `MF6_TIMEOUT_S`, `MF6_KEEP_WORKDIR`. UI: the Results button (`CalculixTools.jsx`,
  `solverFor`: darcy → MODFLOW, structural → CalculiX) opens the mf6 run (no `against`: `/surface?against=` needs u);
  rows «Solver externo / Contraste con el kernel / Piezómetro» (`modflowRows`). Catalog card `modflow6` (analysis
  `groundwater`, icon water). Hito `python validate_modflow.py [--no-server]` (~90 s): three K zones in series exact in
  both (kernel 1e-13, MODFLOW 1e-9 = IMS closure) at 30 / 60 cells (zone limits on grid lines: off-grid limits put
  each code's zone elsewhere); top-face recharge vs Dupuit's parabola 7e-5 / 3e-5, kernel ↔ MODFLOW 3e-5 → 1.2e-5;
  leaky top face + side extraction RMS 1.6e-3 (max 9.6e-3 on the head / leakage edge, singular, halves with h); steady
  point well, far field 1.9e-3; Theis in a one-layer slab (60 geometric steps, BE) kernel −0.4…−0.8 %, MODFLOW
  +0.5…+1.0 %; non-prismatic domain refused; server: graph aquifer 1000 × 50 × 50 m (river, lake, recharge, well) →
  688 cells, |Δh| max 4.3e-3 / RMS 1.3e-3 of the range, CalculiX on a Darcy run and MODFLOW on a structural run → 422.
  Tests `tests/test_mf6.py`, `CalculixTools.test.jsx`. Not done: DISU (overhangs / cavities), unconfined layers,
  time-varying conditions (transport: GWT below).
  **DISV** (`mf6/disv.py`, DB-free; `model.make_grid`: DIS when the mesh fills its bounding box, else DISV; settings
  `grid` 'dis' | 'disv' forces one, the route accepts it): domain = **single-valued top and bottom** over the footprint
  (boundary faces with |n_z| < `WALL_TOL` 0.1 are walls — the chord triangles of a curved T10 wall tilt by sagitta /
  height, 0.02 for 40 m edges on R 500 m: a 1e-6 threshold made them top / bottom and halved the wall area —; the up /
  down faces' projected areas must each equal the footprint's, `AREA_TOL` 1e-3, else ModelError: cavity / overhang).
  Footprint = shapely union of the projected top triangles; plan cells = **Voronoi cells of a rectangular lattice**
  (`cells` [nx, ny, nlay] over the footprint box, default the mean edge; lattice points within `MARGIN` 0.25 h of a wall
  dropped) clipped to it (interior = the lattice rectangles, so generator connections are perpendicular to the shared
  edge as MODFLOW's CVFD assumes; a box gives the DIS cells), split regions keep the generator's piece (lost area > 1e-6
  → error), vertices snapped by KD-tree pairs (shared edges), rings clockwise; `nlay` equal fractions of the local
  thickness, top / bottom at the plan **centroid** (exact volume). `VGrid`: ids (c, l) → MODFLOW `layer cell`, arrays
  (ncpl, nlay), `mf_order`, `store` (head records ncol = ncpl), `cell_of` = nearest generator, `candidate_faces` (wall
  faces per layer: area = edge × layer thickness at the edge, half = generator ↔ edge distance, K_n = k11 k22 / (k22 n_x²
  + k11 n_y²); top / bottom: plan area / |n_z|, K33) — top / bottom matched by `on_triangles`, walls by the **nearest wall
  triangle** (`Prism.nearest_wall`, exact point–triangle distance) and its face set; `interpolate` = linear on the
  generators' Delaunay triangles (default qhull options: `QJ` made slivers of collinear hull points with a NaN
  transform; outside → nearest non-degenerate triangle, linear extrapolation; one row → 1-D) × linear between layer
  centres in σ. Summary `modflow.discretization` DIS | DISV + `notes`; UI row «Rejilla». GWT on a DISV flow model →
  ModelError (GWT stays DIS). Hito section 1e of `validate_modflow.py [--disv-only]` (~50 s): DISV on a box = DIS (same
  centres, GHB / WEL, |Δh| 2.7e-8 m); Thiem annulus (curved walls) MODFLOW 7.3e-3 → 2.1e-3 → 5.4e-4 at 10 / 5 / 2.5 m
  (order 1.87), kernel ↔ MODFLOW 7.2e-3 → 4.1e-4; sloping base 5 → 25 m vs Dupuit 2.7e-3 → 1.9e-4, kernel ↔ MODFLOW
  4.5e-4 (the 3-D kernel is 5.4e-4 off Dupuit); L-shaped aquifer (lake, leaky river, recharge) max 7.0e-3 → 4.2e-3 / RMS
  1.4e-3 → 6.8e-4 (max at the re-entrant corner); unstructured Gmsh T10 island (curved wall, recharge, sea level)
  kernel ↔ MODFLOW 1e-3, both ~2e-3 off Dupuit (top recharge adds a vertical gradient); slab with a cavity refused;
  server: the graph aquifer with `grid: 'disv'` through the queue, `grid: 'disu'` → 422. A point well near which the
  contrast grows with refinement is left out (3-D point sink on the fixed kernel mesh vs a cell sink). Tests
  `tests/test_mf6.py` (DISV block).
- **MODFLOW 6 GWT** (FASE 10.8, `app/design/services/mf6/gwt.py`, DB-free): the same `POST /<run>/modflow` on a done
  **aquifer transport** run (material `scalar_transport` + `porous`, velocity `{run_id}` of a steady Darcy run) → one
  simulation with the Darcy run's flow model (`model.build`) + one GWT model per species (GWF6-GWT6 exchanges: MODFLOW
  computes its own flow). ADV `TVD`; DSP diffc = D, alh = alv = α_L, ath1 = ath2 = atv = α_T (XT3D: 11 s without it, 1.6e-5
  apart); MST porosity (the transport's, else the Darcy run's — filled before `TransportModel`), FIRST_ORDER_DECAY on both
  phases, R → SORPTION LINEAR with bulk density 1, K_d = (R − 1) n_e. Concentration BC on a face → the inflow
  concentration of that face's GHB rows (AUXILIARY `conc<s>` + SSM): a **flux-type** inlet (the kernel fixes c on the face;
  the two analytic solutions differ by 4e-2 at α_L/L 0.01); settings `inlet: 'fixed'` (or a face without GHB rows) → CNC
  in the face's cells (½ cell inside, order 1). `point_source` / `species_source` → SRC; recharge / injection wells,
  `species_flux`, `exchange`, reactions between species, histories, dt_growth, nodal initial arrays, uniform velocity →
  ModelError (422 `modflow_unsupported`). TDIS t_end / n_steps (backward Euler: run the kernel with scheme `be` for a strict
  contrast); IMS BICGSTAB with the closure **scaled by the problem's concentrations** (BC values, initial maximum,
  sources·T/(n_e V)), relative rclose 1e-8: absolute 1e-12 on c ~ 50 hit the caps every step (560 s → 36 s on 13K cells ×
  120 steps). `service.build_gwt_result` → the kernel's transport result dict: `c<s>` series (+ t = 0 from the initial
  field) by trilinear interpolation, `dc<s>` = MODFLOW − kernel; summary `modflow` {model gwt, cells, grid, dt, advection,
  porosity, α, inlet, n_cnc, n_src, notes, budget_discrepancy_pct of gwt0} + `contrast` {kind transport, species [max_abs_dc,
  rel_max, rel_rms at the cell centres, mass_kernel (n_e R × exact ∫ of the T10 field, `kernel_integral`) / mass_mf6 (n_e R
  Σ c V), rel_mass, mass ratios vs each code's own initial mass, cells within `WELL_EXCLUSION` cells of a point source or
  well left out (`excluded_near_points`), probes]}. **Settings** of the POST ({cells, refine, inlet}) are read from the
  contrast run's `solver_config.external.modflow` (before they were read from the kernel run's spec: never applied) and
  enter its hash (`run_hash(parent, settings)`). `grid_lines` fallback for non-tensor meshes: per axis between extent / h
  and 4 extent / h cells (one per distinct corner coordinate gave 617K cells for an unstructured 1.9K-tet beam). Run list
  `porous_transport` → UI `solverFor` 'gwt' («Contrastar con MODFLOW 6 GWT»; other transport → OpenFOAM), `modflowRows`
  (GWT header, «Entrada de concentración», per-species rows shared with `foamRows`). Hito `python validate_mf6_gwt.py
  [--no-server] [--server-only] [--quick]` (~4 min): column with water entering at c = 1 (BE 2000 steps, 100 / 200 cells)
  MODFLOW vs flux-type Ogata–Banks 2.6e-3 → 1.6e-3, kernel vs fixed-type 1.6e-3, code difference − analytic difference
  1.9e-3 → 5.6e-4; CNC inlet kernel ↔ MODFLOW 7.5e-2 → 3.3e-2 → 1.4e-2 (order 1.2); Gaussian pulse R 2 + decay (0.2 m
  section: MODFLOW has one cell across it) kernel ↔ MODFLOW 1.1e-2 → 2.0e-3, mass / e^(−λT) +4.8e-5 in both; 2-D
  point-source plume RMS 1.0e-2 → 4.9e-3 (max 8.7e-2 next to the excluded cells), injected mass MODFLOW 2e-7, kernel 8e-5;
  refusals; server: Darcy study 200 × 20 × 10 m with a pumping well → nitrate (R 1.5, decay 0.01/d, 60 d) on its velocity
  → GWT 13.4K cells 36 s, |Δc| 3.1e-2 / RMS 1.4e-2 of the range, mass −3.8e-2 (inflow inlet; 1.8e-2 / +2.2e-2 with CNC),
  OpenFOAM on that run and MODFLOW on a uniform-velocity transport → 422. Tests `tests/test_mf6.py`,
  `CalculixTools.test.jsx`. Not done: reactions between species (GWT has no chain decay), unconfined / DISV flow under
  GWT, sorption isotherms other than linear.
- **OpenFOAM contrast** (FASE 10.8, `app/design/services/foam/`): `POST /api/design/solver/<run>/openfoam` on a done
  species-transport run → SimulationRun `purpose='foam'` + job `foam.solve` (queue solve), same `_external_contrast`
  route helper (422 `openfoam_unsupported`). `case.py` (DB-free): `poly_mesh` = the study tets (corners; T10 mids
  dropped) as an OpenFOAM polyMesh (tets oriented positively, faces outward of the owner, internal faces sorted by
  (owner, neighbour), boundary triangles grouped per face set used by a condition, rest `walls`); one case per species:
  uniform U (velocity from a run → CaseError: a cell-averaged nodal field is not discretely solenoidal),
  `concentration` → fixedValue, `species_flux` → fixedGradient q/D (refused on faces the flow crosses: FV adds φc
  there, the kernel's natural term does not), free → zeroGradient, `species_source` / `point_source` → fvOptions
  semiImplicitSource (specific / absolute, selectionMode points), **decay → `scalarCodedSource` `eqn -= fvm::Sp(λ, T)`**
  (ESI's semiImplicitSource adds fvm::SuSp(Sp, T) on the right-hand side: a sink is lagged explicitly → a steady closed
  box was singular, PBiCGStab NaN; coded sources compile with wmake ~10 s and are refused as root → the Docker
  command copies the case to an unprivileged user's home, `su - foam`, copies back); exchange, reactions between
  species, porous media, histories, CN / theta, dt_growth → CaseError. Schemes: linearUpwind grad(T), laplacian
  Gauss linear corrected, **gradients leastSquares** (Gauss linear: 1.4e-2 on a linear profile; leastSquares 1e-12),
  **GAMG / GaussSeidel** (PBiCGStab / DILU broke down to NaN on a 48K-cell box at any tolerance); steady =
  steadyState pseudo-iterations (relTol 0.05, `residualControl` T 1e-10, ≤ `STEADY_MAX_ITER` 2000; one step with 60
  non-orthogonal correctors took 235 s on 48K cells), transient = backward (BDF2) | Euler, Δt = t_end / n_steps, 3
  correctors, written at the kernel's output steps. `to_nodes` = per-node least-squares linear fit of the surrounding
  cell centres (2-ring where rank-deficient; exact for linear fields), mids = edge mean. `service.py`: `command()`
  `FOAM_COMMAND` → `scalarTransportFoam -case` on PATH → Docker `FOAM_DOCKER_IMAGE` (opencfd/openfoam-default:2406,
  `available()` checks the image is pulled), `FOAM_TIMEOUT_S`, `FOAM_KEEP_WORKDIR`; `build_result` → the kernel's
  transport result dict (fields `c<s>` (+ series), `dc<s>` = OpenFOAM − kernel), summary `openfoam` {version, wall_s,
  cells, scheme, dt, cases [wall_s, steady_iterations, steady_converged, linear_iterations]} (not converged → warning,
  converged false) + `contrast` {kind transport, species [max_abs_dc, rel_max, rel_rms at the cell centroids (kernel
  by its shape functions), mass_kernel (exact ∫ of its T10 field) / mass_foam (Σ cV), rel_mass, transient mass ratios
  vs each code's own initial mass, cells within `SOURCE_EXCLUSION` 3 mean edges of a point source left out, probes
  (nodal fields at the point, max |Δc| along the curve)]}. UI: Results button `solverFor` transport → OpenFOAM, rows
  `foamRows`; catalog card `openfoam` → integrated. **Not in the worker image** (the worker needs Docker or OpenFOAM
  on PATH). Hito `python validate_openfoam.py [--no-server] [--quick]` (~3 min): linear profile kernel 2e-15 /
  OpenFOAM 3.5e-11; advection–diffusion–decay vs the exponential (20 / 40 elements) kernel 5.2e-5 → 1.3e-5, OpenFOAM
  4.3e-4 → 1.2e-4 (order 1.8), kernel ↔ OpenFOAM 5.3e-4 → 1.6e-4, mass −4.2e-4 → −6.1e-5; volume source parabola
  OpenFOAM 1.0e-3 → 1.8e-4 (order 2.5); closed box point source + decay λ∫c dV = q to 1e-12 in both, field away from
  the source 1.4e-2 → 9.0e-3; Ogata–Banks (BDF2 both) kernel ↔ OpenFOAM 2.1e-3 → 1.2e-3, probe 0.8680 / 0.8681
  (analytic 0.8679); Gaussian pulse with decay m(T)/m(0) vs e^(−λT) +1.7e-5 in both; refusals; server: channel tracer
  (uniform v, decay, BDF2, probes) through the queue 806 cells 14 s, |Δc| 2.0e-3 / RMS 6.2e-4 of the range, mass
  −1.8e-5, MODFLOW on a transport run and OpenFOAM on a structural run → 422. Tests `tests/test_foam.py`,
  `CalculixTools.test.jsx`. Not done: velocity from a fluid run (needs a conservative face flux), interFoam, exchange /
  reactions / porous transport.
- **OpenFOAM laminar flow contrast** (FASE 10.8, `foam/flow.py`, DB-free except `kernel_flow`): the same `POST
  /<run>/openfoam` on a done **Navier–Stokes** run (`service.check` / `solve` dispatch on `flow.is_flow`; Stokes, RANS,
  gravity / body forces, `initial_velocity`, BCs on references, node BCs with history, CN / theta, > `MAX_STEPS` →
  422). `build`: the 8 sub-tets of each T10 as polyMesh; face BCs → patches `velocity` (fixedValue, `history` →
  uniformFixedValue table), `slip` (normal component fixed to 0 on a face with |n·e_i| > 1 − `NORMAL_TOL`, else
  CaseError), `pressure` (load P → p fixedValue P/ρ, U zeroGradient), `free` (p 0, U zeroGradient), walls;
  node-set velocities → `nodal` patches (sub-triangles kept). `run`: `DUAL_COMMAND` = **`polyDualMesh 80`** (one
  polyhedral cell per kernel node; on the sub-tets the FV was first order: Poiseuille Q +9.5 %) + writeCellCentres /
  Volumes (0/C, V removed before the solve), nodal profiles written on the dual boundary faces (`read_dual_boundary`,
  `nodal_patch_values`: nearest kernel sub-triangle, clipped barycentric), then `simpleFoam` (SIMPLEC consistent, U
  relax 0.9, residualControl 1e-9, ≤ `STEADY_MAX_ITER` 4000; enclosed → pRefCell) or `pimpleFoam` (backward | Euler,
  Δt of the kernel, written at its output steps, `TRANSIENT_OUTER` 50 outer correctors with
  `outerCorrectorResidualControl` 1e-7: with 2 the start-up lagged 20 %). Convection **`bounded Gauss linearUpwind
  grad(U)`** (transient unbounded): central `Gauss linear` diverged (simpleFoam FPE) at cell Re ~8 on the server's
  4 × 2 × 1 mm water channel, U relaxation 0.7 too. Forces per velocity patch (`forces`, rhoInf = ρ). `run_case` runs
  `a && b` commands part by part when not through Docker (and turns OSError into FoamError). Contrast
  (`build_result`, `_contrast_state`): kernel P2 / P1 fields at the dual cell centroids (`post.compare.locate`), rel
  max / RMS |Δv| (of the kernel max), Δp (of its range; offset removed when enclosed), `rel_dv_interior` /
  `rel_dp_interior` without boundary cells (the FV boundary rows next to a pressure inlet dominate the max), flow rates
  per BC face (`rel_dq`), wall forces (`rel_df`; kernel steady `fluid.forces` per face-set BC, added to the summary),
  series paired **by time** (the kernel series starts at t = 0: index pairing gave 0.88) → `max_rel_dv_series`,
  `n_series_compared`. Fields on the kernel nodes by `to_nodes_from_cells` (k = 12 nearest centroids, linear LSQ:
  dual cells are not numbered by node) vmag / vx / vy / vz / p (series in transient) + `dv`, `dp`; summary `openfoam`
  {application, mesh 'polyDualMesh', cells (= nodes), sub_tets, steady_iterations, steady_converged, dt, wall_s,
  dual_wall_s}. Run list `flow_model` → UI `solversFor` 'openfoam_flow' (Navier–Stokes runs only). Hito `python
  validate_foam_flow.py [--no-server] [--server-only] [--quick]` (~6 min local + 46 s server): Poiseuille 11 × 5 /
  21 × 9 / 41 × 17 kernel exact (1e-12), OpenFOAM Q +2.61 / +0.72 / +0.07 % (order 1.9, 3.3), wall force −0.17 % on the
  finest; cavity Re 100 n 16 vs the 1024² reference kernel ≤ 0.21 %, OpenFOAM −0.32 / −0.49 / −0.50 % (Ghia is 1.4–3.4
  % off), field |Δv| RMS 1.3 % of the lid; Schäfer–Turek 2D-1 (15.8K nodes) c_D kernel 5.5796 (+0.00 %) / OpenFOAM
  5.5168 (−1.12 %), c_L kernel 0.0122 vs 0.0106, OpenFOAM c_L 0.060 informative (0.5° turn of a force 2 % lift);
  start-up from rest (BDF2 both, 40 steps) vs the series kernel ≤ 0.19 %, OpenFOAM 3.23 % → 1.15 % (21 × 9 → 41 × 17),
  |Δv| per output 3.2e-2 / 2.2e-2; refusals. Server: water channel through the queue 4792 cells, 1959 SIMPLE it., 30 s,
  Q −0.14 % vs dp·W·H³/(12μL), |Δv| RMS 2.3e-2, fields in the pack, parent link, re-contrast / Stokes run → 422. Tests
  `tests/test_foam_flow.py`, `CalculixTools.test.jsx`. Not done: RANS contrast, gravity / body forces, initial
  fields, interFoam.
- **TELEMAC-2D contrast** (FASE 10.8, `app/design/services/telemac/`): `POST /api/design/solver/<run>/telemac`
  [{settings: {dt | courant}}] on a done **2-D** shallow-water run (`domain_2d`; σ layers → 422, the list's `sw_layers`
  hides the button) → SimulationRun `purpose='telemac'` + job `telemac.solve` (queue solve), `_external_contrast` (422
  `telemac_unsupported`: `service.check` — wind series, outfall t_off / mass_rate / Q ≤ 0); settings hashed
  (`run_hash(parent, settings)`); `GET /telemac/status`. The job runs `sw_run.setup` (same mesh: hash checked) →
  `case.build` (DB-free) on the **same nodes and triangles** (P1 FE vs the kernel's cell FV; kernel fields = area-weighted
  cell averages at the nodes): `selafin.py` (big-endian Fortran records, 'SERAFIND' double) geometry with BOTTOM = −depth
  and BOTTOM FRICTION per node (Manning zones → area mean of the triangles), `.cli` one line per boundary node (codes wall
  2 2 2, tide / level 5 4 4, river 4 5 5 + VELOCITY PROFILES 4, free 4 4 4; LITBOR 5 where c_in), liquid boundaries file
  `T SL(i) Q(i)` sampled from the kernel's own signals (≤ `LIQ_SAMPLES_MAX`), tracer values in PRESCRIBED TRACERS VALUES
  (boundary-major). **FRONT2 numbering is replicated** (`tel_order`: each contour from the south-westernmost node, min x +
  y, ties → min y; `liquid_numbers`: a segment with a solid end is solid, a new boundary where LIHBOR / LIUBOR change, a
  contour ending liquid where it started merges with the first; isolated liquid / solid node → ModelError) and checked
  against the listing (`check_liquid`: begin / end global numbers); contiguous sides that TELEMAC merges must share kind
  and signal. Steering: tidal flats 1, negative depths 2, mass-lumping, continuity correction, wave equation (system 2),
  characteristics, solver accuracy 1e-8, **prescribed elevation strong (option 1: Thompson gave +6.4 % on the standing
  wave)**, Δt = period / ⌈period / (courant·h_min/√(gH))⌉, Coriolis constant (area mean of f: note), viscosity ≥ 1e-6
  (note), wind constant only with **`COEFFICIENT OF WIND INFLUENCE FORMULA = 0`** + ρ_air/ρ·C_d Wu (the default 1 =
  Flather overrides the coefficient: +6 % set-up), tracers scheme 14, diffusion option 2, **decay via WAQTEL** (`COUPLING
  WITH = 'WAQTEL'`, WATER QUALITY PROCESS 17, law 2, λ·3600 1/h — implicit Euler: (1 + λΔt)^(−n)), outfalls as sources
  at the nearest node (note); initial state = PREVIOUS COMPUTATION FILE + INITIAL TIME SET TO ZERO (tests); **72-column
  steering lines** (`steering_lines` splits lists at `;`: two tracer names broke DAMOCLES «QUOTE MISSING»); `run_case`
  reports the first DAMOCLES `ERROR:` line. `command()`: `TELEMAC_COMMAND` → `telemac2d.py` on PATH → `docker run
  caeviewer-telemac` (`docker/telemac.Dockerfile`: conda-forge opentelemac 9.1, `LD_LIBRARY_PATH`, waqtel.dico copied
  into `dictionaries/` — the conda build forgets it), `TELEMAC_TIMEOUT_S`, `TELEMAC_KEEP_WORKDIR` (config or env).
  **Not in the worker image** (Docker or TELEMAC on PATH). `build_result`: fields eta / speed / H / u / v (series at the
  kernel's output times), c<s>, deta / dspeed / dc<s> = TELEMAC − kernel on nodes wet in both; summary `telemac`
  {version, dt_s, n_steps, liquid, notes, volume_error (listing), waqtel} + `contrast` {kind shallow_water, eta {max / RMS
  relative to the range (or the depth when still)}, speed (relative to the kernel's max), volumes, wet mismatch, species
  [max / RMS of the range, exact P1 mass (`p1_mass`), nodes within `SOURCE_EXCLUSION` 2 edges of an outfall left out],
  probes}. UI: Results button `solverFor` shallow_water → TELEMAC-2D, rows `telemacRows`; catalog card `telemac` (icon
  waves). Hito `python validate_telemac.py [--no-server] [--server-only] [--quick]` (~15 min local + 2 min server): lake
  at rest with dry island |u| 1e-15, |η| 0; standing M2 (nx 25 / 50) amplitude kernel +0.18 / +0.19 %, TELEMAC +0.21 /
  +0.16 %, phase ≤ 0.4°, kernel ↔ TELEMAC η 9.9e-3 → 5.0e-3 of the range; Manning normal depth kernel −0.03 %, TELEMAC
  0.00 %; wind set-up kernel −0.16 %, TELEMAC −0.01 %; Gaussian pulse + WAQTEL decay L2 n 32 / 64 kernel 0.99 / 0.23 %,
  TELEMAC 2.5 / 0.71 %, mass TELEMAC +1.2e-3 = implicit Euler exactly (kernel 1e-13); tidal flat with river and
  salinity: η RMS 2.9e-3 of the range, |u| 2.1e-2, salinity RMS 8.8e-2 (sharp intrusion front, D 1 m²/s: each scheme's
  own smearing), both volume budgets round-off; outfall plume vs K0 at 10 km (400 / 200 m cells) kernel −5.7 / −1.4 %,
  TELEMAC +11.9 / +1.5 %; refusals. Server: bay (shapefile + GeoTIFF + harmonics) with salinity, E. coli outfall and
  wind → kernel (93 s) → TELEMAC (221 nodes, 1644 steps, 7 s) η 4.7e-3 / RMS 1.0e-3 of the range, salinity RMS 8e-5, E.
  coli mass −1.3e-4, probes Δη ≤ 3 mm, beam / TELEMAC run → 422. Tests `tests/test_telemac.py`,
  `CalculixTools.test.jsx`. Not done: wind / outfall series (D-Flow FM contrast: below).
- **TELEMAC-3D contrast** (FASE 10.8, `telemac/case3d.py` + `telemac/service3d.py`): the same `POST /<run>/telemac` /
  job `telemac.solve` on a done **σ-layer** run (material `layers` > 1: `service.solve` dispatches, `run_case(code=
  'telemac3d')`, `command(work, code)` → `TELEMAC3D_COMMAND` | `telemac3d.py` on PATH | the same Docker image); `check3d`
  refuses profile initial T / S, a whole-column outfall release (TELEMAC puts a source on one plane) and closures other
  than constant | k_epsilon. `build3d` (DB-free) reuses `case.build` for contours / FRONT2 / `.cli` / liquid file / Δt,
  then writes `t3d.cas`: L layers → **L + 1 σ planes** (MESH TRANSFORMATION 1), kernel layer = mean of its two planes;
  **`PRESCRIBED ELEVATIONS` / `PRESCRIBED FLOWRATES` must be present** (one value per liquid boundary) or TELEMAC-3D
  never reads SL(i) / Q(i) from the liquid file (bord3d NCOTE / NDEBIT; TELEMAC-2D does not need them: without them the
  estuary drained to 700 m³); tracers TEMPERATURE / SALINITY (identified by name) + passive TRACERi; linear EOS →
  DENSITY LAW 4 (BETA = [α, −β], standard values [T0, S0]: exact), UNESCO → law 6 (Jackett 2006, note); closure
  constant → vertical model 1 (ν_v, κ_v), k-ε → model 3 + rough bottom regime (own constants: note); bed log-law z0 →
  Nikuradse k_s = 30 z0 per node in BOTTOM FRICTION (law 5; `bottom_drag: False` → law 0); tracer values / vertical
  profiles 1 per liquid boundary; sources at the nearest node, ELEVATIONS OF SOURCES = bed / η0; decay via WAQTEL;
  initial state for tests = 3-D PREVIOUS COMPUTATION FILE (`selafin.write(nplan=)`, `prisms`). `sw3d_run.inflow_rows` /
  `outfall_values` shared with the kernel. Results `res3d.slf` (Z, U, V, W, TA*) + `res2d.slf` (U, V, H, S, B) →
  `kernel_like` (us/vs/ub/vb = top / bottom layer, T_s/T_b, S_s/S_b, c<k> column mean + _s/_b, strat with the
  kernel's EOS) → `contrast3d` = the 2-D contrast (η, ū, volumes, species) + `layers` rows (surface / bottom speed, T, S,
  Δρ, species: max / RMS relative to the kernel's range over **all** wet nodes, nodes within 2 edges of an outfall left
  out) + probe `profiles` (layer centres at the final time). Fields as the kernel's 3-D output + `deta`, `dT_s/_b`,
  `dS_s/_b`, `dstrat`, `dc<k>`; summary `telemac` {three_d, layers, planes, tracers, tracer_lost(_rel), volume_error}.
  **TELEMAC-3D 9.1 loses tracer at a river with prescribed values** (−18 % of the salt with a fresh river, continuous
  ~5e4 psu·m³ per step, independent of the advection scheme 1 / 4 / 5 / 14, tidal flats and velocity profiles; tide
  alone 3e-4) → note on studies with a river carrying tracers + UI row «Balance de trazadores (TELEMAC)». UI:
  `solverFor` sw_layers > 1 → 'telemac3d' («Contrastar con TELEMAC-3D»), `telemacRows` (planes, «Capa: …», «Perfil …»).
  Hito `python validate_telemac3d.py [--no-server] [--server-only] [--quick] [--cases 1,2]` (~50 min local, kernel
  bound): seamount PGE after 6 h kernel 0.15 mm/s (ρ_ref(z)) vs TELEMAC-3D 2.9 mm/s; internal seiche (25 × 10) ω/(NH/L)
  kernel 0.975 / TELEMAC 0.981; lock exchange (100 × 20) Fr 0.427 / 0.415 (both fronts), bottom S RMS 6.4e-2 of the
  range; closed estuary 30 psu + M2 tide 35 psu (6 layers, constant mixing) η RMS 2.1e-2, ū 9.6e-2, S bottom / surface
  RMS 4.5e-2 / 1.0e-1, Δρ 1.2e-1, salt kernel 3e-15 vs TELEMAC −4e-3; refusals. Server: bay 6 layers (tide 12 °C / 35
  psu, warm fresh outfall + E. coli at the bed, wind, k-ε, UNESCO) kernel 103 s → TELEMAC-3D 221 nodes × 7 planes, 822
  steps, 13 s: η 9.7e-3 / RMS 2.1e-3 of the range, ū RMS 6e-2, volume 3e-16, emisario profile |ΔT| 0.023 °C, |ΔS|
  0.06 psu (the plume stays within the excluded cells in 3 h), fields in the pack. Tests `tests/test_telemac.py`,
  `CalculixTools.test.jsx`. Not done: river tracer conservation (TELEMAC side), profile initial states, column
  releases, k-ε contrast beyond informative, non-hydrostatic TELEMAC-3D (D-Flow FM σ layers: below).
- **D-Flow FM contrast** (FASE 10.8, `app/design/services/dflowfm/`): `POST /api/design/solver/<run>/dflowfm`
  [{settings: {dt_max | cfl}}] on a done **2-D** shallow-water run → SimulationRun `purpose='dflowfm'` + job
  `dflowfm.solve` (queue solve), `_external_contrast` (422 `dflowfm_unsupported`: σ layers, wind series, outfall t_off /
  mass_rate / Q ≤ 0, species with different D — D-Flow FM has one `Dicouv`); settings hashed; `GET /dflowfm/status`. The
  job runs `sw_run.setup` (mesh hash checked) → `case.build` (DB-free) on the **same nodes and triangles**: `net.nc`
  (classic NetCDF NetNode / NetLink / NetElemNode / BndLink), **`BedlevType 6`** (cell bed = mean of its nodes = the
  kernel's cell bed; type 3 makes each cell the MIN of its links: tidal flat 7 % deeper, volume +5.1e-2 → −3.2e-4 with 6;
  Manning channel +0.054 % → −0.002 %), one `.pli` per connected piece of each liquid side **shifted outward by ¼ of the
  adjacent edge** (`selectelset` opens an edge when the probe from its circumcentre crosses the polyline), `.bc`
  forcing = the kernel's own signals at the first support point, sampled **past TStop** (D-Flow FM asks for one step
  after the end: «Error found in EC-module»), tide / level → waterlevelbnd, river → dischargebnd split ∝ Σ L H₀^{5/3}
  (note), free → neumannbnd; ext file new format 3.00; tracers `tracerbnd<c_k>` (c_in, default 0), `initialtracer`,
  decay `tracerDecayTime` = 1/λ (implicit Euler: note), outfalls `[SourceSink]` + `tracer<c_k>Delta`; wind constant
  (uniMagDir, C_d = Wu at that speed); Manning = area mean (zones → note); Coriolis `AngLat` from the mean f (note);
  `initial` {eta, u, v, c} (tests / hito) = `IniFieldFile` with nodal samples (triangulation). **Orthogonality**:
  D-Flow FM keeps η at the circumcentre (clipped into obtuse triangles: `cell_centres` = its `GETCIRCUMCENTER`, 1e-12 m)
  and refuses the network when |cos φ| (flow link vs edge) > `Cosphiutrsh` 0.5 — two right triangles sharing a
  circumcentre (`sw.rect_grid`) are refused; `orthogonality` → ModelError above 0.5, note above 0.1 (Mapa meshes:
  worst 0.27, accepted). **Δt**: θ scheme (Teta0 0.55) limited only by the advective CFL → `DT_MAX_DEFAULT` 60 s
  (standing M2: +0.69 % amplitude at Δt 710 s, +0.17 % at 72 s). `command()`: `DFLOWFM_COMMAND` → `dflowfm` on PATH →
  `docker run caeviewer-dflowfm` (`DFLOWFM_DOCKER_IMAGE`; **built from Deltares' sources**, `docker/dflowfm.Dockerfile`
  documents the chain: buildtools oneAPI 2026 → third-party-libs → `doc/delft3d.Dockerfile` fm-suite on almalinux:8, commit
  77a8f230, D-Flow FM 1.2.184, ~2 h; ifx at 8 jobs exhausted the Docker VM: `CMAKE_BUILD_PARALLEL_LEVEL=3`),
  `DFLOWFM_TIMEOUT_S`, `DFLOWFM_KEEP_WORKDIR`. **Not in the worker image** (Docker or D-Flow FM on PATH). `read_map` (h5py):
  output faces matched to the study's triangles by node coordinates (D-Flow FM may renumber), `nodal` = `sw_run`'s
  node averaging (η over wet cells), `read_balance` = its his-file water balance. `build_result`: fields eta / speed / H
  / u / v (series), c<s>, deta / dspeed / dc<s>; summary `dflowfm` {version, n_steps, dt_mean_s, dt_max_s, liquid,
  notes, orthogonality, water_balance {boundary_in/out, storage, volume_error}, cell volume / tracer masses} + `contrast`
  = `telemac.service.contrast` (keys renamed `*_dflowfm`) + exact cell masses of both codes (`mass_*_cells`). UI: 2-D
  shallow water shows **two buttons** (`solversFor` → TELEMAC-2D and D-Flow FM, `data-testid` ccx-btn / ccx-btn-dflowfm),
  rows `dflowfmRows` (shared `swContrastRows` with TELEMAC), run list «D-Flow FM (contraste)»; catalog card `delft3dfm`.
  `sw.tri_grid(x0, x1, nx, ys, bed)` = rows of near-equilateral triangles (odd rows shifted, right half-triangles at
  the sides): orthogonal to 1e-12, used by the hito in both codes. Hito `python validate_dflowfm.py [--no-server]
  [--server-only] [--quick] [--cases 1,2]` (~40 min local, kernel bound; ~3 min server): lake at rest with island
  D-Flow FM |u| = |η| = 0; standing M2 (nx 25 / 50) amplitude kernel +0.17 %, D-Flow FM +0.18 / +0.17 %, phase ≤ 0.2°,
  kernel ↔ D-Flow FM η 2.2e-3 → 1.2e-3 of the range; Manning normal depth −0.001 / −0.002 %; wind set-up +0.02 / +0.12 %;
  Gaussian pulse + decay L2 n 32 / 64 kernel 0.51 / 0.12 %, D-Flow FM 2.1 / 0.55 %, mass D-Flow FM +1.2e-3 (implicit
  Euler, kernel 1e-13); tidal flat with river and salinity η RMS 3.3e-3 of the range, |u| 1.2e-2, salinity 7.6e-2,
  volume gained 6.671e5 / 6.667e5 m³, D-Flow FM balance 1e-7 m³; outfall plume vs K0 at 10 km (400 / 200 m) kernel −4.3 /
  −0.16 %, D-Flow FM −8.6 / −3.3 %; refusals. Server: bay (shapefile + GeoTIFF + harmonics, salinity, E. coli outfall,
  wind) kernel 144 s → D-Flow FM 381 cells, 388 steps, 4 s: η 5.5e-3 / RMS 1.1e-3 of the range, final volume −5.4e-5,
  E. coli cell mass −6.1e-4, probes Δη ≤ 3.7 mm, its balance 1.5e-5 m³ over 4.2e8 m³ in. Tests `tests/test_dflowfm.py`,
  `CalculixTools.test.jsx`. Not done: wind / outfall series, D-Water Quality, per-cell Manning /
  latitude, meshes with |cos φ| > 0.5 (would need D-Flow FM's orthogonalisation, i.e. other triangles).
- **D-Flow FM σ-layer contrast** (FASE 10.8, `dflowfm/case3d.py` + `dflowfm/service3d.py`): the same `POST
  /<run>/dflowfm` / job `dflowfm.solve` on a done **σ-layer** run (`service.solve` dispatches on material `layers` > 1;
  the 2-D refusals still apply, `check3d` adds: closure constant | k_epsilon, UNESCO equation of state only — D-Flow FM has
  no linear law —, one `Dicouv` → the species' D = `D_h`, known outfall release). `build3d` (DB-free) = `case.build` +
  `Kmx` L uniform σ layers (`Layertype 1`, `StretchType 0`: the kernel's layers exactly, one value per cell and layer in
  both codes), `Salinity` / `Temperature` (transport only), uniform initial values or the kernel's [[depth, v]] profile
  as `initialvertical…profile`, the kernel's constants as `Background…` when T or S is not modelled (D-Flow FM's
  defaults are 20 °C / 30 psu), UNESCO → `Idensform 2` (= the kernel's function at p = 0), closure constant →
  `Turbulencemodel 1` (`Vicoww` ν_v, `Dicoww` κ_v), k-ε → 3 (note: informative), bed log law → White–Colebrook with k_s =
  30 · 2z₀/e (same drag as the kernel's law at the bottom-layer centre up to O(z₀/h_b); area mean → note),
  `salinitybnd` / `temperaturebnd` = the inflow T / S, outfalls `[SourceSink]` with `zSource` ±1e4 (bottom / top layer)
  or none (whole column ∝ layer thickness, which TELEMAC-3D cannot do) + `salinityDelta` / `temperatureDelta`,
  **`NcMapDataPrecision = double`** (single precision put 1e-7 into the layer fields and the restart). **Initial states**
  (hito): a first run of one output interval with **`MapFormat 1`** (D-Flow FM refuses a UGRID map as a restart file),
  its t = 0 `s1` / `sa1` / `tem1` / tracers overwritten cell by cell with h5py (reader's face permutation), then
  `RestartFile` + `RestartDateTime`; after the restart the map's `s1` at t = 0 is −999 → rebuilt as bed + H.
  `read_map3d` (layer fields bottom → top), `kernel_like` (= `kernel_nodal`: depth mean, top / bottom layer, column mean
  of species, Δρ with the kernel's EOS) → `telemac.service3d.contrast3d` + probe profiles cell by cell + **contents**:
  exact cell masses of salt / heat / species of both codes and the change of T / S content vs the kernel's
  `stratified.budgets` (the layer rows leave out the nodes within 2 edges of an outfall, where a bed plume stays).
  Summary `dflowfm` {three_d, layers, notes, water_balance}, fields as the kernel's 3-D output + `deta`, `dT_s/_b`,
  `dS_s/_b`, `dstrat`, `dc<k>`. UI: σ-layer shallow water shows **two buttons** (`solversFor` → telemac3d, dflowfm),
  `dflowfmRows` with «Capa: …» / «Contenido: …» (`layerRows`). Hito `python validate_dflowfm3d.py [--no-server]
  [--server-only] [--quick] [--cases 1,2]` (~90 min local, kernel bound; ~3 min server) on `sw.tri_grid` strips (rows
  ≈ dx·√3/2: a 1 m strip of 40 m cells made Δt 0.004 s): seamount PGE after 6 h (943 cells × 10 layers) kernel 0.153
  mm/s vs D-Flow FM 4.47 mm/s (its own σ pressure gradient; TELEMAC-3D 2.9); internal seiche (102 × 10) ω/(NH/L) kernel
  1.003 / D-Flow FM 1.021, amplitude after 1.5 periods 0.943 / 0.961; lock exchange (402 × 20) Fr bottom / surface kernel
  0.459 / 0.461, D-Flow FM 0.435 / 0.404 (all inside 0.36–0.52, code ↔ code ≤ 15 %: the kernel's own front moves 7 % with
  the strip — 0.427 in the TELEMAC hito), bottom S RMS 0.19 of the range; estuary (847 × 6, M2 35 psu + river, constant
  mixing, Manning) η RMS 2.3e-2 / max 7.6e-2 of the range, S bottom / surface RMS 0.12 / 3.1e-2, Δρ 0.16, D-Flow FM water
  balance 4e-14, ū RMS 0.21 **informative** (start-up seiche + lateral baroclinic eddies in the seaward 1.5 km, damped /
  placed differently by each code; the kernel's section flux = its volume change, checked); outfalls at the bed / surface
  / whole column (297 × 5) mass = Q c t (kernel 4e-7, D-Flow FM 1e-16), same column shares (bed 1.0 / 0.06 vs 1.0 / 0.07,
  column uniform in both); refusals. Server: bay 6 layers (tide 12 °C / 35 psu, warm fresh outfall + E. coli at the bed,
  wind, k-ε, UNESCO) kernel 90 s → D-Flow FM 381 cells × 6 layers, 208 steps, 7 s (97 s through the queue): η 8.7e-3 /
  RMS 1.9e-3 of the range, ū RMS 3.2e-2, balance 3.8e-6 m³ of 3.8e8 m³ in, surface speed RMS 0.12 / bottom 3.5e-2 (k-ε
  informative), heat / salt content change +2.9e-3, E. coli final mass −7.8e-4, outfall profile |Δu| 0.007 m/s, |ΔT|
  0.003 °C, |ΔS| 0.009 psu, re-contrast → 422. Tests `tests/test_dflowfm.py`, `CalculixTools.test.jsx`. Not done: profile
  initial states through the API (hito only), z layers, D-Flow FM's own k-ε tuning, D-Water Quality.
- **Shallow water 2-D** (FASE 10.3, `fem/shallow_water.py` + `fem/sw_run.py`): depth-averaged equations on the Mapa
  mode triangle mesh (GEOMETRY `domain_2d`), cell-centred finite volumes, unknowns (H, Hu, Hv) per triangle. HLL flux
  (HLLC-style tangential upwinding), MUSCL on (η, u, v) with LSQ gradients (boundary ghosts weighted 1e-3: exact for
  linear fields with two interior neighbours) + Barth–Jespersen, first order next to near-dry cells, SSP-RK2,
  dt = CFL·A/Σλ L (CFL 0.45 order 2, 0.9 order 1). **Bed**: P1 from the node depths; a cell wet on all three edges
  sees the bed at the edge midpoints (continuous) + centred source −g Σ nL (H_f + H)/2 (z_f − z_c); partly dry cells
  use the cell-constant bed with Audusse's hydrostatic reconstruction (positive, well-balanced). The cell-constant
  bed alone acts as a staircase of weirs on slopes (Δz/H = S·dx/H: −30 % depth error in a 1e-3 river channel at
  50 m cells, Delestre 2012); do not go back. Sources split after the step: Manning semi-implicit (per cell, zone
  attribute `manning_zone_key` overrides n), Coriolis exact rotation (f from each cell's latitude), wind explicit
  (Wu 1982 C_d, meteorological direction), constant ν_t explicit. Boundaries (ids of the mesh: `edge<i>`, `coast`):
  wall (mirror), tide / level (ghost depth η_ext − z, Riemann-invariant velocity), free = transmissive with the
  depth **mirrored about the cell value** (2H_c − H_face: same jump as the interior first-order faces; the plain copy
  blocked a sloping outlet, −30 %), river = exact imposed mass flux Q split ∝ H^{5/3}. Open sides without a BC →
  free (warning), river sides without discharge → error, coast → wall. Mass budget per boundary with the RK weights
  (balance = round-off), clipped negative depth reported. Spec: material `shallow_water` {rho, manning, coriolis, nu_t,
  h_dry, eta0 (None → tide level at t = 0), order, cfl}, `time` {t_end, n_output}, BCs `sw_bc` tide|level|river|free|
  wall + `boundaries`, `tide` {constituents, z0} | `discharge` | `level` | `forcing_dataset` (+ `column`), `ramp_s`;
  load `wind` {speed, direction} | {forcing_dataset, u_column, v_column}; probes lon/lat. Kernel: `mesh_source ==
  'domain_2d'` dispatches to `sw_run.run` before any 3-D meshing; the mesh comes from `geodata.service.
  get_or_build_mesh` (cache or Gmsh, shared with `geo.mesh2d`), tier n_dof = 3·cells. Results: nodes (x, y, 0) in
  the local UTM frame, surface = the triangles, node fields (area-weighted cell averages) `eta` (dry → ground),
  `speed`, `H` as **series**, `u`, `v`, `smax`, `depth`, `flooded`; summary `shallow_water` {boundaries (volume in,
  net out), conditions, balance_error, dt, froude_max, max_eta, wet/flooded areas, manning_zones, latitude_mean,
  probes (curve t, η, |u|, H ≤ 500 rows), frame, mesh_key}. ResultsViewer: plan view for flat models + summary rows.
  Graph: MATERIAL `model_type: 'shallow_water'` (`_sw_material`: `manning_n`, `t_end` + `time_unit` default h,
  probes lon/lat), BC `bc_type` tide (inline `constituents` [{name, amplitude, phase}] + `z0`, or `forcing_dataset`;
  `ramp_h`) | river_inflow (`discharge` + unit m3/s|L/s|m3/h or a series dataset) | open_boundary (`mode` free|level)
  | coast, `boundaries` = side ids (empty → all free sides of the matching kind: tide/open → open, river → river,
  coast → coast + land); LOAD `wind`. Other conditions, or water without a 2-D domain (and vice versa) → 422
  (`_finalize_shallow_water`). Forcing datasets are hashed by content. UI `DesignGraph/ShallowWaterFields.jsx`
  (side chips from the study's domain, forcing pickers from `geoMapStore`; + test). Hito `python
  validate_shallow_water.py [--server …]` (~4 min local): lake at rest with dry island 1e-14; Stoker 0.30 % at nx 400
  (order 0.76); standing M2 wave +0.21 % amplitude, 0.2° phase; Thacker bowl 1.36 % after one period at n 80 (order
  1.6); Manning normal depth +0.01 %; wind set-up −0.16 %; inertial oscillation 4e-13; tide + river on a tidal flat
  budget round-off. Server: bay (shapefile + GeoTIFF + harmonics CSV) → run 6 h (269 cells, 27 s) → level = tide
  0.85 % of the range. Tests `tests/test_shallow_water.py`. Caveats: explicit (dt limited by the deepest smallest
  cell), no Boussinesq / non-hydrostatic effects, no turbulence model beyond constant ν_t, Stoker has a 2-cell wide
  channel (all wall cells) — the order is ~0.8 there, not 1; start-up seiches need friction or time to decay (the
  frictionless standing-wave check starts from the exact state).
- **2-D transport on the shallow-water flow** (FASE 10.4, inside `fem/shallow_water.py`): material `tracers` [{name,
  unit, D m²/s, decay 1/s, threshold, c0}] → extra unknowns H·c (rows 3.. of U). Advective flux = the HLL mass flux F0
  × upwind MUSCL-limited c (same F0 as the water → a uniform c is kept exactly through tides and wetting/drying);
  diffusion ∇·(H D ∇c) with a **corrected face gradient** ḡ + ((c_R − c_L)/d − ḡ·t)t (the plain two-point flux is
  inconsistent on non-orthogonal triangles; two-point next to dry cells), dt ≤ ¼d²/D; decay exact (e^(−λdt)) in the
  split step; clipping of negative depth/mass accounted. Boundaries: `c_in` per side (tide/level/river inflow; free
  sides without values → interior c, zero gradient; default 0 = clean water). Outfalls = `params['sources']`
  [{cell|xy, Q m³/s, mass [Q·c], factor(t)}] (water also enters the water budget). Per-species budget (initial, source,
  boundary in/out, decay, clipped) with the RK weights → round-off. Kernel (`sw_run`): spec load `{'outfall': {lon, lat,
  Q, c [per species], t_off_s}}`; summary `shallow_water.tracers` (masses, max, threshold area / hours, boundary
  out), `tracer_balance_error`, `outfalls`, probe `c_max`/`c_curve`; fields `c<k>` (series), `cmax<k>`, `tabove<k>` [h];
  n_dof = (3 + ns)·cells. Graph: MATERIAL `species` (SpeciesRow shared from TransportFields with `noPulse`; D default 1
  m²/s, decay + `decay_unit` incl. T90_h), BC `concentrations {name: c}` (not on coast), LOAD `load_type: 'outfall'`
  (lon, lat, discharge + unit, `t_off` h, concentrations); names mapped to lists in `_finalize_shallow_water` (unknown
  species → 422). UI `ShallowWaterFields.jsx` (+ `OutfallLoadFields`, `useSWSpecies`), Results rows per species.
  Hito `python validate_sw_transport.py [--server …] [--server-only]` (~20 min local): uniform c exact (0.0) with tide
  + river + wetting; Gaussian diffusion + decay 0.23 % at 64² (order 2.1), mass e^(−λT) 1e-13; advected pulse 4.5 % at
  σ = 3 cells (order 1.6), centre of mass −9.6 m in 5 km; steady outfall plume vs K0 −1.4 % at 10 km (order 2.0),
  section mass 0.04 %; T90 outfall in a tidal estuary budgets 3e-15. Server: bay + tide (salinity 35) + outfall
  (E. coli T90 24 h, 3 h) → budgets 3e-15, salinity ≤ 35·(1 + 1.4e-7) (MUSCL + diffusion correction are not strictly
  monotone), series fields in the surface pack. Tests in `tests/test_shallow_water.py`. Caveats: an outfall goes into
  one cell unless the near field is on (below), constant D unless Elder is chosen (below), the source switches off inside the RK step that crosses `t_off` (½ weight).
- **Near-field outfall dilution + Elder dispersion** (FASE 10.4, `fem/nearfield.py` DB-free + hooks in
  `shallow_water` / `sw3d`): round buoyant jet integral model, top-hat, Boussinesq, along the arc length: Q = π b² V, M =
  Q u (total velocity), Q·T, Q·S; entrainment = the larger of shear α |V − u_a·e| (α = α_j + α₂ sinφ / F_l² clipped to
  [α_j, α_p], top-hat α_j 0.055√2, α_p 0.083√2, α₂ set so the pure plume (F_l² = 5/(8α)) gets α_p) and forced β |u_a⊥|
  (β 0.6 = Briggs' 1.6 in the 2/3 law); dM/ds = (dQ/ds) u_a + π b² g′ ẑ, scalars entrain the ambient at z. Ends at the
  surface (only the axis counts once past the neutral level), at the maximum rise (vertical momentum flux <
  `TOP_FRAC` 1e-4 of its peak: the top-hat radius → ∞ there), at the bed (dense jets) or `s_max`; trapped → spreading
  layer at the **neutral level** with the radius there; `alpha_const` for MTT checks; near-field decay ignored.
  `NearFieldSource`: every `update_s` (default 600 s) the jet is integrated in the port cell's current ambient (2-D:
  depth-mean u, v + uniform `ambient_T` / `ambient_S`, UNESCO; 3-D: the column's layer profiles of u, v, T, S and the
  model's EOS) and the source (water + mass, weights sum 1: budgets unchanged) goes to the wet cells within b of the
  end point (at least its cell) and, in 3-D, to the σ layers of [z − b, z + b] (`release` ignored). Sources now carry
  `cells` / `wc` arrays. Spec outfall `near_field` {diameter m, angle_deg (−90…90 above the horizontal, default 90),
  azimuth_deg (clockwise from N), height m, update_s, ambient_T, ambient_S} + effluent `temperature` (default the
  ambient) / `salinity` (default 0); needs Q > 0, no `mass_rate`. Summary `outfalls[i].near_field` {updates,
  dilution_min / mean / max, reasons, offset_max_m, b_max_m, rise_time_max_s, history (≤ 200), last, trajectory,
  c_end_min_dilution [{name, c0, c_end}], settings}; 3-D outfalls `release: 'near_field'`. **Elder** (2-D only): material
  `dispersion` {model elder, kL 5.93, kT 0.6, manning (u* only; default the cell's n)} → per-cell tensor D_T I + (D_L −
  D_T) ûûᵀ, D_L = kL H u*, D_T = kT H u*, u* = √g n |u| / H^(1/6), added to each species' D; flux = He (D_face ∇c_f)·n
  with the full corrected face gradient (two-point next to dry cells); dt ≤ ¼ d² / (D + max D_L). 3-D + Elder →
  ValueError / GraphSpecError (the layers resolve the vertical shear: use D_h). Graph: MATERIAL `dispersion_model`
  constant | elder, `elder_kL`, `elder_kT` (schema cross rule kT ≤ kL); outfall LOAD `near_field`, `port_diameter_mm`,
  `port_angle_deg`, `port_azimuth_deg`, `port_height_m`, `nf_update_min`, `ambient_T`, `ambient_S` (effluent T / S kept
  for 2-D studies too when the near field is on). Refused: TELEMAC / D-Flow FM contrasts (422), `env_scenarios`
  (compat). Absent → spec and hashes unchanged. UI `ShallowWaterFields.jsx` (`DispersionFields`, `NearFieldFields`),
  Results rows `Results/nearFieldRows.js`. Hito `python validate_nearfield.py [--no-server] [--server-only] [--quick]`
  (~9 min local): pure jet b = b0 + 2α_j s 1e-16, pure plume = MTT power law 2e-7; stratified N: constant α = an
  independent MTT integration 2.8e-3 (1.366 α^(−1/2) (B/N³)^(1/4)), with the entrainment law z_max = 4.150 vs 3.999
  (+3.8 %), neutral level 0.74 z_max, B ×10 +0.17 %; crossflow 2/3 law 1.6090 vs 1.6091; Elder steady plume vs the
  anisotropic K0 (D_L 96, D_T 19 m²/s) axis at 10 km −3.7 % → −1.2 % (400 → 200 m cells), lateral variance +13 → +7.5 %
  (the scheme's lateral numerical diffusion), channel rotated 30° = same field 4e-14; 2-D coupling: dilution = the
  stand-alone jet (27.3), plume within one 400 m cell (far field unchanged), 10 m cells → spread over 4 cells, budgets
  1e-15; 3-D: fresh effluent at the bed of a stratified column trapped at 15.2 m (max rise 27.4), the tracer peaks in
  the layer at 15 m (bottom release: 1 m), budgets 3e-14. Tests `tests/test_nearfield.py`, `ShallowWaterFields.test.jsx`.
  Not done: multiport diffusers (merging), near-field decay, Gaussian profiles / CORMIX-style flow classes, Fischer's
  river dispersion formula, Elder in the contrasts.
- **3-D stratified σ-layer model** (FASE 10.4, `fem/sw3d.py` + `fem/sw3d_run.py`): hydrostatic multilayer shallow water
  with mass exchange (Audusse–Bristeau–Perthame–Sainte-Marie) on the same Mapa-mode triangle mesh: L layers of fixed
  fractions of H per cell, unknowns H, h_α u_α, h_α v_α, h_α c_α (T, S active, passive species). Horizontal fluxes
  (`hll_layers`): wave speeds common to the column; layer **mass** = HLL of each layer state, layer **momentum** =
  upwinded by its own mass flux + the layer fraction of the depth-averaged HLL pressure/dissipation (F1 − F0 ū_up of
  the 2-D flux of (H, ū)). Do not use the plain per-layer HLL momentum flux: its s_L s_R Δ(H u_α) term damps
  baroclinic velocities with the external speed (ν ~ √(gH)Δx/2) and the internal seiche vanishes. Same hydrostatic
  reconstruction / P1 bed / boundaries as the 2-D model → a block-moving column = the 2-D model to round-off (1e-13),
  lake at rest exact, uniform tracer kept. Mass exchange G_{α+½} = Σ_{β≤α}(D_β − l_β ∂H/∂t), upwind vertical advection.
  Baroclinic pressure −h_α(∇_σP'_α + b'_α∇_σz_α) with b' = g(ρ − **ρ_ref(z)**)/ρ₀ (reference = binned mean profile of
  the initial state, `set_reference`; its gradient on z levels is exactly 0, the surface term −h b_ref(η)∇η is
  added): seamount PGE 17 → 0.15 mm/s. ρ(T, S) UNESCO 1981 (p = 0) or linear. Vertical step split after SSP-RK2, implicit
  per column (vectorised Thomas): viscosity / diffusivity from `closure` constant (ν_v, κ_v) | k_epsilon (1-D k-ε on the
  interfaces, buoyancy production, c₃⁻ = c₂ − (c₂ − c₁)Pr_t/Ri_st (= 0 for Ri_st 0.25, Pr_t 1), c₃⁺ 1, Galperin limit
  0.53, Patankar sinks; boundaries: zero k flux and the log-layer ε flux c_μk²/(σ_ε(h/2 + z₀)) with the adjacent k —
  a Dirichlet ε at z₀ is not resolved (ν_t −30 %) and a u_*-based flux kills the spin-up from rest), log-law bed drag
  on the bottom layer (z₀ = `bottom_roughness` or Strickler from Manning per cell: (21.1 n)⁶/30), wind on the top
  layer, Coriolis rotation per layer. Test hooks: `horizontal: False` (+ `dt`) = 1-D columns, `body_force`,
  `surface_stress`, `bottom_drag: False`. Kernel: `sw_run.run` dispatches to `sw3d_run.run` when material `layers` > 1
  (`sw_run.setup` = the shared mesh / Manning / boundaries / wind / outfalls / probes part); spec material `layers`,
  `closure`, `nu_v`, `kappa_v`, `bottom_roughness`, `eos`, `temperature` / `salinity` (scalar or [[depth, v]]; absent →
  not modelled), `D_h`; BC `T_in` / `S_in` (**not** `temperature`: a BC `temperature` key is a thermal condition);
  outfall `temperature`, `salinity`, `release` bottom|surface|column. Summary `shallow_water.stratified` {layers,
  closure, eos, nut_max, stratification_max_kg_m3, stratified_area_m2, density_range, budgets (heat, salt)}, probe
  `profiles` (≤ 25 times: z, u, v, T, S, ρ, ν_t per layer) + surface/bottom tracer curves; fields eta, speed (depth
  mean), speed_s, H (series), u/v, us/vs, ub/vb, smax, smax_b, T_s/T_b, S_s/S_b, strat (Δρ bottom − surface), rho_s,
  c<k> / c<k>_s / c<k>_b, cmax<k>, tabove<k>; material_model `shallow_water_3d`, n_dof (1 + 2L + nt·L)·cells.
  Graph: MATERIAL `vertical_layers` ≥ 2 (+ `closure`, `nu_v`, `kappa_v`, `bottom_z0_mm`, `eos`, `T_surface`/`T_bottom`,
  `S_surface`/`S_bottom`, `profile_depth`, `D_h`; `_sw_3d`), BC `temperature`/`salinity`, outfall `temperature`/
  `salinity`/`release` (dropped for 2-D studies: hashes unchanged). UI `ShallowWaterFields.jsx` (`Stratified3DFields`,
  `TSInputs`, `OutfallRelease`, `useSW3D`), Results rows, preflight label «3D estratificado en L capas σ». Hito `python
  validate_sw3d.py [--server …] [--server-only] [--quick]` (~40 min local): block motion = 2-D 1e-13, lake at rest with
  island, tide + river + wetting budgets 1e-13; vertical diffusion 0.17 %; open channel k-ε: bed stress exact, bottom
  layer on the log law, depth mean +3.3 % vs the log-law integral (k-ε wake, mesh-independent 10–80 layers), k within
  2 %; **Kato–Phillips** D/(1.05u*√(t/N₀)) 0.99–1.03 over 5–30 h; internal seiche ω/(NH/L) 0.975 (25 × 10) → 0.990 (50 × 20, amplitude kept 98 % over 1.5 periods); lock exchange
  Fr 0.43 (Benjamin 0.5, experiments 0.43–0.48); seamount PGE 0.15 mm/s after 6 h. Server: bay, 6 layers, tide 12 °C /
  35 psu, warm fresh outfall at the bed, wind (286 cells × 6 layers × 3 h, 82 s) → budgets 1e-13, stratification
  Δρ ~1 kg/m³, profiles, fields; there ν_t stays ~1e-6 (weak tide, Ri ≫ 1, 6 layers do not resolve the bed layer). Tests `tests/test_sw3d.py`.
  Caveats: one explicit time step for all modes (no mode splitting: Δt set by the external gravity wave, cost ∝ L ×
  2-D cost — 286 cells × 6 layers × 3 h = 93 s), σ layers only (no z levels), Mellor–Yamada not implemented, no surface
  heat flux / evaporation, outfall in one cell and one layer unless the near field is on (trap level).
- **Environmental integration** (FASE 10.7, `app/design/services/env/` + API `/api/design/env`, `env_routes.py`):
  **outfall scenario ROM** (`scenarios.py`, DB-free): passive transport is linear in the source mass → c = c_bg + Σ m_i
  G_i; `layout(spec, settings)` = one unit-response tracer per (candidate position, λ node, D node) (+ background when a
  boundary c_in or c0 ≠ 0), ≤ `MAX_TRACERS` 64, ≤ `MAX_BYTES` 800 MB; `run_spec` = one shallow-water run (2-D or σ
  layers) per wind scenario (`winds` [{label, speed, direction, weight}] or the study's wind) with the outfalls as
  `mass_rate` rows (candidate positions carry tracer mass only, no water); `ScenarioROM` G[w, tracer, step, node]
  float32, λ interpolated **geometrically** (log c linear in λ), D linearly, max over the **output steps** (the kernel's
  own `cmax` is tracked every step: compare with its `c` series); `evaluate` (cmax, tmax, c_final, hours above the
  threshold), `monte_carlo` (Q / c / T90 / D: fixed | normal | lognormal | uniform, candidate weights, categorical wind →
  P(max_t c > threshold) per node, Wilson interval at points, mean / p95, hours above, Spearman sensitivities, 10…20000
  samples, n·N ≤ 6e7). Jobs (`runner.py`): `env.scenarios` → SimulationRun `purpose='env_rom'` (HDF5 like a
  shallow-water run: nominal series, cmax, tmax, hours above; `SOLVER_DATA_DIR/env_rom/<id>/rom.npz`; validation =
  one full run off the λ / D nodes: max |Δc_max| / peak, areas above the threshold), `env.mc` → `purpose='env_mc'`
  (fields prob, cmax_mean, cmax_p95, tabove_mean; `area_prob_m2` at 1 / 5 / 10 / 50 / 90 %), `env.calibrate` →
  `purpose='env_cal'` (Manning n by golden section on log n with reruns, `obs_misfit` on levels / currents). **Field
  data** (`field_data.py`): CSV label / lon / lat / time (hours with unit or ISO dates vs `start`) / quantity (eta,
  speed, u, v or a species, `@surface|@bottom`) / value [/ std], Spanish or English headers; `Locator` = barycentric in
  space + linear in time; `correlate_run` (metrics per quantity, concentrations also in log10, factor-2 fraction) →
  SimExperimentCorrelation(kind='field'); `calibrate_on_rom` = T90 and / or D on the ROM (grid + golden section on the
  log10 RMSE, no reruns), `apply` writes T90 / D into the MATERIAL species row or SPECIES node. API: `GET /<g>/setup`,
  `POST /<g>/rom` (422 settings), `GET /<g>/list`, `GET /run/<id>`, `POST /rom/<id>/evaluate` (binpack surface of the
  scenario), `POST /rom/<id>/mc` (202; n_samples outside 10…20000 → 422 — the dry check used to override it), `POST|GET
  /<g>/field`, `POST /field/<id>/correlate`, `POST /field/<id>/calibrate {param t90 | D | t90+D (rom_id) | manning
  (job), apply, range}`, `GET /cal/<id>`. Graph: node **SPECIES** (one species, appended to the MATERIAL's list) and
  edge **USES_FLOW** (RESULT node with `linked_run_id` of another study ↔ transport MATERIAL → velocity from that run,
  `_env_inputs`). **GIS export** (`app/geodata/export.py`: exact P1 rasterisation, GeoTIFF float32 + GeoKeys, NetCDF
  CF-1.8 with series, KMZ with a GroundOverlay per step + iso-line of the threshold + placemarks) at `GET
  /api/design/solver/<run>/export?format=geotiff|netcdf|kmz` — the same URL as the solver decks: `export_deck`
  dispatches the GIS formats (`GIS_FORMATS`) to `run_export` (two `@bp.route` on that rule left the GIS export
  unreachable: 422 «no se exportan»). UI: SolverPanel → «Ambiental» (`Solver/EnvScenarioPanel.jsx`), Results
  `SWTools.jsx` / `swOverlays.js` (velocity arrows, log scale, iso-line, GIS export menu, probe series). Tests
  `tests/test_env_scenarios.py`, `test_env_integration.py`, `test_sw_export.py`.
  Hito `python validate_env.py [--no-server] [--server-only] [--cases 1,2]` (~8 min local + ~10 min server, worker
  needed): estuary 4 × 1 km (M2 + river + wind, E. coli outfall off at 2 h): ROM = full run with 3× the concentration
  3.5e-8 of the peak at order 1 (float32), 9.8e-5 at order 2 (MUSCL limiter), candidate position 1.8e-2 (the outfall
  water stays at the nominal position); T90 between λ nodes (8 / 17 h in 6–24 h) 3.4e-3 / 1.6e-3 / 2.6e-4 with 2 / 3 / 5
  nodes; Monte Carlo vs the exact P (max_t c monotone in c and T90 → bisection on the ROM's responses): lognormal c,
  4000 samples, 126 nodes max |ΔP| 0.015 = 1.95 σ, uniform T90 0.007 = 1.33 σ, beach point inside the Wilson interval,
  0.36 ms per scenario; field data: T90 9 h (between nodes) recovered 8.985 h without noise (−0.16 %), 8.95 ± 0.23 h with
  5 % noise (5 seeds), Manning 0.035 recovered 0.0350 in 10 reruns. Server = FASE 10.10 marine case: synthetic bay
  (shapefile + GeoTIFF + harmonics), E. coli outfall (T90 24 h, threshold 100 UFC/100 mL), salinity, wind 8 m/s → kernel
  → ROM (calm / WSW 8 m/s, candidate position, T90 12–48 h: 6 tracers, 3 runs, ~8 min) validation 7.5e-4, areas above
  the threshold equal; scenario WSW 8 m/s, T90 24 h = the study's run −5.9e-9; Monte Carlo 2000 samples (lognormal c,
  normal Q, uniform T90, 50 / 50 position, 40 / 60 wind): P(bathing point in the plume) 0.436 [0.415, 0.458], map max
  0.507, area P > 5 % 5.9 km², position dominates (Spearman −0.75); GeoTIFF / NetCDF / KMZ of the probability map; field
  CSV → correlation exact (η 3e-6 m), T90 from 40 h → 23.84 h written to the study; TELEMAC-2D on the same mesh η RMS 1e-3
  of the range, E. coli mass −1.3e-4. Not done: the discharge position as
  a continuous ROM parameter.
- **Structural dynamics** (FASE 11.1, `fem/dynamics.py` + `fem/dyn_run.py`): spec `analysis` {type modal | harmonic |
  transient} (absent / static → the static kernel, hashes unchanged), linear elastic iso / ortho, structural only,
  dispatched in `_solve` after assembling K. Consistent mass with the 14-point degree-5 rule (exact for T10;
  `rule='gauss4'` = CalculiX's C3D10 mass, only for the hito). `Reduced`: supports (zero only: base excitation not
  done) or `ConstrainedSystem(dynamic=True)` (free bodies allowed → rigid modes; contact → error; bolt preload
  ignored with a warning): Kq = TᵀKT, Mq = TᵀMT, reference points carry only **point masses** (connector `{kind:
  'mass', a, mass, inertia [Ixx Iyy Izz]}`, also weighed by gravity loads in statics). **Modal**: dense eigh ≤ 1500
  reduced DOF, eigsh shift-invert with splu ≤ 150K (σ = −1e-11 × median Kd/Md, deterministic v0), LOBPCG + AMG
  above; λ < 1e-12 × scale = rigid (rigid λ come out at ~1e-17 × scale); modes mass-normalised, participation
  Γ = φᵀMr (translations + rotations about the centre of mass), effective-mass fractions + cumulative, `mac()`.
  Stored shapes normalised to max |u| = 1 mm (sign: largest component positive), σvM per mode (relative).
  **Harmonic**: modal superposition (c_i = 2ζω_i or α + βλ_i) + static residual of the truncated modes (exact at
  ω → 0; warning when the highest mode < 1.5 f_end) or direct complex LU per frequency (Rayleigh, or hysteretic
  K(1 + 2iζ) for a modal ζ); fields = real shape at the peak phase at ≤ `n_output` frequencies (peaks + evenly
  spaced), probes FRF (amplitude / phase per component). **Transient**: Newmark (β ¼, γ ½) / HHT-α from rest,
  λ(t) step | ramp | half_sine | sine | table, effective matrix factorised once (AMG-PCG per step above 150K), modal
  ζ → Rayleigh through f1 (first elastic mode) and 4 f1; probes, max |u| and kinetic / strain energy curves, ≤ 60
  snapshots + the step of max |u|, static solve → dynamic amplification. Result `dynamic` {kind modes | frequency |
  time, values, labels, default_step, displacement[], von_mises[]} → HDF5 `fields/displacement/step_k` (+
  von_mises_nodal) with attrs dyn_kind / dyn_values / dyn_labels / default_step / max_u_all / max_vm_all →
  `/surface?step=k` header `dynamic`. Summary `modal` | `harmonic` | `transient`, `analysis`. Graph: node type
  **ANALYSIS** (`analysis_type`, n_modes, shift_hz; f_start / f_end / n_freq / spacing / method; t_end + time_unit
  s|ms, n_steps, scheme, hht_alpha, load_time + t1 / f_load / load_table; damping_kind modal (`zeta` %) | rayleigh
  (alpha, beta); probes [{x, y, z} mm]; n_output; two dynamic nodes → 422), CONNECTOR `connector_type: 'mass'`
  (`mass_kg`, Ixx..); validation accepts a modal study without loads / BCs; preflight label; ROM / topology /
  uncertainty / adaptive → 422 `dynamic_unsupported`. Export: modal → *FREQUENCY / SOL 103 + EIGRL, point masses
  *MASS (+ *ROTARY INERTIA, which CalculiX rejects → header note) / CONM2; harmonic / transient → ExportError. UI
  `DesignGraph/AnalysisFields.jsx`, `ConnectorFields` (mass), `Results/DynamicTools.jsx` (mode selector + animation
  `ModeAnimator`, frequency / time slider, participation table, FRF / history charts, summary rows). Hito `python
  validate_dynamics.py [--server …] [--no-ccx]` (~20 s): cantilever T10 bending +0.36 % vs a 1-D Timoshenko
  reference (3-D clamp, as the static −0.64 %), axial +0.19 %, torsion +0.22 % (6×6 section; 2×2 is 2 % stiff),
  free-free 6 rigid modes, Σ effective mass 1 − 1e-14, first elastic +0.02 %, mass-spring √(k/m) 1.7e-7; FRF
  modal / direct vs exact 1.6e-6, beam 20 modes + residual = direct 3.5e-7, ω → 0 = static 1.5e-10; Newmark order
  2.00, step DAF 2.00004, HHT damps, damped beam settles on the static value; CalculiX *FREQUENCY = kernel with the
  4-point mass ≤ 2.2e-7 (exact mass: 1.3–1.9e-4 at mode 8 = CalculiX's under-integration); server: ANALYSIS node →
  queue → 6 modes in the pack. Tests `tests/test_dynamics.py`, `AnalysisFields.test.jsx`. Not done: MAC
  between runs, modal correlation (FASE 8), modal ROM (base excitation / spectrum / PSD: below).
- **Linear buckling and pre-stressed modal** (`fem/buckling.py`, dispatched by `dyn_run`): static state of the study's
  loads on the `dynamics.Reduced` system (supports or assembly constraints; u = Tq + g), σ₀ = D B u₀ at the
  integration points, **initial-stress matrix** K_G = ∫ ∇Nᵀ S(σ₀) ∇N dV ⊗ I₃ (14-point degree-5 rule: exact for
  straight T10; T4 one point), reduced Tᵀ K_G T (reference DOFs carry none: bolt / spring beams and bolt preload are
  not in σ₀). `analysis {type: 'buckling', n_modes ≤ 50}`: (K + λK_G)φ = 0 solved as −K_G φ = μ K φ, λ = 1/μ > 0
  (dense eigh ≤ `DENSE_MAX`, else Lanczos 'LA' with K⁻¹ by LU / AMG-PCG — a 'SA' search for the negative side never
  converged); no density needed (M = 0); summary `buckling` {load_factors, modes [load_factor, critical_force_N =
  λ·|ΣF|, shape_scale], applied_force_N, prestate {max_u_mm, max_vm_mpa}, eigen {method, reversed_load_buckles,
  reversed_first_factor}}; warnings λ₁ < 1 and «load barely compresses» (λ₁ > 100 × the reversed factor: a clamped bar
  in tension buckles at λ ~ 2e5 from local compressions at the clamp); no positive μ → error. `dynamic` kind
  `buckling` (values λ, shapes max |u| = 1 mm) → pack / viewer like modes. Modal `prestress: true` +
  `prestress_factor` f: (K + fK_G)φ = ω²Mφ, f past λ₁ (negative eigenvalue) → error; summary `modal.prestress`.
  Metric `buckling_factor` (explore / dashboard / history; RESULT `target_min_buckling_factor`), dashboard u / σ of a
  buckling run = its pre-state. Export: *BUCKLE step (loads = reference loads) / SOL 105 (subcase 1 static, subcase 2
  `STATSUB = 1`, `METHOD`, EIGRL V1 = 0); pre-stressed modal, contact, preloaded bolts → ExportError. CalculiX
  contrast (`ccx/service.py`): *BUCKLE .frd = step 1 static (value 0) + one step per mode (value = λ), contrast kind
  `buckling` (rel_lambda, MAC cluster). Graph ANALYSIS `analysis_type: 'buckling'` (`n_modes`), modal `prestress`,
  `prestress_factor` (schema; compat: buckling needs no ρ, buckling / prestress need a mechanical load). UI
  `AnalysisFields.jsx` (option, switch + factor), `DynamicTools.jsx` (`BucklingTable`, rows), CalculiX rows. Hito
  `python validate_buckling.py [--no-ccx] [--no-server] [--server-only]` (~4 min): T10 cantilever 25 × 25 × 500 mm
  vs Euler + Engesser +1.45 / +0.53 / +0.29 % (clamp blocks Poisson, like the static −0.64 %), P₂/P₁ 8.86; pinned
  column (distributing coupling at the pin, symmetric half) vs P_e / (1 + P_e/κGA + Ik²/A) +0.006 % — the Ik²/A
  term is K_G acting on the axial displacement −z w′; a rigid end face (or u_y = u_z = 0) blocks the Poisson expansion
  → −0.57 % at ν 0.3, exact at ν 0 (∝ ν a/L: do not take it for a bug); pre-stressed modal (f/f₀)² = 1 − P/P_cr from
  −P_cr to 0.99 P_cr 2.8e-9, 1.2 P_cr → error; lateral-torsional narrow cantilever 5 × 50 mm vs 4.013 √(EI_z GJ)/L²
  +5.9 / +3.1 / +1.8 % at L 0.5 / 1 / 2 m = warping restrained at the clamp (K 0.076 / 0.038 / 0.019), K → 0 +0.45 %,
  mesh ×2 −0.5 %, reversed load 1e-4 (Kuhn split not symmetric); CalculiX *BUCKLE = the kernel with its 4-point
  C3D10 rule 6.6e-8 / 2.1e-5 (exact rule 3.6e-6 / 1.8e-5); server: ANALYSIS node → queue λ₁ +0.39 %, pack, dashboard
  light, CalculiX contrast through the queue 1.9e-7, pre-stressed modal study. Tests `tests/test_buckling.py`,
  `AnalysisFields.test.jsx`, `CalculixTools.test.jsx`. Not done: non-linear (imperfection / arc-length) buckling,
  shells / frames buckling (MITC3, Timoshenko members have no K_G), thermal pre-stress, bolt preload in σ₀.
- **Base excitation, response spectrum, random vibration** (`fem/base_excitation.py`, dispatched by `dyn_run`): spec
  `analysis.base` {direction (normalised), accel m/s²} = **all supports move together** (relative formulation u = u_r +
  r u_g, K r = 0; reduced force −TᵀMr·a; assembly constraints allowed, a free body → error «rígido»). Results are
  **relative to the base**; probes add the absolute acceleration (ü_r + d a_g); base force = −Fb·q̈ + m_d a_g (`moving
  _mass_kg` = dᵀMr). With consistent mass the base load is exactly the body force −ρad (test 1e-10). **Harmonic /
  transient** + base: `F` override in `dynamics.harmonic/transient` (study loads are added), summary `.base`
  {base_force_N, moving_mass_kg}, harmonic probes `transmissibility` (|abs accel| / A), transient λ(t) scales the base
  acceleration (table = accelerogram). **Spectrum** (`type 'spectrum'`, `spectrum` {points [[T s | f Hz, Sa m/s²]],
  abscissa period | frequency} linear, ends held; `combination` cqc (default, Der Kiureghian ρ with per-mode ζ) | srss,
  `missing_mass` → static solve of (TᵀMr − MΦΓ)·ZPA (Sa at T = 0 / highest frequency) combined SRSS; ζ default 5 %):
  q_i = Γ_i Sa(f_i)/ω_i², sign of the dominant mode, **stresses combined per component then von Mises**; summary
  `spectrum` {modes [f, period, Sa, Γ, mass_fraction, q_peak, base_shear_N, max_u_mm], mass_fraction_sum, missing_mass,
  base_shear_N, max_u/vm, probes}; `dynamic` kind `spectrum` (step 0 = combined, then each mode's peak). **Random**
  (`type 'random'`, `psd` {points [[f, G (m/s²)²/Hz]]} log-log, linear next to a zero end, 0 outside): grid refined ±6
  half-power bandwidths around each mode (`psd_grid`), modal covariance C_ij = ∫G Re(H_iH_j*) df, RMS = √diag(RCRᵀ),
  **exact von Mises RMS** √tr(QΣ_s) (Segalman), probe ASD of u and absolute acceleration, spectral moments (ν₀⁺);
  summary `random` {input_rms_g, modes [q_rms], max_u_rms_mm, max_von_mises_rms_mpa, base_force_rms_N, probes, freqs_hz};
  `dynamic` kind `random` values [1, 3] (1σ, **3σ default step** = what dashboard / targets / hot spots read). Graph
  ANALYSIS `analysis_type` spectrum | random (`base_dir` x|y|z|custom + `base_dx..dz`, `spectrum_table` + `spectrum_unit`
  g | m/s2 + `spectrum_abscissa`, `combination`, `missing_mass`; `psd_table` + `psd_unit` g2/Hz | (m/s2)2/Hz),
  harmonic / transient `base_excitation` + `base_accel` / `base_accel_unit` (`_base_excitation`, `_xy_table`); no study
  load needed. Export → ExportError; ROM / topology / … → 422 `dynamic_unsupported`. UI `AnalysisFields.jsx` (`XYTable`
  «x, y» per line, `ec8Spectrum` EC8 type 1 A–E with η(ζ), NAVMAT P-9492 preset, base switch), `DynamicTools.jsx`
  (`PICKED_KINDS` / `ANIMATED_KINDS`, SpectrumTable, RandomTable, ASD / transmissibility / base force charts, rows).
  Hito `python validate_base_excitation.py [--no-server] [--server-only] [--quick]` (~3 min): harmonic base = absolute
  solve with moving supports 6.4e-8, transmissibility → 1 and base force → m·A at 2 Hz; step base acceleration = an
  absolute Newmark with moving supports 6.6e-9, DAF 2.004; column 3 m, two bending modes 2 % apart, synthetic
  accelerogram → its SDOF spectrum vs time histories (Rayleigh ζ 5 % at both modes): tip −0.4 %, base force at 45° /
  base force along y: CQC 0.988, SRSS 0.709 (in-phase close modes); one direction 0.88 of the history (higher modes
  near-rigid, no Gupta rigid-response term); random vs direct integration of the absolute FRF (no modes) tip |u| RMS
  1.5e-4, absolute acceleration 1.1e-4, **von Mises RMS at every node 3.0e-4**, ν₀⁺ ≈ f₁, single mode = Miles 1.8e-4;
  server: spectrum (EC8 table in g) / random (NAVMAT) / harmonic base graph studies through the queue = local bit for bit,
  dashboard, hot spots on 3σ, schema 422. Tests `tests/test_base_excitation.py`, `AnalysisFields.test.jsx`. Not done:
  multi-support (differential) excitation, Gupta / rigid-response combination, three-direction 100-40-40 / SRSS of
  directions, fatigue from PSD (Dirlik: with the failure criteria item), spectrum / PSD in the export decks.
- **Performance caveat (Windows, OpenBLAS numpy):** batched tiny `np.linalg.solve` in `tet_batch._jac` is ~60× slower
  with OpenBLAS threading on a loaded machine (0.54 s vs 0.009 s per 8000 elements); `OPENBLAS_NUM_THREADS=1` for the
  worker / scripts (backend suite 82 s → 45 s). Not changed in code.

**Assembly & Solving:**
- `assemble_K()`: batched, chunked COO→CSR. `assemble_F()`: face_set force/pressure, body force/gravity,
  node/node_set forces; records applied resultant.
- Linear solves eliminate Dirichlet DOFs (`dirichlet()` + `reduce_system()`); the penalty `apply_bcs()`
  is only used by Newton-Raphson. The kernel reports reactions and an equilibrium check.
- `solve_linear`: direct `spsolve` up to 6000 DOF, else PCG (AMG preconditioner with rigid-body
  near-nullspace via `pyamg`, in requirements; Jacobi fallback if missing). Jacobi does not converge in reasonable time
  on large/slender CAD models (shaft 75K DOF: AMG 155 it, 11 s). SciPy 1.11: `cg` uses `tol`, pass `atol=0`.
- Tier check before enqueue: `sizing.estimate_problem_size(spec)` → `413 TierLimitExceeded`
  (`POST /api/design/solver/<graph_id>/run`); the worker re-checks the exact size.
- `simulation_runs.hash` is not unique (migration `a7c9e2f4b6d1`): the same graph can be run again.

**Tier Limits** (non-negotiable):
```python
Tier 0: ≤30K DOF    Tier 1: ≤600K DOF    Tier 2: ≤6M DOF    Tier 3: ≤60M DOF
```
Exceeded limits raise `TierLimitExceeded` with suggestion for higher tier.

**WebSocket Streaming:**
- Backend: `flask-socketio` with `start_background_task()` for async solves.
- Frontend: `socket.io-client` in `stores/design/runSlice.js`; emits `solver_progress`, `solver_done`, `solver_error` per-run room.

**Validation Hito (FASE 2):** Cantilever T10, L/h=20, n_div=20: −0.64 % vs Timoshenko (requirement ±1 %).
Run `python validate_fem.py` and `python -m pytest tests/test_fem_fase2.py` (patch tests, load resultants,
CG vs direct, hito, conforming bisection).

## Thermal and Thermo-Mechanical (FASE 2 multiphysics)

`app/design/services/fem/thermal.py`: steady conduction on T4/T10 (1 DOF/node, `assemble_thermal`), uniform
source ∫QN dV, heat flux ∫qN dA (positive = into the body), convection ∫hNNᵀ dA + ∫hT∞N dA (Dunavant degree-4
rule: exact for T6), Dirichlet temperature; heat flux q = −k∇T (T10 via Gauss points like stress).
One-way coupling: ε_th = α(T − T_ref)[1,1,1,0,0,0], load ∫BᵀDε_th dV, stress σ = D(ε − ε_th)
(`tb.nodal_stress(..., eps0=)`; default unchanged → structural hashes unchanged, no kernel version bump).
- Spec: `physics` ['thermal'] | ['structural','thermal']; thermal entries live in the same `bcs`/`loads` lists,
  recognised by key: BC `temperature` (°C), loads `heat_flux` (W/m²), `convection` {h, T_inf}, `heat_source` (W/m³).
  Material `k`, `alpha`, `T_ref` (only added to the spec when thermal is active).
- Face set `@free` = boundary faces not referenced by any other BC/LOAD (resolved per spec in the kernel,
  `resolve_free_faces`); `@all` = whole boundary.
- `graph_to_solver_spec` infers the physics: BC `bc_type: 'temperature'`, LOAD `heat_flux|convection|heat_source`
  → thermal; supports/mechanical loads → structural; both → thermo-mechanical. Missing k (or α when coupled) → 422.
  Convection without faces = `@free`; heat flux without faces = `tip` (parametric beam).
- Summary: `thermal` {min/max T, heat_balance_W (source, flux_in, fixed_T_in, convection_out), heat_balance_error},
  `max_temperature`, `min_temperature`, `max_heat_flux_w_m2`. HDF5 fields `temperature`, `heat_flux_nodal`;
  `/surface` adds `T` [°C] and `q` [W/m²] (header `fields`, `min_T`/`max_T`/`max_q`). Results viewer shows only
  the stored fields. Preflight `physics_label`. The coupled equilibrium check is scaled by the gross thermal load.
- Topology / ROM / uncertainty / adaptive are structural only: thermal studies get 422 (`prepare_spec(allow_thermal=)`).
- Hito: `python validate_thermal.py [--server http://127.0.0.1:8080] [--keep]` — linear conduction, internal source
  (parabolic, exact), imposed flux, tip convection (exact to 1e-9), lateral-convection fin (0.15 % vs 1-D theory),
  free expansion (stress-free), constrained bar σ = −EαΔT (1e-8); server: thermal and thermo-mechanical studies
  through the queue. With a full clamp the mid-span σ is +1.7 % over EαΔT (lateral restraint at the end; physical).
  Tests: `tests/test_thermal.py`.

## Material Non-Linearity (FASE 2.5)

`app/design/services/fem/plasticity.py`: small-strain J2 (von Mises) plasticity, isotropic hardening
(`perfect`, `linear` H, `voce` Q/b/H, `table` piecewise linear and flat after the last point), backward-Euler
radial return with the **consistent tangent** (checked against finite differences) → quadratic Newton convergence.
- `solve_plastic`: `load_path` (default [1.0]; [1, 0] = load + unload) × `n_load_steps`, Newton per step
  (`nl_tolerance` 1e-8 on the residual relative to the **peak** load/reaction scale, so unloading to λ = 0 works),
  step growth after easy steps, cut-backs on divergence/stagnation; after 8 halvings the run stops at the last
  converged λ (`plasticity.limit_load_reached`, run still `done`, `converged: false`). Newton systems use the
  direct solver up to 20K DOF (near a limit load PCG crawls), then AMG-PCG with a cap (non-convergence = cut-back).
- Kernel: `material.type = 'elastoplastic_vonmises'` (`constitutive.ElastoplasticVonMises` wraps `J2Material`)
  → `FEMKernel._solve_plastic`; thermal strain (one-way coupling) is supported as an initial strain ramped with λ.
  Outputs: `equivalent_plastic_strain` (nodal/elemental, HDF5 + `/surface` field `ep`), summary `plasticity`
  {load_factor, curve (λ, max |u|, reactions, plastic fraction), cutbacks, plastic_volume_fraction, …}.
  The old penalty Newton path (`apply_bcs` + `NewtonRaphson.solve_assembled`) is no longer reached for J2.
- Graph: MATERIAL `model_type: 'elastoplastic_vonmises'` + `yield_strength`, `hardening_type`
  (perfect|linear|voce|fit), `H`, `hardening_Q`, `hardening_b`, `load_steps`, `unload`. `fit` uses
  `hardening_table`, written by the material library (`node_props_from_material`) from the tensile-test fit
  (`hardening_table_from_fit`: εp = ε − σ/E of the fitted curve); assigning a library material keeps a node's
  elastoplastic model type. UI: `DesignGraph/PlasticityFields.jsx`; Results shows εp, load reached, plastic zone.
- Topology / ROM / uncertainty / adaptive reject elastoplastic studies (422, `prepare_spec(full_kernel=)`).
- Parametric mesh `mesh_source: 'ring'` (`FEMMesh.generate_ring`: quarter thick-walled cylinder, faces inner,
  outer, x0, y0, z0, z1).
- Hito: `python validate_plasticity.py [--server …]` — uniaxial bar exact (linear and Voce hardening, permanent
  elongation after unloading, no residual stress), Newton order ≈ 2, uniaxial limit σ = σy; thick-walled cylinder
  (plane strain): first-yield pressure, elastic-zone hoop stress vs Hill (ν = 0.49, Hill assumes incompressibility),
  collapse pressure (2/√3) σy ln(b/a) within 0.01 %. Tests: `tests/test_plasticity.py`.

## Topology Optimization (FASE 4)

`app/design/services/topology/`: **SIMP** (`simp.py`) on linear tets — modified SIMP (ε = 1e-6),
volume-weighted density filter (`filter.py`, KD-tree, r = 2 × mean edge by default), Heaviside
projection with β continuation 1 → 16, OC update with bisection evaluated through filter+projection.
Ke⁰ of every element is stored once; each iteration rescales it into a fixed reduced (free-DOF) CSR
pattern with one `bincount`. Solves: direct ≤ 3000 DOF, else PCG with a seeded pyamg hierarchy reused
for a few iterations (warm start; a reused hierarchy gets at most 5× the fresh iteration count, and after two
stale failures it is rebuilt every solve — before, β = 16 made every stale attempt run 2000 CG iterations and the
AM hito took 28 min instead of 69 s); if PCG fails the hierarchy is rebuilt once, then the run switches to
direct solves (≤ `DIRECT_FALLBACK_DOF` = 100K; near-void regions, e.g. AM early on, make K too
ill-conditioned). Limit `MAX_ELEMENTS` = 150 000. T10 study meshes are reduced to T4.
- Elements touching BC/load sets are passive solid, except BCs flagged `symmetry` or `keep_solid: False`
  (`graph_to_solver_spec` sets them; plane/symmetry constraints must not freeze material).
- Not supported (clear 422): gravity/body loads, non-zero prescribed displacements.
- `isosurface.py`: marching tetrahedra on nodal density + clipped domain-boundary caps → watertight,
  outward-oriented surface (STL/GLB export, mm).
- Job `topology.simp` (queue `solve`, `runner.py`): files in `SOLVER_DATA_DIR/topology/<run_id>/`
  (`mesh.npz`, `latest.npz` snapshots, `result.npz`, cached `iso_*.npz`); socket events
  `topology_progress|snapshot|done|error` in room = run_id. Runs are `SimulationRun(purpose='topology')`
  with the settings under `spec['topology']` (hashed, reproducible bit for bit).
- API `/api/design/topology`: `POST /<graph_id>/run-simp` (settings from the body over the graph's
  OPTIMIZATION node, which is created/updated), `GET /<run>/state|densities|isosurface|domain`,
  `POST /<run>/extract-mesh` (STL + GEOMETRY node, edge OPTIMIZATION -PRODUCES-> GEOMETRY).
- Parametric `FEMMesh.generate_plate()` (mesh_source `plate`, optional hole) for the hito.
- UI: SolverPanel → "Topología" (`TopologyPanel.jsx`, `stores/topologyStore.js`, `DensityField.jsx`).
- Hito: `python validate_topology.py` — plate with pinned bottom supports and deck load gives the
  deck-arch bridge (volume, grayness, compliance, symmetry, connectivity checks). ~100 s.

### Level set and AM overhang constraint (FASE 4.2–4.3)

- **AM filter** (`am_constraints.py`, Langelaar's printing filter on unstructured meshes): elements are
  sorted into layers along `build_direction`; supporters of an element = elements of earlier layers inside
  the `max_overhang_angle` cone (angle from the horizontal, 45° default). ξ = smin(ρ, p-norm max of the
  supporters' ξ) layer by layer (P = 40); exact adjoint `backprop`. Chain in SIMP: x → density filter → AM
  (passive solid acts as support) → Heaviside → ρ̄ (`SIMPOptimizer.physical` / `chain_rule`).
  Settings `am_constraint`, `build_direction`, `max_overhang_angle`; `to_dict` drops them when off, so plain
  SIMP hashes are unchanged. `overhang_area_fraction` = down-facing iso-surface area steeper than the angle,
  off the build plate. Every topology summary gets `am` {unsupported_volume_fraction (sharp recursion),
  overhang_area_fraction, build_direction (default +Z), constrained}.
- **Level set** (`levelset.py`): **reaction-diffusion level set** (Yamada et al. 2010), *not* the
  Hamilton-Jacobi transport + re-initialisation of the plan (fragile on unstructured tets). Nodal φ ∈ [−1, 1],
  (M/Δt + τL²K_L)φⁿ⁺¹ = M(φⁿ/Δt + w) with w = normalised strain-energy density of the **ersatz** design
  (full-stiffness energy makes the void look valuable and the design flip-flops); constant matrix factorised
  once, volume follows a ramp (`ramp_iter`) via bisection on λ (φ = a − λb, no extra solves). Holes nucleate
  anywhere. Defaults τ 2e-4, Δt 0.1 (Δt 0.5 oscillates).
  Densities are cut elements → grayness ~25 % (one-element band); the 0/1 check uses `black_white` (the
  volume-matched φ contour). Needs several elements across each member, otherwise the 0/1 design can come
  out disconnected. Level set has no AM option.
- Same job kind `topology.simp`, method in `spec['topology']['method']` (`simp` | `levelset`); API
  `POST /<graph_id>/run-levelset` (keys `LEVELSET_KEYS`); the OPTIMIZATION node stores `method`.
  UI: method selector, AM switch + build direction (±X/±Y/±Z) + angle in `TopologyPanel.jsx`.
- The AM filter keeps, per layer, only its supporters' columns (`S_cols`), so a layer costs O(its supports).
- Hito: `python validate_am_levelset.py [h] [png prefix]` (see its docstring for the measured numbers; ~2 min).
  Tests: `tests/test_am_levelset.py`.

## Reduced-Order Models (FASE 5)

`app/design/services/rom/`: **POD-Galerkin** with an exact affine decomposition. Isotropic
D = λ·m mᵀ + μ·diag(2,2,2,1,1,1) (engineering shear) → K = λK_λ + μK_μ; F = Σ (pᵢ/pᵢ⁰)·Fᵢ, gravity loads
also scaled by ρ/ρ₀. Parameters: `E`, `nu`, `load_<i>`, `rho` (only with gravity) — `describe_parameters(spec)`.
- `pod.py`: `PODROMBuilder` — LHS snapshots (normalized) → SVD, energy threshold 1−1e-12 (lower thresholds
  keep too few modes: 0.999999 gave 1 mode / 0.5 % error) → projected r×r operators, element-centroid strain
  modes, surface displacement/strain modes (float32) for the browser; validation vs full solves at fresh LHS points.
- `online_solver.py`: process-wide LRU (4 ROMs); `evaluate()` = r×r solve + whole-volume max u/σvM (<1 ms).
  The `residual` is a force-norm indicator (~1e-2), not an error: the UI shows the validation error.
- `runner.py`: job `rom.build` (queue `solve`) → `SOLVER_DATA_DIR/rom/<run_id>/rom.npz`; runs are
  `SimulationRun(purpose='rom')` with settings under `spec['rom']` (hashed); socket `rom_build_progress|done|error`.
- API `/api/design/rom`: `GET /<graph_id>/parameters`, `POST /<graph_id>/build`, `GET /<graph_id>/list`,
  `GET /<rom_id>`, `GET /<rom_id>/pack` (binary surface pack: uint32 header len + JSON + pad + xyz mm/tris/phi/strain),
  `POST /<rom_id>/evaluate`, `POST /<rom_id>/full-run` + `GET /<rom_id>/compare/<run_id>` (ROM vs full solve).
  Socket `rom_evaluate` (ack) is what the explorer uses; the client coalesces requests while one is in flight.
- UI: SolverPanel → "ROM" (`ROMPanel.jsx`, `ROMExplorer.jsx`, `stores/romStore.js`, `utils/romPack.js`
  rebuilds the surface field from the reduced coefficients in the browser).
- Hito: `python validate_rom.py [--server http://127.0.0.1:8080 --rom-id <id>]` (use 127.0.0.1 on Windows:
  `localhost` adds ~2 s per request via IPv6 fallback). Measured: cantilever error 1e-7, eval+field p95 <1 ms;
  CAD shaft 56K DOF: 3 modes, build 210 s, socket round-trip p95 30 ms, full run 22 s vs ROM 3 ms.

- **Geometric parameters** `geo_<i>` (morph handle i, [m], display mm; ≤ `MAX_GEO_PARAMS` 2 varied): the builder
  gets the *base* mesh (runner builds with `morph: None`) and moves it to each sample (X₀ + Σaᵢ Uᵢ); POD over
  snapshots at sampled geometries (same numbering); reduced operators on a tensor Chebyshev–Lobatto grid
  (`settings.geo_grid` 9 → 81 assemblies for 2 parameters) interpolated online (Lagrange). 5 points are not enough
  (ill-conditioned reduced K amplifies entry errors: 13 % → 6e-5 with 9 points). Strains exact in a through per-element
  H (∂u/∂ξ modes) and J(a) = J₀ + ΣaᵢJᵢ; `residual` None; folding at a corner of the box → ROMError. Explorer: pack
  `morph` arrays + header `geo` (browser moves the surface), surface σvM from the server (`surface_vm_mpa`).
  Uncertainty: ROMEvaluator evaluates geometric ROMs sample by sample; full solves re-assemble per geometry.

## Active Materials and Uncertainty (FASE 6)

`app/design/services/material/`:
- `calibrator.py`: `least_squares_fit` (scipy TRF, bounds, optional weights) → params, std from Σ = s²(JᵀJ)⁻¹
  computed in **column-scaled** variables (unscaled pinv truncated directions: E ~1e5 MPa vs ε0 ~1e-4), R², RMSE,
  AICc; `prediction_band` (delta method); `MaterialCalibrator` object interface.
- `parametric.py`: tensile σ-ε models `linear`, `bilinear`, `ramberg_osgood`, `ludwik`, `voce`, `polynomial_3`
  (internal MPa; implicit laws inverted by vectorized bisection). Every model is fitted as σ = f(ε − ε0) with the
  **toe offset ε0 as a parameter** (pre-shifting the data biased E by up to 27 % on gradual-yield curves), residuals
  weighted by normalized arc length, data truncated at UTS. Best model by AICc. Several specimens → mean ± std
  across specimens; one → fit standard error. `parse_curve_csv`: delimiter/decimal comma, %, Pa/MPa/GPa/psi/ksi,
  force-displacement (needs area + gauge length); header keys match at word start (`tensi` ≠ `extension`).
- `uncertainty.py`: Monte Carlo with truncated normals (inverse CDF, one RNG per variable → prefix-stable samples).
  `ROMEvaluator` (batched: σvM² = μ² uᵣᵀQuᵣ with per-element Q precomputed → one GEMM per block; 2000 samples on a
  56K-DOF ROM ≈ 2.5 s) — only for variables varied in the ROM training (E always exact); `FullEvaluator`
  (affine full solves). Outputs: stats/histograms of max σvM and |u|, Pf with Wilson interval, β (Cornell and
  −Φ⁻¹(Pf)), Spearman sensitivities, convergence, surface mean/std/upper-quantile fields.
- `runner.py`: job `uncertainty.mc` (queue `solve`), `SimulationRun(purpose='uncertainty')`, setup under
  `spec['uncertainty']` (`rom_id`/`material_id` are label keys; `rom_hash` is hashed); files in
  `SOLVER_DATA_DIR/uncertainty/<run_id>/result.npz`; socket `uncertainty_progress|done|error`.
  Sample caps: full solves 100/100/500/2000 by tier, ROM 2000 (413 above).
- API `/api/design/material`: library CRUD (`material_models`, soft delete), `POST /fit-curves`, `POST /<id>/fit`
  (multipart CSV `files`, optional `model`), `/<id>/predict`, `/<id>/assign` (MATERIAL node gets E, ν, ρ, σy and
  `*_std`, `yield_strength/yield_std`, `material_id`), `GET /uncertainty/<graph_id>/setup|list`,
  `POST /uncertainty/<graph_id>/run`, `/<id>/propagate-uncertainty`, `GET /uncertainty/run/<id>[/surface]`.
  The FEM kernel stays linear elastic: the fitted plastic law supplies σy for the failure criterion.
- UI: NodePanel MATERIAL → "Biblioteca y ajuste de ensayo…" (`components/Material/MaterialEditor.jsx`,
  `stores/materialStore.js`); SolverPanel → "Incertidumbre" (`UncertaintyPanel.jsx`, `UncertaintyBand.jsx`,
  `stores/uncertaintyStore.js`). `services/binpack.py` is the shared binary pack (ROM + uncertainty surfaces).
- Hito: `python validate_material.py` — synthetic CSV tensile curves (4 materials/formats, noise, toe, necking):
  elastoplastic model, R² > 0.99, σ0.2 within 3 %, E within 5 % (AISI 304 gradual yield: E −4.4 %, only 10 elastic
  points); MC Pf vs analytic normal reliability, ROM vs full solves.

## Traceability (FASE 7)

`app/design/services/traceability/hasher.py`: the run hash = SHA-256 of **canonical physical inputs**
(spec without graph/node ids, labels, tier; numbers as floats; defaults made explicit; bcs/loads sorted;
CAD geometry replaced by the STEP file sha256, inline meshes by their bytes) + **numerical environment**
(`FEM_KERNEL_VERSION`, `MESHER_VERSION`, numpy, scipy, pyamg, gmsh, Python major.minor). Same parameters →
same hash, even across graphs (hito). Provenance (host, git commit, platform) is stored, not hashed.
**Bump `FEM_KERNEL_VERSION`** whenever a code change alters numerical results for the same inputs.

- `simulation_runs` (migration `b3d5f7a9c2e4`): `purpose` (run|reproduce|adaptive), `inputs`, `environment`,
  `provenance`, `summary`, `mesh_hash` (exact bytes of nodes+elements), `result_hash` (exact bytes of u).
  Lineage: a run's `parent_run_id` is the previous finished run of the graph and `parameter_delta` lists
  changed inputs (`material.E: [old, new]`); a reproduction's parent is the reproduced run.
- The worker re-fingerprints at solve start (its environment is what counts).
- Solves are bitwise deterministic: Gmsh `NumThreads=1`, and the pyamg setup is seeded (it uses random
  vectors) while restoring the global RNG. Keep it that way: `tests/test_traceability.py` checks it.
- API (`/api/design/solver`): `GET /runs?graph_id=`, `GET /<run>/report?format=markdown|jsonld[&download=1]`
  (`reporter.py`, schema.org/Dataset), `POST /<run>/reproduce` (409 `EnvironmentMismatch` unless
  `{"force": true}`), `GET /<run>/reproducibility[?against=]`, `GET /environment`.
- UI: History button in `SolverPanel` → `components/Solver/SimHistory.jsx` (hash colours, deltas,
  report, reproduce dialog with environment check; test `SimHistory.test.jsx`).

## Unified Workspace (FASE 9)

The study (DesignGraph) is the context of the whole UI; tools are modes around it.
- `TopBar.jsx`: 1) mode chips Design | Resultados | Geometría | STEP | CAE/FEA | Catálogo; 2) project context
  (name · version · status · ✓ listo / ⚠ n · tier needed vs declared); 3) actions Validar · Simular (validates, opens
  the solver panel, launches the run; an incomplete graph shows the validation instead) · Historial · Exportar
  (Markdown / JSON-LD report of the latest run, graph JSON-LD).
- `GET /api/design/solver/<graph_id>/preflight`: completeness issues, physics, size estimate + smallest tier that
  fits vs declared, confidence factor (FASE 8 correlator), latest run. Shown by `Workspace/GraphStatusStrip.jsx`
  (plan §9.4, bottom-left of the graph editor, refreshed debounced on graph content changes) and the TopBar.
- Results mode: `Results/ResultsRunList.jsx` (runs `run|reproduce|adaptive` of the study; opens the newest done) +
  `Results/ResultsViewer.jsx` (Three.js; σvM, |u|, ux/uy/uz with symmetric range for components, deformed shape:
  auto = max |u| drawn as 8 % of the model, never < 1×, 1:1 button). Data: `GET /api/design/solver/<run>/surface`
  (binpack: xyz mm, tris, u mm, vm MPa over compacted surface nodes). "Ver resultados 3D" in the solver panel.
- GEOMETRY node `shape: 'beam'` (`length_mm`, `width_mm`, `height_mm`, `n_div`, `element_order` default 2 = T10):
  parametric beam defined in the graph (faces `fixed` x = 0, `tip` x = L). Without `shape`, no geometry_id and no
  mesh_id the legacy default (50×10×10 mm T4 cantilever) is kept.
- `DELETE /api/design/graph/<id>`: 409 when the study has runs or experiments; `?cascade=1` deletes runs (+ h5 and
  topology/rom/uncertainty dirs), field results, correlations, experiments (+ files), physics configs; library
  materials are kept (graph_id cleared), jobs keep their log. The project list asks before both steps.
- Versions (plan §9.1 tree): `POST /api/design/graph/<id>/versions {note}` copies the study (new node ids, same
  creation order so "first MATERIAL" etc. hold; `meta.version_of` = new → source node ids), `parent_id` = source,
  `version` = max of the tree + 1 (PUT no longer bumps it). `GET /<id>/versions` (tree with run counts),
  `GET /<id>/diff[?against=<ancestor>]` (nodes added/removed/changed with old → new properties, edges). The first
  run of a version links to the latest run of the earlier versions (parameter_delta). Deleting a version re-attaches
  later ones to its parent. UI: `GraphProjectList.jsx` groups projects by tree (`versionTree.js`), per version:
  changes (`VersionDiffDialog.jsx`), new version, delete. Tests: `GraphProjectList.test.jsx`.
- Single study store §9.3: done 2026-11-14 (see Key frontend patterns).
- Hito: `python validate_workflow.py [--server http://127.0.0.1:8080] [--keep]` (server + worker): concept →
  graph (beam 500×25×25 T10, steel, fixed, 1 kN) → preflight → run on the job queue → run list + surface pack
  (tip deflection −0.64 % vs Timoshenko, closed surface) → SPA bundle; deletes its study. ~3 s.
  Tests: `components/Workspace/Workspace.test.jsx`.

## Decision-Oriented Post-Processing (FASE 11.2)

`app/design/services/post/` + API `/api/design/post` (`post_routes.py`). Reads the run HDF5 (`data.RunData`: nodes,
elements, surface triangles, u, nodal σvM at a step, volume, node areas); never Gmsh in the web process.
- **Hot spots** (`hotspots.py`, `GET /runs/<run>/hotspots[?step=&n=]`): surface nodes ≥ all 1-ring neighbours, taken
  by decreasing σvM with non-maximum suppression (radius max(6 % of the diagonal, 3 h)), ≥ 30 % of the peak, ≤ 8;
  region = flood fill ≥ 90 % of the value. Face = the **smallest** face set touching the node (T10: mid nodes too — a
  corner-only lookup missed every peak on a mid node), so a hole / fillet wins over the flat face it meets; CAD
  faces `F_<i>` → `geometry_entities` label + entity id (faces only from the mesh cache / parametric rebuild,
  `service.face_sets`). Limit: RESULT `target_max_vm_mpa`, else the run's `sigma_y`, else the study MATERIAL's
  `yield_strength` (linear specs carry no σy) → safety factor + ok/warn(< 1.1)/fail; mode shapes are relative (no
  margin). **Local convergence**: the latest other done run of the study tree whose `parameter_delta` touches only
  mesh keys (`MESH_ONLY`; inline meshes: same volume to 1e-3) → its **max** σvM within half the radius of each hot
  spot (interpolating at the point averaged the peak with the neighbouring face: +5.3 % instead of +1.1 %), change
  < 5 % = converged. `surface_index` = position in the `/surface` pack.
- **Comparison** (`compare.py`): same `mesh_hash` → node by node; else B's fields at A's surface nodes with B's
  shape functions (T4 linear, T10 quadratic; `locate` = k-nearest tet centroids + barycentric test, retried with 4k
  up to 256 — elongated tets' centroids are far; outside points → clipped projection, `outside_fraction` = geometry
  changed). `GET /api/design/solver/<run>/surface?against=<run>` adds `b_vm`, `d_vm` [MPa], `d_u` [mm] (A − B) +
  header `compare` {mode exact|interpolated, max_abs_d_vm_mpa, max_rel_d_vm, max_d_u_mm, outside_fraction};
  `GET /runs/<a>/compare/<b>` = the summary + metrics + parameter_delta.
- **Dashboard** (`GET /<graph>/dashboard`): latest done run of every version of the tree → mass (tet volume × ρ),
  max |u|, σvM, FS, f1, wall time, DOF; lights vs RESULT targets `target_max_u_mm`, `target_max_vm_mpa`,
  `target_min_sf` (≥ 1), `target_max_mass_kg`, `target_min_f1_hz`, `target_max_wall_s` (schema `RESULT`,
  `TARGET_KEYS`): fail / warn (within 10 %) / ok / none. The kernel's RESULT write-back now **merges** (it replaced
  the node's properties and wrote a placeholder safety factor 1.0). **History** (`GET /<graph>/history`): runs of the
  tree, flattened canonical inputs that vary (numeric lists → `key.i`) + results.
- **HTML report** (`report_html.py`, `GET /runs/<run>/report.html`, also `/api/design/solver/<run>/report?format=html`):
  one file, base64 float32 surface (≤ 400K triangles) + a hand-written WebGL viewer (orbit / zoom / deformed, σvM or
  |u|, legend, hot spot labels), summary, hot spots, targets, parameter delta, hashes and environment. No network.
- UI: Results toolbar «Puntos calientes» (markers on the deformed shape + table), «Comparar con» (Δσ / |Δu| / B's σ
  as fields, «Lado a lado» = B drawn beside A in the same scene with a shared colour range), «Tablero» (versions ×
  metrics with lights + scatter attribute ↔ result) — `Results/PostTools.jsx`, `resultsStore` (`against`,
  `hotspots`); RESULT node `DesignGraph/TargetFields.jsx`; TopBar Exportar «Informe HTML 3D». Tests
  `PostTools.test.jsx`.
- Hito `python validate_post.py [--server …] [--server-only] [--keep]` (~5 min local): interpolation T4 / T10
  1.8e-15 on a graded grid, run vs itself through interpolation 2e-16, load ×4 Δσ = ¾σ exact, cantilever n 16 vs 8
  |Δu| 0.9 %; plate with a hole in tension (T10 h 2 mm): the two peaks on face 'hole' at θ = ±90°, σ/σ_net 2.541 vs
  Heywood 2.512 (+1.16 %), local convergence 4 → 2 mm +1.14 %; report 3.8 MB for 110K triangles. Server: beam study
  with targets, two meshes + a version with another height through the queue → convergence reference found,
  interpolated comparison (30 % outside for the taller beam, u ratio = (25/30)³), exact mass, lights (v1 too
  flexible, v2 too heavy), history inputs, report from the API. Tests `tests/test_post.py`.
- **Failure criteria** (`post/failure.py`, DB-free): every criterion maps the nodal stress to an equivalent stress
  σ_eq and a limit so that n = limit / σ_eq (hot spots, dashboard `safety_factor`, `target_min_sf` work unchanged):
  `von_mises` (σy / allowable), `tresca` (σ1 − σ3 vs σy), `max_principal` (Rankine: max(σ1⁺/σut, −σ3⁻/σuc)·σut),
  `coulomb_mohr` (σ1⁺/σut − σ3⁻/σuc), `fatigue`: proportional cycle R·load → load, σa = |1 − R|/2 σvM, σm =
  (1 + R)/2 **signed** σvM (sign of I1; a compressive mean is not credited), line goodman | gerber | soderberg | asme
  scaled proportionally, Se = Se' × Marin (ka = a·Su^b surface, kb, kc load, kd, ke reliability), Se' given or 0.5·Su
  (≤ 1400 MPa, else 700) **only for steel / stainless / cast iron** (`embedding.material_family`), Basquin S–N through
  (10³, f·Su) and (10⁶, Se) (infinite below Se) with the Goodman σar, first-cycle yield n_y; on a **random** run:
  **Dirlik** (closed form E[Z^k] with Γ functions) on the von Mises PSD moments, Basquin continued below Se, exposure
  `duration_h` → damage, life, n = D^(−1/k). The kernel now stores the **nodal stress tensor** `fields/stress_nodal/
  step_0` (N × 6 Voigt) for static runs (`_postprocess`, J2, Neo-Hookean (Cauchy), piezo, Maxwell; not shells /
  frames / dynamic steps) and random runs `fields/vm_psd_moments` (m0 m1 m2 m4 per node: modal covariances weighted
  by fᵏ, `dyn_run._random`); results / hashes unchanged, older runs → «repite el cálculo». Settings on the RESULT node
  (schema; `TARGET_KEYS` stays the targets): `failure_criterion`, `failure_sut_mpa` / `failure_suc_mpa` (else the
  MATERIAL node's `ultimate_strength` / `compressive_strength`, now copied from the library σu / σc), `fatigue_R`,
  `fatigue_method`, `fatigue_se_prime_mpa`, `fatigue_surface`, `fatigue_load`, `fatigue_reliability`, `fatigue_kb`,
  `fatigue_kd`, `fatigue_f`, `fatigue_duration_h` (`service.failure_settings` / `strengths` / `failure`). Hot spots
  run on σ_eq (+ `criterion` summary, no mesh-convergence reference), `run_metrics` adds criterion, max_eq_mpa,
  fatigue_life_cycles | fatigue_life_h. API `GET /api/design/post/runs/<run>/failure[?step=&criterion=&settings=json]`
  (default criterion → `{default: true}`; arrays eq_mpa / sf (∞ → null, ≤ 1e3) / log10_life(_h) in /surface pack
  order: the pack is cached 1 h, so the criterion is not packed). UI `TargetFields.jsx` (`FailureFields`),
  `resultsStore.loadFailure` → `Results/failureFields.js` (`withFailure` → extra fields x_feq, x_fsf ≤ 10, x_flife |
  x_flife_h; `failureRows`). Hito `python validate_failure.py [--no-server] [--server-only] [--quick]` (~6 min):
  invariants (Tresca/σvM ∈ [1, 2/√3]); thick cylinder vs Lamé at the bore (h 4.2 mm): Tresca −0.12 %, σθ +0.02 %,
  Coulomb–Mohr −0.04 %, σvM −0.12 %; cantilever mid-span σ +0.04 % vs Mc/I → Goodman / Gerber / ASME n −0.04 %,
  compressive-mean fibre = Se/σa, R = −1 life 114.1 vs 114.5 cycles; Dirlik vs rainflow of synthesised Gaussian
  processes (2 × 10⁵ s, ≥ 40 samples per cycle — coarser sampling clips peaks): narrow band 1.000 / 0.991 (k 4 / 8),
  bimodal 5 + 35 Hz 0.890 / 0.765 (Dirlik's own error; Rayleigh 1.30 / 1.42), broadband 0.925 / 0.928; stored PSD
  moments vs a direct FRF integration (60 modes) ≤ 4.3e-4 — **m4 needs modes well above the PSD** (24 modes up to
  15 kHz: m4 2.8e-2 away from the clamp); server: Tresca study through the queue (hot spots, dashboard FS, /failure),
  fatigue with Se' estimated for S355, Coulomb–Mohr without σuc → 422, Dirlik on a NAVMAT random run, schema 422.
  Tests `tests/test_failure.py`, `Failure.test.jsx`.
- **REQUIREMENT node** (`post/requirements.py`): one verifiable requirement = `metric` (max_u_mm, max_vm_mpa,
  max_eq_mpa, safety_factor, mass_kg, f1_hz, buckling_factor, fatigue_life_cycles, fatigue_life_h, wall_time_s; sense
  fixed per metric) + `limit` (both required in mode complete), `priority` must | should, `verification` analysis |
  test | inspection | demonstration, free text `req_id`, `statement`, `source`, `rationale` (schema `REQUIREMENT`). No
  edge needed (left out of the «componentes desconectados» check); optional edges `VERIFIES` (RESULT / ANALYSIS →
  requirement) and `REFINES` (requirement → requirement). Not in the spec → run hashes unchanged; not an exploration
  parameter (`params.SKIP_TYPES`). Analysis requirements **are targets**: `service.targets` = RESULT targets merged
  with them, strictest wins (`strictest`) → dashboard lights, hot-spot allowable (σvM), exploration's suggested
  constraints. `evaluate` against `run_metrics`: ok / warn (within 10 %) / fail / unverified (+ `why`: the run does
  not give that metric) / other_method / incomplete, margin (limit − v)/limit or (v − limit)/limit; fatigue criterion
  without a finite life = infinite life (ok). `overall`: fail if a must fails, warn if a should fails or is in the band,
  unverified, ok. `issues` → validation warnings (f1 without a modal ANALYSIS, λ₁ without buckling, fatigue life
  without the fatigue criterion / random run, σ_eq without a criterion, mass without ρ, repeated ids). `run_metrics`
  no longer reports u / σ / FS of a **modal** run (normalised shapes gave u = 1 mm). API `GET /api/design/post/<graph>/
  requirements[?run_id=]` (verification matrix vs the latest or given run; run of another study → 422); dashboard adds
  `requirements` and per version `requirements {req_id: status, value, margin, limit}` (each version evaluates its own
  copies) and folds the requirement overall into the row's light; HTML report section «Requisitos». UI
  `DesignGraph/RequirementFields.jsx` (palette «Requisito», node text «u ≤ 2 mm», `RequirementMatrix` in the
  dashboard), edges in `EdgeTypeDialog`. Hito `python validate_requirements.py [--keep]` (~11 s, worker needed):
  schema 422, same run hash with / without requirements, statuses must / should / test / unverified and exact margins
  on a 500 mm T10 cantilever, targets u ≤ 5 (RESULT 6, requirements 8 / 5), suggested constraints, report, v2 (h 30 mm,
  SF ≥ 1.5) complies, v3 modal f1 83.80 vs Euler–Bernoulli 83.55 Hz verified (warning gone, deflection unverified).
  Tests `tests/test_requirements.py`, `Requirement.test.jsx`.
- Not done: cost in money, hot spots on thermal / fluid fields, rainflow fatigue of transient runs,
  multiaxial non-proportional criteria (critical plane), Tresca / principal on spectrum / random results, notch
  sensitivity (Kf from Kt, q).

## Design Exploration and Optimization (FASE 11.3)

`app/design/services/explore/` + API `/api/design/explore` (`explore_routes.py`), jobs `explore.doe` /
`explore.optimize` (queue `solve`, `runner.run_explore`), SimulationRun `purpose='explore'` with the setup under
`spec['explore']` {kind doe|optimize, method, parameters, evaluator, objectives, constraints, settings} (hashed).
- **Parameters** (`params.py`) = the graph's own: every number / integer field of a node's schema variant (FASE 11.15)
  that holds a value — material, GEOMETRY dimensions / n_div, loads, BC values, connector diameter / preload /
  stiffness, analysis… (`EXCLUDED`: tolerances, output counts, uncertainty std) — plus GEOMETRY morph amounts
  `morphs.<i>.amount_mm`. Id `<node_id>:<path>`; ranges checked against the schema bounds (422); default ±20 %.
  A point → overrides {node_id: {property: value}} → **`graph_to_solver_spec(graph_id, overrides)`** (nodes wrapped
  in memory, `_Overridden`; nothing written) → schema (mode complete) + `compat.check(spec, 'run')`: an invalid point is
  recorded `invalid`, not solved.
- **Evaluators** (`evaluators.py`): `full` = kernel solve per point in the worker, each distinct point a
  SimulationRun(`purpose='explore_point'`, parent = the exploration, `parameter_delta` vs the exploration's base
  inputs, HDF5 → openable in Results; not listed with the study's runs, not written to RESULT nodes); a point whose
  hash already has a done run|reproduce|explore_point **reuses it** (`cached`). `rom` = a done POD ROM of the study:
  at setup every parameter at both range ends must give the ROM's base spec with only E / ν / ρ / load magnitudes /
  morph amounts changed (`rom_q`, `_apply_q`) and inside the ROM's training box, else 422-style error; mass from the
  base mesh volume (morphed by the unit fields for geometric parameters). `surrogate` = RBF of a done DOE with exactly
  the same parameters. Metrics: max_u_mm, max_vm_mpa, mass_kg (tet volume × ρ), volume_cm3, safety_factor (RESULT
  allowable, else σy of the point's material / MATERIAL node), f1_hz, wall_time_s.
- **DOE** (`doe.py`): factorial (levels, ≤ 2000), LHS, scrambled Sobol (seeded); sensitivities per metric: Spearman,
  SRC + R², **Sobol S1 (Saltelli 2010) / ST (Jansen)** on the DOE surrogate (4096 × (d + 2) evaluations) with its LOO
  error; with objectives, the best feasible point / feasible Pareto set of the DOE.
- **Surrogate** (`surrogate.py`): cubic RBF + linear tail, responses in log space when positive, **inputs in log
  coordinates for positive ranges** (`coords`: power laws m ∝ b·h, u ∝ b⁻¹h⁻³ become linear → reproduced exactly; on
  the beam Pareto the LOO error went 1.25 % → 0.04 % and the verification error 7.3 % → 0.24 %), duplicates averaged,
  LOO error closed form (Rippa) = the declared error.
- **Optimization** (`optimize.py`, unit cube, cached F): `sizing` / `shape` = one objective, SLSQP (finite
  differences `fd_step`, continuous parameters only) or COBYLA, from the nominal point + `n_starts` LHS starts;
  constraints g = (limit − value)/|limit| ≥ 0; `pareto` = NSGA-II (SBX η 15, polynomial mutation η 20, constrained
  domination, crowding; vectorised domination matrix — the double loop took minutes on ZDT1), front = feasible
  non-dominated set of **all** evaluated points. On `rom` / `surrogate` the optimum and up to `verify_points` front
  points are **re-run in full** (`role: verify`, predicted vs full `rel_error`; an infeasible verified optimum → warning).
  Caps: full runs per exploration `MAX_FULL_EVALS` {0: 200, 1: 500, 2: 1000, 3: 2000} by tier (413), ROM / surrogate
  200K evaluations. Summary written after every point (UI polls `GET /run/<id>`).
- **Traceability / versions**: the setup is stored in the study's OPTIMIZATION node (`method` doe | sizing | shape |
  pareto; topology keeps its own node: `topology_routes._optimization_node` skips these); `POST /run/<id>/promote
  {point | 'optimum'}` = `create_version` + the point's values written into the copied nodes (version_of map) →
  re-running that version reproduces the optimum's run bit for bit (same hash).
- API: `GET /<graph>/setup` (candidates, metrics, suggested constraints from the RESULT targets, ROMs, DOEs), `POST
  /<graph>/doe`, `POST /<graph>/optimize`, `GET /<graph>/list`, `GET /run/<id>` (+ job progress), `POST
  /run/<id>/promote`. UI: SolverPanel → «Exploración» (`Solver/ExplorePanel.jsx`, `stores/exploreStore.js`: parameter
  picker in display units, DOE / optimization, objectives, constraints, evaluator, scatter of any parameter / metric
  with front, optimum and verification points, Sobol bars, promote, open a point in Results). Tests
  `ExplorePanel.test.jsx`.
- Hito `python validate_explore.py [--server …] [--server-only] [--keep]` (~15 s local + ~25 s server): Ishigami
  Sobol exact (1.3e-3 at 2¹⁵) and through a 200-point surrogate (0.019); RBF linear exact, LOO vs real error same
  order; NSGA-II ZDT1 (30 variables) distance to the true front 2.3e-3, f1 over [0, 1]; SLSQP / COBYLA h = 2^(1/3) to
  1e-7. Server: cantilever 500 mm T10 — min mass with u ≤ 2 mm (26 full runs, SLSQP) h = 36.18 mm vs Timoshenko
  36.30 (−0.31 %, the kernel's −0.6 % deflection error), constraint active to 1e-5, promoted version's run = the
  optimum's bit for bit; DOE LHS 24 (b, h) → Sobol ST h 0.93 vs b 0.14 → NSGA-II on the surrogate: 513 front points
  all on the exact front (edges b = b_min / h = h_max), 6 verified with full runs ≤ 0.24 %; ROM (E, load) → least E
  with u ≤ 2 mm = E·u0/u_adm to 1e-6 %, verification run u = 2.00000 mm (ROM error 5e-11). Tests `tests/test_explore.py`.
- Not done: integer parameters in SLSQP (use COBYLA / Pareto), parameters without a value in the node, connector
  parameters through the ROM, stored-point cap for long cheap runs (every evaluation is kept in the summary).
  Kriging evaluator / EGO: FASE 11.8 below.

## Learned Surrogates (FASE 11.8)

`app/design/services/learn/` + API `/api/design/learn` (`learn_routes.py`), job `learn.train` (queue `solve`),
SimulationRun `purpose='learn'`, files `SOLVER_DATA_DIR/learn/<id>/model.npz` + `model.json`.
- **Data** (`service.collect`): the points with a `run_id` of the study tree's explorations whose parameter set is
  exactly the chosen one (DOE / optimizations with full runs, verification points; ROM / surrogate points never
  train), deduplicated by run. `spec['learn']` {parameters (union of ranges), training [{run_id, values, metrics,
  result_hash}], sources, metrics, fields, settings {kernel, max_modes, pod_tol, log}}; the hasher keeps only values +
  result_hash (+ `LEARN_VERSION`): same data → same hash whatever the run ids. ≥ 3 runs, ≤ `MAX_TRAIN` 500.
- `gp.py` (DB-free): universal Kriging, Matérn 5/2 ARD | sqexp, trend linear when n ≥ 2(d+1)+2 else constant,
  relative nugget, REML with β, σ² profiled (L-BFGS-B multistart, `warm`), duplicates averaged, response in log when
  all > 0; inputs = `explore.surrogate.coords` (log for positive ranges → power laws exact, 1e-13). Closed-form LOO
  {rms_rel, max_rel, nrmse, coverage95, msse} + `loo_points` (parity chart). `relevance()` = mean |∂μ/∂z_i| × span
  over the training box (includes the trend; 1/ℓ alone said b > h on the beam). `predict` → mean / std / lo95 /
  hi95; `expected_improvement`, `prob_le`. Restored bit for bit from `state()` (hyper given, no optimisation).
- `field.py`: POD (thin SVD, energy 1 − `pod_tol`, ≤ `max_modes`) + one GP per mode (no log), std field
  √Σσ_j²φ_j², LOO per run (mode LOO + truncation): rel_l2_mean / max / **pooled** (√Σ‖e‖²/Σ‖s‖²: not inflated by
  almost-zero fields such as barely plastic runs), error of the field maximum. Any physics (J2, contact, fluids…).
  Fields `FIELDS` u (3 comp.), vm, ep, T at the final / default step; identical element connectivity required
  (array_hash of `elements`), else the fields are dropped with a warning (metrics still learned); moving nodes →
  extra field `coords`. The parametric beam re-numbers its mesh when b / h change: fields need parameters that keep
  the mesh (material, loads, morph amounts).
- `ego.py` (DB-free): EGO (Jones 1998): nominal + LHS (`n_initial`, default max(2d+2, 6)), then GP models of the
  objective and every constrained metric, EI × Π P(feasible) (P alone before a feasible point), Sobol 2048 + L-BFGS-B
  on the 5 best; stop at `max_evals`, EI < `ei_tol`, or the maximiser already evaluated. **Responses without log**
  (log flattened Branin's minimum: 2 / 5 seeds within 1 % in 30 evaluations, 5 / 5 without).
- Explore integration: method `ego` (optimize, full runs only; points role initial / search, summary `ego` {history,
  n_initial, n_evals, stopped, models}), DOE method `points` (`settings.points` ≤ `MAX_POINTS` 50, optional
  `predict_model` → summary `verification` {points [{rel_error, z, within95, in_domain, predicted}], declared}),
  evaluator `kriging` {model_id} (`KrigingEvaluator`: mean + `std` per point, `within_range`; the optimum verified
  with a full run like ROM / RBF); setup lists `models`; OPTIMIZATION `method` enum gains `ego`.
- `service.Model` (LRU 4): `predict(points)` → per point metrics {mean, std, lo95, hi95}, `in_domain` (training box
  of the actual points), `outside_by` (relative); `field(values, key)`; `field_pack` = the `/surface` binpack (xyz
  moved by `coords` when learned, u, vm + extra `x_u_std`, `x_vm_std`, other fields + std; header `predicted`).
  `binpack.unpack_arrays` = inverse of `pack_arrays`.
- API: `GET /<g>/setup` (sources, metrics, fields, models), `POST /<g>/train` (202; 422 no data), `GET /<g>/list`,
  `GET /model/<id>` (+ job), `POST /model/<id>/predict {points}`, `GET /model/<id>/field?values=<json>&fields=`,
  `POST /model/<id>/verify {points}` (202 = exploration doe/points).
- UI: SolverPanel → «Aprendizaje» (`Solver/LearnPanel.jsx`, `stores/learnStore.js`: source parameter sets, metrics /
  fields, LOO table, parity chart with 95 % bars, relevance, sliders → prediction ± interval, extrapolation warning,
  «Verificar con run completo», «Campo predicho» → Results viewer via `openPack`); ExplorePanel: «Global con kriging
  (EGO)» + evaluator «Sustituto aprendido». Tests `tests/test_learn.py`, `LearnPanel.test.jsx`.
- Hito `python validate_learn.py [--server] [--server-only] [--quick] [--keep]` (~5 min; server = app in process +
  worker): Branin declared / real NRMSE 0.26 / 0.09 (n 15), 0.022 / 0.014 (30), 0.0043 / 0.0026 (60), real coverage
  1.00; EGO Branin within 1 % at evaluation 18 / 21 / 27; thick cylinder J2 (p, σy), 24 + 8 runs: εp pooled L2
  declared 2.1 % vs real 1.9 %, |u| 0.06 / 0.06 %, 97 % of nodes inside ±2σ. Server: DOE 20 (b, h) → model (deflection
  LOO max 0.34 %), prediction = kernel (−0.9 % vs Timoshenko = the kernel's error), mass exact, out of domain flagged,
  fields dropped with a warning (beam re-meshed); (E, F) DOE 8 → field pack within 0.3 %; verification 0.02 %; EGO
  h 36.185 mm in 8 runs (SLSQP 26); SLSQP on the kriging, optimum verified −0.18 %.
- Not done: similar studies (FASE 8 embedding) as data, GNN fields on other geometries, time-series / modal
  surrogates, batch infill (q-EI), EGO on a cheap evaluator, log-scaled POD coefficients (a field ∝ F/E is 4 % LOO
  with 8 runs).

## Frames and Superelements (FASE 11.9)

`fem/frame.py` (DB-free): **sections** `section(spec)` rect {b, h} (Roark J, Cowper κ) | rhs {b, h, t} (Bredt) | circle
{d} | chs {d, t} | i {h, b, tw, tf, r} (fillets (4 − π)r², rolled-profile J term) | generic {A, Iy, Iz, J, Asy, Asz} |
catalog `CATALOG` IPE 100…600, HEA / HEB 100…300 (nominal dims; IPE 200 A 28.48 cm², Iy 1943, J 6.92 vs 6.98 cm⁴);
outline polygons (I with 8-segment fillets) for drawing, fibre stresses and the STEP. Local axes `local_axes`: e1 along
the member, e3 ≈ `orient` (default global Z, global X for vertical members), `roll`; strong-axis bending = about y
(z = the section's h). **Element** 12×12 Timoshenko (φ = 12EI/(G As L²), the bolt beam generalised), fixed-end loads
qL/2, qL²/12 (exact, also Timoshenko), consistent EB mass (torsion ρ(Iy + Iz)); members split into `n_div` elements
(statics exact with 1; modal order ≈ 4). **Releases** `release_a/b` {mx, my, mz: k} (0 = hinge, > 0 spring N·m/rad):
internal DOFs condensed statically (loads too, Guyan mass), recovered in `end_forces`; torsion released at both ends →
FrameError. Loads: `{frame_nodes, force, moment}` (total split over the nodes), `{line_load [N/m], members, local}`,
`{gravity}`; BCs `{frame_nodes, dofs 0..5, values}`. `solve` (splu; mechanism → FrameError), `internal` (N, Vy, Vz, T,
My, Mz per element), `fibre_stress` (σ = N/A + My z/Iy − Mz y/Iz, torsion τ per section type, σvM), `surface` (outline
extruded, Hermite deflection + section rotation), `modal`. Superelements enter the frame as `superelements` [{nodes, K,
M?, F?, n_modal}] on 6 DOF per node (+ modal coordinates).
`fem/superelement.py`: `reduce(mesh, D, rho, interfaces, n_modes)` = `ConstrainedSystem` with **rigid** couplings per
interface (no supports, `dynamic=True`) → Guyan K_b, Ψ; Craig–Bampton adds fixed-interface modes (eigsh, mass
normalised), K_cb, M_cb; `interior_load` (gravity: F_b + ΨᵀF_i, K_ii⁻¹F_i), `recover` (nodal u of the component),
`rigid_fit` (Kabsch ≥ 3 points; 2 points = minimal rotation + `roll_deg` about their line — the roll is otherwise
undetermined; 1 point = translation; misfit → error), `place` (Q K Qᵀ). `fem/frame_run.py`: kernel `mesh_source
'frame'` (dispatched before any 3-D mesh): spec `frame` {nodes m, members, n_div, sigma_y}, `superelements` [{label,
component (mesh_source / mesh_params / geometry_id / material…), interfaces [{face_set, frame_node, point}], n_modes,
roll_deg}]; each component meshed by the kernel, reduced and cached in `DATA_DIR/superelements/<key>.npz` (key =
canonical component inputs + interfaces + modes + `SUPERELEMENT_VERSION` + `MESHER_VERSION`); static or `analysis`
modal only. Result = drawn members + the components' boundary (their own σvM), extra fields `nax` [kN], `mb` [kN·m];
summary `frame` {nodes (u, θ, reactions), members (section, max N/V/T/M, σvM, utilisation vs σy, diagram ≤ 300),
superelements (cache_hit, key, fit residual, max σvM), mass_kg, volume_m3 (→ `RunData.volume_m3`), max_utilisation};
modal → `dynamic` modes + `modal` table. Hasher: `frame_kernel` (+ `superelement_kernel`, components canonicalised like
studies: CAD → sha256). Sizing exact for the beams. Compat `frame_unsupported`: run only (static | modal), linear
isotropic, structural, no solid connections. Exploration parameters: `frame_sections.<i>.<dim>` (b, h, t, d, tw, tf,
A, Iy, Iz, J).
Graph (`app/design/services/frame_spec.py`): GEOMETRY `shape: 'frame'` + `frame_nodes` [{id, x, y, z} mm],
`frame_sections` [{id, type, name | dims mm | A cm², I cm⁴}], `frame_members` [{id, a, b, section, orient, roll_deg,
end_a / end_b rigid | hinge | semi_rigid, k_a / k_b kN·m/rad (both bending axes), n_div}], `n_div` (default 4),
`frame_superelements` [{label, graph_id (component study), interfaces [{frame_node, face_set | entity_ids, point mm}],
n_modes, roll_deg}]; BC `frame_nodes` (fixed 6 DOF, pinned u, roller_x/y/z, or dofs); LOAD force / remote_force at
`frame_nodes` (+ moment_x..z N·m), `line_load` (N/m | kN/m | N/mm, `members`, `local`), gravity; σy of the MATERIAL
→ `frame.sigma_y`. **Paso a sólido** (`fem/frame_solid.py`: outline extruded per member with Gmsh OCC, members
extended by the largest half-depth at shared nodes, fused, STEP in mm; `frame_service.to_solid`): job `frame.to_solid`
(queue default) → content-addressed STEP + Geometry (+ `geometry.import`, needs the OCC worker) + new study version
whose GEOMETRY has `geometry_id`, T10, `mesh_size_mm`, `frame_origin`; BC / LOAD keep `frame_nodes_origin` and need
faces. API `/api/design/frame`: `GET /sections` (catalog with properties), `POST /section` (properties + outline),
`POST /<graph>/to-solid` (202). UI `DesignGraph/FrameFields.jsx` (sketch XZ/XY/YZ, nodes / sections / members /
superelements tables, «Paso a sólido»; `FrameSupportFields`, `FrameLoadFields` node / member chips; `frameRows` →
Results rows «Pórtico / Esfuerzos máximos / Aprovechamiento / Superelemento»). Tests `tests/test_frame.py`,
`FrameFields.test.jsx`.
Hito `python validate_frames.py [--server] [--server-only] [--keep]` (~10 s): IPE 200/400, HEB 200 vs tables ≤ 7e-4
(J ≤ 1 %); cantilever, uniform load, hinge, semi-rigid exact (1e-12…1e-16); fixed portal vs slope-deflection (Ib/Ic
0.1 / 1 / 10) 2e-7; gravity + line load reaction 2e-16; inclined tripod ΣF, ΣM 1e-11; EB modal 3 modes 1.6e-5 at n 20,
order 3.9; Guyan of a T10 block = full model with rigid couplings 3e-12 (incl. interior gravity, recovered field);
rotated 3-D placement 8e-15; CB 0 / 4 / 12 / 30 modes 0.59 / 0.10 / 4.4e-3 / 1.1e-4; 50 × 50 Timoshenko member vs the
T10 solid as superelement 1.3 %; kernel cache hit, identical hash; STEP volumes = A·L (IPE 1e-3), HEB portal fused in
one solid, meshable. Server: frame study (IPE + RHS, semi-rigid end, line load, superelement from another study)
through the queue = local bit for bit, section dim as exploration parameter, topology → 422, to-solid → version 2
(the Geometry stays `pending` without the OCC worker; there is no geometry DELETE, so each run leaves one row).
Not done: superelements in harmonic / transient, buckling / P-Δ, other interior loads on components, CAD face picking
for interfaces in the UI, BC / LOAD transfer to faces in «paso a sólido».

## Study Templates, Batches and the Python SDK (FASE 11.10)

`app/design/services/templates/` + API `/api/design/templates` (`template_routes.py`), tables `study_templates` /
`study_batches` (`app/design/models/templates.py`, migration `d4f6b8c0e2a3`).
- **Template** (`service.create_template(graph_id, name, description, parameters)`): the study's nodes / edges with node
  ids replaced by the creation order (`n<i>`), `parameters` = exploration candidates of the source
  (`explore.params.candidates`, ids `n<i>:<path>`, label, units, default, optional `range`) and, for CAD studies
  (`kind 'cad'`: a GEOMETRY with `geometry_id`), the **slots** = every list of persistent face ids in a node's properties
  (`find_slots`: keys `entity_ids`, `entity_ids_b`, `*_entity_ids`, `*_face_ids`, `*_anchor_ids`, nested lists too —
  morph handles / constraints, as-built datums, connector sides) with the source faces' signatures; `meta.source_bbox`.
- **Face mapping** (`facematch.py`, DB-free): cost per (source, target) face = 4·|Δ centroid| in **bbox-normalised**
  coordinates + 2·angle(normals)/π (0.5 when only one is planar) + 3·(type differs) + 0.5·|ln area ratio| + 0.5·|ln radius
  ratio| (area / radius relative to the bbox diagonal: a scaled part costs nothing); per slot a Hungarian assignment of
  its k faces; accepted when the worst pair ≤ `MAX_COST` 2.5 (a type change alone is 3: a hole never maps onto a plane)
  and no other face is within `AMBIGUITY` 0.15 (two holes symmetric about the source hole → `ambiguous`). A requirement
  on the absolute cost only (e^(−cost) ≥ 0.35) rejected a hole that moved from 50 % to 33 % of the length although it
  was the only cylinder: do not go back. `confidence` = e^(−cost/2) of the worst pair.
- **Instantiate** (`instantiate(t, geometry_id, values, name, face_map)`, `POST /<t>/instantiate` 201 | 422 with
  `match`): new study (version 1 of its own tree, `meta.template`), GEOMETRY pointed at the target (scans dropped), slots
  rewritten, `values` written through `explore.params.overrides_for` (checked against the template range and the input
  schema, mode save). An unmapped slot → `TemplateError` with the report, nothing created, unless `face_map` {slot id:
  [entity ids of the new part]}. `POST /<t>/match {geometry_id}` = the report alone. Parametric templates: copy + values.
- **Batch** (`run_batch`, `POST /<t>/batch {name, items [{label, geometry_id?, values?, face_map?}], launch}` ≤ 50):
  instantiate + the plain run (`_launch` = `prepare_spec` + `_create_and_enqueue`: schema, compatibility matrix, tier)
  per variant; a variant that cannot be built is recorded (`mapping_failed` | `invalid` | `rejected` + error) and the
  others run. `GET /batches/<id>` (`refresh`) follows the runs and stores their metrics (`explore.evaluators.
  metrics_from_rd`: max |u|, σvM, mass, safety factor, f1, wall time). `GET /`, `GET|DELETE /<t>`, `GET /batches`.
- `samples.py` (tests / hito only): Gmsh plates with holes registered as **ready** geometries without pythonOCC
  (signatures from Gmsh: outward plane normals by `isInside`, cylinder radii by curvature; BREP under
  `DATA_DIR/geometry/samples/`).
- **SDK** `sdk/caeviewer.py` (standard library only; numpy for `Run.surface()`): `Client(base_url)` (`login`,
  `get/post/put/delete` for any route), `Study` (`add(node_type, label, **props)`, `connect`, `update`, `validate`,
  `preflight`, `run`, `runs`, `new_version`, `dashboard`, `save_as_template`, `delete`), `Run` (`wait` → `RunFailed`,
  `summary`, `results`, `hotspots`, `compare`, `surface` = the binpack decoded, `report`, `reproduce`), `Template`
  (`match`, `instantiate`, `batch`), `Batch` (`wait`, `table`); API errors → `APIError(status, message, body)`.
- UI: SolverPanel → «Plantillas» (`Solver/TemplatesPanel.jsx`, `stores/templateStore.js`: save the active study with
  parameters, template chips, variants table — ready geometries, values in display units —, «Comprobar caras» per
  geometry, «Lanzar lote», batch table with states / metrics / open the study). Tests `tests/test_templates.py`,
  `TemplatesPanel.test.jsx`.
- Hito `python validate_templates.py [--server …] [--keep]` (~1 min, worker needed): 5 plates (L 150…400 mm, hole
  Ø 8…30 moved, other face order): clamped / loaded end, hole and top face all mapped (min confidence 43 %), symmetric
  holes → ambiguous, no hole → 4 %; CAD batch through the queue: 4 variants = studies built by hand on each part **bit
  for bit** (input, mesh and result hashes), elongation vs F/E ∫dx/A(x) +0.4…+2.4 % (clamp), mass ρV ≤ 0.14 %, the
  symmetric part `mapping_failed` while the others run, face_map → 201, value outside the template range → 422; SDK over
  HTTP (app served in process): beam study → run → wait −0.57 % vs Timoshenko, hot spots + surface pack, template with
  the length → batch of 3 lengths −0.63 / −0.57 / −0.53 %, APIError 422. Sample geometries are deleted afterwards.
- Not done: topological matching (face adjacency), inserting part of a template into an existing study, reusing runs
  with the same hash in a batch, picking ambiguous faces in the UI (API / SDK `face_map` only).

## Unified Input Validation (FASE 11.15)

`app/design/services/inputs/`: one mechanism for everything the user enters, so no workflow receives data it
cannot handle. **Three layers:**
- `schema.py` — declarative rules per node type (`SCHEMA`: MATERIAL / BC / LOAD / CONNECTOR / ANALYSIS by their
  discriminator `model_type` / `bc_type` / `load_type` / `connector_type` / `analysis_type`, plus GEOMETRY, SPECIES,
  OPTIMIZATION): type number | integer | enum | bool | vec3 | list, bounds gt/ge/lt/le, enum values, `required`,
  cross rules (f_end > f_start, t_unload < t_end, α_T ≤ α_L…). `validate(type, props, mode)`: mode `save` (types,
  ranges, cross rules) or `complete` (+ required: a node can be saved half filled). Absent = missing / None / '';
  numbers may be numeric strings, parsed strictly (`_NUM_RE`: no '1_000', 'inf', '1,5'). **A rule never rejects what
  `graph_to_solver_spec` + the kernel solve correctly** (0 false positives on every saved node; keys without a rule are
  free). Served at `GET /api/design/graph/input-schema` and evaluated in the browser by `frontend/src/utils/
  inputRules.js` (same rules and messages; error order may differ: Flask sorts JSON keys). **Parity fixture** `tests/fixtures/
  input_rules_cases.json` = schema + hand cases + `fixture.generated()` (every bad value of every field of every
  variant, every missing required field, every broken cross rule: ~1080) with the Python errors; regenerate with
  `python -m app.design.services.inputs.fixture` after changing the schema (`test_fixture_is_current` fails
  otherwise); `inputRules.test.js` must give the same errors.
- `compat.py` — workflow compatibility matrix on the solver spec: `check(spec, workflow)` → [{kind, message}] for
  run | adaptive | topology | rom | uncertainty | export | env_scenarios; `matrix(spec)` for the preflight
  (`workflows`). Holds the rules that lived in `prepare_spec` (same kinds: physics_ / nonlinear_ / connections_ /
  dynamic_ / anisotropic_unsupported) plus what used to fail only in the worker: prescribed u ≠ 0 in topology / ROM /
  uncertainty, gravity in topology, no load or support, fluid on T4, dynamic + thermal / non-linear material / ρ = 0,
  connections with thermal / non-linear / time; export = `export_deck.check_spec`. Every rule mirrors an error the
  tool raises later (or a silently wrong model: J2 in SIMP would optimise the elastic D).
- `guard.py` — node POST / PUT → `node_error_response` (mode save) → 422 `input_schema` + `fields`; `prepare_spec(…,
  workflow=)` → `study_issues` (all nodes, mode complete; 422 `input_schema` + `issues`) before building the spec, then
  `compat.check` on the merged spec (422 with the matrix kind + `reasons`); `_create_and_enqueue` → `assert_compatible`
  (`IncompatibleStudy`, app error handler → 422): nothing reaches the queue without the rules. Preflight issues include
  the schema issues (`ready` false). `flask inputs audit` lists saved nodes that break the schema.
- Frontend: `NodePanel` evaluates the schema as you type (error list + Guardar disabled; «Para simular falta: …»
  for required fields; a server 422 keeps the edits), `designStore.updateNode` returns {ok, error, fields};
  `Workspace/WorkflowGate.jsx` (`useWorkflow(wf)`, `WorkflowNotice`) disables Simular / h-Refinar and the launch
  buttons of Topología / ROM / Incertidumbre with the matrix reasons (tests `InputValidation.test.jsx`).
- Hito `python validate_inputs.py [--server …]`: every generated bad value rejected on its field (MATERIAL 692, BC 107,
  LOAD 91, CONNECTOR 80, ANALYSIS 68…), fixture current; each matrix rule fires and the real tool (kernel, SIMP, POD
  builder, export) fails on the same study, while the compatible beam passes all of them and the plain run still
  solves the studies the tools refuse; server: 1025 invalid nodes → 422 with the field, none saved, topology / run /
  adaptive refused with the matrix kind / missing μ, no job enqueued. Tests `tests/test_inputs.py`.
- Not covered by the node schema: importers (CSV / Excel / geodata keep their own row checks), tool settings
  (`SIMPSettings`, `ROMSettings`, … validate themselves), GEOMETRY domain / CAD selections.

## Continuous Validation (FASE 8)

`app/design/services/validation/` + API `/api/design/validation` (`validation_routes.py`). Experiments live in
`experimental_records` (`test_type` `tensile` | `structural`, `conditions`, downsampled `raw_data`, `scalar_summary`;
the uploaded file under `DATA_DIR/experiments/<id>/`, relative `file_ref`); comparisons in
`sim_experiment_correlations` (migration `c8e4a6b2d9f1`: `run_id` nullable, `kind` material|structural, `graph_id`,
`material_id`, `details` JSONB with per-sensor values / curves).
- `sensors.py`: `parse_sensor_csv` (label, x, y, z [mm, CAD frame], quantity ux|uy|uz|umag|strain, value [mm | µε],
  optional std, dx/dy/dz gauge direction; Spanish headers, `;` + decimal comma, `[m]` and `mm/mm` scaled).
  `MeshProbe` locates sensors in the run mesh (KD-tree on centroids + barycentric test; outside points projected,
  distance is an upper bound, flagged when > ½ mean edge) and interpolates u / strain with the T4/T10 shape functions.
  The run's field is scaled by `conditions.load_factor` (test load / model load).
- `correlator.py`: `correlation_metrics` (R² about the identity line; about zero when n < 3 or the readings barely
  spread (CV < 10 %), else a uniform offset gives R² ≪ 0; max relative error with a 5 %-of-max floor; slope
  measured/simulated; confidence = max(R²,0)·e^(−maxerr/0.25)·(1−e^(−n/3))). **Mixed quantities (mm and µε) are
  normalized per quantity group** (`group_scales`) before pooling. `SimulationCorrelator`: study signatures
  (geometry identity, material, BCs/loads, mesh size) → similarity of past structural correlations (one per
  (experiment, run)) → confidence before simulating C = (Σsᵢcᵢ/Σsᵢ)(1−e^(−Σsᵢ)); recommends a tensile test if the
  material is uncalibrated and sensor positions (max |u|, max σvM surface nodes of the latest run).
  Study similarity = **study embedding** (`embedding.py`, plan's "embedding semántico", no language model): named
  vector blocks — geometry (CAD/mesh identity → 1, else bbox size + aspect ratios, max 0.8), material (constitutive
  model group, *family* from the material name via a keyword taxonomy — library name/description, else the MATERIAL
  node's `material_name`/label; RBF-encoded log E, ν, log ρ, log σy; μ for fluids, μr/|Br| for magnets), physics,
  loading (load + support kinds), discretization (order, log DOF) — weighted per-block cosine (weights `WEIGHTS`;
  a block missing on either side drops out, unknown family is no penalty); another physics caps the similarity at
  0.45. `find_similar_runs` returns `similarity_breakdown` + the case's `material_family` (shown in the Validation
  panel). Tests `tests/test_embedding.py` (taxonomy, ranking: other steel > stainless > aluminium > PLA; thermal /
  fluid ≤ 0.45).
- `recalibrator.py`: tensile → refit (FASE 6 machinery), before/after metrics vs the material's current model,
  `replace` or `bayes` (inverse variance; prior without std gets 5 % CV), δ per parameter, appended to
  `material.calibration.history`, linked MATERIAL nodes synced. Structural → only the stiffness scale is
  identifiable from one load case: E* = E_run / k (exact, u ∝ 1/E), an *effective* E written to the graph's MATERIAL
  node (`E_source`); a poor fit after the correction (R² < 0.9 or error > 15 %) warns that BCs/loads are wrong.
  E_run is the E of the run compared against (latest done `run|reproduce`, or `run_id`), not the node's.
- API: `GET /status`, `POST /experiments/preview|/experiments` (multipart; `calibrate=1` recalibrates tensile /
  correlates structural), `GET|DELETE /experiments[/<id>]`, `POST /<graph_id>/correlate`, `GET /<graph_id>/correlations`,
  `GET /correlations/<id>`, `GET /<graph_id>/confidence`, `POST /<graph_id>/recalibrate` (`apply: false` = preview).
- UI: SolverPanel → "Validación" (`components/Validation/ValidationPanel.jsx`, `ExperimentUpload.jsx`,
  `CorrelationView.jsx`, `stores/validationStore.js`; test `ValidationPanel.test.jsx`).
- Hito: `python validate_validation.py` (synthetic data with known truth): tensile recalibration E error 0.14 %
  (replace) / 0.22 % (bayes, 3 specimens, std shrinking); structural E* within 1.2 % with 1 % sensor noise; a
  flexible-clamp control case is flagged instead of calibrating a false E. Tests: `tests/test_validation.py`.

## Adaptive Meshing (FASE 3)

Loop (`FEMKernel.solve_adaptive`): solve → ZZ estimate → Dörfler marking → conforming bisection, until the
**estimated relative energy-norm error** η = √(Σηₑ² / (‖u_h‖²_E + Σηₑ²)) < `target_error` or `max_cycles` solves.
Linear elastic structural only (T4 or T10; T10 is the default and the one worth using).
- `error_estimator.py`: `zz_estimate` — T4: nodal averaging; **T10: SPR** (quadratic least-squares fit of the
  Gauss-point stresses on each corner patch, linear on thin boundary patches; mids = mean of the two end
  patches). Indicators integrated with a 14-point degree-5 rule. `mark_dorfler(eta2, theta)`.
  Effectivity (estimate / true) on the FASE 2 beam: 0.70–0.77 on coarse meshes → ~1 above ~15K DOF
  (the clamp singularity is on the boundary). Nodal averaging for T10 gave 0.42–0.55: do not go back.
- `mesh_adaptivity.refine_mesh`: longest-edge bisection of the corner tets (conforming), T10 mids rebuilt;
  a split edge's new corner takes the old mid-node position (follows curved CAD faces), unsplit edges keep
  their mid node. Node sets: new node joins when both edge ends are in the set; face sets rebuilt from the
  boundary faces whose nodes are all in the set. No coarsening (the old random-removal stub was deleted).
- Every refined mesh is tier-checked; at the limit the loop stops with the last solution (`stopped: 'tier'`).
- API `POST /api/design/solver/<graph_id>/run-adaptive` {target_error 0.05, max_cycles 5, theta 0.5 + overrides}:
  uses the study's spec (`prepare_spec`, 422 thermal/elastoplastic, 413 initial tier), `spec['adaptive']` (hashed),
  `SimulationRun(purpose='adaptive')`, job `fem.adaptive` (queue `solve`). Socket `adaptive_progress` per cycle +
  `solver_progress`/`solver_done`. `GET /<run>/status` adds `adaptive` and `adaptive_log`. Results = last mesh
  (Results mode, `/surface`). Adaptive runs are reproducible bit for bit (`/reproduce`).
- UI: SolverPanel "h-Refinar" + error objetivo / ciclos máx. (`designStore.startAdaptiveRun`, `adaptiveSettings`),
  `AdaptiveMonitor.jsx` (estimated error vs target, mesh growth). Test `stores/designStore.test.js`.
- Hito: `python validate_adaptive.py [--server URL]` (~2 min local): true error from an extrapolated reference
  energy; coarse beam estimate < 5 % in 3 cycles (true error 6.5 % then — ask ~3.5 % for a true 5 %); energy rate
  1.3–1.4 vs uniform 0.41; uniform n_div 80 accuracy with 6.8× fewer DOF. Server: queue, log, surface, reproduce.
  Tests: `tests/test_adaptive.py`.

### Supported CAE Mesh Formats

`.vtu`, `.vtk`, `.pvtu` (VTK/ParaView), `.inp` (Abaqus), `.bdf`/`.nas`/`.dat` (Nastran/ANSYS), `.msh` (GMSH), `.med` (Salome MED), `.exo`/`.e` (Exodus II), `.cdb` (ANSYS CDB), `.xdmf`/`.xmf` (XDMF), `.k`/`.key` (LS-DYNA single), `.zip` (LS-DYNA multi-file assembly).

LS-DYNA and Abaqus `.inp` are parsed with native Python parsers; all others go through `meshio`.
