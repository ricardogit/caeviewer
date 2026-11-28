/**
 * FASE 11.2 — decision-oriented post-processing in the Results mode:
 *  - hot spots (GET /api/design/post/runs/<run>/hotspots): markers on the deformed surface + table with value, CAD
 *    face, safety factor against σy / σadm and local mesh convergence;
 *  - comparison with another run (GET /surface?against=): difference fields (exact on the same mesh, interpolated
 *    otherwise) and a side-by-side copy in the same scene → one camera and one colour range for both;
 *  - dashboard per version (GET /post/<graph>/dashboard) with traffic lights against the RESULT node targets, and the
 *    history chart attribute ↔ result (GET /post/<graph>/history).
 */
import React, { useEffect, useMemo, useState } from 'react';
import * as THREE from 'three';
import { Html } from '@react-three/drei';
import axios from 'axios';
import {
  Box, Typography, Button, IconButton, Tooltip, Select, MenuItem, FormControl, InputLabel, ToggleButton,
  Dialog, DialogTitle, DialogContent, Table, TableHead, TableRow, TableCell, TableBody, CircularProgress, Alert,
} from '@mui/material';
import { Close, Whatshot, CompareArrows, Dashboard } from '@mui/icons-material';
import {
  CartesianGrid, ResponsiveContainer, Scatter, ScatterChart, Tooltip as RTooltip, XAxis, YAxis,
} from 'recharts';
import { colormap } from '../../utils/colormap';
import { fmt } from './resultsField';
import { RequirementMatrix } from '../DesignGraph/RequirementFields';

const SF_COLOR = { ok: '#66bb6a', warn: '#ffa726', fail: '#ef5350' };
export const LIGHT = { ok: ['#66bb6a', 'cumple'], warn: ['#ffa726', 'al límite (≤ 10 %)'],
  fail: ['#ef5350', 'no cumple'], none: ['#555', 'sin objetivo'] };

// ── hot spots ────────────────────────────────────────────────────────────────

/** Numbered labels at the hot spot nodes, on the deformed shape (inside the Canvas). */
export function HotspotMarkers({ pack, hotspots, k, offset = 0 }) {
  if (!pack || !hotspots?.length) return null;
  const xyz = pack.xyz.data;
  const u = pack.u?.data;
  return hotspots.map((h) => {
    const i = h.surface_index;
    if (i == null || i >= pack.nNodes) return null;
    const p = [0, 1, 2].map((c) => xyz[3 * i + c] + (u ? k * u[3 * i + c] : 0) + (c === 0 ? offset : 0));
    return (
      <Html key={h.rank} position={p} center zIndexRange={[20, 0]} style={{ pointerEvents: 'none' }}>
        <div data-testid="hotspot-marker" style={{ transform: 'translateY(-14px)', background: '#fff', color: '#000',
          borderRadius: 9, padding: '0 5px', font: '600 11px system-ui',
          boxShadow: `0 0 0 2px ${SF_COLOR[h.status] || '#c62828'}` }}>{h.rank}</div>
      </Html>
    );
  });
}

export function HotspotPanel({ data, loading, onClose }) {
  if (!data && !loading) return null;
  const hs = data?.hotspots || [];
  return (
    <Box data-testid="hotspot-panel" sx={{ position: 'absolute', top: 60, right: 12, width: 380, maxHeight: '55%',
      overflow: 'auto', bgcolor: '#1a1a1aee', border: '1px solid #333', borderRadius: 1, p: 1 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', mb: 0.5 }}>
        <Whatshot sx={{ color: '#ff7043', fontSize: 16, mr: 0.5 }} />
        <Typography sx={{ color: '#ffab91', fontSize: 12, flex: 1 }}>Puntos calientes</Typography>
        <IconButton size="small" onClick={onClose} sx={{ color: '#888' }}><Close fontSize="small" /></IconButton>
      </Box>
      {loading && <CircularProgress size={16} />}
      {data?.error && <Alert severity="warning" sx={{ py: 0, fontSize: 11 }}>{data.error}</Alert>}
      {data && !data.error && (
        <>
          <Typography sx={{ color: '#999', fontSize: 10, mb: 0.5 }}>
            {data.relative ? 'Forma modal normalizada: tensiones relativas, sin margen.'
              : data.limit_mpa ? `Límite: ${data.limit_source} = ${fmt(data.limit_mpa)} MPa`
                : 'Sin límite: declare σy en el MATERIAL o σ admisible en un nodo RESULT.'}
            {data.convergence_ref ? ` · Convergencia frente al run ${data.convergence_ref.run_id.slice(0, 8)} `
              + `(${data.convergence_ref.n_nodes} nodos)` : ' · Sin run en otra malla para la convergencia local.'}
          </Typography>
          <Table size="small" sx={{ '& td, & th': { color: '#ddd', fontSize: 11, px: 0.5, py: 0.25, borderColor: '#333' } }}>
            <TableHead><TableRow>
              <TableCell>#</TableCell><TableCell>σvM [MPa]</TableCell><TableCell>Cara</TableCell>
              <TableCell>FS</TableCell><TableCell>Malla</TableCell>
            </TableRow></TableHead>
            <TableBody>
              {hs.map((h) => (
                <TableRow key={h.rank} data-testid="hotspot-row">
                  <TableCell>{h.rank}</TableCell>
                  <TableCell>
                    <Tooltip title={`(${h.point_mm.map((c) => c.toFixed(2)).join(', ')}) mm · zona ≥ 90 %: `
                      + `${fmt(h.region_area_mm2)} mm²`}><span>{fmt(h.value_mpa)}</span></Tooltip>
                  </TableCell>
                  <TableCell>{h.face_label || h.face || '—'}</TableCell>
                  <TableCell sx={{ color: `${SF_COLOR[h.status] || '#ddd'} !important` }}>
                    {h.safety_factor != null ? fmt(h.safety_factor) : '—'}
                  </TableCell>
                  <TableCell>
                    {h.convergence
                      ? <Tooltip title={`Run de referencia: ${fmt(h.convergence.ref_value_mpa)} MPa`}>
                        <span style={{ color: h.convergence.converged ? '#66bb6a' : '#ffa726' }}>
                          {(h.convergence.change * 100).toFixed(1)} % {h.convergence.converged ? '✓' : '✗'}
                        </span></Tooltip>
                      : '—'}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      )}
    </Box>
  );
}

// ── comparison ───────────────────────────────────────────────────────────────

/** Run picker + side-by-side switch. */
export function CompareBar({ runs, runId, against, setAgainst, compare, sideBySide, setSideBySide }) {
  const others = (runs || []).filter((r) => r.status === 'done' && r.run_id !== runId);
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, bgcolor: '#1a1a1acc', px: 1, borderRadius: 1 }}>
      <CompareArrows sx={{ color: '#90caf9', fontSize: 16 }} />
      <FormControl size="small" sx={{ minWidth: 170 }}>
        <InputLabel sx={{ color: '#888', fontSize: 11 }}>Comparar con</InputLabel>
        <Select value={against || ''} label="Comparar con" onChange={(e) => setAgainst(e.target.value || null)}
          sx={{ color: '#fff', fontSize: 11, height: 28 }} inputProps={{ 'data-testid': 'compare-select' }}>
          <MenuItem value="" sx={{ fontSize: 12 }}>— ninguno —</MenuItem>
          {others.map((r) => (
            <MenuItem key={r.run_id} value={r.run_id} sx={{ fontSize: 12 }}>
              {r.run_id.slice(0, 8)} · {r.created_at?.slice(5, 16).replace('T', ' ')}
              {r.max_von_mises_mpa != null ? ` · σ ${Number(r.max_von_mises_mpa).toPrecision(3)}` : ''}
            </MenuItem>
          ))}
        </Select>
      </FormControl>
      {compare && !compare.error && (
        <>
          <ToggleButton size="small" value="sbs" selected={sideBySide} onChange={() => setSideBySide(!sideBySide)}
            sx={{ fontSize: 10, py: 0.25, textTransform: 'none' }}>Lado a lado</ToggleButton>
          <Tooltip title={compare.mode === 'exact' ? 'Misma malla: diferencia nodo a nodo'
            : `Mallas distintas: interpolado con las funciones de forma del otro run`
              + (compare.outside_fraction > 0 ? ` · ${(compare.outside_fraction * 100).toFixed(1)} % de los puntos fuera `
                + `de su malla (geometría distinta)` : '')}>
            <Typography data-testid="compare-info" sx={{ color: '#ccc', fontSize: 10 }}>
              {compare.mode === 'exact' ? 'exacta' : 'interpolada'} · max|Δσ| {fmt(compare.max_abs_d_vm_mpa)} MPa
              ({(compare.max_rel_d_vm * 100).toFixed(1)} %)
            </Typography>
          </Tooltip>
        </>
      )}
      {compare?.error && <Typography sx={{ color: '#ef9a9a', fontSize: 10 }}>{compare.error}</Typography>}
    </Box>
  );
}

/** The compared run drawn beside this one (same scene → same camera): its σvM / |u| on this surface. */
export function CompareMesh({ pack, field, k, norm, offset }) {
  const geometry = useMemo(() => {
    if (!pack?.b_vm) return null;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pack.nNodes * 3), 3));
    g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(pack.nNodes * 3), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(pack.tris.data), 1));
    return g;
  }, [pack]);
  useEffect(() => {
    if (!geometry || !norm) return;
    const pos = geometry.attributes.position.array;
    const col = geometry.attributes.color.array;
    const xyz = pack.xyz.data;
    const u = pack.u.data;
    const du = pack.d_u.data;
    const bvm = pack.b_vm.data;
    for (let i = 0; i < pack.nNodes; i += 1) {
      let m2 = 0;
      for (let c = 0; c < 3; c += 1) {
        const ub = u[3 * i + c] - du[3 * i + c];
        m2 += ub * ub;
        pos[3 * i + c] = xyz[3 * i + c] + k * ub + (c === 0 ? offset : 0);
      }
      col.set(colormap(norm.t(field === 'umag' ? Math.sqrt(m2) : bvm[i])), 3 * i);
    }
    geometry.attributes.position.needsUpdate = true;
    geometry.attributes.color.needsUpdate = true;
    geometry.computeVertexNormals();
  }, [geometry, pack, field, k, norm, offset]);
  if (!geometry) return null;
  return (
    <mesh geometry={geometry}>
      <meshStandardMaterial vertexColors side={THREE.DoubleSide} roughness={0.6} metalness={0.05} />
    </mesh>
  );
}

/** Values of the compared run for the side-by-side colour range. */
export function compareValues(pack, field) {
  const n = pack.nNodes;
  const out = new Float32Array(n);
  if (field === 'umag') {
    const u = pack.u.data;
    const du = pack.d_u.data;
    for (let i = 0; i < n; i += 1) {
      out[i] = Math.hypot(u[3 * i] - du[3 * i], u[3 * i + 1] - du[3 * i + 1], u[3 * i + 2] - du[3 * i + 2]);
    }
  } else out.set(pack.b_vm.data);
  return out;
}

// ── dashboard + history ──────────────────────────────────────────────────────

export function lightOf(row, key) { return row.lights?.[key] || 'none'; }

function TargetCell({ value, light }) {
  const [c] = LIGHT[light] || LIGHT.none;
  return (
    <TableCell data-light={light}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
        <Box sx={{ width: 9, height: 9, borderRadius: '50%', bgcolor: c, flex: 'none' }} />
        {value != null ? fmt(value) : '—'}
      </Box>
    </TableCell>
  );
}

export function StudyDashboard({ open, onClose, graphId }) {
  const [dash, setDash] = useState(null);
  const [hist, setHist] = useState(null);
  const [err, setErr] = useState(null);
  const [xKey, setXKey] = useState('');
  const [yKey, setYKey] = useState('');
  useEffect(() => {
    if (!open || !graphId) return;
    setErr(null);
    Promise.all([axios.get(`/api/design/post/${graphId}/dashboard`), axios.get(`/api/design/post/${graphId}/history`)])
      .then(([d, h]) => {
        setDash(d.data);
        setHist(h.data);
        setXKey(h.data.inputs[0] || 'index');
        setYKey(h.data.results[0] || '');
      })
      .catch((e) => setErr(e.response?.data?.error || e.message));
  }, [open, graphId]);
  const points = useMemo(() => (hist?.runs || []).map((r, i) => ({
    x: xKey === 'index' ? i + 1 : r.inputs[xKey], y: r.results[yKey], run: r.run_id.slice(0, 8), v: r.version,
  })).filter((p) => p.x != null && p.y != null), [hist, xKey, yKey]);
  const metrics = dash?.metrics || [];
  return (
    <Dialog open={open} onClose={onClose} maxWidth="lg" fullWidth PaperProps={{ sx: { bgcolor: '#1e1e1e', color: '#eee' } }}>
      <DialogTitle sx={{ fontSize: 15, display: 'flex', alignItems: 'center' }}>
        <Dashboard sx={{ mr: 1, color: '#4db6ac' }} /> Tablero del estudio por versión
        <Box sx={{ flex: 1 }} />
        <IconButton onClick={onClose} sx={{ color: '#888' }}><Close /></IconButton>
      </DialogTitle>
      <DialogContent>
        {err && <Alert severity="error">{err}</Alert>}
        {!dash && !err && <CircularProgress size={20} />}
        {dash && (
          <>
            <Typography sx={{ fontSize: 11, color: '#999', mb: 1 }}>
              Última simulación terminada de cada versión. Objetivos (nodo RESULT y requisitos por análisis, gana el más estricto):{' '}
              {Object.keys(dash.targets).length
                ? metrics.filter((m) => dash.targets[m.target_key] != null).map((m) => `${m.label} ${m.sense === 'max' ? '≤' : '≥'} `
                  + `${fmt(dash.targets[m.target_key])} ${m.unit}`).join(' · ')
                : 'ninguno (añádalos en un nodo RESULT del grafo).'}
            </Typography>
            <Table size="small" data-testid="dashboard-table"
              sx={{ '& td, & th': { color: '#ddd', fontSize: 12, borderColor: '#333', px: 1 } }}>
              <TableHead><TableRow>
                <TableCell>Versión</TableCell><TableCell>Run</TableCell>
                {metrics.map((m) => <TableCell key={m.key}>{m.label}{m.unit ? ` [${m.unit}]` : ''}</TableCell>)}
                <TableCell>Global</TableCell>
              </TableRow></TableHead>
              <TableBody>
                {dash.versions.map((v) => (
                  <TableRow key={v.graph_id} selected={v.current} data-testid="dashboard-row">
                    <TableCell>v{v.version}{v.note ? ` · ${v.note}` : ''}</TableCell>
                    <TableCell sx={{ fontFamily: 'monospace' }}>{v.run ? v.run.run_id.slice(0, 8) : 'sin simular'}</TableCell>
                    {metrics.map((m) => <TargetCell key={m.key} value={v.run?.[m.key]} light={lightOf(v, m.key)} />)}
                    <TableCell><Box component="span" sx={{ color: LIGHT[v.overall || 'none'][0] }}>
                      {LIGHT[v.overall || 'none'][1]}</Box></TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <Box sx={{ mt: 2 }}><RequirementMatrix graphId={graphId} /></Box>
          </>
        )}
        {hist && (
          <Box sx={{ mt: 3 }}>
            <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', mb: 1 }}>
              <Typography sx={{ fontSize: 13, color: '#80cbc4', flex: 1 }}>
                Historial del estudio ({hist.runs.length} simulaciones)
              </Typography>
              <FormControl size="small" sx={{ minWidth: 200 }}>
                <InputLabel sx={{ color: '#888' }}>Eje X (atributo)</InputLabel>
                <Select value={xKey} label="Eje X (atributo)" onChange={(e) => setXKey(e.target.value)}
                  sx={{ color: '#fff', fontSize: 12 }}>
                  <MenuItem value="index">Orden de cálculo</MenuItem>
                  {hist.inputs.map((k) => <MenuItem key={k} value={k} sx={{ fontSize: 12 }}>{k}</MenuItem>)}
                </Select>
              </FormControl>
              <FormControl size="small" sx={{ minWidth: 200 }}>
                <InputLabel sx={{ color: '#888' }}>Eje Y (resultado)</InputLabel>
                <Select value={yKey} label="Eje Y (resultado)" onChange={(e) => setYKey(e.target.value)}
                  sx={{ color: '#fff', fontSize: 12 }}>
                  {hist.results.map((k) => <MenuItem key={k} value={k} sx={{ fontSize: 12 }}>{hist.result_labels[k]}</MenuItem>)}
                </Select>
              </FormControl>
            </Box>
            {points.length ? (
              <Box sx={{ height: 260 }} data-testid="history-chart">
                <ResponsiveContainer>
                  <ScatterChart margin={{ top: 8, right: 16, bottom: 16, left: 8 }}>
                    <CartesianGrid stroke="#333" />
                    <XAxis dataKey="x" type="number" name={xKey} domain={['auto', 'auto']} tick={{ fill: '#aaa', fontSize: 11 }} />
                    <YAxis dataKey="y" type="number" name={yKey} domain={['auto', 'auto']} tick={{ fill: '#aaa', fontSize: 11 }} />
                    <RTooltip contentStyle={{ background: '#222', border: '1px solid #444', fontSize: 11 }}
                      formatter={(val) => fmt(val)} />
                    <Scatter data={points} fill="#4db6ac" />
                  </ScatterChart>
                </ResponsiveContainer>
              </Box>
            ) : <Typography sx={{ fontSize: 12, color: '#888' }}>Sin datos para esos ejes.</Typography>}
          </Box>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Toolbar buttons of the Results viewer: hot spots on/off and the dashboard. */
export function PostButtons({ showHot, toggleHot, openDashboard, disabledHot }) {
  return (
    <Box sx={{ display: 'flex', gap: 0.5 }}>
      <Button size="small" variant={showHot ? 'contained' : 'outlined'} color="warning" startIcon={<Whatshot />}
        disabled={disabledHot} onClick={toggleHot} sx={{ fontSize: 10, py: 0.25 }} data-testid="hotspots-btn">
        Puntos calientes</Button>
      <Button size="small" variant="outlined" startIcon={<Dashboard />} onClick={openDashboard}
        sx={{ fontSize: 10, py: 0.25 }} data-testid="dashboard-btn">Tablero</Button>
    </Box>
  );
}
