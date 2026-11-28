/**
 * RESULT node objectives (FASE 11.2): the dashboard per version compares the latest run of every version against
 * them (traffic light: ok / within 10 % / fail). The σ allowable is also the limit of the hot spot safety factors
 * (before σy). Keys = inputs/schema.py RESULT (TARGET_KEYS).
 * Failure criterion (post/failure.py): failure_criterion von_mises | tresca | max_principal | coulomb_mohr | fatigue,
 * strengths failure_sut_mpa / failure_suc_mpa (empty = the library material's σu / σc), fatigue_* (cycle R, mean-stress
 * line, Se', Marin factors, random exposure). It decides the safety factor of hot spots, dashboard and targets.
 */
import React from 'react';
import { Box, FormControl, InputLabel, MenuItem, Select, TextField, Typography } from '@mui/material';

export const TARGETS = [
  ['target_max_u_mm', 'Desplazamiento máx. ≤', 'mm'],
  ['target_max_vm_mpa', 'σvM admisible ≤', 'MPa'],
  ['target_min_sf', 'Factor de seguridad ≥', ''],
  ['target_max_mass_kg', 'Masa ≤', 'kg'],
  ['target_min_f1_hz', '1.ª frecuencia ≥', 'Hz'],
  ['target_min_buckling_factor', 'Factor de pandeo λ₁ ≥', ''],
  ['target_max_wall_s', 'Tiempo de cálculo ≤', 's'],
];

const num = (v) => (v === '' || v == null ? null : Number(v));

export const CRITERIA = [
  ['von_mises', 'von Mises (dúctil, σy)'],
  ['tresca', 'Tresca: cortante máximo (dúctil, σy)'],
  ['max_principal', 'Tensión principal máxima (frágil, σut / σuc)'],
  ['coulomb_mohr', 'Coulomb–Mohr (frágil, σut y σuc)'],
  ['fatigue', 'Fatiga (ciclo de carga, o Dirlik en vibración aleatoria)'],
];
const MEAN = [['goodman', 'Goodman'], ['gerber', 'Gerber'], ['soderberg', 'Soderberg (σy)'], ['asme', 'Elipse ASME (σy)']];
const SURF = [['machined', 'Mecanizado / estirado en frío'], ['ground', 'Rectificado'], ['polished', 'Pulido (probeta)'],
  ['hot_rolled', 'Laminado en caliente'], ['forged', 'Forjado']];
const LOADK = [['bending', 'Flexión (kc 1)'], ['axial', 'Axial (kc 0.85)'], ['torsion', 'Torsión (kc 0.59)']];

const inp = { style: { color: '#fff', fontSize: 12 } };
const lab = { style: { color: '#888', fontSize: 11 } };

function Sel({ value, label, aria, onChange, options }) {
  return (
    <FormControl size="small">
      <InputLabel sx={{ color: '#888', fontSize: 11 }}>{label}</InputLabel>
      <Select value={value} label={label} sx={{ color: '#fff', fontSize: 12 }} displayEmpty={value === ''}
        onChange={(e) => onChange(e.target.value)} inputProps={{ 'aria-label': aria }}>
        {options.map(([v, l]) => <MenuItem key={v || 'none'} value={v} sx={{ fontSize: 12 }}>{l}</MenuItem>)}
      </Select>
    </FormControl>
  );
}

function Field({ props, setProp, errors, k, label, unit, select }) {
  const text = unit ? `${label} [${unit}]` : label;
  if (select) {
    return (
      <Sel value={props[k] ?? ''} label={text} aria={label} onChange={(v) => setProp(k, v || null)}
        options={[['', 'por defecto'], ...select]} />
    );
  }
  return (
    <TextField size="small" type="number" label={text} value={props[k] ?? ''} error={Boolean(errors[k])}
      helperText={errors[k] || ''} onChange={(e) => setProp(k, num(e.target.value))}
      inputProps={{ ...inp, 'aria-label': label }} InputLabelProps={lab} />
  );
}

export function FailureFields({ props, setProp, errors = {} }) {
  const crit = props.failure_criterion || 'von_mises';
  const f = { props, setProp, errors };
  const brittle = crit === 'max_principal' || crit === 'coulomb_mohr';
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75, mt: 1 }} data-testid="failure-fields">
      <Typography variant="caption" sx={{ color: '#80cbc4' }}>
        Criterio de fallo: decide el factor de seguridad de los puntos calientes, del tablero y del objetivo.
      </Typography>
      <Sel value={crit} label="Criterio de fallo" aria="Criterio de fallo" options={CRITERIA}
        onChange={(v) => setProp('failure_criterion', v === 'von_mises' ? null : v)} />
      {(brittle || crit === 'fatigue') && (
        <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0.75 }}>
          <Field {...f} k="failure_sut_mpa" label="σut (vacío = material)" unit="MPa" />
          {brittle && <Field {...f} k="failure_suc_mpa" label="σuc (vacío = material)" unit="MPa" />}
        </Box>
      )}
      {crit === 'fatigue' && (
        <>
          <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0.75 }}>
            <Field {...f} k="fatigue_R" label="R = carga mín / máx" />
            <Field {...f} k="fatigue_method" label="Tensión media" select={MEAN} />
            <Field {...f} k="fatigue_se_prime_mpa" label="Se' probeta (vacío = 0.5·σu, aceros)" unit="MPa" />
            <Field {...f} k="fatigue_surface" label="Acabado (ka)" select={SURF} />
            <Field {...f} k="fatigue_load" label="Carga (kc)" select={LOADK} />
            <Field {...f} k="fatigue_reliability" label="Fiabilidad (ke)" unit="%" />
            <Field {...f} k="fatigue_kb" label="Tamaño kb" />
            <Field {...f} k="fatigue_kd" label="Temperatura kd" />
            <Field {...f} k="fatigue_duration_h" label="Exposición aleatoria" unit="h" />
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Ciclo proporcional entre R·carga y la carga del estudio: σa = |1 − R|/2·σvM, σm con el signo del primer
            invariante (una media de compresión no se acredita). Vida por la recta S–N (10³, 0.9·σu) – (10⁶, Se).
            En un run de vibración aleatoria: daño de Dirlik sobre la PSD de σvM durante la exposición.
          </Typography>
        </>
      )}
    </Box>
  );
}

export default function TargetFields({ props, setProp, errors = {} }) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75, mt: 1 }} data-testid="target-fields">
      <Typography variant="caption" sx={{ color: '#80cbc4' }}>
        Objetivos del estudio (tablero por versión en Resultados; vacío = sin objetivo). El σ admisible es también
        el límite de los puntos calientes.
      </Typography>
      <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0.75 }}>
        {TARGETS.map(([k, label, unit]) => (
          <TextField key={k} size="small" type="number" label={unit ? `${label} [${unit}]` : label}
            value={props[k] ?? ''} error={Boolean(errors[k])} helperText={errors[k] || ''}
            onChange={(e) => setProp(k, num(e.target.value))}
            inputProps={{ style: { color: '#fff', fontSize: 12 }, 'aria-label': label }}
            InputLabelProps={{ style: { color: '#888', fontSize: 11 } }} />
        ))}
      </Box>
      <FailureFields props={props} setProp={setProp} errors={errors} />
    </Box>
  );
}
