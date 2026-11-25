import { describe, it, expect } from 'vitest';
import {
  arrowSegments, exportUrl, fieldThreshold, isConcentration, isolineSegments, logNormalizer, sampleNodes, velocityKeys,
} from './swOverlays';

// 3×3 node grid on [0, 2]², 8 triangles
const xyz = [];
for (let j = 0; j < 3; j += 1) for (let i = 0; i < 3; i += 1) xyz.push(i, j, 0);
const tris = [];
for (let j = 0; j < 2; j += 1) {
  for (let i = 0; i < 2; i += 1) {
    const a = 3 * j + i;
    tris.push(a, a + 1, a + 4, a, a + 4, a + 3);
  }
}

describe('swOverlays', () => {
  it('iso-line of a linear field lies on the level set', () => {
    const vals = [];
    for (let k = 0; k < 9; k += 1) vals.push(xyz[3 * k] + 0.5 * xyz[3 * k + 1]);
    const seg = isolineSegments(xyz, tris, vals, 1.3, 0.1);
    expect(seg.length).toBeGreaterThan(0);
    for (let p = 0; p < seg.length; p += 3) {
      expect(seg[p] + 0.5 * seg[p + 1]).toBeCloseTo(1.3, 6);
      expect(seg[p + 2]).toBeCloseTo(0.1, 6);
    }
  });

  it('arrows: longest one is 0.9 spacing, direction follows (u, v)', () => {
    const s = sampleNodes(xyz, 9, 2);
    expect(s.nodes.length).toBeGreaterThan(1);
    const u = new Array(9).fill(1);
    const v = new Array(9).fill(0);
    const { positions, vmax } = arrowSegments(xyz, u, v, s);
    expect(vmax).toBe(1);
    const dx = positions[3] - positions[0];
    expect(dx).toBeCloseTo(0.9 * s.spacing, 6);
    expect(positions[4] - positions[1]).toBeCloseTo(0, 6);
    expect(positions.length).toBe(s.nodes.length * 18);       // 3 segments × 2 points × xyz
  });

  it('log normaliser floors at 1e-4 of the max', () => {
    const n = logNormalizer([0, 100]);
    expect(n.min).toBeCloseTo(0.01, 12);
    expect(n.t(100)).toBeCloseTo(1, 12);
    expect(n.t(1)).toBeCloseTo(0.5, 12);
    expect(n.t(0)).toBe(0);
  });

  it('thresholds, concentration fields, velocity keys and export URLs', () => {
    const summary = { shallow_water: { tracers: [{ threshold: 500 }, {}] } };
    expect(fieldThreshold(summary, 'x_c0')).toBe(500);
    expect(fieldThreshold(summary, 'x_cmax0')).toBe(500);
    expect(fieldThreshold(summary, 'x_c0_b')).toBe(500);
    expect(fieldThreshold(summary, 'x_c1')).toBe(null);
    expect(fieldThreshold(summary, 'x_eta')).toBe(null);
    expect(isConcentration('x_c2_s')).toBe(true);
    expect(isConcentration('x_speed')).toBe(false);
    const pack = { x_u: {}, x_v: {}, x_us: {}, x_vs: {} };
    expect(velocityKeys(pack, 'x_speed')).toEqual(['x_u', 'x_v']);
    expect(velocityKeys(pack, 'x_speed_s')).toEqual(['x_us', 'x_vs']);
    expect(velocityKeys({}, 'x_eta')).toBe(null);
    expect(exportUrl('r1', 'geotiff', { field: 'x_eta', step: 3, crs: 'wgs84' }))
      .toBe('/api/design/solver/r1/export?format=geotiff&field=eta&step=3&crs=wgs84');
    expect(exportUrl('r1', 'kmz', { field: 'x_c0', log: true, level: 500, step: 3 }))
      .toBe('/api/design/solver/r1/export?format=kmz&field=c0&log=1&level=500');
  });
});
