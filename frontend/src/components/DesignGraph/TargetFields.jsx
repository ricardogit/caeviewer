/**
 * RESULT node objectives (FASE 11.2): the dashboard per version compares the latest run of every version against
 * them (traffic light: ok / within 10 % / fail). The σ allowable is also the limit of the hot spot safety factors
 * (before σy). Keys = inputs/schema.py RESULT (TARGET_KEYS).
 */
import React from 'react';
import { Box, TextField, Typography } from '@mui/material';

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
    </Box>
  );
}
