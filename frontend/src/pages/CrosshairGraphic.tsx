import { memo } from "react";

// Concentric chamfered squares echo the geometry of the X and the hollow diamond.
// Keep the line work static while typing. Only the enclosing groups move on entry.
export const CrosshairGraphic = memo(function CrosshairGraphic() {
  return (
    <svg className="crosshair-graphic" aria-hidden="true" viewBox="-230 -176 460 352" fill="none" stroke="currentColor">
      <g strokeWidth=".8" opacity=".42">
        <path d="M-230 0h166m128 0h166M0-176v112M0 64v112" strokeDasharray="2 5" />
        <path d="M-186-130h12m-6-6v12m354-6h12m-6-6v12M-186 130h12m-6-6v12m354-6h12m-6-6v12" />
        <circle r="145" strokeDasharray="1 6.59" />
      </g>
      <g className="reticle-contours" strokeWidth=".95">
        {Array.from({ length: 38 }, (_, i) => {
          const t = i / 37;
          const r = 38 + 97 * t;
          const cut = r * (0.075 + 0.155 * Math.sin(t * Math.PI));
          const side = r - cut;
          return (
            <path key={i} opacity={0.95 - 0.78 * t}
              transform={`rotate(${82 * t})`}
              d={`M${-cut} ${-side}H${cut}L${side} ${-cut}V${cut}L${cut} ${side}H${-cut}L${-side} ${cut}V${-cut}Z`} />
          );
        })}
      </g>
      <g className="reticle-lock">
        <path d="M-151 0h14m274 0h14M0-151v14M0 137v14" strokeWidth="1.5" />
        <path d="M0-15 15 0 0 15-15 0ZM0-6-6 0 0 6 6 0Z" fill="currentColor" fillRule="evenodd" stroke="none" />
      </g>
    </svg>
  );
});
