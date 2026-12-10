import { useState } from 'react';
import type { TelemetryMessage } from '@/lib/types';

/**
 * Setpoint de cada pistão (mm). O P1 vem sempre do firmware (`sp_mm`); os outros vêm do
 * último comando enviado pelo backend (`sp6`). `null` = desconhecido.
 */
export function setpointsOf(m: TelemetryMessage | null | undefined): (number | null)[] {
  if (!m) return Array(6).fill(null);
  return Array.from({ length: 6 }, (_, i) => {
    const v = i === 0 ? m.sp_mm : m.sp6?.[i];
    return v === null || v === undefined || !Number.isFinite(v) ? null : v;
  });
}

/** Preferência liga/desliga guardada no navegador (vale para as próximas visitas). */
export function usePersistedFlag(key: string, initial: boolean) {
  const [value, setValue] = useState(() => {
    try {
      const v = localStorage.getItem(key);
      return v === null ? initial : v === '1';
    } catch {
      return initial;
    }
  });
  const set = (v: boolean) => {
    setValue(v);
    try {
      localStorage.setItem(key, v ? '1' : '0');
    } catch {
      /* sem storage: vale só nesta sessão */
    }
  };
  return [value, set] as const;
}

/**
 * Histórico em anel das amostras de telemetria (tempo, curso e setpoint dos seis), para
 * o gráfico 3D. Tamanho fixo: nada é alocado por amostra.
 */
export class TelemetryHistory {
  readonly capacity: number;
  readonly t: Float64Array;
  readonly y: Float32Array;
  readonly sp: Float32Array;
  /** quantas amostras válidas há (até `capacity`) */
  size = 0;
  /** muda a cada push/clear: quem desenha só refaz a geometria quando mudar */
  version = 0;
  private head = 0;

  constructor(capacity = 3000) {
    this.capacity = capacity;
    this.t = new Float64Array(capacity);
    this.y = new Float32Array(capacity * 6);
    this.sp = new Float32Array(capacity * 6);
  }

  push(t: number, Y: readonly number[], sp: readonly (number | null)[]) {
    const k = this.head;
    this.t[k] = t;
    for (let i = 0; i < 6; i++) {
      this.y[k * 6 + i] = Y[i] ?? NaN;
      this.sp[k * 6 + i] = sp[i] ?? NaN;
    }
    this.head = (k + 1) % this.capacity;
    this.size = Math.min(this.size + 1, this.capacity);
    this.version++;
  }

  clear() {
    this.size = 0;
    this.head = 0;
    this.version++;
  }

  /** índice físico da j-ésima amostra mais antiga (0 = mais antiga) */
  private slot(j: number) {
    return (this.head - this.size + j + this.capacity) % this.capacity;
  }

  /** tempo da amostra mais recente (NaN se vazio) */
  latestTime() {
    return this.size ? this.t[this.slot(this.size - 1)] : NaN;
  }

  /**
   * Reamostra a janela [tEnd − windowS, tEnd] em `n` pontos igualmente espaçados
   * (interpolação linear). Antes da primeira amostra o valor é NaN.
   * `out` recebe n × 6 valores (ponto a ponto, pistão a pistão); `which` escolhe curso ou setpoint.
   */
  resample(tEnd: number, windowS: number, n: number, out: Float32Array, which: 'y' | 'sp' = 'y') {
    const src = which === 'y' ? this.y : this.sp;
    out.fill(NaN);
    if (!this.size) return;
    let j = 0;
    for (let k = 0; k < n; k++) {
      const tq = tEnd - windowS + (windowS * k) / (n - 1);
      // avança até a amostra j+1 passar de tq (as amostras estão em ordem de tempo)
      while (j < this.size - 1 && this.t[this.slot(j + 1)] <= tq) j++;
      const a = this.slot(j);
      const ta = this.t[a];
      if (tq < ta) continue; // antes do começo do histórico
      if (j === this.size - 1) {
        // depois da última amostra: segura o último valor (só até tEnd)
        for (let i = 0; i < 6; i++) out[k * 6 + i] = src[a * 6 + i];
        continue;
      }
      const b = this.slot(j + 1);
      const tb = this.t[b];
      const f = tb > ta ? (tq - ta) / (tb - ta) : 0;
      for (let i = 0; i < 6; i++) {
        const va = src[a * 6 + i];
        const vb = src[b * 6 + i];
        out[k * 6 + i] = Number.isNaN(va) || Number.isNaN(vb) ? (Number.isNaN(vb) ? va : vb) : va + (vb - va) * f;
      }
    }
  }
}
