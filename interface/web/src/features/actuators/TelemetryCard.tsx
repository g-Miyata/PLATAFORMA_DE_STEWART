import { LayoutGrid } from 'lucide-react';
import { lazy, Suspense } from 'react';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { useThrottledTelemetry } from '@/features/control/useThrottled';
import { useGeometry } from '@/features/platform3d/geometry';
import { fmt, PISTON_COLORS, PISTONS } from '@/lib/pistons';
import type { TelemetryMessage } from '@/lib/types';
import { setpointsOf, usePersistedFlag } from './telemetryData';

const PistonColumns3D = lazy(() => import('./PistonColumns3D').then((m) => ({ default: m.PistonColumns3D })));

const pctOf = (v: number | null | undefined, range: number) =>
  v === null || v === undefined || !Number.isFinite(v) ? null : Math.max(0, Math.min(100, (v / range) * 100));

/** Visão simplificada: uma barra vertical por pistão, com a marca do setpoint. */
function PistonBars({ m, range }: { m: TelemetryMessage | null; range: number }) {
  const sp = setpointsOf(m);
  return (
    <div aria-hidden className="grid grid-cols-6 gap-2 sm:gap-3">
      {PISTONS.map((p, i) => {
        const y = pctOf(m?.Y[i], range);
        const s = pctOf(sp[i], range);
        return (
          <div key={p} className="flex flex-col items-center gap-1.5 text-xs tabular-nums">
            <div className="relative h-40 w-full max-w-9 overflow-hidden rounded-md bg-surface-3">
              <div
                className="absolute inset-x-0 bottom-0 rounded-md transition-[height] duration-150 motion-reduce:transition-none"
                style={{ height: `${y ?? 0}%`, background: PISTON_COLORS[i] }}
              />
              {s !== null && <div className="absolute inset-x-0 border-t-2 border-dashed border-fg" style={{ bottom: `${s}%` }} />}
            </div>
            <span className="inline-flex items-center gap-1 font-semibold">
              <span className="size-2 rounded-full" style={{ background: PISTON_COLORS[i] }} />P{p}
            </span>
            <span>{fmt(m?.Y[i], 1, 'mm')}</span>
            <span className="text-muted">PWM {m ? m.PWM[i] : '—'}</span>
          </div>
        );
      })}
    </div>
  );
}

/** Mesmos números das vistas visuais, em tabela, para leitores de tela. */
function TelemetrySrTable({ m }: { m: TelemetryMessage | null }) {
  const sp = setpointsOf(m);
  return (
    <table className="sr-only">
      <caption>Curso, setpoint e PWM de cada pistão</caption>
      <thead>
        <tr>
          <th scope="col">Pistão</th>
          <th scope="col">Curso</th>
          <th scope="col">Setpoint</th>
          <th scope="col">PWM</th>
        </tr>
      </thead>
      <tbody>
        {PISTONS.map((p, i) => (
          <tr key={p}>
            <th scope="row">P{p}</th>
            <td>{fmt(m?.Y[i], 1, 'mm')}</td>
            <td>{fmt(sp[i], 1, 'mm')}</td>
            <td>{m ? m.PWM[i] : '—'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function TelemetryCard() {
  const geometry = useGeometry();
  const range = geometry.stroke_max - geometry.stroke_min;
  const m = useThrottledTelemetry((s) => s.telemetry, 200);
  const [simple, setSimple] = usePersistedFlag('stewart-atuadores-telemetria-simples', false);

  return (
    <Card
      title="Telemetria"
      description={
        m
          ? simple
            ? 'Barra: curso medido. Tracejado: setpoint.'
            : 'Haste: curso medido (mm). Anel: setpoint, forte quando o erro passa de 3 mm. Faixa acesa: PWM.'
          : 'Sem dados: conecte a serial ou o simulador.'
      }
      actions={
        <Button size="sm" variant={simple ? 'primary' : 'ghost'} aria-pressed={simple} onClick={() => setSimple(!simple)}>
          <LayoutGrid aria-hidden />
          Visão simplificada
        </Button>
      }
    >
      <TelemetrySrTable m={m} />
      {simple ? (
        <PistonBars m={m} range={range} />
      ) : (
        <Suspense fallback={<div className="h-96" />}>
          <PistonColumns3D strokeMin={geometry.stroke_min} strokeMax={geometry.stroke_max} />
        </Suspense>
      )}
    </Card>
  );
}
