/**
 * Structural dynamics in the Results viewer (FASE 11.1, header.dynamic of /surface):
 * - DynamicBar: mode list (modal) or frequency / time slider (harmonic / transient) → /surface?step=k; modes can be
 *   animated (the deformed shape oscillates: ModeAnimator, inside the Canvas); frequencies / times play in a loop.
 * - DynamicCharts: modal participation table, FRF (max |u| and probe magnitudes vs f, log scale) or the transient
 *   histories (max |u|, probes, energies vs t).
 * - dynamicRows: summary rows.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useFrame } from '@react-three/fiber';
import { Box, Button, MenuItem, Select, Slider, ToggleButton, Typography } from '@mui/material';
import { Pause, PlayArrow, ShowChart } from '@mui/icons-material';
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from 'recharts';
import useResultsStore from '../../stores/resultsStore';
import { fmt } from './resultsField';

const COLORS = ['#90caf9', '#ffb74d', '#81c784', '#e57373', '#ba68c8', '#4dd0e1'];
const btn = { fontSize: 11, textTransform: 'none', py: 0.25 };

/** Oscillates the deformed shape of a mode: x = X + k·sin(2π t / 1.6 s)·u (positions only, colours unchanged). */
export function ModeAnimator({ geometry, pack, k, active }) {
  useFrame(({ clock }) => {
    if (!active || !geometry || !pack) return;
    const s = Math.sin((2 * Math.PI * clock.getElapsedTime()) / 1.6);
    const pos = geometry.attributes.position.array;
    const xyz = pack.xyz.data;
    const u = pack.u.data;
    for (let i = 0; i < pos.length; i += 1) pos[i] = xyz[i] + k * s * u[i];
    geometry.attributes.position.needsUpdate = true;
    geometry.computeVertexNormals();
  });
  return null;
}

export function DynamicBar({ dyn, animate, setAnimate, showCharts, setShowCharts }) {
  const setStep = useResultsStore((s) => s.setStep);
  const stepLoading = useResultsStore((s) => s.stepLoading);
  const n = dyn.values.length;
  const [pos, setPos] = useState(dyn.step);
  const [playing, setPlaying] = useState(false);
  useEffect(() => { setPos(dyn.step); }, [dyn.step]);
  useEffect(() => {
    if (!playing || stepLoading) return undefined;
    const id = setTimeout(() => setStep((pos + 1) % n), 450);
    return () => clearTimeout(id);
  }, [playing, stepLoading, pos, n, setStep]);
  const modes = dyn.kind === 'modes' || dyn.kind === 'buckling';
  return (
    <Box data-testid="dynamic-bar" sx={{ display: 'flex', alignItems: 'center', gap: 1, bgcolor: '#1a1a1acc', px: 1,
      borderRadius: 1 }}>
      {modes ? (
        <>
          <Select size="small" value={dyn.step} onChange={(e) => setStep(e.target.value)}
            sx={{ color: '#fff', fontSize: 12, minWidth: 200 }} inputProps={{ 'aria-label': 'Modo' }}>
            {dyn.labels.map((l, i) => <MenuItem key={l} value={i}>{l}</MenuItem>)}
          </Select>
          <Button size="small" sx={{ minWidth: 0, p: 0.25 }} onClick={() => setAnimate(!animate)}
            aria-label={animate ? 'Detener animación' : 'Animar modo'}>
            {animate ? <Pause fontSize="small" /> : <PlayArrow fontSize="small" />}
          </Button>
        </>
      ) : (
        <>
          <Button size="small" sx={{ minWidth: 0, p: 0.25 }} onClick={() => setPlaying((v) => !v)}
            aria-label={playing ? 'Pausa' : 'Reproducir'}>
            {playing ? <Pause fontSize="small" /> : <PlayArrow fontSize="small" />}
          </Button>
          <Slider size="small" sx={{ width: 200 }} min={0} max={n - 1} step={1} value={pos}
            onChange={(_, v) => setPos(v)} onChangeCommitted={(_, v) => setStep(v)}
            aria-label={dyn.kind === 'frequency' ? 'Frecuencia' : 'Instante'} />
          <Typography variant="caption" sx={{ color: '#ccc', whiteSpace: 'nowrap', minWidth: 80 }}>
            {dyn.labels[pos]}
          </Typography>
        </>
      )}
      <ToggleButton value="charts" size="small" selected={showCharts} onChange={() => setShowCharts(!showCharts)}
        sx={btn} aria-label="Gráficos dinámicos">
        <ShowChart fontSize="small" />
      </ToggleButton>
    </Box>
  );
}

function Chart({ title, data, keys, x, xUnit, log, unit }) {
  return (
    <Box sx={{ height: 150, mb: 0.5 }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, ml: 1 }}>{title}{unit ? ` [${unit}]` : ''}</Typography>
      <ResponsiveContainer width="100%" height="88%">
        <LineChart data={data} margin={{ top: 2, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid stroke="#333" strokeDasharray="3 3" />
          <XAxis dataKey={x} type="number" domain={['dataMin', 'dataMax']} tick={{ fontSize: 9, fill: '#999' }}
            tickFormatter={(v) => fmt(v)} unit={` ${xUnit}`} />
          <YAxis tick={{ fontSize: 9, fill: '#999' }} width={50} tickFormatter={(v) => fmt(v)}
            scale={log ? 'log' : 'auto'} domain={log ? ['auto', 'auto'] : undefined} allowDataOverflow={false} />
          <RTooltip contentStyle={{ background: '#222', border: '1px solid #444', fontSize: 11 }}
            formatter={(v) => fmt(v)} labelFormatter={(v) => `${x} = ${fmt(v)} ${xUnit}`} />
          {keys.length > 1 && <Legend wrapperStyle={{ fontSize: 10 }} />}
          {keys.map((k, i) => <Line key={k} dataKey={k} dot={false} stroke={COLORS[i % COLORS.length]}
            isAnimationActive={false} strokeWidth={1.4} />)}
        </LineChart>
      </ResponsiveContainer>
    </Box>
  );
}

const DIRS = ['X', 'Y', 'Z', 'θx', 'θy', 'θz'];

function ModalTable({ modal }) {
  return (
    <Box sx={{ maxHeight: 320, overflow: 'auto' }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, mb: 0.5 }}>
        Masa efectiva por dirección [% de la masa / inercia total] · acumulada al final
      </Typography>
      <Box component="table" sx={{ borderCollapse: 'collapse', width: '100%', fontSize: 10.5, color: '#ddd',
        fontFamily: 'monospace', '& td, & th': { px: 0.5, textAlign: 'right' }, '& th': { color: '#90caf9' } }}>
        <thead>
          <tr><th>Modo</th><th>f [Hz]</th>{DIRS.map((d) => <th key={d}>{d}</th>)}</tr>
        </thead>
        <tbody>
          {modal.modes.map((m) => (
            <tr key={m.n} style={m.rigid ? { color: '#888' } : undefined}>
              <td>{m.n}</td><td>{fmt(m.f_hz)}</td>
              {m.mass_fraction.map((v, i) => <td key={DIRS[i]}>{v >= 0.0005 ? (100 * v).toFixed(1) : '·'}</td>)}
            </tr>
          ))}
          <tr style={{ borderTop: '1px solid #444' }}>
            <td colSpan={2}>Σ</td>
            {modal.cumulative_fraction.map((v, i) => <td key={DIRS[i]}>{(100 * v).toFixed(1)}</td>)}
          </tr>
        </tbody>
      </Box>
    </Box>
  );
}

function BucklingTable({ b }) {
  return (
    <Box sx={{ maxHeight: 320, overflow: 'auto' }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, mb: 0.5 }}>
        Factores de pandeo λ (carga crítica = λ × cargas del estudio)
      </Typography>
      <Box component="table" sx={{ borderCollapse: 'collapse', width: '100%', fontSize: 10.5, color: '#ddd',
        fontFamily: 'monospace', '& td, & th': { px: 0.5, textAlign: 'right' }, '& th': { color: '#90caf9' } }}>
        <thead><tr><th>Modo</th><th>λ</th><th>Fuerza crítica [kN]</th></tr></thead>
        <tbody>
          {b.modes.map((m) => (
            <tr key={m.n}><td>{m.n}</td><td>{fmt(m.load_factor)}</td>
              <td>{m.critical_force_N != null ? fmt(m.critical_force_N / 1000) : '—'}</td></tr>
          ))}
        </tbody>
      </Box>
    </Box>
  );
}

export function DynamicCharts({ summary }) {
  const h = summary?.harmonic;
  const tr = summary?.transient;
  const frf = useMemo(() => {
    if (!h) return null;
    const names = (h.probes || []).map((p, i) => `P${i + 1}`);
    return {
      keys: ['máx. |u|', ...names],
      data: h.freqs_hz.map((f, j) => Object.fromEntries([['f', f], ['máx. |u|', h.max_u_mm[j]],
        ...names.map((nm, i) => [nm, h.probes[i].magnitude_mm[j]])])),
      phase: names.length ? h.freqs_hz.map((f, j) => Object.fromEntries([['f', f],
        ...names.map((nm, i) => [nm, h.probes[i].phase_deg[j][
          h.probes[i].amplitude_mm[j].indexOf(Math.max(...h.probes[i].amplitude_mm[j]))]])])) : null,
      names,
    };
  }, [h]);
  const hist = useMemo(() => {
    if (!tr) return null;
    const c = tr.curve;
    const names = (tr.probes || []).map((p, i) => `P${i + 1}`);
    return {
      u: c.t.map((t, j) => Object.fromEntries([['t', t], ['máx. |u|', c.max_u_mm[j]],
        ...names.map((nm, i) => [nm, Math.hypot(...tr.probes[i].u_mm[j])])])),
      e: c.t.map((t, j) => ({ t, cinética: c.kinetic_J[j], deformación: c.strain_J[j] })),
      keys: ['máx. |u|', ...names],
    };
  }, [tr]);
  return (
    <Box data-testid="dynamic-charts" sx={{ position: 'absolute', top: 56, right: 12, width: 420, bgcolor: '#1a1a1aee',
      border: '1px solid #333', borderRadius: 1, p: 1 }}>
      {summary?.modal && <ModalTable modal={summary.modal} />}
      {summary?.buckling && <BucklingTable b={summary.buckling} />}
      {frf && (
        <>
          <Chart title="Respuesta en frecuencia (amplitud)" data={frf.data} keys={frf.keys} x="f" xUnit="Hz" unit="mm" log />
          {frf.phase && <Chart title="Fase (componente dominante)" data={frf.phase} keys={frf.names} x="f" xUnit="Hz"
            unit="°" />}
        </>
      )}
      {hist && (
        <>
          <Chart title="Desplazamiento" data={hist.u} keys={hist.keys} x="t" xUnit="s" unit="mm" />
          <Chart title="Energía" data={hist.e} keys={['cinética', 'deformación']} x="t" xUnit="s" unit="J" />
        </>
      )}
    </Box>
  );
}

export function dynamicRows(s) {
  if (s.buckling) {
    const b = s.buckling;
    const m1 = b.modes[0];
    return [
      ['Análisis', `pandeo lineal · ${b.modes.length} modos`],
      ['Factor de pandeo λ₁', `${fmt(m1.load_factor)}${m1.load_factor < 1 ? ' (< 1: la carga supera la crítica)' : ''}`],
      ...(m1.critical_force_N != null ? [['Fuerza crítica (modo 1)', `${fmt(m1.critical_force_N / 1000)} kN`]] : []),
      ['Factores', b.load_factors.slice(0, 4).map((x) => fmt(x)).join(' · ') + (b.load_factors.length > 4 ? ' …' : '')],
      ['Estado previo', `|u| ${fmt(b.prestate.max_u_mm)} mm · σvM ${fmt(b.prestate.max_vm_mpa)} MPa`],
    ];
  }
  if (s.modal) {
    const el = s.modal.modes.filter((m) => !m.rigid);
    const ps = s.modal.prestress;
    return [
      ['Análisis', `modal · ${s.modal.modes.length} modos${s.modal.n_rigid ? ` (${s.modal.n_rigid} rígidos)` : ''}`
        + (ps ? ` · pretensado × ${fmt(ps.factor)}` : '')],
      ['Frecuencias', el.slice(0, 4).map((m) => fmt(m.f_hz)).join(' · ') + (el.length > 4 ? ' … Hz' : ' Hz')],
      ['Masa total', `${fmt(s.modal.total_mass_kg)} kg`],
      ['Masa efectiva Σ', s.modal.cumulative_fraction.slice(0, 3).map((v) => `${(100 * v).toFixed(0)} %`).join(' / ')
        + ' (X / Y / Z)'],
    ];
  }
  if (s.harmonic) {
    const h = s.harmonic;
    const d = h.damping || {};
    return [
      ['Análisis', `armónico · ${h.method === 'direct' ? 'directo' : 'superposición modal'} · `
        + `${fmt(h.freqs_hz[0])}–${fmt(h.freqs_hz[h.freqs_hz.length - 1])} Hz`],
      ['Amortiguamiento', d.kind === 'rayleigh' ? `Rayleigh α ${fmt(d.alpha)} · β ${fmt(d.beta)}`
        : `ζ ${fmt(100 * d.zeta)} %`],
      ...(h.peaks || []).slice(0, 3).map((p, i) => [`Pico ${i + 1}`, `${fmt(p.f_hz)} Hz · ${fmt(p.max_u_mm)} mm`]),
    ];
  }
  if (s.transient) {
    const t = s.transient;
    return [
      ['Análisis', `transitorio · ${t.scheme === 'hht' ? `HHT α ${fmt(t.hht_alpha)}` : 'Newmark'} · Δt ${fmt(t.dt)} s`
        + ` · ${t.n_steps} pasos`],
      ['Despl. máx. (t)', `${fmt(t.max_u_mm)} mm (t = ${fmt(t.t_max_u_s)} s)`],
      ['Estático / amplificación', `${fmt(t.static_u_mm)} mm · ×${fmt(t.dynamic_amplification)}`],
      ['σvM máx. guardada', `${fmt(t.max_von_mises_mpa)} MPa`],
    ];
  }
  return [];
}
