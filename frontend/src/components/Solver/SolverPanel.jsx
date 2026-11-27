/**
 * SolverPanel — FEM solver configuration and launcher.
 * FASE 2: structural linear elastic + cantilever validation.
 */
import React, { useEffect } from 'react';
import {
  Box, Typography, TextField, Select, MenuItem, FormControl,
  InputLabel, Button, Chip, Divider, CircularProgress, Alert,
  ToggleButtonGroup, ToggleButton, Tooltip, LinearProgress,
  Accordion, AccordionSummary, AccordionDetails, IconButton,
} from '@mui/material';
import {
  PlayArrow, Stop, ExpandMore, Science,
  Warning, Close, Refresh, History, ViewInAr,
} from '@mui/icons-material';

import useDesignStore, { useStudy } from '../../stores/designStore';
import ConvergenceMonitor from './ConvergenceMonitor';
import AdaptiveMonitor from './AdaptiveMonitor';
import SimHistory from './SimHistory';
import TopologyPanel from './TopologyPanel';
import { useWorkflow, workflowReason, WorkflowNotice } from '../Workspace/WorkflowGate';
import ROMPanel from './ROMPanel';
import UncertaintyPanel from './UncertaintyPanel';
import ValidationPanel from '../Validation/ValidationPanel';
import EnvScenarioPanel from './EnvScenarioPanel';
import ExplorePanel from './ExplorePanel';
import LearnPanel from './LearnPanel';
import TemplatesPanel from './TemplatesPanel';
import TwinPanel from './TwinPanel';
import useResultsStore from '../../stores/resultsStore';

const STATUS_COLOR = {
  idle: 'default', queued: 'info', running: 'warning',
  done: 'success', failed: 'error', cancelled: 'default',
};
const STATUS_LABEL = {
  idle: 'En espera', queued: 'En cola', running: 'Calculando...',
  done: 'Completado', failed: 'Error', cancelled: 'Cancelado',
};

export default function SolverPanel({ onClose }) {
  const { activeGraphId } = useStudy('activeGraphId');
  const {
    runStatus, activePhysics, tier, tolerance,
    currentIter, currentResidual, percentComplete, currentStatus,
    convergenceLog, resultSummary, runError: error, adaptiveLog,
    cantileverParams, cantileverResult, cantileverLoading,
    setActivePhysics, setTier, setCantileverParam,
    adaptiveSettings, setAdaptiveSetting, startAdaptiveRun,
    startRun, cancelRun, runCantileverTest, resetRun, clearRunError: clearError,
  } = useStudy(
    'runStatus', 'activePhysics', 'tier', 'tolerance', 'currentIter', 'currentResidual', 'percentComplete',
    'currentStatus', 'convergenceLog', 'resultSummary', 'runError', 'adaptiveLog', 'cantileverParams',
    'cantileverResult', 'cantileverLoading', 'setActivePhysics', 'setTier', 'setCantileverParam',
    'adaptiveSettings', 'setAdaptiveSetting', 'startAdaptiveRun', 'startRun', 'cancelRun', 'runCantileverTest',
    'resetRun', 'clearRunError'
  );

  // section and history dialog live in the workspace store (FASE 9) so TopBar actions can drive them
  const mode = useDesignStore((st) => st.solverMode);
  const setMode = useDesignStore((st) => st.setSolverMode);
  const historyOpen = useDesignStore((st) => st.historyOpen);
  const setHistoryOpen = useDesignStore((st) => st.setHistoryOpen);
  const activeRunId = useDesignStore((st) => st.activeRunId);
  const isWater = useDesignStore((st) => (st.graphData?.nodes || []).some((n) => n.data?.node_type === 'MATERIAL'
    && n.data?.properties?.model_type === 'shallow_water'));
  const loadPreflight = useDesignStore((st) => st.loadPreflight);
  useEffect(() => {
    if (runStatus === 'done' && activeGraphId) loadPreflight(activeGraphId);
  }, [runStatus, activeGraphId, loadPreflight]);

  const isRunning = runStatus === 'running' || runStatus === 'queued';
  const wfRun = useWorkflow('run');               // FASE 11.15 compatibility matrix (preflight)
  const wfAdaptive = useWorkflow('adaptive');

  const handleStart = async () => {
    if (!activeGraphId) return;
    await startRun(activeGraphId);
  };

  const handleCantilever = async () => {
    await runCantileverTest(activeGraphId || 'test');
  };

  return (
    <Box sx={{
      width: 320, height: '100%', bgcolor: '#1a1a1a',
      borderLeft: '2px solid #2196f3', display: 'flex', flexDirection: 'column',
      overflow: 'hidden',
    }}>
      {/* Header */}
      <Box sx={{ display: 'flex', alignItems: 'center', px: 1.5, py: 1,
                 borderBottom: '1px solid #333', bgcolor: '#0d1b2a' }}>
        <Science sx={{ color: '#2196f3', mr: 1 }} />
        <Typography variant="subtitle2" sx={{ color: '#90caf9', flex: 1, fontWeight: 700 }}>
          Solver FEM
        </Typography>
        <Chip
          label={STATUS_LABEL[runStatus] || runStatus}
          size="small"
          color={STATUS_COLOR[runStatus] || 'default'}
          sx={{ mr: 1, height: 20, fontSize: 10 }}
        />
        <Tooltip title={activeGraphId ? 'Historial de simulaciones' : 'Selecciona un grafo'}>
          <span>
            <IconButton size="small" onClick={() => setHistoryOpen(true)} disabled={!activeGraphId}
              sx={{ color: '#90caf9', mr: 0.5 }}>
              <History fontSize="small" />
            </IconButton>
          </span>
        </Tooltip>
        {onClose && (
          <IconButton size="small" onClick={onClose} sx={{ color: '#888' }}>
            <Close fontSize="small" />
          </IconButton>
        )}
      </Box>

      <Box sx={{ flex: 1, overflow: 'auto', p: 1.5, display: 'flex', flexDirection: 'column', gap: 1.5 }}>

        {/* Error */}
        {error && (
          <Alert severity="error" onClose={clearError} sx={{ fontSize: 12 }}>
            {error}
          </Alert>
        )}

        {/* Mode selector */}
        <ToggleButtonGroup
          value={mode} exclusive onChange={(_, v) => v && setMode(v)}
          size="small" fullWidth
          sx={{ '& .MuiToggleButton-root': { px: 0.5, fontSize: '10.5px !important', textTransform: 'none' } }}
        >
          <ToggleButton value="graph" sx={{ fontSize: 11 }}>
            Grafo
          </ToggleButton>
          <ToggleButton value="cantilever" sx={{ fontSize: 11 }}>
            Viga
          </ToggleButton>
          <ToggleButton value="topology" sx={{ fontSize: 11 }}>
            Topología
          </ToggleButton>
          <ToggleButton value="rom" sx={{ fontSize: 11 }}>
            ROM
          </ToggleButton>
          <ToggleButton value="uncertainty" sx={{ fontSize: 11 }}>
            Incertidumbre
          </ToggleButton>
          <ToggleButton value="explore" sx={{ fontSize: 11 }}>
            Exploración
          </ToggleButton>
          <ToggleButton value="learn" sx={{ fontSize: 11 }}>
            Aprendizaje
          </ToggleButton>
          <ToggleButton value="templates" sx={{ fontSize: 11 }}>
            Plantillas
          </ToggleButton>
          <ToggleButton value="validation" sx={{ fontSize: 11 }}>
            Validación
          </ToggleButton>
          <ToggleButton value="twin" sx={{ fontSize: 11 }}>
            Gemelo
          </ToggleButton>
          {isWater && (
            <ToggleButton value="env" sx={{ fontSize: 11 }}>
              Ambiental
            </ToggleButton>
          )}
        </ToggleButtonGroup>

        {['topology', 'rom', 'uncertainty', 'env', 'explore'].includes(mode) && (
          <WorkflowNotice wf={mode === 'env' ? 'env_scenarios' : mode === 'explore' ? 'run' : mode} />
        )}
        {mode === 'topology' && <TopologyPanel graphId={activeGraphId} />}
        {mode === 'rom' && <ROMPanel graphId={activeGraphId} />}
        {mode === 'uncertainty' && <UncertaintyPanel graphId={activeGraphId} />}
        {mode === 'explore' && <ExplorePanel graphId={activeGraphId} />}
        {mode === 'learn' && <LearnPanel graphId={activeGraphId} />}
        {mode === 'templates' && <TemplatesPanel graphId={activeGraphId} />}
        {mode === 'validation' && <ValidationPanel graphId={activeGraphId} />}
        {mode === 'twin' && <TwinPanel graphId={activeGraphId} />}
        {mode === 'env' && activeGraphId && <EnvScenarioPanel graphId={activeGraphId} />}

        {/* ── Graph mode ───────────────────────────────────────────────── */}
        {mode === 'graph' && (
          <>
            <Accordion disableGutters sx={{ bgcolor: '#141414', border: '1px solid #333' }}>
              <AccordionSummary expandIcon={<ExpandMore sx={{ color: '#888', fontSize: 16 }} />}>
                <Typography variant="caption" sx={{ color: '#aaa', fontWeight: 600 }}>
                  Física y parámetros
                </Typography>
              </AccordionSummary>
              <AccordionDetails sx={{ p: 1.5, display: 'flex', flexDirection: 'column', gap: 1 }}>
                <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
                  {['structural', 'thermal', 'fluid', 'electromagnetic'].map(ph => (
                    <Chip
                      key={ph} label={ph} size="small"
                      onClick={() => {
                        const next = activePhysics.includes(ph)
                          ? activePhysics.filter(p => p !== ph)
                          : [...activePhysics, ph];
                        if (next.length > 0) setActivePhysics(next);
                      }}
                      sx={{
                        height: 22, fontSize: 10, cursor: 'pointer',
                        bgcolor: activePhysics.includes(ph) ? '#1565c0' : '#222',
                        color: activePhysics.includes(ph) ? '#90caf9' : '#666',
                        '&:hover': { bgcolor: activePhysics.includes(ph) ? '#1976d2' : '#333' },
                      }}
                    />
                  ))}
                </Box>

                <FormControl size="small" fullWidth>
                  <InputLabel sx={{ color: '#888', fontSize: 12 }}>Tier de modelo</InputLabel>
                  <Select value={tier} onChange={e => setTier(e.target.value)}
                          label="Tier de modelo" sx={{ color: '#fff', fontSize: 12 }}>
                    {[[0,'Tier 0 — Nano (≤30K DOF)'],[1,'Tier 1 — Interactivo (≤600K DOF)'],
                       [2,'Tier 2 — Estándar (≤6M DOF)'],[3,'Tier 3 — HPC (≤60M DOF)']].map(([v,l]) => (
                      <MenuItem key={v} value={v} sx={{ fontSize: 12 }}>{l}</MenuItem>
                    ))}
                  </Select>
                </FormControl>

                <TextField
                  label="Tolerancia" value={tolerance} size="small" fullWidth
                  inputProps={{ style: { color: '#fff', fontSize: 12 } }}
                  InputLabelProps={{ style: { color: '#888', fontSize: 12 } }}
                />
              </AccordionDetails>
            </Accordion>

            <WorkflowNotice wf="run" />
            <Box sx={{ display: 'flex', gap: 1 }}>
              <Button
                variant="contained" fullWidth
                startIcon={isRunning ? <Stop /> : <PlayArrow />}
                onClick={isRunning ? cancelRun : handleStart}
                disabled={!activeGraphId || runStatus === 'queued' || (!isRunning && !wfRun.ok)}
                color={isRunning ? 'error' : 'primary'}
                sx={{ fontWeight: 700, flex: 1 }}
              >
                {isRunning ? 'Cancelar' : 'Simular'}
              </Button>
              <Tooltip title={workflowReason(wfAdaptive) || 'FASE 3: resolver, estimar el error (ZZ/SPR) y refinar donde hace falta hasta el error objetivo'}>
                <span style={{ flex: 1, display: 'flex' }}>
                <Button
                  variant="outlined" fullWidth
                  startIcon={<Warning sx={{ fontSize: 16 }} />}
                  onClick={() => activeGraphId && startAdaptiveRun(activeGraphId)}
                  disabled={!activeGraphId || isRunning || runStatus === 'queued' || !wfAdaptive.ok}
                  sx={{ fontWeight: 700, flex: 1, color: '#ff9800', borderColor: '#ff9800', fontSize: 11 }}
                >
                  h-Refinar
                </Button>
                </span>
              </Tooltip>
            </Box>
            <Box sx={{ display: 'flex', gap: 1, alignItems: 'center' }}>
              <Typography variant="caption" sx={{ color: '#888', fontSize: 10, flexShrink: 0 }}>
                Adaptativo:
              </Typography>
              <TextField
                label="Error objetivo %" type="number" size="small"
                value={+(adaptiveSettings.target_error * 100).toFixed(2)}
                onChange={e => setAdaptiveSetting('target_error', Math.max(0.1, Number(e.target.value) || 5) / 100)}
                inputProps={{ min: 0.1, max: 50, step: 0.5, style: { color: '#fff', fontSize: 11 } }}
                InputLabelProps={{ style: { color: '#888', fontSize: 11 } }}
              />
              <TextField
                label="Ciclos máx." type="number" size="small"
                value={adaptiveSettings.max_cycles}
                onChange={e => setAdaptiveSetting('max_cycles', Math.min(12, Math.max(1, parseInt(e.target.value, 10) || 5)))}
                inputProps={{ min: 1, max: 12, style: { color: '#fff', fontSize: 11 } }}
                InputLabelProps={{ style: { color: '#888', fontSize: 11 } }}
              />
            </Box>
          </>
        )}

        {/* ── Cantilever mode ──────────────────────────────────────────── */}
        {mode === 'cantilever' && (
          <>
            <Typography variant="caption" sx={{ color: '#888' }}>
              Viga en voladizo (hito FASE 2): flecha media de la cara de punta contra Timoshenko.
              Usa L/h ≥ 10; en vigas cortas el empotramiento 3D rigidiza ~1-2 %.
            </Typography>

            <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 1 }}>
              {[
                ['length', 'Longitud [mm]'], ['width', 'Ancho [mm]'],
                ['height', 'Altura [mm]'],   ['E', 'Módulo E [GPa]'],
                ['nu', 'Poisson ν'],          ['force_y', 'Fuerza -Y [N]'],
                ['n_div', 'Divisiones'],
              ].map(([k, lbl]) => (
                <TextField
                  key={k} label={lbl} size="small"
                  type="number"
                  value={cantileverParams[k]}
                  onChange={e => setCantileverParam(k, parseFloat(e.target.value) || 0)}
                  inputProps={{ style: { color: '#fff', fontSize: 12 } }}
                  InputLabelProps={{ style: { color: '#888', fontSize: 11 } }}
                />
              ))}
            </Box>

            <ToggleButtonGroup
              size="small" exclusive fullWidth
              value={cantileverParams.order ?? 2}
              onChange={(_, v) => v && setCantileverParam('order', v)}
            >
              <ToggleButton value={1} sx={{ fontSize: 11 }}>T4 lineal</ToggleButton>
              <ToggleButton value={2} sx={{ fontSize: 11 }}>T10 cuadrático</ToggleButton>
            </ToggleButtonGroup>

            <Button
              variant="contained" fullWidth color="secondary"
              startIcon={cantileverLoading ? <CircularProgress size={16} color="inherit" /> : <Science />}
              onClick={handleCantilever}
              disabled={cantileverLoading}
              sx={{ fontWeight: 700 }}
            >
              {cantileverLoading ? 'Calculando...' : 'Correr validación'}
            </Button>

            {cantileverResult && <CantileverResult result={cantileverResult} />}
          </>
        )}

        {/* ── Progress ─────────────────────────────────────────────────── */}
        {(isRunning || runStatus === 'done') && mode === 'graph' && (
          <>
            <Divider sx={{ borderColor: '#333' }} />

            {isRunning && (
              <>
                <LinearProgress
                  variant={percentComplete > 0 ? 'determinate' : 'indeterminate'}
                  value={percentComplete}
                  sx={{ borderRadius: 1 }}
                />
                <Typography variant="caption" sx={{ color: '#aaa', fontSize: 10 }}>
                  {currentStatus || `Iter ${currentIter} | Residuo: ${currentResidual?.toExponential(2) ?? '—'}`}
                </Typography>
              </>
            )}

            {convergenceLog.length > 0 && (
              <ConvergenceMonitor log={convergenceLog} />
            )}

            {runStatus === 'done' && resultSummary && (
              <ResultSummary summary={resultSummary} runId={activeRunId} />
            )}
          </>
        )}

        {/* ── Adaptive results ─────────────────────────────────────────────── */}
        {adaptiveLog && adaptiveLog.length > 0 && (
          <>
            <AdaptiveMonitor adaptiveLog={adaptiveLog} target={adaptiveSettings.target_error} />
          </>
        )}
      </Box>

      {/* Reset */}
      {(runStatus === 'done' || runStatus === 'failed' || runStatus === 'cancelled') && (
        <Box sx={{ p: 1.5, borderTop: '1px solid #333' }}>
          <Button
            size="small" fullWidth startIcon={<Refresh />}
            onClick={resetRun} sx={{ color: '#888' }}
          >
            Nueva simulación
          </Button>
        </Box>
      )}

      <SimHistory open={historyOpen} graphId={activeGraphId} onClose={() => setHistoryOpen(false)} />
    </Box>
  );
}

function ResultSummary({ summary, runId }) {
  const setAppMode = useDesignStore((st) => st.setAppMode);
  const openRun = useResultsStore((st) => st.open);
  const showResults = () => {
    openRun(runId);
    setAppMode('results');
  };
  const rows = [
    ['Despl. máx', `${summary.max_displacement_mm?.toFixed(4)} mm`],
    ['σ_vm máx', `${summary.max_von_mises_mpa?.toFixed(2)} MPa`],
    ['Nodos', summary.n_nodes?.toLocaleString()],
    ['Elementos', summary.n_elements?.toLocaleString()],
    ['Iter', summary.n_iterations],
    ['Tiempo', `${summary.wall_time_s?.toFixed(2)} s`],
  ];
  return (
    <Box sx={{ bgcolor: '#0d1b0d', border: '1px solid #2e7d32', borderRadius: 1, p: 1 }}>
      <Typography variant="caption" sx={{ color: '#81c784', fontWeight: 700, display: 'block', mb: 0.5 }}>
        ✓ Simulación completada
      </Typography>
      {rows.map(([lbl, val]) => (
        <Box key={lbl} sx={{ display: 'flex', justifyContent: 'space-between' }}>
          <Typography variant="caption" sx={{ color: '#888', fontSize: 10 }}>{lbl}</Typography>
          <Typography variant="caption" sx={{ color: '#a5d6a7', fontFamily: 'monospace', fontSize: 10 }}>{val}</Typography>
        </Box>
      ))}
      {runId && (
        <Button size="small" fullWidth variant="outlined" startIcon={<ViewInAr />} onClick={showResults}
          sx={{ mt: 1, fontSize: 11, color: '#a5d6a7', borderColor: '#2e7d32' }}>
          Ver resultados 3D
        </Button>
      )}
    </Box>
  );
}

function CantileverResult({ result }) {
  const { fem, analytical, validation } = result;
  const pass = validation.pass_1pct;
  const color = pass ? '#2e7d32' : '#c62828';
  const bgColor = pass ? '#0d1b0d' : '#1b0d0d';
  const chipColor = pass ? '#81c784' : '#ef9a9a';

  return (
    <Box sx={{ bgcolor: bgColor, border: `1px solid ${color}`, borderRadius: 1, p: 1 }}>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', mb: 0.5 }}>
        <Typography variant="caption" sx={{ color: chipColor, fontWeight: 700 }}>
          {pass ? '✓ Hito ±1 % cumplido' : '⚠ Error > 1 %'}
        </Typography>
        <Chip
          label={`Error: ${validation.relative_error_pct?.toFixed(2)}%`}
          size="small"
          sx={{ height: 18, fontSize: 9, bgcolor: pass ? '#1b5e20' : '#b71c1c', color: chipColor }}
        />
      </Box>

      {[
        ['FEM flecha (' + (fem.element_type || '') + ')', `${fem.tip_deflection_mm?.toFixed(4)} mm`],
        ['Timoshenko', `${analytical.timoshenko_tip_deflection_mm?.toFixed(4)} mm`],
        ['Euler-Bernoulli', `${analytical.tip_deflection_mm?.toFixed(4)} mm (${validation.relative_error_eb_pct?.toFixed(2)} %)`],
        ['L/h', analytical.slenderness],
        ['FEM σ_vm máx', `${fem.max_von_mises_mpa?.toFixed(2)} MPa`],
        ['Nodos / Elem.', `${fem.n_nodes?.toLocaleString()} / ${fem.n_elements?.toLocaleString()}`],
        ['Solver', fem.solver],
        ['Tiempo', `${fem.wall_time_s?.toFixed(2)} s`],
      ].map(([l, v]) => (
        <Box key={l} sx={{ display: 'flex', justifyContent: 'space-between' }}>
          <Typography variant="caption" sx={{ color: '#888', fontSize: 10 }}>{l}</Typography>
          <Typography variant="caption" sx={{ color: chipColor, fontFamily: 'monospace', fontSize: 10 }}>{v}</Typography>
        </Box>
      ))}
    </Box>
  );
}
