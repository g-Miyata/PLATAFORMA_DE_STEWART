import { describe, expect, it } from 'vitest';
import type { TelemetryMessage } from '@/lib/types';
import { setpointsOf, TelemetryHistory } from './telemetryData';

const six = (v: number) => [v, v, v, v, v, v];

describe('setpointsOf', () => {
  it('usa o sp do firmware para o P1 e o sp6 para os outros', () => {
    const m = {
      sp_mm: 12,
      sp6: [99, 20, null, 40, 50, 60],
    } as unknown as TelemetryMessage;
    expect(setpointsOf(m)).toEqual([12, 20, null, 40, 50, 60]);
  });

  it('sem sp6 (backend antigo) só o P1 é conhecido', () => {
    const m = { sp_mm: 7 } as unknown as TelemetryMessage;
    expect(setpointsOf(m)).toEqual([7, null, null, null, null, null]);
    expect(setpointsOf(null)).toEqual(Array(6).fill(null));
  });
});

describe('TelemetryHistory', () => {
  it('interpola linearmente na janela e marca NaN antes do começo', () => {
    const h = new TelemetryHistory(10);
    h.push(1, six(10), six(50));
    h.push(2, six(20), six(50));
    const out = new Float32Array(5 * 6);
    // janela [0, 2] em 5 pontos: 0, 0.5, 1, 1.5, 2
    h.resample(2, 2, 5, out);
    expect(Number.isNaN(out[0])).toBe(true);
    expect(Number.isNaN(out[6])).toBe(true);
    expect(out[12]).toBeCloseTo(10);
    expect(out[18]).toBeCloseTo(15);
    expect(out[24]).toBeCloseTo(20);
    h.resample(2, 2, 5, out, 'sp');
    expect(out[24]).toBeCloseTo(50);
  });

  it('descarta as amostras mais antigas quando enche', () => {
    const h = new TelemetryHistory(3);
    for (let t = 0; t < 5; t++) h.push(t, six(t * 10), six(NaN));
    expect(h.size).toBe(3);
    expect(h.latestTime()).toBe(4);
    const out = new Float32Array(3 * 6);
    h.resample(4, 2, 3, out); // t = 2, 3, 4
    expect([out[0], out[6], out[12]]).toEqual([20, 30, 40]);
  });

  it('clear zera e muda a versão', () => {
    const h = new TelemetryHistory(3);
    h.push(0, six(1), six(1));
    const v = h.version;
    h.clear();
    expect(h.size).toBe(0);
    expect(h.version).not.toBe(v);
    expect(Number.isNaN(h.latestTime())).toBe(true);
  });
});
