/**
 * CadGeometryFields — GEOMETRY node → versioned CAD geometry + meshing parameters (FASE 2).
 * The solver meshes the BREP with Gmsh (cached) and maps every CAD face to a face set.
 */
import React, { useEffect, useState } from 'react';
import axios from 'axios';
import { FormControl, FormControlLabel, InputLabel, MenuItem, Select, Stack, Switch, TextField, Typography }
  from '@mui/material';
import FaceSelector from './FaceSelector';
import { CadShellFields } from './ShellFields';

const inputStyle = { style: { color: '#fff' } };
const labelStyle = { style: { color: '#888' } };
const helperStyle = { style: { color: '#666', fontSize: 11 } };

// FASE 11.7: defaults of app/design/services/fem/mesh_templates.py (per element order)
export const TEMPLATE_DEFAULTS = {
  1: { fillet_per_90: 3, hole_per_360: 16, chamfer_across: 2 },
  2: { fillet_per_90: 2, hole_per_360: 12, chamfer_across: 1 },
};
const TEMPLATE_FIELDS = [
  ['fillet_per_90', 'Elementos por 90° de redondeo'],
  ['hole_per_360', 'Elementos por vuelta de agujero'],
  ['chamfer_across', 'Elementos a lo ancho de un chaflán'],
];

const num = (v) => (v === '' ? undefined : Number(v));

/** Size templates per CAD feature (holes, fillets, chamfers): switch + optional counts (0 = that feature off). */
export function MeshTemplateFields({ props, setProp }) {
  const order = Number(props.element_order ?? 2) === 1 ? 1 : 2;
  return (
    <>
      <FormControlLabel
        control={<Switch size="small" checked={!!props.mesh_templates}
          onChange={(e) => setProp('mesh_templates', e.target.checked || undefined)} />}
        label={<Typography variant="body2" sx={{ color: '#ccc' }}>Plantillas de tamaño por rasgo</Typography>}
      />
      {props.mesh_templates && (
        <Stack spacing={1} data-testid="mesh-templates">
          {TEMPLATE_FIELDS.map(([k, label]) => (
            <TextField key={k} label={label} size="small" fullWidth type="number"
              value={props[`mesh_${k}`] ?? ''} placeholder={String(TEMPLATE_DEFAULTS[order][k])}
              onChange={(e) => setProp(`mesh_${k}`, num(e.target.value))}
              inputProps={{ ...inputStyle, min: 0 }} InputLabelProps={labelStyle} />
          ))}
          <Typography variant="caption" sx={{ color: '#666' }}>
            Agujeros (cilindros cóncavos ≥ 180°), redondeos (cilindros / toros ≤ 100°) y chaflanes o escalones
            más estrechos que el elemento. Vacío = valor por defecto, 0 = sin plantilla; nunca por debajo de
            1/8 del tamaño de elemento.
          </Typography>
        </Stack>
      )}
    </>
  );
}

/** Element size per solid of an assembly (each solid is meshed on its own). */
export function SolidSizeFields({ props, setProp, nSolids }) {
  const rows = props.solid_mesh_sizes || [];
  const value = (i) => rows.find((r) => Number(r.solid) === i)?.mesh_size_mm ?? '';
  const set = (i, v) => {
    const rest = rows.filter((r) => Number(r.solid) !== i);
    const next = v === '' ? rest : [...rest, { solid: i, mesh_size_mm: Number(v) }].sort((a, b) => a.solid - b.solid);
    setProp('solid_mesh_sizes', next.length ? next : undefined);
  };
  return (
    <Stack spacing={1} data-testid="solid-sizes">
      <Typography variant="caption" sx={{ color: '#888' }}>
        Ensamblaje de {nSolids} sólidos: cada uno se malla por separado (interfaces no coincidentes, únelas con
        uniones). Tamaño por sólido [mm], vacío = el del estudio:
      </Typography>
      {Array.from({ length: nSolids }, (_, k) => k + 1).map((i) => (
        <TextField key={i} label={`Sólido ${i}`} size="small" type="number" value={value(i)}
          onChange={(e) => set(i, e.target.value)} placeholder="del estudio"
          inputProps={{ ...inputStyle, min: 0 }} InputLabelProps={labelStyle} />
      ))}
    </Stack>
  );
}

export default function CadGeometryFields({ props, setProp }) {
  const [geometries, setGeometries] = useState([]);
  useEffect(() => {
    axios.get('/api/geometry').then(({ data }) => setGeometries(data.geometries || [])).catch(() => setGeometries([]));
  }, []);

  const current = props.geometry_id;
  const known = geometries.some((g) => g.id === current);
  const nSolids = geometries.find((g) => g.id === current)?.n_solids || 1;
  return (
    <>
      <FormControl size="small" fullWidth>
        <InputLabel sx={{ color: '#888' }}>Geometría CAD</InputLabel>
        <Select
          value={current || ''}
          label="Geometría CAD"
          onChange={(e) => setProp('geometry_id', e.target.value || undefined)}
          sx={{ color: '#fff' }}
        >
          <MenuItem value=""><em>Ninguna (malla CAE o viga de prueba)</em></MenuItem>
          {current && !known && <MenuItem value={current}>{current.slice(0, 8)}… (otra versión)</MenuItem>}
          {geometries.map((g) => (
            <MenuItem key={g.id} value={g.id} disabled={g.status !== 'ready'}>
              {g.name} · v{g.version}{g.status !== 'ready' ? ` (${g.status})` : ` · ${g.n_faces} caras`}
            </MenuItem>
          ))}
        </Select>
      </FormControl>
      {current && (
        <>
          <FormControl size="small" fullWidth>
            <InputLabel sx={{ color: '#888' }}>Elemento</InputLabel>
            <Select
              value={props.element_order ?? 2}
              label="Elemento"
              onChange={(e) => setProp('element_order', e.target.value)}
              sx={{ color: '#fff' }}
            >
              <MenuItem value={2}>T10 cuadrático (recomendado)</MenuItem>
              <MenuItem value={1}>T4 lineal (bloquea en flexión)</MenuItem>
            </Select>
          </FormControl>
          <TextField
            label="Tamaño de elemento [mm]"
            size="small" fullWidth type="number"
            value={props.mesh_size_mm ?? ''}
            onChange={(e) => setProp('mesh_size_mm', e.target.value === '' ? undefined : parseFloat(e.target.value))}
            placeholder="automático"
            helperText="Vacío = automático (~15 000 tetraedros). La malla se guarda en caché."
            inputProps={inputStyle}
            InputLabelProps={labelStyle}
            FormHelperTextProps={helperStyle}
          />
          <MeshTemplateFields props={props} setProp={setProp} />
          <CadShellFields props={props} setProp={setProp} FaceSelector={FaceSelector} />
          {nSolids > 1 && <SolidSizeFields props={props} setProp={setProp} nSolids={nSolids} />}
          <Typography variant="caption" sx={{ color: '#666' }}>
            Las condiciones de frontera y cargas se aplican sobre caras de esta geometría.
          </Typography>
        </>
      )}
    </>
  );
}
