import { Html, OrbitControls } from '@react-three/drei';
import { useFrame, useThree } from '@react-three/fiber';
import { forwardRef, memo, useEffect, useImperativeHandle, useMemo, useRef, type ComponentRef, type RefObject } from 'react';
import * as THREE from 'three';
import { Canvas } from '@/components/Canvas3D';
import { Invalidator, onlyWhen } from '@/features/platform3d/Invalidator';
import { PISTON_COLORS, PISTONS } from '@/lib/pistons';
import { liveDataChanged, useTelemetry } from '@/stores/telemetry';
import { useUi } from '@/stores/ui';
import type { TelemetryHistory } from './telemetryData';

/** pontos por faixa (a janela é reamostrada: a geometria tem tamanho fixo) */
const N = 240;
/** comprimento do eixo do tempo, profundidade entre faixas e altura do curso todo (unidades da cena) */
const LEN_T = 7;
const LANE = 0.75;
const HEIGHT = 2.2;
const TICK_S = 5;
const LABEL_CLS = 'pointer-events-none select-none whitespace-nowrap text-[11px] leading-none text-muted tabular-nums';

const STORES = [onlyWhen(useTelemetry, liveDataChanged)];
const laneZ = (i: number) => (2.5 - i) * LANE; // P1 na frente
const xAt = (k: number) => -LEN_T / 2 + (LEN_T * k) / (N - 1);
const BACK_Z = laneZ(5) - LANE * 0.7;
const FRONT_Z = laneZ(0) + LANE * 0.7;
const TARGET = new THREE.Vector3(0.3, 1.15, 1.25);
/**
 * Câmera de frente, um pouco à direita e de cima. Alvo, direção e distância foram
 * calculados projetando os cantos da cena: cabem com margem a partir de REF_ASPECT.
 */
const CAM_DIR = new THREE.Vector3(0.4, 0.8, 1).normalize();
const CAM_DIST = 11.1;
/** proporção do canvas em que CAM_DIST enquadra tudo; mais estreito, a câmera recua */
const REF_ASPECT = 1.55;

function cssVar(name: string) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#888888';
}

interface LaneGeo {
  area: THREE.BufferGeometry;
  line: THREE.BufferGeometry;
  sp: THREE.BufferGeometry;
}

function makeLane(): LaneGeo {
  const area = new THREE.BufferGeometry();
  area.setAttribute('position', new THREE.BufferAttribute(new Float32Array(N * 2 * 3), 3));
  const idx: number[] = [];
  for (let k = 0; k < N - 1; k++) {
    const a = 2 * k;
    idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
  }
  area.setIndex(idx);
  const line = new THREE.BufferGeometry();
  line.setAttribute('position', new THREE.BufferAttribute(new Float32Array(N * 3), 3));
  const sp = new THREE.BufferGeometry();
  sp.setAttribute('position', new THREE.BufferAttribute(new Float32Array(N * 3), 3));
  sp.setAttribute('lineDistance', new THREE.BufferAttribute(new Float32Array(N), 1));
  for (const g of [area, line, sp]) g.boundingSphere = new THREE.Sphere(new THREE.Vector3(0, HEIGHT / 2, 0), LEN_T);
  return { area, line, sp };
}

/** Grade do chão (linhas de tempo e base de cada faixa) e da parede do fundo (níveis de curso). */
function Grid({ windowS }: { windowS: number }) {
  const theme = useUi((s) => s.theme);
  const invalidate = useThree((s) => s.invalidate);
  const mat = useMemo(() => new THREE.LineBasicMaterial({ transparent: true, opacity: 0.9 }), []);
  useEffect(() => {
    mat.color.set(cssVar('--c-border-strong'));
    invalidate();
  }, [theme, mat, invalidate]);

  const geo = useMemo(() => {
    const p: number[] = [];
    const xLeft = -LEN_T / 2;
    const xRight = LEN_T / 2;
    // base de cada faixa
    for (let i = 0; i < 6; i++) p.push(xLeft, 0, laneZ(i), xRight, 0, laneZ(i));
    // marcas de tempo: atravessam o chão e sobem na parede
    for (let s = 0; s <= windowS + 1e-6; s += TICK_S) {
      const x = xRight - (LEN_T * s) / windowS;
      p.push(x, 0, FRONT_Z, x, 0, BACK_Z, x, 0, BACK_Z, x, HEIGHT, BACK_Z);
    }
    // níveis de curso na parede do fundo (0, 1/2 e curso todo)
    for (const f of [0, 0.5, 1]) p.push(xLeft, HEIGHT * f, BACK_Z, xRight, HEIGHT * f, BACK_Z);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(p, 3));
    return g;
  }, [windowS]);

  return <lineSegments geometry={geo} material={mat} />;
}

function Lanes({ history, visible, range, windowS }: { history: TelemetryHistory; visible: boolean[]; range: number; windowS: number }) {
  const lanes = useMemo(() => PISTONS.map(() => makeLane()), []);
  const mats = useMemo(
    () =>
      PISTON_COLORS.map((c) => ({
        area: new THREE.MeshBasicMaterial({
          color: c,
          transparent: true,
          opacity: 0.2,
          side: THREE.DoubleSide,
          depthWrite: false,
        }),
        line: new THREE.LineBasicMaterial({ color: c }),
        sp: new THREE.LineDashedMaterial({
          color: c,
          dashSize: 0.09,
          gapSize: 0.07,
          transparent: true,
          opacity: 0.85,
        }),
        dot: new THREE.MeshStandardMaterial({
          color: c,
          emissive: c,
          emissiveIntensity: 0.4,
        }),
      })),
    [],
  );
  // THREE.Line direto: o JSX <line> é o do SVG
  const objs = useMemo(
    () =>
      lanes.map((g, i) => {
        const line = new THREE.Line(g.line, mats[i].line);
        const sp = new THREE.Line(g.sp, mats[i].sp);
        line.frustumCulled = sp.frustumCulled = false;
        return { line, sp };
      }),
    [lanes, mats],
  );
  const dots = useRef<(THREE.Mesh | null)[]>([]);
  const ys = useMemo(() => new Float32Array(N * 6), []);
  const sps = useMemo(() => new Float32Array(N * 6), []);
  const drawn = useRef(-1);
  const scale = HEIGHT / range;

  useFrame(() => {
    if (drawn.current === history.version) return;
    drawn.current = history.version;
    const tEnd = history.latestTime();
    if (Number.isNaN(tEnd)) {
      ys.fill(NaN);
      sps.fill(NaN);
    } else {
      history.resample(tEnd, windowS, N, ys, 'y');
      history.resample(tEnd, windowS, N, sps, 'sp');
    }
    for (let i = 0; i < 6; i++) {
      const z = laneZ(i);
      const { area, line, sp } = lanes[i];
      const ap = area.getAttribute('position') as THREE.BufferAttribute;
      const lp = line.getAttribute('position') as THREE.BufferAttribute;
      const spp = sp.getAttribute('position') as THREE.BufferAttribute;
      const dist = sp.getAttribute('lineDistance') as THREE.BufferAttribute;
      let first = -1; // primeiro ponto com curso conhecido
      let spFirst = -1;
      let spLast = -1;
      let along = 0;
      for (let k = 0; k < N; k++) {
        const x = xAt(k);
        const raw = ys[k * 6 + i];
        const known = !Number.isNaN(raw);
        if (known && first < 0) first = k;
        const y = known ? Math.max(0, Math.min(range, raw)) * scale : 0;
        ap.setXYZ(2 * k, x, y, z);
        ap.setXYZ(2 * k + 1, x, 0, z);
        lp.setXYZ(k, x, y, z);
        const s = sps[k * 6 + i];
        const sy = Number.isNaN(s) ? y : Math.max(0, Math.min(range, s)) * scale;
        if (!Number.isNaN(s)) {
          if (spFirst < 0) spFirst = k;
          spLast = k;
        }
        if (k > 0) along += Math.hypot(LEN_T / (N - 1), sy - spp.getY(k - 1));
        spp.setXYZ(k, x, sy, z);
        dist.setX(k, along);
      }
      ap.needsUpdate = lp.needsUpdate = spp.needsUpdate = dist.needsUpdate = true;
      const start = Math.max(first, 0);
      area.setDrawRange(first < 0 ? 0 : start * 6, first < 0 ? 0 : (N - 1 - start) * 6);
      line.setDrawRange(start, first < 0 ? 0 : N - start);
      sp.setDrawRange(Math.max(spFirst, 0), spFirst < 0 ? 0 : spLast - spFirst + 1);
      const dot = dots.current[i];
      if (dot) {
        dot.visible = first >= 0;
        dot.position.set(xAt(N - 1), lp.getY(N - 1), z);
      }
    }
  });

  return (
    <>
      {lanes.map((g, i) => (
        <group key={i} visible={visible[i]}>
          <mesh geometry={g.area} material={mats[i].area} frustumCulled={false} />
          <primitive object={objs[i].line} />
          <primitive object={objs[i].sp} />
          <mesh ref={(m) => void (dots.current[i] = m)} material={mats[i].dot} visible={false}>
            <sphereGeometry args={[0.06, 16, 12]} />
            {/* o rótulo acompanha o ponto "agora" da faixa */}
            <Html position={[0.28, 0, 0]} center zIndexRange={[10, 0]}>
              <span className={`${LABEL_CLS} font-semibold`} style={{ color: PISTON_COLORS[i] }}>
                P{PISTONS[i]}
              </span>
            </Html>
          </mesh>
        </group>
      ))}
    </>
  );
}

function Labels({ range, windowS }: { range: number; windowS: number }) {
  const ticks: number[] = [];
  for (let s = 0; s <= windowS + 1e-6; s += TICK_S * 2) ticks.push(s);
  const cls = LABEL_CLS;
  return (
    <>
      {ticks.map((s) => (
        <Html key={`t${s}`} position={[LEN_T / 2 - (LEN_T * s) / windowS, 0, FRONT_Z + 0.25]} center zIndexRange={[10, 0]}>
          <span className={cls}>{s === 0 ? 'agora' : `−${s} s`}</span>
        </Html>
      ))}
      {[0, 0.5, 1].map((f) => (
        <Html key={`y${f}`} position={[-LEN_T / 2 - 0.15, HEIGHT * f, BACK_Z]} center zIndexRange={[10, 0]}>
          <span className={cls}>
            {Math.round(range * f)}
            {f === 1 ? ' mm' : ''}
          </span>
        </Html>
      ))}
    </>
  );
}

/** Recua a câmera em telas estreitas para o eixo do tempo caber, e guarda essa vista para o "Vista inicial". */
function FitCamera({ controls }: { controls: RefObject<ComponentRef<typeof OrbitControls> | null> }) {
  const camera = useThree((s) => s.camera);
  const aspect = useThree((s) => s.size.width / Math.max(1, s.size.height));
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => {
    const dist = CAM_DIST * Math.max(1, REF_ASPECT / aspect);
    camera.position.copy(TARGET).addScaledVector(CAM_DIR, dist);
    camera.lookAt(TARGET);
    const c = controls.current;
    if (c) {
      c.target.copy(TARGET);
      c.update();
      c.saveState();
    }
    invalidate();
  }, [aspect, camera, controls, invalidate]);
  return null;
}

function VisibilityInvalidator({ visible }: { visible: boolean[] }) {
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => invalidate(), [visible, invalidate]);
  return null;
}

export interface Waterfall3DHandle {
  resetView: () => void;
}

interface Waterfall3DProps {
  history: TelemetryHistory;
  visible: boolean[];
  /** curso físico do atuador (mm): altura total do gráfico */
  range: number;
  windowS?: number;
  ariaLabel: string;
}

/**
 * Cascata 3D: o curso de cada pistão ao longo do tempo, uma faixa atrás da outra (P1 na
 * frente). A linha cheia é o curso medido, a tracejada o setpoint. Arraste para girar.
 */
export const Waterfall3D = memo(
  forwardRef<Waterfall3DHandle, Waterfall3DProps>(function Waterfall3D({ history, visible, range, windowS = 30, ariaLabel }, ref) {
    const controls = useRef<ComponentRef<typeof OrbitControls>>(null);
    useImperativeHandle(ref, () => ({
      resetView: () => controls.current?.reset(),
    }));

    return (
      <div role="img" aria-label={ariaLabel} className="relative h-96 w-full cursor-grab active:cursor-grabbing">
        <Canvas frameloop="demand" dpr={[1, 2]} camera={{ position: [0, 4, 9], fov: 32 }} gl={{ antialias: true, alpha: true }}>
          <Invalidator stores={STORES} />
          <VisibilityInvalidator visible={visible} />
          <ambientLight intensity={0.8} />
          <directionalLight position={[2, 5, 4]} intensity={1.2} />
          <Grid windowS={windowS} />
          <Lanes history={history} visible={visible} range={range} windowS={windowS} />
          <Labels range={range} windowS={windowS} />
          <FitCamera controls={controls} />
          <OrbitControls
            ref={controls}
            target={TARGET}
            enableZoom={false}
            enablePan={false}
            minPolarAngle={0.15}
            maxPolarAngle={Math.PI / 2 - 0.02}
            minAzimuthAngle={-Math.PI / 2}
            maxAzimuthAngle={Math.PI / 2}
          />
        </Canvas>
      </div>
    );
  }),
);
