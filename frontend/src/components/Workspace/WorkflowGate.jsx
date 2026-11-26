/**
 * FASE 11.15 — workflow compatibility matrix in the UI. The preflight (GET /preflight → `workflows`) says which
 * tool can take the active study and why not; tools disable their launch button and show the reasons, so an
 * incompatible study never reaches the queue (the backend refuses it too: 422 with the same reasons).
 */
import React from 'react';
import { Alert } from '@mui/material';
import useDesignStore from '../../stores/designStore';

const OPEN = { ok: true, reasons: [], label: '' };

/** {ok, reasons, label} of a workflow for the active study (ok while the preflight is not loaded). */
export function useWorkflow(wf) {
  const w = useDesignStore((s) => s.preflight?.workflows?.[wf]);
  return w || OPEN;
}

export const workflowReason = (w) => (w && !w.ok ? w.reasons.map((r) => r.message).join(' ') : '');

export function WorkflowNotice({ wf, sx }) {
  const w = useWorkflow(wf);
  if (w.ok) return null;
  return (
    <Alert severity="warning" data-testid={`workflow-notice-${wf}`} sx={{ fontSize: 12, py: 0, ...sx }}>
      {w.label ? <b>{w.label}: </b> : null}
      {w.reasons.map((r) => <div key={r.kind + r.message}>{r.message}</div>)}
    </Alert>
  );
}
