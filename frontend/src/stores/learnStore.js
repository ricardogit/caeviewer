/**
 * Learn store — FASE 11.8: surrogates learned from the study's run history (Kriging per metric, POD + Kriging per
 * field). Training sources = explorations with full runs; a model predicts with uncertainty, flags extrapolation and
 * is checked with verification runs (an exploration «points» whose summary compares predicted and actual).
 */
import { create } from 'zustand';
import axios from 'axios';

const API = '/api/design/learn';
const X = '/api/design/explore';

const msg = (e) => e.response?.data?.error || e.message;

const useLearnStore = create((set, get) => ({
  setup: null,
  params: [],                 // chosen parameter ids
  metrics: ['max_u_mm', 'max_vm_mpa', 'mass_kg'],
  fields: [],
  kernel: 'matern52',
  model: null,                // GET /model/<id>
  point: {},                  // id → value (model units)
  prediction: null,
  verification: null,         // exploration run of the verification
  error: null,
  busy: false,

  loadSetup: async (graphId) => {
    if (!graphId) return;
    try {
      const r = await axios.get(`${API}/${graphId}/setup`);
      set({ setup: r.data, error: null });
    } catch (e) { set({ error: msg(e) }); }
  },
  reset: () => set({ setup: null, model: null, prediction: null, verification: null, point: {}, params: [], error: null }),
  toggle: (key, value, on) => set((s) => ({
    [key]: on ? [...new Set([...s[key], value])] : s[key].filter((v) => v !== value),
  })),
  set: (patch) => set(patch),

  /** Parameter sets offered by the sources (a model learns exactly one set). */
  paramSets: () => {
    const seen = new Map();
    for (const s of get().setup?.sources || []) {
      const k = s.parameters.map((p) => p.id).sort().join('|');
      if (!seen.has(k)) seen.set(k, { key: k, parameters: s.parameters, n_full: 0 });
      seen.get(k).n_full += s.n_full;
    }
    return [...seen.values()];
  },

  train: async (graphId) => {
    const { params, metrics, fields, kernel } = get();
    set({ busy: true, error: null });
    try {
      const r = await axios.post(`${API}/${graphId}/train`, { parameters: params, metrics, fields, settings: { kernel } });
      set({ busy: false });
      await get().openModel(r.data.model_id);
      get().poll(r.data.model_id, graphId);
    } catch (e) { set({ busy: false, error: msg(e) }); }
  },

  poll: async (modelId, graphId) => {
    for (let i = 0; i < 600; i += 1) {
      const m = get().model;
      if (!m || m.model_id !== modelId || ['done', 'failed', 'cancelled'].includes(m.status)) break;
      await new Promise((res) => { setTimeout(res, 1000); });
      await get().openModel(modelId, true);
    }
    if (graphId) get().loadSetup(graphId);
  },

  openModel: async (modelId, keepPoint = false) => {
    try {
      const r = await axios.get(`${API}/model/${modelId}`);
      const point = keepPoint ? get().point : Object.fromEntries((r.data.parameters || [])
        .map((p) => [p.id, (p.range[0] + p.range[1]) / 2]));
      set({ model: r.data, point, ...(keepPoint ? {} : { prediction: null, verification: null }) });
      if (!keepPoint && r.data.status === 'done') get().predict();
    } catch (e) { set({ error: msg(e) }); }
  },

  setValue: (id, v) => { set((s) => ({ point: { ...s.point, [id]: v } })); get().predict(); },

  predict: async () => {
    const { model, point } = get();
    if (!model || model.status !== 'done') return;
    try {
      const r = await axios.post(`${API}/model/${model.model_id}/predict`, { points: [point] });
      set({ prediction: r.data.predictions[0] });
    } catch (e) { set({ error: msg(e) }); }
  },

  verify: async () => {
    const { model, point } = get();
    set({ busy: true, error: null });
    try {
      const r = await axios.post(`${API}/model/${model.model_id}/verify`, { points: [point] });
      set({ busy: false, verification: { run_id: r.data.run_id, status: 'queued' } });
      for (let i = 0; i < 1800; i += 1) {
        await new Promise((res) => { setTimeout(res, 1000); });
        const d = (await axios.get(`${X}/run/${r.data.run_id}`)).data;
        if (get().verification?.run_id !== r.data.run_id) return;
        set({ verification: d });
        if (['done', 'failed', 'cancelled'].includes(d.status)) break;
      }
    } catch (e) { set({ busy: false, error: msg(e) }); }
  },

  /** URL of the predicted-field surface pack at the current point. */
  fieldUrl: () => {
    const { model, point } = get();
    return model ? `${API}/model/${model.model_id}/field?values=${encodeURIComponent(JSON.stringify(point))}` : null;
  },
}));

export default useLearnStore;
