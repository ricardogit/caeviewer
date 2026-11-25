/**
 * Shallow-water extras of the Results viewer (FASE 10.7): velocity arrows and iso-line overlays (R3F), the
 * toolbar (arrows, log scale, iso-line level, GIS export) and the time series at the control points.
 */
import React, { useMemo, useState } from 'react';
import * as THREE from 'three';
import {
  Box, Typography, Switch, FormControlLabel, TextField, Button, Menu, MenuItem, ToggleButton, Tooltip,
} from '@mui/material';
import { Download, ShowChart } from '@mui/icons-material';
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip as RTooltip, ResponsiveContainer, Legend } from 'recharts';
import { arrowSegments, exportUrl, isolineSegments, sampleNodes, velocityKeys } from './swOverlays';
import { fmt } from './resultsField';

function Segments({ positions, color }) {
  const geom = useMemo(() => {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    return g;
  }, [positions]);
  if (!positions.length) return null;
  return (
    <lineSegments geometry={geom}>
      <lineBasicMaterial color={color} depthTest={false} />
    </lineSegments>
  );
}

/** Arrows of the current step's velocity + the iso-line of `level` on the shown field. */
export function SWOverlay({ pack, field, values, arrows, level }) {
  const xyz = pack.xyz.data;
  const zTop = useMemo(() => {
    const [lo, hi] = pack.header?.bbox_mm || [[0, 0, 0], [1, 1, 1]];
    return hi[2] + 1e-3 * Math.hypot(hi[0] - lo[0], hi[1] - lo[1]);
  }, [pack]);
  const sample = useMemo(() => sampleNodes(xyz, pack.nNodes), [xyz, pack.nNodes]);
  const vk = velocityKeys(pack, field);
  const vmaxAll = useMemo(() => {
    if (!vk) return null;
    const m = (pack.header?.extra_fields || []).filter((f) => vk.includes(`x_${f.key}`));
    const a = m.map((f) => Math.max(Math.abs(f.min_all ?? f.min), Math.abs(f.max_all ?? f.max)));
    return a.length === 2 ? Math.hypot(a[0], a[1]) / Math.SQRT2 : null;
  }, [pack, vk]);
  const arrowPos = useMemo(() => {
    if (!arrows || !vk) return new Float32Array(0);
    return arrowSegments(xyz, pack[vk[0]].data, pack[vk[1]].data, sample, zTop, vmaxAll).positions;
  }, [arrows, vk, xyz, pack, sample, zTop, vmaxAll]);
  const isoPos = useMemo(() => (level != null && Number.isFinite(level) && values
    ? isolineSegments(xyz, pack.tris.data, values, level, zTop) : new Float32Array(0)), [level, values, xyz, pack, zTop]);
  return (
    <>
      <Segments positions={arrowPos} color="#f5f5f5" />
      <Segments positions={isoPos} color="#000000" />
    </>
  );
}

const btn = { fontSize: 11, textTransform: 'none', py: 0.25 };

export function SWToolbar({ runId, pack, field, step, arrows, setArrows, log, setLog, canLog, level, setLevel,
  showProbes, setShowProbes }) {
  const [anchor, setAnchor] = useState(null);
  const hasVel = Boolean(velocityKeys(pack, field));
  const probes = (pack.header?.summary?.shallow_water?.probes || []).filter((p) => p.curve?.length);
  const dl = (format, opts) => {
    setAnchor(null);
    window.open(exportUrl(runId, format, opts), '_blank');
  };
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, bgcolor: '#1a1a1acc', px: 1, borderRadius: 1 }}
      data-testid="sw-toolbar">
      {hasVel && <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#ccc' } }}
        control={<Switch size="small" checked={arrows} onChange={(e) => setArrows(e.target.checked)} />}
        label="Flechas" />}
      {canLog && <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#ccc' } }}
        control={<Switch size="small" checked={log} onChange={(e) => setLog(e.target.checked)} />} label="Log" />}
      <Tooltip title="Isolínea del campo mostrado (por defecto, el umbral de la especie)">
        <TextField size="small" label="Isolínea" value={level ?? ''} type="number"
          onChange={(e) => setLevel(e.target.value === '' ? null : Number(e.target.value))}
          sx={{ width: 96, '& input': { fontSize: 11, py: 0.5 }, '& label': { fontSize: 11 } }} />
      </Tooltip>
      {probes.length > 0 && (
        <ToggleButton size="small" value="p" selected={showProbes} onChange={() => setShowProbes(!showProbes)}
          sx={btn} aria-label="Series en puntos de control">
          <ShowChart fontSize="small" sx={{ mr: 0.5 }} /> Puntos
        </ToggleButton>
      )}
      {pack.header?.purpose !== 'env_scenario' && (
        <Button size="small" startIcon={<Download fontSize="small" />} sx={btn} onClick={(e) => setAnchor(e.currentTarget)}>
          Exportar
        </Button>
      )}
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        <MenuItem sx={{ fontSize: 12 }} onClick={() => dl('geotiff', { field, step })}>
          GeoTIFF (campo y paso mostrados, UTM)
        </MenuItem>
        <MenuItem sx={{ fontSize: 12 }} onClick={() => dl('geotiff', { field, step, crs: 'wgs84' })}>
          GeoTIFF WGS84
        </MenuItem>
        <MenuItem sx={{ fontSize: 12 }} onClick={() => dl('netcdf', {})}>NetCDF (todos los campos y pasos, CF)</MenuItem>
        <MenuItem sx={{ fontSize: 12 }} onClick={() => dl('kmz', { field, log, level })}>
          KMZ Google Earth (animación + isolínea)
        </MenuItem>
      </Menu>
    </Box>
  );
}

const COLORS = ['#90caf9', '#ffb74d', '#81c784', '#e57373', '#ba68c8', '#4dd0e1'];

function Chart({ title, data, keys, unit }) {
  return (
    <Box sx={{ height: 130, mb: 0.5 }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, ml: 1 }}>{title}{unit ? ` [${unit}]` : ''}</Typography>
      <ResponsiveContainer width="100%" height="88%">
        <LineChart data={data} margin={{ top: 2, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid stroke="#333" strokeDasharray="3 3" />
          <XAxis dataKey="t" type="number" domain={['dataMin', 'dataMax']} tick={{ fontSize: 9, fill: '#999' }}
            tickFormatter={(v) => fmt(v)} unit=" h" />
          <YAxis tick={{ fontSize: 9, fill: '#999' }} width={46} tickFormatter={(v) => fmt(v)} />
          <RTooltip contentStyle={{ background: '#222', border: '1px solid #444', fontSize: 11 }}
            formatter={(v) => fmt(v)} labelFormatter={(v) => `t = ${fmt(v)} h`} />
          {keys.length > 1 && <Legend wrapperStyle={{ fontSize: 10 }} />}
          {keys.map((k, i) => <Line key={k} dataKey={k} dot={false} stroke={COLORS[i % COLORS.length]}
            isAnimationActive={false} strokeWidth={1.4} />)}
        </LineChart>
      </ResponsiveContainer>
    </Box>
  );
}

/** η, |u| and concentrations against time at every control point of the run. */
export function ProbeCharts({ summary }) {
  const w = summary?.shallow_water;
  const probes = (w?.probes || []).filter((p) => p.curve?.length);
  const [sel, setSel] = useState(0);
  const p = probes[Math.min(sel, probes.length - 1)];
  const hydro = useMemo(() => (p?.curve || []).map((r) => {
    const row = { t: r[0] / 3600, 'η': r[1], '|u|': r[2] };
    if (r.length > 4) { row['|u| sup.'] = r[4]; row['|u| fondo'] = r[5]; }
    return row;
  }), [p]);
  const conc = useMemo(() => {
    if (p?.c_curve) {
      const names = (w.tracers || []).map((t, k) => t.name || `c${k}`);
      return { keys: names, data: p.c_curve.map((r) => Object.fromEntries([['t', r[0] / 3600], ...names.map((n, k) => [n, r[1 + k]])])) };
    }
    if (p?.tracer_curve) {
      const cols = p.tracer_columns.slice(1).map((c) => c.replace(/_surface$/, ' sup.').replace(/_bottom$/, ' fondo'));
      return { keys: cols, data: p.tracer_curve.map((r) => Object.fromEntries([['t', r[0] / 3600], ...cols.map((n, k) => [n, r[1 + k]])])) };
    }
    return null;
  }, [p, w]);
  if (!p) return null;
  const speedKeys = hydro[0] && '|u| sup.' in hydro[0] ? ['|u|', '|u| sup.', '|u| fondo'] : ['|u|'];
  return (
    <Box data-testid="probe-charts" sx={{ position: 'absolute', top: 56, right: 12, width: 380, bgcolor: '#1a1a1aee',
      border: '1px solid #333', borderRadius: 1, p: 1 }}>
      <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mb: 0.5 }}>
        {probes.map((q, i) => (
          <ToggleButton key={q.label || i} value={i} size="small" selected={i === sel} onChange={() => setSel(i)}
            sx={{ ...btn, px: 1 }}>{q.label || `P${i + 1}`}</ToggleButton>
        ))}
        <Typography sx={{ color: '#888', fontSize: 10, alignSelf: 'center', ml: 'auto' }}>
          prof. {fmt(p.depth_m)} m
        </Typography>
      </Box>
      <Chart title="Nivel η" data={hydro} keys={['η']} unit="m" />
      <Chart title="Velocidad" data={hydro} keys={speedKeys} unit="m/s" />
      {conc && <Chart title="Concentración" data={conc.data} keys={conc.keys} />}
    </Box>
  );
}
