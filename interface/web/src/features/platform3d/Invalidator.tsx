import { useThree } from '@react-three/fiber';
import { useEffect } from 'react';

type Subscribable = { subscribe: (listener: () => void) => () => void };

/**
 * Só repassa as mudanças em que `changed(estado, anterior)` é verdadeiro. Ex.: no store
 * de telemetria, ignora as linhas do console (até 60/s) e redesenha só com dados novos.
 */
export function onlyWhen<S>(
  store: { subscribe: (listener: (state: S, prev: S) => void) => () => void },
  changed: (state: S, prev: S) => boolean,
): Subscribable {
  return { subscribe: (listener) => store.subscribe((s, p) => changed(s, p) && listener()) };
}

/** Com frameloop="demand", pede um novo quadro sempre que algum dos stores muda. */
export function Invalidator({ stores }: { stores: Subscribable[] }) {
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => {
    const unsubs = stores.map((s) => s.subscribe(() => invalidate()));
    return () => unsubs.forEach((u) => u());
  }, [invalidate, stores]);
  return null;
}
