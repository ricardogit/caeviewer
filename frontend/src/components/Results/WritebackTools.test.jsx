// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import WritebackButton, { writebackSummary } from './WritebackTools';
import useDesignStore from '../../stores/designStore';

vi.mock('axios');

const RES = { geometry_id: 'g2', geometry_version: 2, reused: false, face_kinds: { offset: 1, slide: 2, zero: 4 },
  deviation_max_mm: 0.0016, volume_source_mm3: 116858.4, volume_mm3: 114693.1, study: { id: 's2', version: 2 } };

describe('CAD write-back button', () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('only on finished runs that deform the CAD', () => {
    const { rerender } = render(<WritebackButton run={{ run_id: 'r', status: 'done', cad_writeback: null }} />);
    expect(screen.queryByTestId('wb-btn')).toBeNull();
    rerender(<WritebackButton run={{ run_id: 'r', status: 'running', cad_writeback: 'morph' }} />);
    expect(screen.queryByTestId('wb-btn')).toBeNull();
    rerender(<WritebackButton run={{ run_id: 'r', status: 'done', cad_writeback: 'morph' }} />);
    expect(screen.getByTestId('wb-btn').textContent).toBe('Devolver al CAD');
  });

  it('summary text', () => {
    expect(writebackSummary(null)).toBe('');
    expect(writebackSummary(RES)).toBe('Geometría v2 · caras 1 offset, 2 slide, 4 zero · desviación máx 0.0016 mm · '
      + 'volumen 116858 → 114693 mm³');
  });

  it('launches, polls the chain and offers the STEP and the new study version', async () => {
    const loadGraph = vi.fn();
    useDesignStore.setState({ loadGraph });
    axios.post.mockResolvedValue({ data: { job_id: 'j1', what: 'morph' } });
    axios.get
      .mockResolvedValueOnce({ data: { stage: 'prepare', status: 'running' } })
      .mockResolvedValueOnce({ data: { stage: 'cad', status: 'done', result: RES } });
    render(<WritebackButton run={{ run_id: 'r1', status: 'done', cad_writeback: 'morph' }} poll={1} />);
    fireEvent.click(screen.getByTestId('wb-btn'));
    await waitFor(() => expect(screen.getByTestId('wb-step')).toBeTruthy());
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/r1/cad-writeback');
    expect(axios.get).toHaveBeenCalledWith('/api/design/solver/cad-writeback/j1');
    expect(screen.getByTestId('wb-step').getAttribute('href')).toBe('/api/geometry/g2/step');
    fireEvent.click(screen.getByTestId('wb-study'));
    expect(loadGraph).toHaveBeenCalledWith('s2');
  });

  it('shows the error of a failed chain', async () => {
    axios.post.mockResolvedValue({ data: { job_id: 'j1' } });
    axios.get.mockResolvedValue({ data: { stage: 'cad', status: 'failed', error: 'B-rep no válido' } });
    render(<WritebackButton run={{ run_id: 'r1', status: 'done', cad_writeback: 'as_built' }} poll={1} />);
    fireEvent.click(screen.getByTestId('wb-btn'));
    await waitFor(() => expect(screen.getByTestId('wb-btn').textContent).toBe('Devolver al CAD: error'));
  });
});
