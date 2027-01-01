import { useEffect, useRef, useState } from "react";

const REDUCED_MOTION = "(prefers-reduced-motion: reduce)";

function prefersReducedMotion() {
  return typeof window !== "undefined" && window.matchMedia(REDUCED_MOTION).matches;
}

export function useRollingNumber(target: number, duration = 520, enabled = true): number {
  const [display, setDisplay] = useState(() => (!enabled || prefersReducedMotion() ? target : 0));
  const currentRef = useRef(display);

  useEffect(() => {
    const snap = () => {
      currentRef.current = target;
      setDisplay(target);
    };

    if (!enabled || prefersReducedMotion()) {
      snap();
      return;
    }

    const from = currentRef.current;
    if (from === target) return;

    const media = window.matchMedia(REDUCED_MOTION);
    const delta = target - from;
    let start: number | null = null;
    let frame = 0;

    const tick = (now: number) => {
      if (start === null) start = now;
      const progress = Math.max(0, Math.min(1, (now - start) / duration));
      // Ease-out cubic settles cleanly without overshoot.
      const eased = 1 - (1 - progress) ** 3;
      const next = progress >= 1 ? target : from + delta * eased;
      currentRef.current = next;
      setDisplay(next);
      if (progress < 1) frame = requestAnimationFrame(tick);
    };

    const handleMotionChange = (event: MediaQueryListEvent) => {
      if (event.matches) {
        cancelAnimationFrame(frame);
        snap();
      }
    };

    media.addEventListener("change", handleMotionChange);
    frame = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(frame);
      media.removeEventListener("change", handleMotionChange);
    };
  }, [target, duration, enabled]);

  return display;
}
