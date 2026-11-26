/**
 * Assemblies (fem/connectors.py, fem/contact.py): CONNECTOR nodes (tie between solids, contact with separation and
 * Coulomb friction, spring, bolt, point mass) and the remote BC / LOAD fields
 * (reference point coupled to faces). Every side is a set of CAD faces (`entity_ids`, side B `entity_ids_b`, tie
 * slave `slave_entity_ids`) or, on the parametric beam / inline meshes, face-set names (`face_set`, `face_set_b`,
 * `slave_face_set`). Couplings: rigid (RBE2) or distributing (RBE3); reference point in mm, empty = face centroid.
 */
import React from 'react';
import {
  Box, Button, FormControl, FormControlLabel, IconButton, InputLabel, MenuItem, Select, Switch, TextField, Typography,
} from '@mui/material';
import { Add, Close } from '@mui/icons-material';
import FaceSelector from './FaceSelector';

const tf = {
  size: 'small', inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } },
};
const num = (v) => (v === '' || v == null ? null : Number(v));

export const CONNECTOR_TYPES = [
  ['tie', 'Tie (unión pegada entre sólidos)'],
  ['contact', 'Contacto (separación + rozamiento)'],
  ['spring', 'Muelle (6 rigideces)'],
  ['bolt', 'Tornillo (viga + pretensado)'],
  ['solid_bolt', 'Tornillo sólido mallado (sección de pretensado)'],
  ['spot_weld', 'Soldadura por puntos'],
  ['seam_weld', 'Cordón de soldadura'],
  ['adhesive', 'Adhesivo (capa elástica)'],
  ['mass', 'Masa puntual (motor, equipo)'],
];
const JOINTS = ['solid_bolt', 'spot_weld', 'seam_weld', 'adhesive'];
export const REMOTE_BCS = ['remote_displacement'];
export const REMOTE_LOADS = ['remote_force'];

function NumField({ props, setProp, k, label, def }) {
  return (
    <TextField {...tf} type="number" sx={{ flex: 1 }} label={label} value={props[k] ?? def ?? ''}
      inputProps={{ ...tf.inputProps, 'aria-label': label }}
      onChange={(e) => setProp(k, num(e.target.value))} />
  );
}

function FaceSetInput({ value, onChange, label, placeholder }) {
  const v = Array.isArray(value) ? value.join(', ') : value || '';
  return (
    <TextField {...tf} fullWidth label={label} value={v} placeholder={placeholder || 'tip (fixed, tip, y0, y1, z0, z1)'}
      inputProps={{ ...tf.inputProps, 'aria-label': label }}
      onChange={(e) => {
        const names = e.target.value.split(',').map((s) => s.trim()).filter(Boolean);
        onChange(names.length ? names : null);
      }} />
  );
}

/** One side of a connection: CAD faces or face-set names. */
function Side({ props, setProp, cad, idsKey, setKey, title, placeholder }) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.5 }}>
      <Typography sx={{ color: '#aaa', fontSize: 11, fontWeight: 600 }}>{title}</Typography>
      {cad
        ? <FaceSelector entityIds={props[idsKey]} onChange={(ids) => setProp(idsKey, ids)} required />
        : <FaceSetInput label={`Caras: ${title.toLowerCase()}`} value={props[setKey]} placeholder={placeholder}
          onChange={(v) => setProp(setKey, v)} />}
    </Box>
  );
}

function CouplingSelect({ props, setProp, def }) {
  return (
    <FormControl size="small" fullWidth>
      <InputLabel sx={{ color: '#888' }}>Acoplamiento</InputLabel>
      <Select value={props.coupling || def} label="Acoplamiento" sx={{ color: '#fff', fontSize: 12 }}
        onChange={(e) => setProp('coupling', e.target.value)}>
        <MenuItem value="rigid">Rígido (RBE2: las caras se mueven como sólido rígido)</MenuItem>
        <MenuItem value="distributing">Distribuido (RBE3: reparte la carga, no rigidiza)</MenuItem>
      </Select>
    </FormControl>
  );
}

function PointFields({ props, setProp, prefix = '', title = 'Punto de referencia [mm] (vacío = centroide)' }) {
  return (
    <Box>
      <Typography sx={{ color: '#888', fontSize: 11, mb: 0.5 }}>{title}</Typography>
      <Box sx={{ display: 'flex', gap: 0.5 }}>
        {['x', 'y', 'z'].map((c) => (
          <NumField key={c} props={props} setProp={setProp} k={`${prefix}point_${c}`} label={`${prefix ? 'B ' : ''}${c}`} />
        ))}
      </Box>
    </Box>
  );
}

/** List of points [{x, y, z}] in mm (spot welds, seam path). */
export function PointList({ props, setProp, k, title, min = 1 }) {
  const pts = props[k] || [];
  const set = (i, c, v) => setProp(k, pts.map((p, j) => (j === i ? { ...p, [c]: num(v) } : p)));
  return (
    <Box data-testid={`points-${k}`}>
      <Typography sx={{ color: '#888', fontSize: 11, mb: 0.5 }}>{title}</Typography>
      {pts.map((p, i) => (
        <Box key={i} sx={{ display: 'flex', gap: 0.5, mb: 0.5, alignItems: 'center' }}>
          {['x', 'y', 'z'].map((c) => (
            <TextField key={c} {...tf} type="number" sx={{ flex: 1 }} label={`${c}${i + 1}`} value={p[c] ?? ''}
              inputProps={{ ...tf.inputProps, 'aria-label': `${k} ${i + 1} ${c}` }}
              onChange={(e) => set(i, c, e.target.value)} />
          ))}
          <IconButton size="small" aria-label={`quitar punto ${i + 1}`} disabled={pts.length <= min}
            onClick={() => setProp(k, pts.filter((_, j) => j !== i))}><Close sx={{ fontSize: 14 }} /></IconButton>
        </Box>
      ))}
      <Button size="small" startIcon={<Add />} onClick={() => setProp(k, [...pts, { x: null, y: null, z: null }])}>
        Punto
      </Button>
    </Box>
  );
}

function JointFields({ kind, props, setProp, cad }) {
  if (kind === 'solid_bolt') {
    return (
      <>
        <Side props={props} setProp={setProp} cad={cad} idsKey="entity_ids" setKey="face_set"
          title="Vástago (cara cilíndrica del tornillo mallado)" placeholder="S16" />
        <PointFields props={props} setProp={setProp}
          title="Posición de la sección de pretensado [mm] (vacío = mitad del vástago)" />
        <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
          <NumField props={props} setProp={setProp} k="preload" label="Pretensado" />
          <Select size="small" value={props.preload_unit || 'kN'} sx={{ color: '#fff', fontSize: 12, minWidth: 72 }}
            onChange={(e) => setProp('preload_unit', e.target.value)}>
            {['N', 'kN'].map((u) => <MenuItem key={u} value={u}>{u}</MenuItem>)}
          </Select>
        </Box>
        <Typography sx={{ color: '#777', fontSize: 11 }}>
          El tornillo es un sólido de la malla (cabeza, vástago, tuerca). Se corta por un plano normal al eje y las dos
          mitades se acortan hasta que la fuerza en la sección es el pretensado; después la longitud queda bloqueada
          y actúan las cargas. Une cabeza y tuerca a las piezas con un tie o un contacto.
        </Typography>
      </>
    );
  }
  return (
    <>
      <Side props={props} setProp={setProp} cad={cad} idsKey="entity_ids" setKey="face_set"
        title="Pieza A (sus caras siguen a B)" placeholder="B_z0" />
      <Side props={props} setProp={setProp} cad={cad} idsKey="entity_ids_b" setKey="face_set_b" title="Pieza B"
        placeholder="A_z1" />
      {kind === 'spot_weld' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <NumField props={props} setProp={setProp} k="diameter_mm" label="Diámetro de pepita [mm]" />
            <NumField props={props} setProp={setProp} k="tolerance_mm" label="Tolerancia [mm] (vacío = auto)" />
          </Box>
          <PointList props={props} setProp={setProp} k="weld_points" title="Puntos de soldadura [mm]" />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Cada punto une las caras de A que caen dentro de la pepita (Ø) con B mediante un tie mortar. Resultado:
            fuerza normal (+ = arranque) y cortante por punto. Las caras deben tocarse (sólidos apilados).
          </Typography>
        </>
      )}
      {kind === 'seam_weld' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <NumField props={props} setProp={setProp} k="width_mm" label="Ancho del cordón [mm]" />
            <NumField props={props} setProp={setProp} k="tolerance_mm" label="Tolerancia [mm] (vacío = auto)" />
          </Box>
          <PointList props={props} setProp={setProp} k="path_points" title="Recorrido del cordón [mm] (≥ 2 puntos)" min={2} />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Une la franja de A a menos de medio ancho del recorrido. Resultado: fuerza total y carga por unidad de
            longitud a lo largo del cordón.
          </Typography>
        </>
      )}
      {kind === 'adhesive' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <NumField props={props} setProp={setProp} k="thickness_mm" label="Espesor [mm]" />
            <NumField props={props} setProp={setProp} k="E_GPa" label="E [GPa]" />
            <NumField props={props} setProp={setProp} k="nu" label="ν" def={0.35} />
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Capa delgada de rigidez normal E/t y tangencial G/t entre las caras (pueden tocarse o estar separadas el
            espesor). Resultados: tensión de pelado y cortante en la capa (campos adh_sn, adh_tau).
          </Typography>
        </>
      )}
    </>
  );
}

const DOF_LABELS = ['UX', 'UY', 'UZ', 'RX', 'RY', 'RZ'];
const DOF_KEYS = ['ux_mm', 'uy_mm', 'uz_mm', 'rx_deg', 'ry_deg', 'rz_deg'];

/** BC «Desplazamiento remoto»: prescribed u [mm] / rotation [°] of a reference point coupled to faces. */
export function RemoteBCFields({ props, setProp, cad }) {
  const dofs = props.remote_dofs ?? [0, 1, 2, 3, 4, 5];
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      {!cad && <FaceSetInput label="Conjunto de caras (viga de prueba)" value={props.face_set}
        onChange={(v) => setProp('face_set', v)} />}
      <CouplingSelect props={props} setProp={setProp} def="rigid" />
      <PointFields props={props} setProp={setProp} />
      <Typography sx={{ color: '#888', fontSize: 11 }}>Grados de libertad impuestos del punto (u en mm, giro en °):</Typography>
      <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 0.5 }}>
        {DOF_LABELS.map((lbl, i) => {
          const on = dofs.includes(i);
          return (
            <Box key={lbl} sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
              <Box role="checkbox" aria-checked={on} aria-label={lbl}
                onClick={() => setProp('remote_dofs', on ? dofs.filter((d) => d !== i) : [...dofs, i].sort())}
                sx={{ px: 0.75, py: 0.25, cursor: 'pointer', borderRadius: 0.5, fontSize: 11, fontWeight: on ? 700 : 400,
                  border: `1px solid ${on ? '#4caf50' : '#555'}`, bgcolor: on ? '#1b5e20' : '#222',
                  color: on ? '#81c784' : '#888' }}>
                {lbl}
              </Box>
              {on && <NumField props={props} setProp={setProp} k={DOF_KEYS[i]} label={i < 3 ? 'mm' : '°'} def={0} />}
            </Box>
          );
        })}
      </Box>
      <Typography sx={{ color: '#777', fontSize: 11 }}>
        Rígido: las caras giran como un sólido (rigidiza). Distribuido: solo impone el movimiento medio; con giros
        impuestos necesita caras que no estén en una recta.
      </Typography>
    </Box>
  );
}

/** LOAD «Carga remota»: force (magnitude, unit and direction from the LOAD fields) + moment at a reference point. */
export function RemoteLoadFields({ props, setProp, cad }) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      {!cad && <FaceSetInput label="Conjunto de caras (viga de prueba)" value={props.face_set}
        onChange={(v) => setProp('face_set', v)} />}
      <CouplingSelect props={props} setProp={setProp} def="distributing" />
      <PointFields props={props} setProp={setProp} />
      <Box sx={{ display: 'flex', gap: 0.5 }}>
        {['x', 'y', 'z'].map((c) => (
          <NumField key={c} props={props} setProp={setProp} k={`moment_${c}`} label={`M${c} [N·m]`} />
        ))}
      </Box>
      <Typography sx={{ color: '#777', fontSize: 11 }}>
        La fuerza (arriba) y el momento actúan en el punto de referencia; una fuerza fuera del centroide añade su
        momento. Distribuido (por defecto) reparte la carga sin rigidizar las caras.
      </Typography>
    </Box>
  );
}

/** CONNECTOR node: tie, contact, spring, bolt or point mass. */
export default function ConnectorFields({ props, setProp, cad }) {
  const kind = props.connector_type || 'tie';
  const mode = props.tie_mode || 'auto';
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <FormControl size="small" fullWidth>
        <InputLabel sx={{ color: '#888' }}>Tipo de unión</InputLabel>
        <Select value={kind} label="Tipo de unión" sx={{ color: '#fff' }}
          onChange={(e) => setProp('connector_type', e.target.value)}>
          {CONNECTOR_TYPES.map(([k, l]) => <MenuItem key={k} value={k}>{l}</MenuItem>)}
        </Select>
      </FormControl>

      {(kind === 'tie' || kind === 'contact') && (
        <>
          <FormControl size="small" fullWidth>
            <InputLabel sx={{ color: '#888' }}>Caras</InputLabel>
            <Select value={mode} label="Caras" sx={{ color: '#fff', fontSize: 12 }}
              onChange={(e) => setProp('tie_mode', e.target.value)}>
              <MenuItem value="auto">Automático: todas las caras en contacto entre sólidos</MenuItem>
              <MenuItem value="faces">Elegir caras maestra y esclava</MenuItem>
            </Select>
          </FormControl>
          {mode === 'auto' && props.pairs?.length > 0 && (
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }} data-testid="connector-pairs">
              <Typography sx={{ color: '#90caf9', fontSize: 11 }}>
                Solo {props.pairs.length} pareja{props.pairs.length > 1 ? 's' : ''} de cuerpos elegida
                {props.pairs.length > 1 ? 's' : ''} en la revisión del ensamblaje
              </Typography>
              <Button size="small" onClick={() => setProp('pairs', null)}>Todas</Button>
            </Box>
          )}
          {mode === 'faces' && (
            <>
              <Side props={props} setProp={setProp} cad={cad} idsKey="entity_ids" setKey="face_set" title="Maestra"
                placeholder="A_x1" />
              <Side props={props} setProp={setProp} cad={cad} idsKey="slave_entity_ids" setKey="slave_face_set"
                title="Esclava" placeholder="B_x0" />
            </>
          )}
          {kind === 'tie' ? (
            <>
              <Box sx={{ display: 'flex', gap: 0.5 }}>
                <NumField props={props} setProp={setProp} k="tolerance_mm" label="Tolerancia [mm] (vacío = automática)" />
              </Box>
              <Typography sx={{ color: '#777', fontSize: 11 }}>
                Une sólidos mallados por separado (mallas no coincidentes) con un acoplamiento mortar: transmite fuerzas y
                momentos como si fueran una pieza. Esclava = la cara de malla más fina (en automático, la de más nodos).
              </Typography>
            </>
          ) : (
            <>
              <Box sx={{ display: 'flex', gap: 0.5 }}>
                <NumField props={props} setProp={setProp} k="friction" label="Rozamiento μ" def={0} />
                <NumField props={props} setProp={setProp} k="search_mm" label="Búsqueda [mm] (vacío = auto)" />
                <NumField props={props} setProp={setProp} k="load_steps" label="Pasos de carga" def={1} />
              </Box>
              <Typography sx={{ color: '#777', fontSize: 11 }}>
                Las caras pueden separarse (sin tracción) y deslizar con rozamiento de Coulomb (μ = 0: sin rozamiento);
                no penetran. Mortar dual entre mallas no coincidentes, pequeños desplazamientos. Un cuerpo sujeto solo
                por el contacto necesita rozamiento o carga por desplazamiento. Con tornillos pretensados, el
                pretensado se aplica primero y luego las cargas.
              </Typography>
            </>
          )}
        </>
      )}

      {JOINTS.includes(kind) && <JointFields kind={kind} props={props} setProp={setProp} cad={cad} />}

      {kind !== 'tie' && kind !== 'contact' && !JOINTS.includes(kind) && (
        <>
          <Side props={props} setProp={setProp} cad={cad} idsKey="entity_ids" setKey="face_set"
            title={kind === 'bolt' ? 'Lado A (cabeza)' : kind === 'mass' ? 'Caras de anclaje' : 'Lado A'} />
          {kind === 'spring' && (
            <FormControlLabel sx={{ color: '#ccc', '& .MuiTypography-root': { fontSize: 12 } }}
              control={<Switch size="small" checked={!!props.to_ground}
                onChange={(e) => setProp('to_ground', e.target.checked || null)} />}
              label="A tierra (lado B fijo)" />
          )}
          {!(kind === 'spring' && props.to_ground) && kind !== 'mass' && (
            <Side props={props} setProp={setProp} cad={cad} idsKey="entity_ids_b" setKey="face_set_b"
              title={kind === 'bolt' ? 'Lado B (tuerca)' : 'Lado B'} />
          )}
          <CouplingSelect props={props} setProp={setProp} def="rigid" />
          <PointFields props={props} setProp={setProp}
            title={kind === 'mass' ? 'Centro de gravedad [mm] (vacío = centroide de las caras)' : 'Punto A [mm] (vacío = centroide)'} />
          {!(kind === 'spring' && props.to_ground) && kind !== 'mass' && (
            <PointFields props={props} setProp={setProp} prefix="b_" title="Punto B [mm] (vacío = centroide)" />
          )}
        </>
      )}

      {kind === 'spring' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            {['kx', 'ky', 'kz'].map((k) => <NumField key={k} props={props} setProp={setProp} k={k} label={k} />)}
            <Select size="small" value={props.k_unit || 'N/mm'} sx={{ color: '#fff', fontSize: 12, minWidth: 80 }}
              onChange={(e) => setProp('k_unit', e.target.value)}>
              {['N/mm', 'kN/mm', 'N/m'].map((u) => <MenuItem key={u} value={u}>{u}</MenuItem>)}
            </Select>
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            {['krx', 'kry', 'krz'].map((k) => (
              <NumField key={k} props={props} setProp={setProp} k={k} label={`${k} [N·m/rad]`} />
            ))}
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Rigideces en ejes globales entre los dos puntos (o del punto A a tierra). Vacío = 0 (libre).
          </Typography>
        </>
      )}

      {kind === 'mass' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <NumField props={props} setProp={setProp} k="mass_kg" label="Masa [kg]" />
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            {['Ixx', 'Iyy', 'Izz'].map((k) => (
              <NumField key={k} props={props} setProp={setProp} k={k} label={`${k} [kg·m²]`} />
            ))}
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Masa concentrada en el punto (centro de gravedad del equipo) unida a las caras por el acoplamiento:
            entra en la dinámica (modal, armónico, transitorio) y en el peso con gravedad. Inercias en ejes
            globales respecto al punto; vacío = 0.
          </Typography>
        </>
      )}

      {kind === 'bolt' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <NumField props={props} setProp={setProp} k="diameter_mm" label="Diámetro [mm]" />
            <NumField props={props} setProp={setProp} k="E_GPa" label="E [GPa] (vacío = material)" />
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <NumField props={props} setProp={setProp} k="washer_d_mm" label="Arandela Ø [mm] (vacío = caras enteras)" />
            <Select size="small" value={props.washer_side || 'both'} sx={{ color: '#fff', fontSize: 12, minWidth: 110 }}
              onChange={(e) => setProp('washer_side', e.target.value)} inputProps={{ 'aria-label': 'arandela en' }}>
              <MenuItem value="both">A y B</MenuItem>
              <MenuItem value="a">Solo A</MenuItem>
              <MenuItem value="b">Solo B</MenuItem>
            </Select>
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <NumField props={props} setProp={setProp} k="preload" label="Pretensado" />
            <Select size="small" value={props.preload_unit || 'kN'} sx={{ color: '#fff', fontSize: 12, minWidth: 72 }}
              onChange={(e) => setProp('preload_unit', e.target.value)}>
              {['N', 'kN'].map((u) => <MenuItem key={u} value={u}>{u}</MenuItem>)}
            </Select>
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Viga de Timoshenko de sección circular entre cabeza y tuerca. El pretensado es la fuerza axial del
            tornillo con la unión montada (las cargas exteriores la cambian según la rigidez de la unión). Con
            arandela, el acoplamiento solo toma las caras a menos de su radio del punto (asiento de cabeza / tuerca).
          </Typography>
        </>
      )}
    </Box>
  );
}
