/**
 * Template store — FASE 11.10: study templates (snapshot of a study with parameters and CAD face slots), face
 * mapping onto another part, instantiation and batches of variants (one study + run per variant).
 */
import { create } from 'zustand';
import axios from 'axios';

const API = '/api/design/templates';
const msg = (e) => e.response?.data?.error || e.message;

let pollTimer = null;

const useTemplateStore = create((set, get) => ({
  candidates: [],             // exploration candidates of the active study (parameters to declare)
  templates: [],
  geometries: [],             // ready CAD geometries
  template: null,             // selected template (GET /<id>)
  rows: [],                   // batch variants [{label, geometry_id, values {param id: display value}}]
  matches: {},                // geometry_id → match report
  batch: null,
  error: null,
  busy: false,

  set: (patch) => set(patch),

  load: async (graphId) => {
    try {
      const [t, g] = await Promise.all([axios.get(`${API}/`), axios.get('/api/geometry')]);
      set({ templates: t.data.templates, geometries: (g.data.geometries || []).filter((x) => x.status === 'ready'),
        error: null });
      if (graphId) {
        const s = await axios.get(`/api/design/explore/${graphId}/setup`);
        set({ candidates: s.data.parameters || [] });
      }
    } catch (e) { set({ error: msg(e) }); }
  },

  createTemplate: async (graphId, name, description, paramIds) => {
    set({ busy: true, error: null });
    try {
      const r = await axios.post(`${API}/`, { graph_id: graphId, name, description,
        parameters: paramIds.map((id) => ({ id })) });
      set((s) => ({ busy: false, templates: [r.data, ...s.templates] }));
      get().select(r.data.id);
      return r.data;
    } catch (e) { set({ busy: false, error: msg(e) }); return null; }
  },

  select: async (id) => {
    if (!id) { set({ template: null, rows: [], matches: {}, batch: null }); return; }
    try {
      const r = await axios.get(`${API}/${id}`);
      const t = r.data;
      const geo = t.meta?.source_geometry_id || '';
      set({ template: t, matches: {}, batch: null, error: null,
        rows: [{ label: 'Variante 1', geometry_id: geo, values: {} }] });
    } catch (e) { set({ error: msg(e) }); }
  },

  deleteTemplate: async (id) => {
    try {
      await axios.delete(`${API}/${id}`);
      set((s) => ({ templates: s.templates.filter((t) => t.id !== id),
        template: s.template?.id === id ? null : s.template }));
    } catch (e) { set({ error: msg(e) }); }
  },

  addRow: () => set((s) => ({ rows: [...s.rows, { label: `Variante ${s.rows.length + 1}`,
    geometry_id: s.rows[s.rows.length - 1]?.geometry_id || '', values: {} }] })),
  removeRow: (i) => set((s) => ({ rows: s.rows.filter((_, k) => k !== i) })),
  setRow: (i, patch) => set((s) => ({ rows: s.rows.map((r, k) => (k === i ? { ...r, ...patch } : r)) })),
  setValue: (i, pid, v) => set((s) => ({ rows: s.rows.map((r, k) => (k === i
    ? { ...r, values: { ...r.values, [pid]: v } } : r)) })),

  /** Face mapping of every distinct geometry of the rows. */
  checkFaces: async () => {
    const { template, rows } = get();
    if (template?.kind !== 'cad') return;
    const out = {};
    for (const gid of [...new Set(rows.map((r) => r.geometry_id).filter(Boolean))]) {
      try {
        out[gid] = (await axios.post(`${API}/${template.id}/match`, { geometry_id: gid })).data;
      } catch (e) { out[gid] = { ok: false, error: msg(e), slots: [] }; }
    }
    set({ matches: out });
  },

  /** Display values → model units (parameter display_scale). */
  items: () => {
    const { template, rows } = get();
    const params = template?.parameters || [];
    return rows.map((r) => {
      const values = {};
      for (const p of params) {
        const v = r.values[p.id];
        if (v !== undefined && v !== '') values[p.id] = Number(v) / (p.display_scale || 1);
      }
      return { label: r.label, ...(template.kind === 'cad' && r.geometry_id ? { geometry_id: r.geometry_id } : {}),
        values };
    });
  },

  launch: async (name) => {
    const { template } = get();
    set({ busy: true, error: null });
    try {
      const r = await axios.post(`${API}/${template.id}/batch`, { name, items: get().items() });
      set({ busy: false, batch: r.data });
      get().poll(r.data.id);
    } catch (e) { set({ busy: false, error: msg(e) }); }
  },

  poll: (batchId) => {
    clearTimeout(pollTimer);
    const tick = async () => {
      try {
        const r = await axios.get(`${API}/batches/${batchId}`);
        set({ batch: r.data });
        if (r.data.status !== 'done') pollTimer = setTimeout(tick, 3000);
      } catch (e) { set({ error: msg(e) }); }
    };
    pollTimer = setTimeout(tick, 1500);
  },

  stop: () => clearTimeout(pollTimer),
}));

export default useTemplateStore;
