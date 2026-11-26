/**
 * TwinPanel — FASE 11.6: manufacturing digital twin of the study. Scan of the real part (STL / PLY / point cloud) →
 * alignment with the nominal geometry (reference faces, robust ICP) → deviation per face → new study version «tal
 * como se fabricó» (the mesh moved onto the scan; Results shows the measured deviation as a field and the run can be
 * compared with the nominal one) or the mirror-compensated shape; shape compensation by simulation (the shape whose
 * deformed shape under the study's loads is the nominal one) with the compensated STL.
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  Box, Typography, Button, TextField, Select, MenuItem, Alert, LinearProgress, Table, TableHead, TableBody,
  TableRow, TableCell, IconButton, Chip,
} from '@mui/material';
import { UploadFile, Delete, Straighten, CallSplit, AutoFixHigh, Download, ViewInAr } from '@mui/icons-material';
import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts';
import useTwinStore, { settingsBody } from '../../stores/twinStore';
import useDesignStore from '../../stores/designStore';
import useResultsStore from '../../stores/resultsStore';
import { useWorkflow } from '../Workspace/WorkflowGate';
import FaceSelector from '../DesignGraph/FaceSelector';
import { FaceSetInput } from '../DesignGraph/MorphFields';

const tf = { size: 'small', inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } } };
const cell = { color: '#ddd', fontSize: 11, py: 0.25, px: 0.5, borderColor: '#333' };
const mm = (v, d = 3) => (v == null || !Number.isFinite(Number(v)) ? '—' : (Number(v) * 1e3).toFixed(d));
const STATUS = { queued: 'En cola', running: 'Calculando', done: 'Terminada', failed: 'Error', cancelled: 'Cancelada' };

/** Per-face deviation table (exported for the tests). */
export function DeviationTable({ dev }) {
  if (!dev) return null;
  const faces = (dev.faces || []).filter((f) => f.n_points > 0);
  return (
    <Table size="small" data-testid="twin-faces">
      <TableHead>
        <TableRow>
          {['Cara', 'Puntos', 'Media', 'σ', 'Mín', 'Máx', 'p95 |d|', 'Cubierta'].map((h) => (
            <TableCell key={h} sx={{ ...cell, color: '#999' }}>{h}</TableCell>
          ))}
        </TableRow>
      </TableHead>
      <TableBody>
        {faces.map((f) => (
          <TableRow key={f.face} sx={f.ok === false ? { bgcolor: 'rgba(244,67,54,0.15)' } : undefined}>
            <TableCell sx={cell}>{f.label || f.face}{f.ok === false ? ' ✗' : f.ok ? ' ✓' : ''}</TableCell>
            <TableCell sx={cell}>{f.n_points}</TableCell>
            <TableCell sx={cell}>{mm(f.mean_m)}</TableCell>
            <TableCell sx={cell}>{mm(f.std_m)}</TableCell>
            <TableCell sx={cell}>{mm(f.min_m)}</TableCell>
            <TableCell sx={cell}>{mm(f.max_m)}</TableCell>
            <TableCell sx={cell}>{mm(f.p95_abs_m)}</TableCell>
            <TableCell sx={cell}>{Math.round(100 * (f.coverage || 0))} %</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function Histogram({ hist }) {
  const data = useMemo(() => (hist?.counts || []).map((c, i) => ({
    d: ((hist.edges_m[i] + hist.edges_m[i + 1]) / 2) * 1e3, n: c,
  })), [hist]);
  if (!data.length) return null;
  return (
    <Box sx={{ height: 110 }}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
          <XAxis dataKey="d" tick={{ fill: '#888', fontSize: 9 }} tickFormatter={(v) => v.toFixed(2)} />
          <YAxis tick={{ fill: '#888', fontSize: 9 }} />
          <Tooltip formatter={(v) => [v, 'puntos']} labelFormatter={(v) => `${Number(v).toFixed(3)} mm`} />
          <Bar dataKey="n" fill="#4fc3f7" />
        </BarChart>
      </ResponsiveContainer>
    </Box>
  );
}

export default function TwinPanel({ graphId }) {
  const s = useTwinStore();
  const nodes = useDesignStore((st) => st.graphData.nodes);
  const loadGraph = useDesignStore((st) => st.loadGraph);
  const setAppMode = useDesignStore((st) => st.setAppMode);
  const openRun = useResultsStore((st) => st.open);
  const wfComp = useWorkflow('compensation');
  const geo = nodes.find((n) => n.data?.node_type === 'GEOMETRY');
  const cad = !!geo?.data?.properties?.geometry_id;
  const [units, setUnits] = useState('mm');
  const [form, setForm] = useState({ datum: null, nominal: null, tolerance: '', maxDistance: '', radius: '', trim: '' });
  const [comp, setComp] = useState({ max_iter: 8, tol: 0.001, relax: 1 });
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  useEffect(() => { s.load(graphId); return () => s.stop(); }, [graphId]); // eslint-disable-line react-hooks/exhaustive-deps

  const dev = s.scan?.summary?.deviation;
  const body = settingsBody({ ...form, tolerance: form.tolerance, maxDistance: form.maxDistance }, cad);
  const version = async (factor) => {
    const r = await s.createVersion(graphId, factor, body);
    if (r?.id && window.confirm?.(`Versión ${r.version ?? ''} creada. ¿Abrirla ahora?`)) loadGraph(r.id);
  };
  const cr = s.compRun;
  const cs = cr?.summary?.compensation;

  if (!graphId) return <Typography sx={{ color: '#888', fontSize: 12 }}>Abre un estudio.</Typography>;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }} data-testid="twin-panel">
      {s.error && <Alert severity="error" onClose={s.clearError} sx={{ fontSize: 12 }}>{s.error}</Alert>}
      <Typography sx={{ color: '#bbb', fontSize: 12 }}>
        Escaneo de la pieza real → alineación con la geometría nominal → desviación por cara → simulación «tal como
        se fabricó» o forma compensada.
      </Typography>

      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center' }}>
        <Button component="label" size="small" variant="outlined" startIcon={<UploadFile />} disabled={s.busy}>
          Subir escaneo
          <input hidden type="file" accept=".stl,.ply,.xyz,.csv,.txt,.asc,.pts" aria-label="fichero de escaneo"
            onChange={(e) => { const f = e.target.files?.[0]; if (f) s.upload(graphId, f, units); e.target.value = ''; }} />
        </Button>
        <Select size="small" value={units} onChange={(e) => setUnits(e.target.value)} sx={{ color: '#fff', fontSize: 12 }}
          inputProps={{ 'aria-label': 'unidades del escaneo' }}>
          {['mm', 'cm', 'm', 'in', 'um'].map((u) => <MenuItem key={u} value={u} sx={{ fontSize: 12 }}>{u}</MenuItem>)}
        </Select>
      </Box>
      {s.busy && <LinearProgress />}

      {s.scans.length > 0 && (
        <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
          {s.scans.map((x) => (
            <Chip key={x.id} size="small" label={`${x.name} · ${(x.n_points || 0).toLocaleString()} pt`}
              color={x.id === s.scanId ? 'primary' : 'default'} onClick={() => s.select(x.id)}
              onDelete={() => s.remove(graphId, x.id)} deleteIcon={<Delete aria-label={`borrar ${x.name}`} />} />
          ))}
        </Box>
      )}

      {s.scan && (
        <>
          <Typography sx={{ color: '#80cbc4', fontSize: 12, mt: 1 }}>Alineación y desviación</Typography>
          <Typography sx={{ color: '#888', fontSize: 11 }}>
            Caras de referencia (datum): la alineación usa solo esas caras (vacío = toda la pieza).
          </Typography>
          {cad
            ? <FaceSelector entityIds={form.datum} onChange={(ids) => set('datum', ids)} />
            : <FaceSetInput label="Caras de referencia" value={form.datum} onChange={(v) => set('datum', v)} />}
          <Box sx={{ display: 'flex', gap: 1 }}>
            <TextField {...tf} type="number" label="Tolerancia [mm]" value={form.tolerance}
              onChange={(e) => set('tolerance', e.target.value)} />
            <TextField {...tf} type="number" label="Dist. máx. [mm]" value={form.maxDistance}
              onChange={(e) => set('maxDistance', e.target.value)} />
            <TextField {...tf} type="number" label="Fracción ICP" value={form.trim} placeholder="0.9"
              onChange={(e) => set('trim', e.target.value)} />
          </Box>
          <Button size="small" variant="contained" startIcon={<Straighten />} disabled={s.measuring}
            onClick={() => s.measure(graphId, body)}>
            Medir desviación
          </Button>
          {s.measuring && <LinearProgress />}
          {dev && (
            <>
              <Typography sx={{ color: '#ccc', fontSize: 11 }} data-testid="twin-alignment">
                Alineación: {dev.alignment?.method}, giro {Number(dev.alignment?.rotation_deg || 0).toFixed(3)}°,
                desplazamiento {Number(dev.alignment?.translation_mm || 0).toFixed(3)} mm, RMS {mm(dev.alignment?.rms_m, 4)} mm
                · {dev.n_points?.toLocaleString()} puntos ({dev.n_outliers} atípicos) · p95 |d| {mm(dev.p95_abs_m)} mm
                {dev.out_of_tolerance?.length ? ` · fuera de tolerancia: ${dev.out_of_tolerance.length} caras` : ''}
              </Typography>
              <Histogram hist={dev.histogram} />
              <DeviationTable dev={dev} />
            </>
          )}

          <Typography sx={{ color: '#80cbc4', fontSize: 12, mt: 1 }}>Nueva versión del estudio</Typography>
          <Typography sx={{ color: '#888', fontSize: 11 }}>Caras que se dejan nominales (opcional)</Typography>
          {cad
            ? <FaceSelector entityIds={form.nominal} onChange={(ids) => set('nominal', ids)} />
            : <FaceSetInput label="Caras nominales" value={form.nominal} onChange={(v) => set('nominal', v)} />}
          <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
            <Button size="small" variant="outlined" startIcon={<CallSplit />} disabled={s.busy}
              onClick={() => version(1)}>
              Tal como se fabricó
            </Button>
            <Button size="small" variant="outlined" startIcon={<AutoFixHigh />} disabled={s.busy}
              onClick={() => version(-1)}>
              Forma compensada (espejo)
            </Button>
          </Box>
        </>
      )}

      <Typography sx={{ color: '#80cbc4', fontSize: 12, mt: 1 }}>Compensación por simulación</Typography>
      <Typography sx={{ color: '#888', fontSize: 11 }}>
        Forma de fabricación cuya deformada bajo las cargas del estudio (recuperación elástica, alabeo, peso) es la
        nominal.
      </Typography>
      <Box sx={{ display: 'flex', gap: 1 }}>
        <TextField {...tf} type="number" label="Iteraciones máx." value={comp.max_iter}
          onChange={(e) => setComp((c) => ({ ...c, max_iter: e.target.value }))} />
        <TextField {...tf} type="number" label="Tolerancia (residuo / |u|)" value={comp.tol}
          onChange={(e) => setComp((c) => ({ ...c, tol: e.target.value }))} />
        <TextField {...tf} type="number" label="Relajación" value={comp.relax}
          onChange={(e) => setComp((c) => ({ ...c, relax: e.target.value }))} />
      </Box>
      <Button size="small" variant="contained" startIcon={<AutoFixHigh />} disabled={s.busy || !wfComp.ok}
        title={wfComp.ok ? '' : wfComp.reasons.map((r) => r.message).join(' ')}
        onClick={() => s.compensate(graphId, comp)}>
        Compensar
      </Button>
      {cr && (
        <Box data-testid="twin-comp">
          <Typography sx={{ color: '#ccc', fontSize: 11 }}>
            {STATUS[cr.status] || cr.status}
            {cs && ` · ${cs.iterations} iteraciones, residuo / |u| ${Number(cs.residual_ratio).toExponential(1)}, `
              + `corrección máx. ${mm(cs.max_offset_m)} mm${cs.converged ? '' : ' (sin converger)'}`}
            {cr.error && ` · ${cr.error}`}
          </Typography>
          {cr.status === 'done' && (
            <Box sx={{ display: 'flex', gap: 1 }}>
              <Button size="small" startIcon={<ViewInAr />} onClick={() => { openRun(cr.run_id); setAppMode('results'); }}>
                Ver en Resultados
              </Button>
              <IconButton size="small" component="a" href={`/api/design/twin/run/${cr.run_id}/stl`}
                aria-label="descargar STL compensado" sx={{ color: '#4fc3f7' }}>
                <Download fontSize="small" />
              </IconButton>
            </Box>
          )}
        </Box>
      )}
    </Box>
  );
}
