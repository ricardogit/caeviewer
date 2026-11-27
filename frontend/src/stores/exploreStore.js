/**
 * Design exploration store — FASE 11.3: DOE, sensitivities, constrained / Pareto optimization over the study's
 * parameters (node properties), evaluated with full runs, a ROM or a DOE surrogate; promote a point to a version.
 * Progress by polling GET /api/design/explore/run/<id> (the job writes its summary after every point).
 */
import { create } from 'zustand';
import axios from 'axios';

const API = '/api/design/explore';
const POLL_MS = 1500;
let pollTimer = null;

export const DEFAULT_FORM = {
  kind: 'doe',                 // doe | optimize
  doeMethod: 'lhs',            // factorial | lhs | sobol
  optMethod: 'sizing',         // sizing | shape | pareto | ego (FASE 11.8)
  nInitial: 6,                 // EGO: initial LHS (+ nominal)
  maxEvals: 20,                // EGO: full-run budget
  nSamples: 16,
  levels: 3,
  seed: 0,
  algorithm: 'slsqp',          // slsqp | cobyla
  maxIter: 40,
  population: 40,
  generations: 30,
  verifyPoints: 6,
  evaluator: 'full',           // full | rom | surrogate | kriging (learned surrogate, FASE 11.8)
  romId: '',
  modelId: '',
  doeId: '',
};

/** Request body from the panel state (exported for the tests). */
export function buildBody(form, chosen, objectives, constraints) {
  const parameters = Object.entries(chosen).map(([id, c]) => ({
    id, range: c.range, ...(form.kind === 'doe' && form.doeMethod === 'factorial' ? { levels: c.levels || form.levels } : {}),
  }));
  const evaluator = { kind: form.evaluator };
  if (form.evaluator === 'rom') evaluator.rom_id = form.romId;
  if (form.evaluator === 'surrogate') evaluator.doe_id = form.doeId;
  if (form.evaluator === 'kriging') evaluator.model_id = form.modelId;
  const settings = form.kind === 'doe'
    ? { n_samples: form.nSamples, levels: form.levels, seed: form.seed }
    : form.optMethod === 'ego'
      ? { n_initial: form.nInitial, max_evals: form.maxEvals, seed: form.seed }
      : form.optMethod === 'pareto'
      ? { population: form.population, generations: form.generations, seed: form.seed, verify_points: form.verifyPoints }
      : { algorithm: form.algorithm, max_iter: form.maxIter, seed: form.seed };
  const objs = form.kind === 'optimize' && form.optMethod !== 'pareto' ? objectives.slice(0, 1) : objectives;
  return {
    parameters, method: form.kind === 'doe' ? form.doeMethod : form.optMethod, evaluator, settings,
    objectives: objs.filter((o) => o.metric), constraints: constraints.filter((c) => c.metric && c.value !== '' && c.value != null)
      .map((c) => ({ ...c, value: Number(c.value) })),
  };
}

const useExploreStore = create((set, get) => ({
  setup: null,
  chosen: {},                  // param id → { range: [lo, hi], levels }
  objectives: [{ metric: 'mass_kg', sense: 'min' }],
  constraints: [],
  form: { ...DEFAULT_FORM },
  explorations: [],
  active: null,                // GET /run/<id>
  error: null,
  launching: false,

  loadSetup: async (graphId) => {
    const r = await axios.get(`${API}/${graphId}/setup`);
    set({
      setup: r.data, error: null,
      constraints: (r.data.suggested_constraints || []).map(({ metric, op, value }) => ({ metric, op, value })),
      chosen: Object.fromEntries(Object.entries(get().chosen).filter(([id]) => r.data.parameters.some((p) => p.id === id))),
    });
    return r.data;
  },
  toggleParam: (p, on) => set((s) => {
    const chosen = { ...s.chosen };
    if (on) chosen[p.id] = { range: [...p.default_range] };
    else delete chosen[p.id];
    return { chosen };
  }),
  setRange: (id, i, v) => set((s) => {
    const c = s.chosen[id];
    const range = [...c.range];
    range[i] = v;
    return { chosen: { ...s.chosen, [id]: { ...c, range } } };
  }),
  setForm: (k, v) => set((s) => ({ form: { ...s.form, [k]: v } })),
  setObjective: (i, patch) => set((s) => {
    const objectives = [...s.objectives];
    objectives[i] = { ...objectives[i], ...patch };
    return { objectives };
  }),
  addObjective: () => set((s) => ({ objectives: [...s.objectives, { metric: 'max_u_mm', sense: 'min' }] })),
  removeObjective: (i) => set((s) => ({ objectives: s.objectives.filter((_, k) => k !== i) })),
  setConstraint: (i, patch) => set((s) => {
    const constraints = [...s.constraints];
    constraints[i] = { ...constraints[i], ...patch };
    return { constraints };
  }),
  addConstraint: () => set((s) => ({ constraints: [...s.constraints, { metric: 'max_u_mm', op: 'le', value: '' }] })),
  removeConstraint: (i) => set((s) => ({ constraints: s.constraints.filter((_, k) => k !== i) })),

  list: async (graphId) => {
    const r = await axios.get(`${API}/${graphId}/list`);
    set({ explorations: r.data.explorations || [] });
  },

  launch: async (graphId) => {
    const { form, chosen, objectives, constraints } = get();
    const body = buildBody(form, chosen, objectives, constraints);
    set({ launching: true, error: null });
    try {
      const r = await axios.post(`${API}/${graphId}/${form.kind === 'doe' ? 'doe' : 'optimize'}`, body);
      set({ launching: false });
      await get().open(r.data.run_id, graphId);
      get().list(graphId);
      return r.data.run_id;
    } catch (e) {
      const d = e.response?.data || {};
      set({ launching: false, error: d.message || d.error || e.message });
      return null;
    }
  },

  open: async (runId, graphId) => {
    clearTimeout(pollTimer);
    const r = await axios.get(`${API}/run/${runId}`);
    set({ active: r.data });
    if (['queued', 'running'].includes(r.data.status)) {
      pollTimer = setTimeout(() => {
        if (get().active?.run_id === runId) get().open(runId, graphId);
      }, POLL_MS);
    } else if (graphId) {
      get().list(graphId);
    }
    return r.data;
  },
  close: () => { clearTimeout(pollTimer); set({ active: null }); },

  promote: async (runId, point) => {
    try {
      const r = await axios.post(`${API}/run/${runId}/promote`, { point });
      await get().open(runId);
      return r.data;
    } catch (e) {
      set({ error: e.response?.data?.error || e.message });
      return null;
    }
  },
}));

export default useExploreStore;
