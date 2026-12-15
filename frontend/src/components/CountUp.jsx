import { useEffect, useState } from "react";

// Animates a number from 0 up to `value` (ease-out) when it first appears or changes.
export default function CountUp({ value, duration = 1400 }) {
  const [shown, setShown] = useState(0);
  useEffect(() => {
    if (!value) return undefined;
    let frame;
    const start = performance.now();
    const tick = (now) => {
      const t = Math.min(1, (now - start) / duration);
      setShown(Math.round(value * (1 - Math.pow(1 - t, 3))));
      if (t < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value, duration]);
  return shown.toLocaleString();
}
