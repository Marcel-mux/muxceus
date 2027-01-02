import { useEffect, useRef } from "react";
import { Crosshair } from "./Brand";

export type Expression = "idle" | "happy" | "listening" | "thinking" | "talking" | "concerned" | "asleep";

export function CeusMark({ mood, track = false }: { mood: Expression; track?: boolean }) {
  const bot = useRef<SVGSVGElement>(null);
  useEffect(() => {
    const node = bot.current;
    if (!track || !node) return;
    const media = matchMedia("(pointer: fine) and (prefers-reduced-motion: no-preference)");
    let frame = 0;
    function follow(e: PointerEvent) {
      if (!media.matches || !node || frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        const box = node.getBoundingClientRect();
        const x = Math.tanh((e.clientX - box.x - box.width / 2) / 130);
        const y = Math.tanh((e.clientY - box.y - box.height / 2) / 130);
        node.style.setProperty("--look-x", x * 7 + "px");
        node.style.setProperty("--look-y", y * 5 + "px");
      });
    }
    window.addEventListener("pointermove", follow, { passive: true });
    return () => {
      window.removeEventListener("pointermove", follow);
      cancelAnimationFrame(frame);
    };
  }, [track]);

  return (
    <svg ref={bot} className="ceus-bot" data-mood={mood} aria-hidden="true"
      viewBox="-32.5 0 256 178" fill="currentColor">
      <g className="ceus-float">
        <Crosshair />
        {/* Center the face in a 256-unit grid while the mark keeps its original origin. */}
        <g transform="translate(-32.5 0)">
          <g className="ceus-face">
            <ExpressionPaths mood={mood} />
          </g>
        </g>
      </g>
    </svg>
  );
}

function ExpressionPaths({ mood }: { mood: Expression }) {
  if (mood === "thinking") {
    return <>{[86, 128, 170].map(x => (
      <g key={x} transform={`translate(${x} 93)`}>
        <path className="ceus-dot" d="M0 -16 16 0 0 16 -16 0Z" />
      </g>
    ))}</>;
  }

  const eye = {
    idle: "M74 76 84 66H101V100L91 110H74Z",
    listening: "M72 71 82 61H103V101L93 111H72Z",
    happy: "M58 93 86 65 114 93 102 105 86 89 70 105Z",
    talking: "M74 76 84 66H101V100L91 110H74Z",
    concerned: "M61 86 100 63V82L61 105Z",
    asleep: "M60 91H106L93 104H73Z",
  }[mood];

  return (
    <>
      <g className="ceus-eyes">
        <path d={eye} />
        <path transform="translate(256 0) scale(-1 1)" d={eye} />
      </g>
      {mood === "talking" ? (
        <g className="ceus-voice">
          <path d="M104 119H116V135H104Z" />
          <path d="M122 112H134V142H122Z" />
          <path d="M140 119H152V135H140Z" />
        </g>
      ) : mood === "concerned" ? (
        <path d="M98 135 115 118H141L158 135H140L135 130H121L116 135Z" />
      ) : mood === "asleep" ? (
        <path d="M112 122H144L134 132H122Z" />
      ) : (
        <path d="M98 117H115L122 124H134L141 117H158L139 136H117Z" />
      )}
    </>
  );
}
