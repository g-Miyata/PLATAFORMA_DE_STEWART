import { Environment, Html, Lightformer } from '@react-three/drei';
import { useFrame, useThree } from '@react-three/fiber';
import { memo, useEffect, useMemo, useRef } from 'react';
import * as THREE from 'three';
import { Canvas } from '@/components/Canvas3D';
import { Invalidator, onlyWhen } from '@/features/platform3d/Invalidator';
import { PM } from '@/features/platform3d/premium/assets';
import { ACT, ActuatorBody, ActuatorRod, UJoint } from '@/features/platform3d/premium/PremiumParts';
import { fmt, PISTON_COLORS, PISTONS } from '@/lib/pistons';
import { liveDataChanged, useTelemetry } from '@/stores/telemetry';
import { setpointsOf } from './telemetryData';

// Cena em mm (como o modelo da bancada), Y para cima: cada atuador fica em pé com a junta
// da base na origem, igual ao sistema local das peças (+Y ao longo da perna).
const SPACING = 160;
/** gira o atuador para o motor ir para trás e à direita (o tubo e a haste ficam de frente) */
const TURN = 0.9;
const MAX_PWM = 255;
/** erro (mm) a partir do qual o alvo fica destacado */
const ERR_WARN_MM = 3;
const BASE_Y = -34;
const LABEL_Y = -125;

const STORES = [onlyWhen(useTelemetry, liveDataChanged)];
const baseMat = new THREE.MeshStandardMaterial({ color: '#4b535b', metalness: 0.3, roughness: 0.6 });
const _color = new THREE.Color();

const clampTo = (v: number, hi: number) => Math.max(0, Math.min(hi, v));

interface PistonProps {
  index: number;
  strokeMin: number;
  range: number;
}

/** Um atuador do modelo da bancada (mesmas peças), com a haste pelo curso medido. */
function Piston({ index, strokeMin, range }: PistonProps) {
  const color = PISTON_COLORS[index];
  const rod = useRef<THREE.Group>(null);
  const ghost = useRef<THREE.Mesh>(null);
  const ghostMat = useRef<THREE.MeshBasicMaterial>(null);
  const label = useRef<HTMLSpanElement>(null);
  // material próprio do tubo: acende na cor do pistão conforme o PWM
  const tubeMat = useMemo(() => PM.aluminum.clone(), []);

  useFrame(() => {
    const m = useTelemetry.getState().telemetry;
    const y = m ? clampTo(m.Y[index] ?? 0, range) : 0;
    // L = distância entre juntas; a ponta da haste fica a ACT.joint da junta de cima
    const L = strokeMin + y;
    if (rod.current) rod.current.position.y = L - ACT.joint - ACT.rodLength / 2;
    const pwm = m ? Math.abs(m.PWM[index] ?? 0) : 0;
    tubeMat.emissive.copy(_color.set(color)).multiplyScalar(Math.min(1, pwm / MAX_PWM) * 0.35);
    const sp = setpointsOf(m)[index];
    if (ghost.current) {
      ghost.current.visible = sp !== null;
      if (sp !== null) {
        ghost.current.position.y = strokeMin + clampTo(sp, range) - ACT.joint;
        if (ghostMat.current) ghostMat.current.opacity = Math.abs(sp - y) > ERR_WARN_MM ? 0.85 : 0.4;
      }
    }
    if (label.current && m) label.current.textContent = fmt(m.Y[index], 1);
  });

  return (
    <group position={[(index - 2.5) * SPACING, 0, 0]}>
      <group rotation={[0, TURN, 0]}>
        <UJoint />
        <ActuatorBody index={index} highlighted={false} selected={false} tubeMaterial={tubeMat} />
        <group ref={rod}>
          <ActuatorRod />
        </group>
      </group>
      {/* alvo (setpoint): anel na altura em que a ponta da haste deveria estar */}
      <mesh ref={ghost} rotation={[Math.PI / 2, 0, 0]} visible={false}>
        <torusGeometry args={[26, 3.2, 12, 48]} />
        <meshBasicMaterial ref={ghostMat} color={color} transparent opacity={0.4} depthWrite={false} />
      </mesh>
      <Html position={[0, LABEL_Y, 0]} center zIndexRange={[10, 0]} style={{ pointerEvents: 'none' }}>
        <div aria-hidden className="flex flex-col items-center whitespace-nowrap text-xs leading-tight tabular-nums">
          <span className="inline-flex items-center gap-1 font-semibold text-fg">
            <span className="size-2 rounded-full" style={{ background: color }} />P{PISTONS[index]}
          </span>
          <span ref={label} className="text-muted">
            —
          </span>
        </div>
      </Html>
    </group>
  );
}

/**
 * Enquadra os atuadores com a haste toda estendida e os rótulos embaixo, recuando a
 * câmera quando o card é estreito.
 */
function FitCamera({ top }: { top: number }) {
  const camera = useThree((s) => s.camera) as THREE.PerspectiveCamera;
  const aspect = useThree((s) => s.size.width / Math.max(1, s.size.height));
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => {
    const bottom = LABEL_Y - 25;
    const halfH = (top - bottom) / 2;
    const halfW = SPACING * 3 + 50;
    const tan = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
    const dist = Math.max(halfH / tan, halfW / (tan * aspect)) * 1.05 + 80;
    const cy = (top + bottom) / 2;
    camera.position.set(dist * 0.12, cy + dist * 0.16, dist);
    camera.lookAt(0, cy, 0);
    invalidate();
  }, [top, aspect, camera, invalidate]);
  return null;
}

/** Luz de estúdio local (sem HDR externo): o cromo e o alumínio têm o que refletir. */
function Lights() {
  return (
    <>
      <ambientLight intensity={0.35} />
      <hemisphereLight args={['#ffffff', '#30343a', 0.6]} />
      <directionalLight position={[900, 1600, 1400]} intensity={2} />
      <directionalLight position={[-1200, 700, -400]} intensity={0.5} color="#dfe8ff" />
      <Environment resolution={128} frames={1}>
        <Lightformer form="rect" intensity={3} position={[0, 500, 1600]} scale={[2400, 1400, 1]} />
        <Lightformer form="rect" intensity={1.6} position={[1700, 400, 300]} rotation={[0, -Math.PI / 2, 0]} scale={[1200, 600, 1]} />
        <Lightformer form="rect" intensity={1.2} position={[-1700, 600, 300]} rotation={[0, Math.PI / 2, 0]} scale={[1200, 600, 1]} />
        <Lightformer form="rect" intensity={0.8} position={[0, 2000, 0]} rotation={[Math.PI / 2, 0, 0]} scale={[3000, 3000, 1]} color="#cfe0ff" />
      </Environment>
    </>
  );
}

/**
 * Os seis atuadores da bancada em pé, lado a lado, com as mesmas peças do modelo 3D: a
 * haste sai do tubo conforme o curso medido, o anel marca o setpoint (forte quando o erro
 * passa de 3 mm) e o tubo acende na cor do pistão com o PWM. Decorativo: os números estão
 * na tabela para leitores de tela.
 */
// memo: o card re-renderiza 5×/s com a tabela; o canvas (e os rótulos Html) não precisam
export const PistonColumns3D = memo(function PistonColumns3D({ strokeMin, strokeMax }: { strokeMin: number; strokeMax: number }) {
  const range = strokeMax - strokeMin;
  return (
    <div aria-hidden className="h-96 w-full">
      <Canvas frameloop="demand" dpr={[1, 2]} camera={{ position: [0, 400, 2500], fov: 30, near: 50, far: 20000 }} gl={{ antialias: true, alpha: true }}>
        <Invalidator stores={STORES} />
        <FitCamera top={strokeMax - ACT.joint + 30} />
        <Lights />
        <mesh material={baseMat} position={[0, BASE_Y, 0]}>
          <boxGeometry args={[SPACING * 6 + 40, 14, 160]} />
        </mesh>
        {PISTONS.map((_, i) => (
          <Piston key={i} index={i} strokeMin={strokeMin} range={range} />
        ))}
      </Canvas>
    </div>
  );
});
