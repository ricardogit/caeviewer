// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import CalculixButton, { calculixRows } from './CalculixTools';
import useResultsStore from '../../stores/resultsStore';

vi.mock('axios');

describe('CalculiX contrast (FASE 11.11)', () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('summary rows for static and modal contrasts', () => {
    expect(calculixRows({})).toEqual([]);
    const st = calculixRows({ calculix: { version: '2.24', wall_s: 0.84, deck_lines: 1180, warnings: [] },
      contrast: { kind: 'static', rel_du: 8.4e-7, rel_peak_vm: -3.4e-6, rel_vm_top1pct: 6.4e-6 } });
    expect(st[0]).toEqual(['Solver externo', 'CalculiX 2.24 · 0.840 s · mazo 1180 líneas']);
    expect(st[1][1]).toContain('|Δu| máx 0.0000840 %');
    const mo = calculixRows({ calculix: { version: '2.24', wall_s: 1, deck_lines: 9 },
      contrast: { kind: 'modal', modes: [{}, {}], max_rel_f: 6.2e-6, min_mac: 0.9999955 } });
    expect(mo[1][1]).toMatch(/^2 modos · Δf máx 0.000620 % · MAC mín. 0.99999[56]$/);
  });

  it('only on finished normal runs; a CalculiX run offers the comparison with its kernel run', () => {
    const setAgainst = vi.fn();
    useResultsStore.setState({ setAgainst });
    const { rerender } = render(<CalculixButton run={{ run_id: 'r', status: 'running', purpose: 'run' }} />);
    expect(screen.queryByTestId('ccx-btn')).toBeNull();
    rerender(<CalculixButton run={{ run_id: 'r', status: 'done', purpose: 'adaptive' }} />);
    expect(screen.queryByTestId('ccx-btn')).toBeNull();
    rerender(<CalculixButton run={{ run_id: 'c', status: 'done', purpose: 'ccx', parent_run_id: 'k' }} />);
    fireEvent.click(screen.getByTestId('ccx-compare'));
    expect(setAgainst).toHaveBeenCalledWith('k');
  });

  it('launches the contrast, waits for the ccx run and opens it against the kernel run', async () => {
    const open = vi.fn();
    const setAgainst = vi.fn();
    const listRuns = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns });
    axios.post.mockResolvedValue({ data: { run_id: 'c1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 'k1', status: 'done', purpose: 'run' }} />);
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(setAgainst).toHaveBeenCalledWith('k1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/k1/calculix');
    expect(open).toHaveBeenCalledWith('c1');
  });

  it('shows the error of a refused model', async () => {
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockRejectedValue({ response: { data: { error: 'CalculiX no reproduce este modelo: tornillos' } } });
    render(<CalculixButton run={{ run_id: 'k1', status: 'done', purpose: 'run' }} />);
    fireEvent.click(screen.getByTestId('ccx-btn'));
    expect(await screen.findByText('CalculiX: error')).toBeTruthy();
  });
});
