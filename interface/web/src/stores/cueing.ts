import { useEffect, useState } from 'react';
import { create } from 'zustand';
import type { CueingProfile, CueingTickMessage, Pose } from '@/lib/types';

interface CueingState {
  tick: CueingTickMessage | null;
  onTick: (msg: CueingTickMessage) => void;
}

/** Último cueing_tick do backend (30 Hz enquanto há fonte ativa ou plataforma engatada). */
export const useCueing = create<CueingState>((set) => ({
  tick: null,
  onTick: (tick) => set({ tick }),
}));

/** Pose do cueing quando o perfil ativo é `profile` (senão null). */
export function cueingPose(tick: CueingTickMessage | null, profile: CueingProfile | undefined): Pose | null {
  return profile && tick?.profile === profile ? tick.pose : null;
}

/** A mesma pose, lida no máximo a cada `ms` (para tabelas: o 3D lê direto do store). */
export function useThrottledCueingPose(profile: CueingProfile | undefined, ms = 250): Pose | null {
  const [pose, setPose] = useState(() => cueingPose(useCueing.getState().tick, profile));
  useEffect(() => {
    if (!profile) return;
    const id = setInterval(() => setPose(cueingPose(useCueing.getState().tick, profile)), ms);
    return () => clearInterval(id);
  }, [profile, ms]);
  return profile ? pose : null;
}
