/**
 * Manufacturing digital twin store — FASE 11.6: scans of the real part, deviation measurement (job twin.deviation,
 * polled through the scan's summary), «as built» / compensated study versions and the compensation run.
 */
import { create } from 'zustand';
import axios from 'axios';

const API = '/api/design/twin';
const SOLVER = '/api/design/solver';
const POLL_MS = 1500;
let pollTimer = null;

const err = (e) => e?.response?.data?.error || e?.message || String(e);

/** API body for the alignment / deviation settings of the panel (mm, faces). Exported for the tests. */
export function settingsBody(form, cad) {
  const b = {};
  const faces = (k, v) => {
    if (!v || !v.length) return;
    b[cad ? `as_built_${k}_entity_ids` : `as_built_${k}_faces`] = v;
  };
  faces('datum', form.datum);
  faces('nominal', form.nominal);
  for (const [k, key] of [['tolerance', 'as_built_tolerance_mm'], ['maxDistance', 'as_built_max_distance_mm'],
    ['radius', 'as_built_radius_mm'], ['trim', 'as_built_trim']]) {
    if (form[k] !== '' && form[k] != null && Number.isFinite(Number(form[k]))) b[key] = Number(form[k]);
  }
  return b;
}

const useTwinStore = create((set, get) => ({
  scans: [],
  scanId: null,
  scan: null,
  busy: false,
  measuring: false,
  error: null,
  compRun: null,           // {run_id, status, summary}

  clearError: () => set({ error: null }),

  load: async (graphId) => {
    if (!graphId) return set({ scans: [], scan: null, scanId: null });
    try {
      const r = await axios.get(`${API}/scans`, { params: { graph_id: graphId } });
      const scans = r.data || [];
      const keep = scans.some((s) => s.id === get().scanId) ? get().scanId : scans[0]?.id || null;
      set({ scans, scanId: keep });
      if (keep) await get().select(keep);
      else set({ scan: null });
    } catch (e) { set({ error: err(e) }); }
  },

  select: async (scanId) => {
    set({ scanId });
    try {
      const r = await axios.get(`${API}/scans/${scanId}`);
      set({ scan: r.data });
    } catch (e) { set({ error: err(e) }); }
  },

  upload: async (graphId, file, units = 'mm') => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('graph_id', graphId);
    fd.append('units', units);
    set({ busy: true, error: null });
    try {
      const r = await axios.post(`${API}/scans`, fd);
      await get().load(graphId);
      await get().select(r.data.id);
      return r.data;
    } catch (e) { set({ error: err(e) }); return null; } finally { set({ busy: false }); }
  },

  remove: async (graphId, scanId) => {
    try {
      await axios.delete(`${API}/scans/${scanId}`);
      if (get().scanId === scanId) set({ scanId: null, scan: null });
      await get().load(graphId);
    } catch (e) { set({ error: err(e) }); }
  },

  measure: async (graphId, body) => {
    const { scanId } = get();
    if (!scanId) return;
    const before = get().scan?.summary?.deviation?.measured_at || null;
    set({ measuring: true, error: null });
    try {
      const r = await axios.post(`${API}/scans/${scanId}/deviation`, { graph_id: graphId, ...body });
      const jobId = r.data.job_id;
      clearInterval(pollTimer);
      pollTimer = setInterval(async () => {
        try {
          const j = await axios.get(`/api/jobs/${jobId}`);
          const st = j.data?.status;
          if (st === 'failed' || st === 'cancelled') {
            clearInterval(pollTimer);
            set({ measuring: false, error: j.data?.error || 'La medición de la desviación falló.' });
          } else if (st === 'done') {
            clearInterval(pollTimer);
            await get().select(scanId);
            const now = get().scan?.summary?.deviation?.measured_at;
            set({ measuring: false, error: now && now !== before ? null : get().error });
          }
        } catch (e) { clearInterval(pollTimer); set({ measuring: false, error: err(e) }); }
      }, POLL_MS);
    } catch (e) { set({ measuring: false, error: err(e) }); }
  },

  createVersion: async (graphId, factor, body) => {
    const { scanId } = get();
    set({ busy: true, error: null });
    try {
      const r = await axios.post(`${API}/${graphId}/as-built`, { scan_id: scanId, as_built_factor: factor, ...body });
      return r.data;
    } catch (e) { set({ error: err(e) }); return null; } finally { set({ busy: false }); }
  },

  compensate: async (graphId, cfg) => {
    set({ busy: true, error: null, compRun: null });
    try {
      const r = await axios.post(`${API}/${graphId}/compensate`, cfg);
      const runId = r.data.run_id;
      set({ compRun: { run_id: runId, status: 'queued' } });
      clearInterval(pollTimer);
      pollTimer = setInterval(async () => {
        try {
          const s = await axios.get(`${SOLVER}/${runId}/status`);
          const st = s.data?.status;
          if (['done', 'failed', 'cancelled'].includes(st)) {
            clearInterval(pollTimer);
            const res = st === 'done' ? await axios.get(`${SOLVER}/${runId}/results`) : null;
            set({ compRun: { run_id: runId, status: st, summary: res?.data?.summary, error: s.data?.error } });
          } else set({ compRun: { run_id: runId, status: st } });
        } catch (e) { clearInterval(pollTimer); set({ error: err(e) }); }
      }, POLL_MS);
    } catch (e) { set({ error: err(e) }); } finally { set({ busy: false }); }
  },

  stop: () => clearInterval(pollTimer),
}));

export default useTwinStore;
