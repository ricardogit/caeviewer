// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import { MeshTemplateFields, SolidSizeFields } from './CadGeometryFields';
import { meshNgRows } from '../Results/ResultsViewer';

vi.mock('axios');
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

describe('Next-generation mesh (FASE 11.7)', () => {
  beforeEach(() => cleanup());

  it('template switch shows the counts with the defaults of the element order', () => {
    const setProp = vi.fn();
    const { rerender } = render(<MeshTemplateFields props={{}} setProp={setProp} />);
    expect(screen.queryByTestId('mesh-templates')).toBeNull();
    fireEvent.click(screen.getByRole('checkbox'));
    expect(setProp).toHaveBeenCalledWith('mesh_templates', true);
    rerender(<MeshTemplateFields props={{ mesh_templates: true, element_order: 1 }} setProp={setProp} />);
    const hole = screen.getByLabelText('Elementos por vuelta de agujero');
    expect(hole.getAttribute('placeholder')).toBe('16');
    fireEvent.change(hole, { target: { value: '24' } });
    expect(setProp).toHaveBeenCalledWith('mesh_hole_per_360', 24);
  });

  it('per-solid sizes: one field per solid, empty removes the entry', () => {
    const setProp = vi.fn();
    render(<SolidSizeFields props={{ solid_mesh_sizes: [{ solid: 2, mesh_size_mm: 1.5 }] }} setProp={setProp}
      nSolids={3} />);
    expect(screen.getByLabelText('Sólido 2').value).toBe('1.5');
    fireEvent.change(screen.getByLabelText('Sólido 1'), { target: { value: '4' } });
    expect(setProp).toHaveBeenLastCalledWith('solid_mesh_sizes',
      [{ solid: 1, mesh_size_mm: 4 }, { solid: 2, mesh_size_mm: 1.5 }]);
    fireEvent.change(screen.getByLabelText('Sólido 2'), { target: { value: '' } });
    expect(setProp).toHaveBeenLastCalledWith('solid_mesh_sizes', undefined);
  });

  it('results rows: slivers, templates, narrow faces, solids', () => {
    const rows = meshNgRows({
      units: 'mm',
      slivers: { before: { lt_5: 418, lt_10: 886 }, after: { lt_5: 178, lt_10: 635 }, edge_removals: 559,
        flips_23: 33, relocated: 716 },
      templates: { hole: 44, fillet: 25, chamfer: 52, refined: 102, min_size: 1.2 },
      narrow_faces: [{ face: 119, width_m: 0.00026, needles: 127 }],
      solids: [{ solid: 1, mesh_size: 5, n_elements: 641 }, { solid: 2, mesh_size: 2.5, n_elements: 1680,
        cache_hit: true }],
    });
    expect(rows.map((r) => r[0])).toEqual(['Eliminación de slivers', 'Plantillas por rasgo', 'Caras estrechas',
      'Mallado por sólido']);
    expect(rows[0][1]).toContain('418 → 178');
    expect(rows[2][1]).toContain('#119');
    expect(rows[3][1]).toContain('(caché)');
    expect(meshNgRows({ slivers: { before: { lt_5: 0 }, after: { lt_5: 0 } } })).toEqual([]);
  });
});
