/**
 * NodePanel — right-side property panel for the selected design node.
 * Shows type-specific form fields and updates node via API.
 */
import React, { useState, useEffect, useMemo } from 'react';
import {
  Box, Typography, TextField, Select, MenuItem, FormControl, InputLabel,
  Divider, IconButton, Chip, Button, Slider, Tooltip, Alert,
} from '@mui/material';
import { errorText, getInputSchema, loadInputSchema, validateNode } from '../../utils/inputRules';
import { Close, Delete, LibraryBooks } from '@mui/icons-material';
import MaterialEditor from '../Material/MaterialEditor';
import useDesignStore, { useStudy } from '../../stores/designStore';
import { NODE_COLORS } from './GraphEditor';
import FaceSelector, { useStudyGeometryId } from './FaceSelector';
import CadGeometryFields from './CadGeometryFields';
import MorphFields from './MorphFields';
import ConnectorFields, { RemoteBCFields, RemoteLoadFields } from './ConnectorFields';
import AnalysisFields from './AnalysisFields';
import AssemblyReviewDialog from './AssemblyReviewDialog';
import TargetFields from './TargetFields';
import RequirementFields from './RequirementFields';
import PlasticityFields from './PlasticityFields';
import OrthotropicFields from './OrthotropicFields';
import HyperelasticFields from './HyperelasticFields';
import ViscoelasticFields from './ViscoelasticFields';
import PiezoFields from './PiezoFields';
import FluidFields, { InletRampField, InletTurbulenceFields } from './FluidFields';
import MagneticFields, { CoilFields } from './MagneticFields';
import TransportFields, {
  ConcentrationBCFields, FluidRunPicker, SpeciesLoadFields, SpeciesRow, SPECIES_LOADS,
} from './TransportFields';
import DarcyFields, { HeadBCFields, DarcyLoadFields, DARCY_LOADS } from './DarcyFields';
import ShallowWaterFields, { OutfallLoadFields, SWBCFields, WindLoadFields, SW_BCS } from './ShallowWaterFields';
import { ShellGeometryFields, ShellLoadFields, ShellSupportFields, useShellShape } from './ShellFields';
import { FrameGeometryFields, FrameLoadFields, FrameSupportFields, useFrame } from './FrameFields';

// [model_type, label, implemented]; the not-yet-implemented ones are shown disabled.
export const MATERIAL_TYPES = [
  ['linear_elastic_isotropic', 'Elástico lineal isótropo', true],
  ['linear_elastic_orthotropic', 'Elástico lineal ortótropo', true],
  ['elastoplastic_vonmises', 'Elastoplástico von Mises (J2)', true],
  ['thermoelastic', 'Termoelástico isótropo (α)', true],
  ['fourier_isotropic', 'Solo térmico (Fourier isótropo)', true],
  ['hyperelastic_neohookean', 'Hiperelástico Neo-Hookean', true],
  ['viscoelastic_maxwell', 'Viscoelástico Maxwell (Prony)', true],
  ['piezoelectric', 'Piezoeléctrico (6mm, u + φ)', true],
  ['thermopiezoelectric', 'Termo-piezoeléctrico (α, piroeléctrico p3)', true],
  ['newtonian_fluid', 'Fluido newtoniano (Stokes)', true],
  ['linear_magnetic', 'Magnético (μr, imán Br, saturación B-H)', true],
  ['scalar_transport', 'Transporte de contaminantes (advección–difusión–reacción)', true],
  ['porous_medium', 'Medio poroso (Darcy, agua subterránea)', true],
  ['shallow_water', 'Agua (aguas someras 2D: marea, ríos, viento)', true],
];

// FASE 2: solids have translational DOFs only; symmetry needs planar axis-aligned faces.
const BC_TYPES = [
  ['fixed', 'Empotrado (UX, UY, UZ)'], ['pinned', 'Articulado (UX, UY, UZ)'],
  ['roller_x', 'Rodillo: UX = 0'], ['roller_y', 'Rodillo: UY = 0'], ['roller_z', 'Rodillo: UZ = 0'],
  ['symmetry', 'Simetría (normal = 0)'],
  ['remote_displacement', 'Desplazamiento / giro remoto (punto de referencia)'],
  ['temperature', 'Temperatura impuesta (térmico)'],
  ['voltage', 'Potencial eléctrico / electrodo (piezo)'],
  ['velocity', 'Velocidad impuesta / entrada (fluido)'],
  ['magnetic_potential', 'Potencial magnético / polo (magnético)'],
  ['coil', 'Bobina N·I (magnético)'],
  ['concentration', 'Concentración impuesta (transporte)'],
  ['hydraulic_head', 'Carga hidráulica impuesta (Darcy)'],
  ['tide', 'Marea (aguas someras 2D)'], ['river_inflow', 'Caudal de río (aguas someras 2D)'],
  ['open_boundary', 'Mar abierto: salida libre / nivel (aguas someras 2D)'],
  ['coast', 'Costa / pared (aguas someras 2D)'],
];
const BC_DEFAULT_DOFS = { fixed: [0, 1, 2], pinned: [0, 1, 2], roller_x: [0], roller_y: [1], roller_z: [2] };
const LOAD_TYPES = [
  ['force', 'Fuerza total sobre caras'], ['pressure', 'Presión normal'], ['gravity', 'Gravedad (peso propio)'],
  ['remote_force', 'Carga remota: fuerza + momento en un punto'],
  ['line_load', 'Carga lineal en barras (pórtico)'],
  ['heat_flux', 'Flujo de calor (térmico)'], ['convection', 'Convección (térmico)'],
  ['heat_source', 'Fuente de calor interna (térmico)'],
  ['surface_charge', 'Carga eléctrica superficial (piezo)'],
  ['magnetic_flux', 'Flujo magnético normal Bn (magnético)'],
  ['point_source', 'Vertido puntual (transporte)'], ['species_flux', 'Flujo de especie en caras (transporte)'],
  ['exchange', 'Intercambio con el exterior (transporte)'], ['species_source', 'Fuente de especie en volumen (transporte)'],
  ['well', 'Pozo de bombeo / inyección (Darcy)'], ['recharge', 'Recarga por infiltración (Darcy)'],
  ['leakage', 'Goteo río / acuitardo (Darcy)'],
  ['wind', 'Viento (aguas someras 2D)'], ['outfall', 'Vertido / emisario (aguas someras 2D)'],
  ['torque', 'Par (próximamente)'],
];
const LOAD_UNITS = {
  force: ['N', 'kN', 'MN', 'lbf'], remote_force: ['N', 'kN', 'MN', 'lbf'], line_load: ['N/m', 'kN/m', 'N/mm'], pressure: ['Pa', 'kPa', 'MPa', 'GPa', 'psi', 'bar'], gravity: ['m/s²', 'g'],
  heat_flux: ['W/m²', 'kW/m²'], convection: ['W/m²·K'], heat_source: ['W/m³', 'kW/m³', 'MW/m³'],
  surface_charge: ['C/m²', 'mC/m²', 'µC/m²'], magnetic_flux: ['T', 'mT'],
  point_source: [''], species_flux: [''], exchange: [''], species_source: [''],
  well: [''], recharge: [''], leakage: [''], wind: [''], outfall: ['m3/s'],
};
const THERMAL_LOADS = ['heat_flux', 'convection', 'heat_source'];
// face-based scalar loads of the field physics (same panel as the thermal ones)
const FIELD_LOADS = [...THERMAL_LOADS, 'surface_charge', 'magnetic_flux'];
// BCs that prescribe a scalar field on faces instead of displacements: [property, label, default face set]
export const SCALAR_BC = {
  temperature: ['temperature', 'Temperatura [°C]', 'fixed'],
  voltage: ['voltage', 'Potencial [V]', 'z0'],
  magnetic_potential: ['magnetic_potential', 'Potencial magnético ψ [A·vuelta]', 'fixed'],
};
// FASE 2 multiphysics: conductivity for thermal studies, α and T_ref for thermal stresses
const THERMAL_MATERIAL = [['k', 'Conductividad k [W/m·K]', 'ej: 50'], ['alpha', 'Dilatación α [1/K]', 'ej: 1.2e-5'],
  ['T_ref', 'T de referencia (sin tensión) [°C]', '20']];

export default function NodePanel({ node, graphId, onClose }) {
  const { updateNode, deleteNode } = useStudy('updateNode', 'deleteNode');
  const [label, setLabel] = useState(node.data.label || '');
  const [props, setProps] = useState(node.data.properties || {});
  const [level, setLevel] = useState(node.data.level || 0);
  const [dirty, setDirty] = useState(false);
  const [matEditor, setMatEditor] = useState(false);
  const [assembly, setAssembly] = useState(false);
  const activeGraphId = useDesignStore((s) => s.activeGraphId);

  const nodeType = node.data.node_type;
  const color = NODE_COLORS[nodeType] || '#888';
  const studyGeometryId = useStudyGeometryId();
  const shellShape = useShellShape();
  const frame = useFrame();
  // FASE 11.15: the node input schema (types, ranges, units, required, cross rules) evaluated as you type
  const [schema, setSchema] = useState(getInputSchema);
  const [serverErrors, setServerErrors] = useState(null);
  useEffect(() => {
    if (!schema) loadInputSchema().then(s => { if (s) setSchema(s); });
  }, [schema]);
  const fieldErrors = useMemo(() => (schema ? validateNode(schema, nodeType, props, 'save') : []),
    [schema, nodeType, props]);
  const missing = useMemo(() => (schema ? validateNode(schema, nodeType, props, 'complete')
    .filter(e => e.message === 'es obligatorio') : []), [schema, nodeType, props]);

  // Reset when selection changes
  useEffect(() => {
    setLabel(node.data.label || '');
    setProps(node.data.properties || {});
    setLevel(node.data.level || 0);
    setDirty(false);
    setServerErrors(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset the form only when another node is selected, not on every edit
  }, [node.id]);

  const setProp = (key, value) => {
    setProps(p => ({ ...p, [key]: value }));
    setDirty(true);
    setServerErrors(null);
  };

  const handleSave = async () => {
    const updates = { label, level, properties: props };
    if (nodeType === 'GEOMETRY' && props.tier != null) {
      updates.tier = props.tier;
    }
    const r = await updateNode(node.id, updates);
    if (r && r.ok === false) {
      setServerErrors(r.fields?.length ? r.fields : [{ key: '', label: '', message: r.error }]);
      return;                                     // keep the edits: nothing was saved
    }
    setDirty(false);
  };

  const handleDelete = () => {
    deleteNode(node.id);
    onClose();
  };

  return (
    <Box
      sx={{
        position: 'absolute', top: 0, right: 0, bottom: 0,
        width: 280,
        bgcolor: '#1a1a1a',
        borderLeft: `2px solid ${color}`,
        zIndex: 20,
        overflow: 'auto',
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      {/* Header */}
      <Box sx={{ display: 'flex', alignItems: 'center', px: 1.5, py: 1,
                 borderBottom: '1px solid #333', bgcolor: `${color}18` }}>
        <Chip label={nodeType} size="small"
              sx={{ bgcolor: color, color: '#000', fontWeight: 700, fontSize: 10, mr: 1 }} />
        <Typography variant="subtitle2" sx={{ color: '#fff', flex: 1, fontSize: 13 }}>
          Propiedades
        </Typography>
        <Tooltip title="Eliminar nodo (Delete)">
          <IconButton size="small" onClick={handleDelete} sx={{ color: '#f44336', mr: 0.5 }}>
            <Delete fontSize="small" />
          </IconButton>
        </Tooltip>
        <IconButton size="small" onClick={onClose} sx={{ color: '#888' }}>
          <Close fontSize="small" />
        </IconButton>
      </Box>

      <Box sx={{ p: 1.5, flex: 1, display: 'flex', flexDirection: 'column', gap: 1.5 }}>

        {/* Label */}
        <TextField
          label="Etiqueta"
          value={label}
          onChange={e => { setLabel(e.target.value); setDirty(true); }}
          size="small"
          fullWidth
          inputProps={{ style: { color: '#fff' } }}
          InputLabelProps={{ style: { color: '#888' } }}
          sx={{ '& .MuiOutlinedInput-root': { borderColor: color } }}
        />

        {/* Level */}
        <Box>
          <Typography variant="caption" sx={{ color: '#888' }}>
            Nivel de abstracción: {['Sistema', 'Subsistema', 'Componente', 'Feature'][level]}
          </Typography>
          <Slider
            value={level}
            min={0} max={3} step={1} marks
            onChange={(_, v) => { setLevel(v); setDirty(true); }}
            sx={{ color, mt: 0.5 }}
          />
        </Box>

        <Divider sx={{ borderColor: '#333' }} />

        {/* Type-specific fields */}
        {nodeType === 'CONCEPT' && (
          <TextField
            label="Descripción"
            multiline rows={3}
            value={props.description || ''}
            onChange={e => setProp('description', e.target.value)}
            size="small" fullWidth
            inputProps={{ style: { color: '#fff' } }}
            InputLabelProps={{ style: { color: '#888' } }}
          />
        )}

        {nodeType === 'GEOMETRY' && (
          <>
            <CadGeometryFields props={props} setProp={setProp} />
            <Divider sx={{ borderColor: '#333' }} />
            {!props.geometry_id && !props.mesh_id && (
              <ParametricShapeFields props={props} setProp={setProp} graphId={activeGraphId || graphId} />
            )}
            {props.shape !== 'domain_2d' && (props.geometry_id || props.shape === 'beam') && (
              <MorphFields props={props} setProp={setProp} cad={!!props.geometry_id} />
            )}
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Tipo de representación</InputLabel>
              <Select
                value={props.sdf_func || 'custom'}
                onChange={e => setProp('sdf_func', e.target.value)}
                label="Tipo de representación"
                sx={{ color: '#fff' }}
              >
                {['custom', 'sphere', 'box', 'cylinder', 'torus'].map(t => (
                  <MenuItem key={t} value={t}>{t}</MenuItem>
                ))}
              </Select>
            </FormControl>
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Tier (límite de modelo)</InputLabel>
              <Select
                value={props.tier ?? 1}
                onChange={e => setProp('tier', e.target.value)}
                label="Tier"
                sx={{ color: '#fff' }}
              >
                {[
                  [0, 'Tier 0 — Nano (≤ 5K nodos)'],
                  [1, 'Tier 1 — Interactivo (≤ 100K nodos)'],
                  [2, 'Tier 2 — Estándar (≤ 1M nodos)'],
                  [3, 'Tier 3 — HPC local (≤ 10M nodos)'],
                ].map(([v, lbl]) => <MenuItem key={v} value={v}>{lbl}</MenuItem>)}
              </Select>
            </FormControl>
            <TextField
              label="ID de malla CAE"
              size="small" fullWidth
              value={props.mesh_id || ''}
              onChange={e => setProp('mesh_id', e.target.value)}
              placeholder="UUID de CAEMesh"
              helperText="Opcional: vincula a una malla existente"
              inputProps={{ style: { color: '#fff' } }}
              InputLabelProps={{ style: { color: '#888' } }}
              FormHelperTextProps={{ style: { color: '#666', fontSize: 11 } }}
            />
            <TextField
              label="ID de archivo STEP"
              size="small" fullWidth
              value={props.step_file_id || ''}
              onChange={e => setProp('step_file_id', e.target.value)}
              placeholder="UUID de STEPFile"
              helperText="Opcional: origen STEP file"
              inputProps={{ style: { color: '#fff' } }}
              InputLabelProps={{ style: { color: '#888' } }}
              FormHelperTextProps={{ style: { color: '#666', fontSize: 11 } }}
            />
          </>
        )}

        {nodeType === 'MATERIAL' && (
          <>
            <Button size="small" variant="contained" color="secondary" startIcon={<LibraryBooks />}
              onClick={() => setMatEditor(true)}>
              Biblioteca de materiales…
            </Button>
            <Typography variant="caption" sx={{ color: '#888', mt: -0.5 }}>
              Catálogo (40 materiales), importados de CSV/Excel o CAPP, y ajuste con tus ensayos de tracción.
            </Typography>
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Modelo constitutivo</InputLabel>
              <Select
                value={props.model_type || 'linear_elastic_isotropic'}
                onChange={e => setProp('model_type', e.target.value)}
                label="Modelo constitutivo"
                sx={{ color: '#fff' }}
              >
                {MATERIAL_TYPES.map(([t, lbl, ok]) => (
                  <MenuItem key={t} value={t} disabled={!ok}>{ok ? lbl : `${lbl} (pendiente)`}</MenuItem>
                ))}
              </Select>
            </FormControl>
            {props.material_name && (
              <Chip size="small" label={`Biblioteca: ${props.material_name}${props.constitutive_fit ? ` (${props.constitutive_fit})` : ''}`}
                sx={{ bgcolor: '#263238', color: '#90caf9', fontSize: 10, alignSelf: 'flex-start' }} />
            )}
            {[['E', 'Módulo de Young [Pa]', 70e9],
              ['nu', 'Coeficiente de Poisson', 0.33],
              ['rho', 'Densidad [kg/m³]', 2700],
              ['yield_strength', 'Límite elástico σy [Pa]', '']]
              .filter(() => !['scalar_transport', 'porous_medium', 'shallow_water'].includes(props.model_type))
              .filter(([k]) => !['linear_elastic_orthotropic', 'piezoelectric', 'thermopiezoelectric', 'newtonian_fluid',
                'linear_magnetic']
                .includes(props.model_type) || k === 'rho')
              .filter(([k]) => !['hyperelastic_neohookean', 'viscoelastic_maxwell'].includes(props.model_type)
                || k !== 'yield_strength')
              .map(([k, lbl, d0]) => [k, lbl, props.model_type === 'newtonian_fluid' && k === 'rho' ? 1000 : d0])
              .map(([k, lbl, def]) => (
              <Box key={k} sx={{ display: 'flex', gap: 0.5 }}>
                <TextField
                  label={lbl} size="small" sx={{ flex: 2 }}
                  type="number"
                  value={props[k] ?? def}
                  onChange={e => setProp(k, e.target.value === '' ? null : parseFloat(e.target.value))}
                  inputProps={{ style: { color: '#fff' } }}
                  InputLabelProps={{ style: { color: '#888' } }}
                />
                <TextField
                  label="± desv." size="small" sx={{ flex: 1 }}
                  type="number"
                  value={props[k === 'yield_strength' ? 'yield_std' : `${k}_std`] ?? ''}
                  onChange={e => setProp(k === 'yield_strength' ? 'yield_std' : `${k}_std`,
                    e.target.value === '' ? null : parseFloat(e.target.value))}
                  inputProps={{ style: { color: '#fff' } }}
                  InputLabelProps={{ style: { color: '#888' } }}
                />
              </Box>
            ))}
            <Typography variant="caption" sx={{ color: '#777' }}>
              Las desviaciones alimentan la propagación de incertidumbre (Solver → Incertidumbre).
            </Typography>
            {props.model_type === 'elastoplastic_vonmises' && <PlasticityFields props={props} setProp={setProp} />}
            {props.model_type === 'linear_elastic_orthotropic' && <OrthotropicFields props={props} setProp={setProp} />}
            {props.model_type === 'hyperelastic_neohookean' && <HyperelasticFields props={props} setProp={setProp} />}
            {props.model_type === 'viscoelastic_maxwell' && <ViscoelasticFields props={props} setProp={setProp} />}
            {['piezoelectric', 'thermopiezoelectric'].includes(props.model_type) && (
              <PiezoFields props={props} setProp={setProp} thermal={props.model_type === 'thermopiezoelectric'} />
            )}
            {props.model_type === 'newtonian_fluid' && <FluidFields props={props} setProp={setProp} />}
            {props.model_type === 'linear_magnetic' && <MagneticFields props={props} setProp={setProp} />}
            {props.model_type === 'scalar_transport' && <TransportFields props={props} setProp={setProp} />}
            {props.model_type === 'porous_medium' && <DarcyFields props={props} setProp={setProp} />}
            {props.model_type === 'shallow_water' && <ShallowWaterFields props={props} setProp={setProp} />}
            {!['scalar_transport', 'porous_medium', 'shallow_water'].includes(props.model_type) && (
              <Typography variant="caption" sx={{ color: '#ffab91', mt: 0.5 }}>Propiedades térmicas</Typography>
            )}
            {!['scalar_transport', 'porous_medium', 'shallow_water'].includes(props.model_type) && THERMAL_MATERIAL.map(([k, lbl, ph]) => (
              <TextField key={k} label={lbl} size="small" fullWidth type="number" placeholder={ph}
                value={props[k] ?? ''}
                onChange={e => setProp(k, e.target.value === '' ? null : parseFloat(e.target.value))}
                inputProps={{ style: { color: '#fff' }, 'aria-label': lbl }}
                InputLabelProps={{ style: { color: '#888' } }} />
            ))}
            {matEditor && (
              <MaterialEditor open graphId={graphId} nodeId={node.id} onClose={() => setMatEditor(false)}
                onAssigned={(p) => {
                  setProps(p);
                  setDirty(false);
                  useDesignStore.setState((st) => ({
                    graphData: {
                      ...st.graphData,
                      nodes: st.graphData.nodes.map((n) => (n.id === node.id
                        ? { ...n, data: { ...n.data, properties: p } } : n)),
                    },
                  }));
                }} />
            )}
          </>
        )}

        {nodeType === 'BC' && (
          <>
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Tipo de BC</InputLabel>
              <Select
                value={props.bc_type || 'fixed'}
                onChange={e => {
                  setProp('bc_type', e.target.value);
                  setProp('dofs', BC_DEFAULT_DOFS[e.target.value]);
                }}
                label="Tipo de BC"
                sx={{ color: '#fff' }}
              >
                {BC_TYPES.map(([t, lbl]) => <MenuItem key={t} value={t}>{lbl}</MenuItem>)}
              </Select>
            </FormControl>
            {SW_BCS.includes(props.bc_type) && <SWBCFields props={props} setProp={setProp} />}
            {shellShape && ['fixed', 'pinned', 'symmetry'].includes(props.bc_type || 'fixed') && (
              <ShellSupportFields props={props} setProp={setProp} shape={shellShape} />
            )}
            {frame && <FrameSupportFields frame={frame} props={props} setProp={setProp} />}
            {!SW_BCS.includes(props.bc_type) && !frame && (
              <FaceSelector entityIds={props.entity_ids} onChange={ids => setProp('entity_ids', ids)}
                required={props.bc_type === 'symmetry'} />
            )}
            {SCALAR_BC[props.bc_type] && (() => {
              const [key, lbl, defFace] = SCALAR_BC[props.bc_type];
              return (
                <>
                  <TextField
                    label={lbl} size="small" fullWidth type="number"
                    value={props[key] ?? ''}
                    onChange={e => setProp(key, e.target.value === '' ? null : parseFloat(e.target.value))}
                    inputProps={{ style: { color: '#fff' }, 'aria-label': lbl }}
                    InputLabelProps={{ style: { color: '#888' } }}
                  />
                  {!studyGeometryId && props.bc_type !== 'temperature' && (
                    <TextField
                      label="Conjunto de caras (viga de prueba)" size="small" fullWidth
                      value={props.face_set || ''}
                      onChange={e => setProp('face_set', e.target.value || null)}
                      placeholder={`${defFace} (fixed, tip, y0, y1, z0, z1)`}
                      inputProps={{ style: { color: '#fff' } }}
                      InputLabelProps={{ style: { color: '#888' } }}
                    />
                  )}
                </>
              );
            })()}
            {props.bc_type === 'remote_displacement' && (
              <RemoteBCFields props={props} setProp={setProp} cad={!!studyGeometryId} />
            )}
            {props.bc_type === 'coil' && <CoilFields props={props} setProp={setProp} showFaceSet={!studyGeometryId} />}
            {props.bc_type === 'concentration' && (
              <ConcentrationBCFields props={props} setProp={setProp} showFaceSet={!studyGeometryId} />
            )}
            {props.bc_type === 'hydraulic_head' && (
              <HeadBCFields props={props} setProp={setProp} showFaceSet={!studyGeometryId} />
            )}
            {props.bc_type === 'velocity' && (
              <>
                <Box sx={{ display: 'flex', gap: 0.5 }}>
                  {['vx', 'vy', 'vz'].map(k => (
                    <TextField key={k} label={k} size="small" type="number" sx={{ flex: 1 }}
                      value={props[k] ?? ''}
                      onChange={e => setProp(k, e.target.value === '' ? null : parseFloat(e.target.value))}
                      inputProps={{ style: { color: '#fff' }, 'aria-label': `velocidad ${k}` }}
                      InputLabelProps={{ style: { color: '#888' } }} />
                  ))}
                  <Select size="small" value={props.unit || 'm/s'} onChange={e => setProp('unit', e.target.value)}
                    sx={{ color: '#fff', minWidth: 72 }}>
                    {['m/s', 'mm/s'].map(u => <MenuItem key={u} value={u}>{u}</MenuItem>)}
                  </Select>
                </Box>
                <Typography variant="caption" sx={{ color: '#777' }}>
                  Fluido: «Empotrado» = pared sin deslizamiento; «Rodillo» = pared con deslizamiento; caras sin
                  condición = salida libre (p = 0) o presión impuesta con una CARGA «Presión normal».
                </Typography>
                <InletTurbulenceFields props={props} setProp={setProp} />
                <InletRampField props={props} setProp={setProp} />
                {!studyGeometryId && (
                  <TextField
                    label="Conjunto de caras (viga de prueba)" size="small" fullWidth
                    value={props.face_set || ''}
                    onChange={e => setProp('face_set', e.target.value || null)}
                    placeholder="fixed (fixed, tip, y0, y1, z0, z1)"
                    inputProps={{ style: { color: '#fff' } }}
                    InputLabelProps={{ style: { color: '#888' } }}
                  />
                )}
              </>
            )}
            {!['symmetry', 'velocity', 'coil', 'concentration', 'hydraulic_head', 'remote_displacement', ...SW_BCS].includes(props.bc_type) && !SCALAR_BC[props.bc_type] && (
              <Box>
                <Typography variant="caption" sx={{ color: '#888', mb: 0.5, display: 'block' }}>
                  Desplazamientos restringidos:
                </Typography>
                <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 0.5 }}>
                  {[['UX', 0], ['UY', 1], ['UZ', 2]].map(([lbl, idx]) => {
                    const dofs = props.dofs || BC_DEFAULT_DOFS[props.bc_type || 'fixed'] || [0, 1, 2];
                    const checked = dofs.includes(idx);
                    return (
                      <Box
                        key={lbl}
                        onClick={() => {
                          const newDofs = checked ? dofs.filter(d => d !== idx) : [...dofs, idx].sort();
                          setProp('dofs', newDofs);
                        }}
                        sx={{
                          p: 0.5,
                          border: `1px solid ${checked ? '#4caf50' : '#555'}`,
                          borderRadius: 0.5,
                          cursor: 'pointer',
                          bgcolor: checked ? '#1b5e20' : '#222',
                          color: checked ? '#81c784' : '#888',
                          fontSize: 12,
                          textAlign: 'center',
                          fontWeight: checked ? 700 : 400,
                          transition: 'all 0.15s',
                          '&:hover': { bgcolor: checked ? '#2e7d32' : '#333' },
                        }}
                      >
                        {lbl}
                      </Box>
                    );
                  })}
                </Box>
              </Box>
            )}
            {!SCALAR_BC[props.bc_type] && !['velocity', 'coil', 'concentration', 'hydraulic_head', 'remote_displacement', ...SW_BCS].includes(props.bc_type) && (
              <TextField
                label="Desplazamiento prescrito [m]"
                size="small" fullWidth type="number"
                value={props.value ?? 0}
                onChange={e => setProp('value', parseFloat(e.target.value))}
                placeholder="0"
                inputProps={{ style: { color: '#fff' } }}
                InputLabelProps={{ style: { color: '#888' } }}
              />
            )}
            {!studyGeometryId && !['concentration', 'hydraulic_head', 'remote_displacement', ...SW_BCS].includes(props.bc_type) && (
              <TextField
                label="Conjunto de nodos (malla CAE / viga de prueba)"
                size="small" fullWidth
                value={props.node_set || ''}
                onChange={e => setProp('node_set', e.target.value)}
                placeholder="ej: fixed"
                inputProps={{ style: { color: '#fff' } }}
                InputLabelProps={{ style: { color: '#888' } }}
              />
            )}
          </>
        )}

        {nodeType === 'LOAD' && (() => {
          const lt = props.load_type || 'force';
          const units = LOAD_UNITS[lt] || ['N'];
          const unit = units.includes(props.unit) ? props.unit : units[0];
          const dir = [props.dir_x ?? 0, props.dir_y ?? 0, props.dir_z ?? -1];
          const n = Math.hypot(...dir) || 1;
          const num = (k, lbl, def = '') => (
            <TextField key={k} label={lbl} size="small" type="number" sx={{ flex: 1 }}
              value={props[k] ?? def}
              onChange={e => setProp(k, e.target.value === '' ? null : parseFloat(e.target.value))}
              inputProps={{ style: { color: '#fff' }, 'aria-label': lbl }}
              InputLabelProps={{ style: { color: '#888' } }} />
          );
          const typeSelect = (
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Tipo de carga</InputLabel>
              <Select
                value={lt}
                onChange={e => { setProp('load_type', e.target.value); setProp('unit', (LOAD_UNITS[e.target.value] || ['N'])[0]); }}
                label="Tipo de carga"
                sx={{ color: '#fff' }}
              >
                {LOAD_TYPES.map(([t, lbl]) => (
                  <MenuItem key={t} value={t} disabled={!LOAD_UNITS[t]}>{lbl}</MenuItem>
                ))}
              </Select>
            </FormControl>
          );
          if (lt === 'wind') {
            return (
              <>
                {typeSelect}
                <WindLoadFields props={props} setProp={setProp} />
              </>
            );
          }
          if (lt === 'outfall') {
            return (
              <>
                {typeSelect}
                <OutfallLoadFields props={props} setProp={setProp} />
              </>
            );
          }
          if (DARCY_LOADS.includes(lt)) {
            return (
              <>
                {typeSelect}
                {!(lt === 'well' && props.at_point) && (
                  <FaceSelector entityIds={props.entity_ids} onChange={ids => setProp('entity_ids', ids)} />
                )}
                <DarcyLoadFields lt={lt} props={props} setProp={setProp} showFaceSet={!studyGeometryId} />
              </>
            );
          }
          if (SPECIES_LOADS.includes(lt)) {
            return (
              <>
                {typeSelect}
                {['species_flux', 'exchange'].includes(lt) && (
                  <FaceSelector entityIds={props.entity_ids} onChange={ids => setProp('entity_ids', ids)} />
                )}
                <SpeciesLoadFields lt={lt} props={props} setProp={setProp} showFaceSet={!studyGeometryId} />
              </>
            );
          }
          if (FIELD_LOADS.includes(lt)) {
            return (
              <>
                {typeSelect}
                {lt !== 'heat_source' && (
                  <FaceSelector entityIds={props.entity_ids} onChange={ids => setProp('entity_ids', ids)} />
                )}
                {lt === 'convection' ? (
                  <Box sx={{ display: 'flex', gap: 1 }}>
                    {num('h', 'h [W/m²·K]')}
                    {num('T_inf', 'T∞ [°C]', 20)}
                  </Box>
                ) : (
                  <Box sx={{ display: 'flex', gap: 1 }}>
                    {num('magnitude', lt === 'heat_flux' ? 'Flujo (+ entra al sólido)'
                      : lt === 'surface_charge' ? 'Densidad de carga libre'
                        : lt === 'magnetic_flux' ? 'Bn (+ entra al sólido)' : 'Potencia por volumen', 0)}
                    <FormControl size="small" sx={{ flex: 1 }}>
                      <InputLabel sx={{ color: '#888' }}>Unidad</InputLabel>
                      <Select value={unit} label="Unidad" onChange={e => setProp('unit', e.target.value)} sx={{ color: '#fff' }}>
                        {units.map(u => <MenuItem key={u} value={u}>{u}</MenuItem>)}
                      </Select>
                    </FormControl>
                  </Box>
                )}
                <Typography variant="caption" sx={{ color: '#888' }}>
                  {lt === 'heat_source' ? 'Uniforme en todo el sólido.'
                    : lt === 'convection' ? 'Sin caras seleccionadas: todo el resto de la superficie (caras sin otra condición).'
                      : lt === 'surface_charge' ? 'Sin caras seleccionadas (viga de prueba): cara z1.'
                        : 'Sin caras seleccionadas (viga de prueba): cara del extremo.'}
                </Typography>
                {!studyGeometryId && lt !== 'heat_source' && (
                  <TextField
                    label="Conjunto de caras (viga de prueba)" size="small" fullWidth
                    value={props.face_set || ''}
                    onChange={e => setProp('face_set', e.target.value || null)}
                    placeholder={lt === 'convection' ? '@free (resto de la superficie)' : lt === 'surface_charge' ? 'z1' : 'tip'}
                    inputProps={{ style: { color: '#fff' } }}
                    InputLabelProps={{ style: { color: '#888' } }}
                  />
                )}
              </>
            );
          }
          return (
            <>
              {typeSelect}
              {shellShape && <ShellLoadFields props={props} setProp={setProp} shape={shellShape} />}
              {frame && <FrameLoadFields frame={frame} props={props} setProp={setProp} />}
              {lt !== 'gravity' && !frame && (!shellShape || (shellShape === 'shell_cad' && !props.at_point)) && (
                <FaceSelector entityIds={props.entity_ids} onChange={ids => setProp('entity_ids', ids)}
                  required={lt === 'pressure'} />
              )}
              <Box sx={{ display: 'flex', gap: 1 }}>
                <TextField
                  label={lt === 'gravity' ? 'Aceleración' : lt === 'pressure' ? 'Presión' : lt === 'line_load' ? 'Carga por metro' : 'Fuerza total'}
                  size="small" type="number" sx={{ flex: 2 }}
                  value={props.magnitude ?? (lt === 'gravity' ? 9.80665 : 0)}
                  onChange={e => setProp('magnitude', parseFloat(e.target.value))}
                  inputProps={{ style: { color: '#fff' } }}
                  InputLabelProps={{ style: { color: '#888' } }}
                />
                <FormControl size="small" sx={{ flex: 1 }}>
                  <InputLabel sx={{ color: '#888' }}>Unidad</InputLabel>
                  <Select value={unit} label="Unidad" onChange={e => setProp('unit', e.target.value)} sx={{ color: '#fff' }}>
                    {units.map(u => <MenuItem key={u} value={u}>{u}</MenuItem>)}
                  </Select>
                </FormControl>
              </Box>
              {lt === 'pressure' ? (
                <>
                  <Typography variant="caption" sx={{ color: '#888' }}>
                    Normal a cada cara; positiva empuja hacia el interior del sólido (fluido: presión de entrada).
                  </Typography>
                  {!studyGeometryId && !shellShape && (
                    <TextField
                      label="Conjunto de caras (viga de prueba)" size="small" fullWidth
                      value={props.face_set || ''}
                      onChange={e => setProp('face_set', e.target.value || null)}
                      placeholder="fixed, tip, y0, y1, z0, z1"
                      inputProps={{ style: { color: '#fff' } }}
                      InputLabelProps={{ style: { color: '#888' } }}
                    />
                  )}
                </>
              ) : (
                <>
                  <Box sx={{ display: 'flex', gap: 1 }}>
                    {['dir_x', 'dir_y', 'dir_z'].map((k, i) => (
                      <TextField
                        key={k} label={['Dx', 'Dy', 'Dz'][i]}
                        size="small" type="number"
                        value={props[k] ?? [0, 0, -1][i]}
                        onChange={e => setProp(k, parseFloat(e.target.value))}
                        inputProps={{ style: { color: '#fff', fontSize: 12 } }}
                        InputLabelProps={{ style: { color: '#888', fontSize: 12 } }}
                        sx={{ flex: 1 }}
                      />
                    ))}
                  </Box>
                  <Box sx={{ bgcolor: '#1b3a1b', border: '1px solid #2e7d32', borderRadius: 0.5, p: 1 }}>
                    <Typography variant="caption" sx={{ color: '#81c784', fontSize: 11 }}>
                      {lt === 'gravity' ? 'Aceleración' : lt === 'remote_force' ? 'Fuerza en el punto de referencia'
                        : 'Fuerza total (repartida por área)'}:
                    </Typography>
                    <Typography variant="caption" sx={{ color: '#a5d6a7', fontFamily: 'monospace', display: 'block', fontSize: 10, mt: 0.25 }}>
                      [{dir.map(d => (((props.magnitude ?? (lt === 'gravity' ? 9.80665 : 0)) * d) / n).toFixed(2)).join(', ')}] {unit}
                    </Typography>
                  </Box>
                </>
              )}
              {lt === 'remote_force' && (
                <RemoteLoadFields props={props} setProp={setProp} cad={!!studyGeometryId} />
              )}
              {!studyGeometryId && lt === 'force' && (
                <TextField
                  label="Conjunto de nodos (malla CAE / viga de prueba)"
                  size="small" fullWidth
                  value={props.node_set || ''}
                  onChange={e => setProp('node_set', e.target.value)}
                  placeholder="ej: tip"
                  inputProps={{ style: { color: '#fff' } }}
                  InputLabelProps={{ style: { color: '#888' } }}
                />
              )}
            </>
          );
        })()}

        {nodeType === 'RESULT' && (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            <Box sx={{ bgcolor: '#0d1b0d', border: '1px solid #2e7d32', borderRadius: 1, p: 1 }}>
              {props.run_id ? (
                <>
                  <Typography variant="caption" sx={{ color: '#81c784', fontWeight: 700, display: 'block', mb: 0.5 }}>
                    ✓ Simulación completada
                  </Typography>
                  {[
                    ['run_id', 'Run ID'],
                    ['max_von_mises_mpa', 'σ_max von Mises [MPa]'],
                    ['max_displacement_mm', 'Desplazamiento máx [mm]'],
                    ['safety_factor', 'Factor de seguridad'],
                  ].map(([k, lbl]) => props[k] != null && (
                    <Box key={k} sx={{ display: 'flex', justifyContent: 'space-between', mb: 0.25 }}>
                      <Typography variant="caption" sx={{ color: '#888', fontSize: 10 }}>{lbl}</Typography>
                      <Typography variant="caption" sx={{ color: '#a5d6a7', fontFamily: 'monospace', fontSize: 10 }}>
                        {typeof props[k] === 'number' ? props[k].toFixed(props[k] > 100 ? 2 : 4) : props[k]}
                      </Typography>
                    </Box>
                  ))}
                </>
              ) : (
                <Typography variant="caption" sx={{ color: '#666' }}>
                  Sin resultados — ejecuta una simulación primero
                </Typography>
              )}
            </Box>
          </Box>
        )}

        {nodeType === 'SPECIES' && (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            <Typography variant="caption" sx={{ color: '#9ccc65' }}>
              Especie del estudio (transporte 3D o aguas someras): se añade a las del material, en orden de creación.
              El nombre es el que usan los contornos y vertidos.
            </Typography>
            <SpeciesRow sp={{ name: label, ...props }} i={0} noPulse
              onChange={(sp) => { const { name, ...rest } = sp; setProps({ ...rest, name }); setDirty(true); }}
              onRemove={() => {}} canRemove={false} />
          </Box>
        )}

        {nodeType === 'CONNECTOR' && (
          <>
            <ConnectorFields props={props} setProp={setProp} cad={!!studyGeometryId} />
            <Button size="small" variant="outlined" sx={{ mt: 1 }} onClick={() => setAssembly(true)}>
              Revisión del ensamblaje (tornillos, contactos)…
            </Button>
            {assembly && <AssemblyReviewDialog open={assembly} onClose={() => setAssembly(false)} graphId={activeGraphId} />}
          </>
        )}

        {nodeType === 'ANALYSIS' && <AnalysisFields props={props} setProp={setProp} />}

        {nodeType === 'REQUIREMENT' && (
          <RequirementFields props={props} setProp={setProp}
            errors={Object.fromEntries((serverErrors || fieldErrors).map((e) => [e.key, e.message]))} />
        )}

        {nodeType === 'RESULT' && (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75, mt: 1 }}>
            <Typography variant="caption" sx={{ color: '#80deea' }}>
              Run enlazado de otro estudio (entrada de flujo): únalo con una arista «Usa flujo» al material de
              transporte; su velocidad y su huella entran en el estudio.
            </Typography>
            <FluidRunPicker value={props.linked_run_id} onChange={(v) => setProp('linked_run_id', v || null)} />
            <TargetFields props={props} setProp={setProp}
              errors={Object.fromEntries((serverErrors || fieldErrors).map((e) => [e.key, e.message]))} />
          </Box>
        )}

        {nodeType === 'OPTIMIZATION' && (
          <>
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Objetivo</InputLabel>
              <Select
                value={props.objective || 'minimize_mass'}
                onChange={e => setProp('objective', e.target.value)}
                label="Objetivo"
                sx={{ color: '#fff' }}
              >
                {['minimize_mass', 'minimize_compliance', 'maximize_stiffness'].map(t => (
                  <MenuItem key={t} value={t}>{t.replace(/_/g, ' ')}</MenuItem>
                ))}
              </Select>
            </FormControl>
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Tipo de restricción</InputLabel>
              <Select
                value={props.constraint_type || 'volume_fraction'}
                onChange={e => setProp('constraint_type', e.target.value)}
                label="Tipo de restricción"
                sx={{ color: '#fff' }}
              >
                {['volume_fraction', 'stress_limit', 'displacement_limit'].map(t => (
                  <MenuItem key={t} value={t}>{t.replace(/_/g, ' ')}</MenuItem>
                ))}
              </Select>
            </FormControl>
            <TextField
              label="Valor de restricción"
              size="small" fullWidth type="number"
              value={props.constraint_value ?? 0.5}
              onChange={e => setProp('constraint_value', parseFloat(e.target.value))}
              placeholder="0.5 (50% de volumen)"
              inputProps={{ style: { color: '#fff' } }}
              InputLabelProps={{ style: { color: '#888' } }}
            />
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Método</InputLabel>
              <Select
                value={props.method || 'SIMP'}
                onChange={e => setProp('method', e.target.value)}
                label="Método"
                sx={{ color: '#fff' }}
              >
                {['SIMP', 'level_set', 'topopt'].map(t => <MenuItem key={t} value={t}>{t}</MenuItem>)}
              </Select>
            </FormControl>
          </>
        )}
      </Box>

      {/* Save button */}
      {(nodeType !== 'RESULT' || dirty) && (
        <Box sx={{ p: 1.5, borderTop: '1px solid #333', display: 'flex', flexDirection: 'column', gap: 1 }}>
          {(serverErrors || fieldErrors).length > 0 && (
            <Alert severity="error" data-testid="node-input-errors" sx={{ py: 0, fontSize: 12 }}>
              {(serverErrors || fieldErrors).map(e => <div key={e.key + e.message}>{e.label ? errorText(e) : e.message}</div>)}
            </Alert>
          )}
          {!fieldErrors.length && !serverErrors && missing.length > 0 && (
            <Alert severity="info" data-testid="node-input-missing" sx={{ py: 0, fontSize: 12 }}>
              Para simular falta: {missing.map(e => e.label).join(', ')}
            </Alert>
          )}
          <Button
            variant="contained" fullWidth size="small"
            disabled={!dirty || fieldErrors.length > 0}
            onClick={handleSave}
            sx={{ bgcolor: color, '&:hover': { bgcolor: `${color}cc` }, color: '#000', fontWeight: 700 }}
          >
            Guardar cambios
          </Button>
        </Box>
      )}
    </Box>
  );
}


/** FASE 9: parametric geometry defined in the graph (no CAD): a beam fixed at x = 0, loaded at x = L.
 *  BC/LOAD nodes without faces use the default sets 'fixed' / 'tip'. */
function ParametricShapeFields({ props, setProp, graphId }) {
  const tf = {
    size: 'small', type: 'number', inputProps: { style: { color: '#fff', fontSize: 12 } },
    InputLabelProps: { style: { color: '#888' } },
  };
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <FormControl size="small" fullWidth>
        <InputLabel sx={{ color: '#888' }}>Forma paramétrica (sin CAD)</InputLabel>
        <Select value={props.shape || ''} label="Forma paramétrica (sin CAD)" sx={{ color: '#fff' }}
          onChange={(e) => setProp('shape', e.target.value || undefined)}>
          <MenuItem value="">— ninguna (viga de prueba 50×10×10 T4) —</MenuItem>
          <MenuItem value="beam">Viga prismática (empotrada en x = 0)</MenuItem>
          <MenuItem value="shell_plate">Lámina: placa plana</MenuItem>
          <MenuItem value="shell_cylinder">Lámina: panel cilíndrico</MenuItem>
          <MenuItem value="frame">Pórtico de barras (vigas Timoshenko)</MenuItem>
        </Select>
      </FormControl>
      <ShellGeometryFields props={props} setProp={setProp} />
      <FrameGeometryFields props={props} setProp={setProp} graphId={graphId} />
      {props.shape === 'beam' && (
        <>
          <Box sx={{ display: 'flex', gap: 1 }}>
            <TextField {...tf} label="L [mm]" value={props.length_mm ?? 50} onChange={(e) => setProp('length_mm', Number(e.target.value))} />
            <TextField {...tf} label="b [mm]" value={props.width_mm ?? 10} onChange={(e) => setProp('width_mm', Number(e.target.value))} />
            <TextField {...tf} label="h [mm]" value={props.height_mm ?? 10} onChange={(e) => setProp('height_mm', Number(e.target.value))} />
          </Box>
          <Box sx={{ display: 'flex', gap: 1 }}>
            <TextField {...tf} label="Divisiones a lo largo" value={props.n_div ?? 12} onChange={(e) => setProp('n_div', Number(e.target.value))} />
            <FormControl size="small" fullWidth>
              <InputLabel sx={{ color: '#888' }}>Elemento</InputLabel>
              <Select value={props.element_order ?? 2} label="Elemento" sx={{ color: '#fff' }}
                onChange={(e) => setProp('element_order', e.target.value)}>
                <MenuItem value={2}>T10 (cuadrático)</MenuItem>
                <MenuItem value={1}>T4 (lineal, rígido en flexión)</MenuItem>
              </Select>
            </FormControl>
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Caras: «fixed» (x = 0) y «tip» (x = L) para BC y cargas sin caras CAD.
          </Typography>
        </>
      )}
    </Box>
  );
}
