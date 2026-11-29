/** FASE 11.7: shell studies (MITC3 triangles, 6 DOF per node) — parametric plate / cylindrical panel, the gauge
 *  (thickness) as a parameter, edge supports and point forces. */
import React, { useMemo } from 'react';
import { Box, TextField, Typography, FormControl, InputLabel, Select, MenuItem, FormControlLabel, Switch } from '@mui/material';
import useDesignStore from '../../stores/designStore';

export const SHELL_SHAPES = ['shell_plate', 'shell_cylinder'];

export const SHELL_EDGES = {
  shell_plate: [['x0', 'x = 0'], ['x1', 'x = L'], ['y0', 'y = 0'], ['y1', 'y = B']],
  shell_cylinder: [['phi0', 'generatriz φ = 0 (cumbrera)'], ['phi1', 'generatriz φ = ángulo'], ['y0', 'extremo y = 0'],
    ['y1', 'extremo y = L']],
};

export const SHELL_SUPPORTS = [
  ['clamped', 'Empotrado (u y giros)'],
  ['hinged', 'Articulado (u, giros libres)'],
  ['symmetry_x', 'Simetría plano ⊥ X'],
  ['symmetry_y', 'Simetría plano ⊥ Y'],
  ['symmetry_z', 'Simetría plano ⊥ Z'],
  ['diaphragm_x', 'Diafragma ⊥ X (uy = uz = 0)'],
  ['diaphragm_y', 'Diafragma ⊥ Y (ux = uz = 0)'],
  ['diaphragm_z', 'Diafragma ⊥ Z (ux = uy = 0)'],
];

const tf = {
  size: 'small', type: 'number', inputProps: { style: { color: '#fff', fontSize: 12 } },
  InputLabelProps: { style: { color: '#888' } },
};

/** MITC3 (flat 3-node) or MITC6 (curved 6-node: mid nodes on the surface, faster convergence on curved shells). */
export function ShellElementSelect({ props, setProp }) {
  return (
    <FormControl size="small" sx={{ minWidth: 150 }}>
      <InputLabel sx={{ color: '#888', fontSize: 12 }}>Elemento</InputLabel>
      <Select label="Elemento" value={props.shell_element || 'MITC3'} data-testid="shell-element"
        sx={{ color: '#fff', fontSize: 12 }}
        onChange={(e) => setProp('shell_element', e.target.value === 'MITC3' ? undefined : e.target.value)}>
        <MenuItem value="MITC3">MITC3 (3 nodos, plano)</MenuItem>
        <MenuItem value="MITC6">MITC6 (6 nodos, curvo)</MenuItem>
      </Select>
    </FormControl>
  );
}

function Num({ k, label, props, setProp, def }) {
  return (
    <TextField {...tf} label={label} value={props[k] ?? def ?? ''}
      inputProps={{ ...tf.inputProps, 'aria-label': label }}
      onChange={(e) => setProp(k, e.target.value === '' ? undefined : Number(e.target.value))} />
  );
}

/** GEOMETRY: dimensions, divisions and gauge of a parametric shell. */
export function ShellGeometryFields({ props, setProp }) {
  if (!SHELL_SHAPES.includes(props.shape)) return null;
  const plate = props.shape === 'shell_plate';
  return (
    <Box data-testid="shell-geometry" sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Box sx={{ display: 'flex', gap: 1 }}>
        {plate ? (
          <>
            <Num k="length_mm" label="L [mm]" def={1000} props={props} setProp={setProp} />
            <Num k="width_mm" label="B [mm]" def={1000} props={props} setProp={setProp} />
          </>
        ) : (
          <>
            <Num k="radius_mm" label="R [mm]" def={1000} props={props} setProp={setProp} />
            <Num k="length_mm" label="L [mm]" def={1000} props={props} setProp={setProp} />
            <Num k="angle_deg" label="Ángulo [°]" def={90} props={props} setProp={setProp} />
          </>
        )}
      </Box>
      <Box sx={{ display: 'flex', gap: 1 }}>
        <Num k="thickness_mm" label="Espesor t [mm]" props={props} setProp={setProp} />
        <Num k="n_div" label={plate ? 'Divisiones en x' : 'Divisiones en y'} def={16} props={props} setProp={setProp} />
        <Num k="n_div_y" label={plate ? 'Divisiones en y' : 'Divisiones en φ'} def={16} props={props} setProp={setProp} />
      </Box>
      <ShellElementSelect props={props} setProp={setProp} />
      <Typography sx={{ color: '#777', fontSize: 11 }}>
        Lámina {props.shell_element || 'MITC3'} (6 GDL por nodo). Bordes para apoyos y cargas: {SHELL_EDGES[props.shape].map(([k]) => k).join(', ')}.
        {plate ? ' Placa en el plano z = 0.' : ' Cilindro x = R sen φ, z = R cos φ, eje y.'}
      </Typography>
    </Box>
  );
}

/** The study's shell kind: 'shell_plate' | 'shell_cylinder' (parametric), 'shell_cad' (CAD mid-surface) or null. */
export function useShellShape() {
  const nodes = useDesignStore((s) => s.graphData.nodes);
  return useMemo(() => {
    const g = nodes.find((n) => n.data?.node_type === 'GEOMETRY');
    const p = g?.data?.properties || {};
    if (p.geometry_id && p.shell_face_ids !== undefined) return 'shell_cad';
    return SHELL_SHAPES.includes(p.shape) ? p.shape : null;
  }, [nodes]);
}

function EdgeSelect({ shape, value, onChange, label, def, allowAll }) {
  return (
    <FormControl size="small" fullWidth>
      <InputLabel sx={{ color: '#888' }}>{label}</InputLabel>
      <Select value={value || def} label={label} sx={{ color: '#fff' }} inputProps={{ 'aria-label': label }}
        onChange={(e) => onChange(e.target.value === 'all' ? undefined : e.target.value)}>
        {allowAll && <MenuItem value="all">Toda la lámina</MenuItem>}
        {SHELL_EDGES[shape].map(([k, lbl]) => <MenuItem key={k} value={k}>{k} · {lbl}</MenuItem>)}
      </Select>
    </FormControl>
  );
}

/** BC on a shell study: support kind + edge. */
export function ShellSupportFields({ props, setProp, shape }) {
  const def = props.bc_type === 'pinned' ? 'hinged' : 'clamped';
  return (
    <Box data-testid="shell-support" sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <FormControl size="small" fullWidth>
        <InputLabel sx={{ color: '#888' }}>Apoyo de lámina</InputLabel>
        <Select value={props.shell_support || def} label="Apoyo de lámina" sx={{ color: '#fff' }}
          inputProps={{ 'aria-label': 'Apoyo de lámina' }}
          onChange={(e) => setProp('shell_support', e.target.value)}>
          {SHELL_SUPPORTS.map(([k, lbl]) => <MenuItem key={k} value={k}>{lbl}</MenuItem>)}
        </Select>
      </FormControl>
      {SHELL_EDGES[shape] ? (
        <EdgeSelect shape={shape} value={props.face_set} def="x0" label="Borde"
          onChange={(v) => setProp('face_set', v)} />
      ) : (
        <Typography sx={{ color: '#777', fontSize: 11 }}>Caras CAD: las caras laterales de la pared (sus bordes).</Typography>
      )}
    </Box>
  );
}

/** LOAD on a shell study: force on an edge or at a point; pressure on the whole shell. */
export function ShellLoadFields({ props, setProp, shape }) {
  const lt = props.load_type || 'force';
  if (lt === 'pressure') {
    return (
      <Typography data-testid="shell-load" sx={{ color: '#777', fontSize: 11 }}>
        Presión normal sobre toda la lámina (positiva en contra de la normal: −z en la placa, hacia el eje en el
        cilindro).
      </Typography>
    );
  }
  if (lt !== 'force') return null;
  return (
    <Box data-testid="shell-load" sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <FormControlLabel sx={{ color: '#ccc', '& .MuiTypography-root': { fontSize: 12 } }}
        control={<Switch size="small" checked={!!props.at_point}
          onChange={(e) => setProp('at_point', e.target.checked || undefined)} />}
        label="Fuerza puntual (nodo más cercano)" />
      {props.at_point ? (
        <Box sx={{ display: 'flex', gap: 1 }}>
          {['x', 'y', 'z'].map((k) => <Num key={k} k={k} label={`${k} [mm]`} props={props} setProp={setProp} />)}
        </Box>
      ) : !SHELL_EDGES[shape] ? null : (
        <EdgeSelect shape={shape} value={props.face_set} def="x1" label="Borde cargado (fuerza total repartida)"
          onChange={(v) => setProp('face_set', v)} />
      )}
    </Box>
  );
}

/** GEOMETRY with CAD: model a thin-walled solid as a shell (mid-surface of the faces of one side of the wall). The
 *  other solids of an assembly stay tetrahedral and are coupled to the shell edges that touch them. */
export function CadShellFields({ props, setProp, FaceSelector }) {
  const on = props.shell_face_ids !== undefined;
  return (
    <Box data-testid="cad-shell" sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <FormControlLabel sx={{ color: '#ccc', '& .MuiTypography-root': { fontSize: 12 } }}
        control={<Switch size="small" checked={on}
          onChange={(e) => setProp('shell_face_ids', e.target.checked ? [] : undefined)} />}
        label="Modelar como lámina (superficie media)" />
      {on && (
        <>
          <Typography sx={{ color: '#888', fontSize: 11 }}>
            Caras de un lado de cada pared (la lámina se coloca a medio espesor de cada pared; nervios, esquinas y
            uniones en T se unen solos; los demás sólidos se mallan con tetraedros y se acoplan a sus bordes):
          </Typography>
          <FaceSelector entityIds={props.shell_face_ids} onChange={(ids) => setProp('shell_face_ids', ids)} required />
          <Box sx={{ display: 'flex', gap: 1 }}>
            <Num k="thickness_mm" label="Espesor t [mm] (vacío = medido)" props={props} setProp={setProp} />
            <ShellElementSelect props={props} setProp={setProp} />
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Apoyos y cargas de borde: sobre las caras laterales de la pared; presión: sobre las caras elegidas.
          </Typography>
        </>
      )}
    </Box>
  );
}
