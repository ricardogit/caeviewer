/**
 * Results store — FASE 9: finished runs of the active study and the 3D surface of the selected one.
 */
import { create } from 'zustand';
import axios from 'axios';
import { parsePack } from '../utils/romPack';
import { withFailure } from '../components/Results/failureFields';

const API = '/api/design/solver';
const POST = '/api/design/post';
export const FIELD_RUN_PURPOSES = ['run', 'reproduce', 'adaptive', 'compensation', 'env_rom', 'env_mc', 'ccx', 'aster', 'mf6', 'foam', 'telemac', 'dflowfm'];

const useResultsStore = create((set, get) => ({
  runs: [],
  runsLoading: false,
  runId: null,
  pack: null,
  loading: false,
  error: null,
  field: 'vm',          // vm | umag | ux | uy | uz
  scale: null,          // deformation scale (null = auto)
  against: null,        // FASE 11.2: run compared with (its fields on this run's surface: b_vm, d_vm, d_u)
  hotspots: null,       // FASE 11.2: GET /post/runs/<run>/hotspots
  hotspotsLoading: false,

  setField: (field) => set({ field }),
  /** Show a pack computed elsewhere (FASE 10.7 scenario explorer) under run id `runId`. */
  openPack: (runId, pack, field) => set((s) => ({ runId, pack, loading: false, error: null,
    field: field || s.field, scale: null })),
  setScale: (scale) => set({ scale }),
  stepLoading: false,

  /** Transient runs (FASE 10.2): reload the surface at output step `step` (header.times), keeping the view. */
  setStep: async (step) => {
    const { runId } = get();
    if (!runId) return;
    set({ stepLoading: true });
    try {
      const r = await axios.get(`${API}/${runId}/surface`, {
        params: { step, ...(get().against ? { against: get().against } : {}) }, responseType: 'arraybuffer' });
      if (get().runId !== runId) return;
      set({ pack: parsePack(r.data), stepLoading: false });
      get().loadFailure();
    } catch (e) {
      if (get().runId === runId) set({ stepLoading: false, error: e.message });
    }
  },

  listRuns: async (graphId) => {
    if (!graphId) {
      set({ runs: [] });
      return [];
    }
    set({ runsLoading: true });
    try {
      const r = await axios.get(`${API}/runs`, { params: { graph_id: graphId, limit: 100 } });
      const runs = (r.data.runs || []).filter((x) => FIELD_RUN_PURPOSES.includes(x.purpose));
      set({ runs, runsLoading: false });
      return runs;
    } catch (e) {
      set({ runsLoading: false, error: e.response?.data?.error || e.message });
      return [];
    }
  },

  open: async (runId) => {
    if (!runId) {
      set({ runId: null, pack: null, error: null });
      return;
    }
    const keep = get().runId === runId;                  // re-open (comparison changed): keep the view
    set({ runId, loading: true, error: null, pack: keep ? get().pack : null, scale: keep ? get().scale : null,
      ...(keep ? {} : { against: null, hotspots: null }) });
    const { against } = get();
    try {
      const r = await axios.get(`${API}/${runId}/surface`, {
        params: against ? { against } : {}, responseType: 'arraybuffer' });
      if (get().runId !== runId) return;
      set({ pack: parsePack(r.data), loading: false });
      get().loadFailure();
    } catch (e) {
      if (get().runId !== runId) return;
      let msg = e.message;
      const d = e.response?.data;
      if (d instanceof ArrayBuffer) {
        try { msg = JSON.parse(new TextDecoder().decode(d)).error || msg; } catch { /* binary */ }
      } else if (d?.error) msg = d.error;
      set({ loading: false, error: msg });
    }
  },

  /** Compare with another finished run (null = stop): reloads the surface with ?against=. */
  setAgainst: async (against) => {
    const { runId, open } = get();
    if (against === runId) return;
    set({ against: against || null });
    if (runId) await open(runId);
  },

  loadHotspots: async () => {
    const { runId } = get();
    if (!runId) return null;
    set({ hotspotsLoading: true });
    try {
      const step = get().pack?.header?.dynamic ? get().pack?.header?.step : undefined;
      const r = await axios.get(`${POST}/runs/${runId}/hotspots`, { params: step != null ? { step } : {} });
      if (get().runId === runId) set({ hotspots: r.data, hotspotsLoading: false });
      return r.data;
    } catch (e) {
      if (get().runId === runId) {
        set({ hotspotsLoading: false, hotspots: { error: e.response?.data?.error || e.message, hotspots: [] } });
      }
      return null;
    }
  },
  clearHotspots: () => set({ hotspots: null }),

  /** Failure criterion of the study (RESULT node: Tresca, principal, Coulomb–Mohr, fatigue) → extra fields of the
   *  pack (σ equivalente, factor de seguridad, vida) + header.failure. Plain von Mises: nothing added. */
  loadFailure: async () => {
    const { runId, pack } = get();
    if (!runId || !pack?.header?.run_id || pack.header.purpose === 'predicted') return;
    const step = pack.header.dynamic ? pack.header.dynamic.step : undefined;
    try {
      const r = await axios.get(`${POST}/runs/${runId}/failure`, { params: step != null ? { step } : {} });
      if (get().runId !== runId || get().pack !== pack || !r.data || r.data.default || !r.data.surface) return;
      set({ pack: withFailure(pack, r.data) });
    } catch (e) {
      const msg = e.response?.data?.error;
      if (msg && get().runId === runId && get().pack === pack) set({ pack: withFailure(pack, { error: msg }) });
    }
  },
}));

export default useResultsStore;
