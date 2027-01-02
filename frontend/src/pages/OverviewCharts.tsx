import { useEffect, useId, useState, type PointerEvent } from "react";
import { EmptyState, fmtNum } from "../components/ui";

export interface Bucket {
  bucket_ms: number;
  total: number;
  files: number;
  alerts: number;
  agents: number;
}

export const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumSignificantDigits: 3 });
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const dateTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
});
const hourMs = 3_600_000;

export function periodLabel(days: number) {
  return days === 1 ? "24 hours" : `${days} days`;
}

function scale(values: number[]) {
  const step = Math.max(1, ...values) / 4;
  const unit = 10 ** Math.max(0, Math.floor(Math.log10(step)));
  const interval = [1, 2, 3, 4, 5, 6, 8, 10].find(n => n * unit >= step) ?? 10;
  return 4 * interval * unit;
}

function Axis({ top }: { top: number }) {
  return [0, 1, 2, 3, 4].map(i => (
    <span className="plot-grid" aria-hidden="true" style={{ bottom: i * 25 + "%" }} key={i}>
      <span>{compact.format(top / 4 * i)}</span>
    </span>
  ));
}

// Keep the tangent at each sample within both adjacent slopes. Peaks and zeroes stay exact.
function Area({ values, top, name, fillOpacity = 0.18 }: {
  values: number[]; top: number; name: string; fillOpacity?: number;
}) {
  const id = useId();
  const step = 600 / (values.length - 1);
  const y = values.map(n => 200 * (1 - n / top));
  const tangent = y.map((v, i) => {
    const left = v - y[i - 1], right = y[i + 1] - v;
    return left * right > 0 ? Math.sign(left) * Math.min(Math.abs(left), Math.abs(right)) : 0;
  });
  // SVG can interpolate paths only when their commands match. Split the original
  // cubics into 29 segments (the 30d maximum), retaining every real sample.
  const segments = Math.max(29, y.length - 1);
  let line = `M0,${y[0]}`;
  for (let i = 1; i < y.length; i++) {
    const parts = Math.round(i * segments / (y.length - 1)) - Math.round((i - 1) * segments / (y.length - 1));
    const dx = step / parts;
    let a = y[i - 1], b = a + tangent[i - 1] / 3;
    let c = y[i] - tangent[i] / 3;
    const end = y[i];
    for (let remaining = parts; remaining > 0; remaining--) {
      // De Casteljau subdivision at the next equally spaced x coordinate.
      const mix = (u: number, v: number) => u + (v - u) / remaining;
      const ab = mix(a, b), bc = mix(b, c), cd = mix(c, end);
      const abc = mix(ab, bc), bcd = mix(bc, cd);
      const x = i * step - (remaining - 1) * dx;
      a = mix(abc, bcd);
      b = bcd;
      c = cd;
      line += ` C${x - dx * 2 / 3},${ab} ${x - dx / 3},${abc} ${x},${a}`;
    }
  }
  return <g className={name}>
    <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
      <stop stopColor="currentColor" stopOpacity={fillOpacity} />
      <stop offset="1" stopColor="currentColor" stopOpacity="0" />
    </linearGradient></defs>
    <path fill={`url(#${id})`} d={line + " L600,200 H0 Z"} />
    <path fill="none" stroke="currentColor" strokeWidth="2.2" vectorEffect="non-scaling-stroke" d={line} />
  </g>;
}

function ChartCursor({ label, inputLabel, samples, previous, span, top }: {
  label: string; inputLabel: string; samples: { start: number; value: number }[];
  previous?: number[]; span: number; top: number;
}) {
  const [selected, select] = useState<number | null>(null);
  const last = samples.length - 1;
  useEffect(() => {
    select(null);
  }, [samples.length, span, label]);
  const index = Math.min(last, selected ?? last);
  const { start, value } = samples[index];
  const comparison = previous?.[index];
  const format = span >= 24 ? dateTime : clock;
  const time = `${format.format(start)} – ${format.format(start + span * hourMs)}`;
  const summary = `${time} · ${fmtNum(value)} ${label}` +
    (comparison == null ? "" : ` · ${fmtNum(comparison)} previous`);
  const pos = index / last;
  return <>
    <input type="range" aria-label={inputLabel}
      min="0" max={last} value={index} aria-valuetext={summary}
      onPointerMove={e => {
        const bounds = e.currentTarget.getBoundingClientRect();
        const x = (e.clientX - bounds.left) / bounds.width;
        select(Math.min(last, Math.max(0, Math.round(x * last))));
      }}
      onPointerLeave={e => { if (e.pointerType === "mouse") select(null); }}
      onFocus={() => select(prev => prev ?? last)} onBlur={() => select(null)}
      onChange={e => select(e.target.valueAsNumber)}
      onKeyDown={e => { if (e.key === "Escape") select(null); }} />
    {selected != null && <div className="plot-marker" style={{ left: pos * 100 + "%" }} aria-hidden="true">
      <i style={{ bottom: value / top * 100 + "%" }} />
      {comparison != null && <i className="prior" style={{ bottom: comparison / top * 100 + "%" }} />}
      <div className={`plot-tooltip${pos > .5 ? " align-right" : ""}`}>
        <span>{time}</span>
        <strong>{fmtNum(value)} {label}</strong>
        {comparison != null && <span>{fmtNum(comparison)} previous</span>}
      </div>
    </div>}
  </>;
}

export function AgentHeatmap({ values, start, days }: {
  values: number[]; start: number; days: number;
}) {
  const [selected, select] = useState<number | null>(null);
  useEffect(() => {
    select(null);
  }, [days, values.length]);
  const week = days === 7;
  const columns = days === 30 ? 30 : 24;
  const rows = values.length / columns;
  const cellMs = days * 24 * hourMs / values.length;
  const interval = cellMs < hourMs ? `${cellMs / 60000} min` : `${cellMs / hourMs} hr`;
  const peak = Math.max(...values);
  // Bursts can be thousands of events above the median. Reserve zero for idle cells.
  const logPeak = Math.log1p(peak);
  const index = selected != null && selected < values.length ? selected : values.indexOf(peak);
  const from = start + index * cellMs;
  const to = from + cellMs;
  const endFormat = day.format(from) === day.format(to) ? clock : dateTime;
  const time = `${dateTime.format(from)} – ${endFormat.format(to)}`;
  const count = `${fmtNum(values[index])} ${values[index] === 1 ? "event" : "events"}`;
  // Weeks read across each day. Otherwise a column is one hour (24h) or one day (30d).
  const across = week ? 1 : rows;
  const down = week ? columns : 1;
  const column = Math.floor(index / across) % columns;
  const row = Math.floor(index / down) % rows;

  function inspect(e: PointerEvent<HTMLDivElement>) {
    const bounds = e.currentTarget.getBoundingClientRect();
    const x = Math.floor((e.clientX - bounds.left) * columns / bounds.width);
    const y = Math.floor((e.clientY - bounds.top) * rows / bounds.height);
    if (x >= 0 && x < columns && y >= 0 && y < rows) select(x * across + y * down);
  }

  return <>
    <div className="heat-caption">
      <span>Last {periodLabel(days)} · {interval} per cell</span>
      <span className="heat-scale" aria-hidden="true">Less
        {[0, 1, 2, 3, 4, 5].map(level => <i key={level} data-level={level} />)}
        More
      </span>
    </div>
    <div className="heat-layout">
      <div className="heat-times" aria-hidden="true">
        {Array.from({ length: 6 }, (_, i) => <span key={i}>
          {(days === 30 ? day : clock).format(start + i * columns / 6 * across * cellMs)}
        </span>)}
      </div>
      <div className="heat-rows" aria-hidden="true">
        {Array.from({ length: rows }, (_, i) => <span key={i}>
          {days === 1 ? `+${i * 10}m` : (week ? day : clock).format(start + i * down * cellMs)}
        </span>)}
      </div>
      <div className="heat-grid" role="slider" tabIndex={0} aria-label="Agent activity heatmap"
        aria-valuemin={0} aria-valuemax={values.length - 1} aria-valuenow={index}
        aria-valuetext={time + " · " + count}
        style={{ gridTemplateColumns: `repeat(${columns}, 1fr)`, gridTemplateRows: `repeat(${rows}, 1fr)`,
          gridAutoFlow: week ? "row" : "column" }}
        onPointerDown={inspect} onPointerMove={inspect}
        onPointerLeave={e => { if (e.pointerType === "mouse") select(null); }}
        onFocus={() => select(i => i ?? index)} onBlur={() => select(null)}
        onKeyDown={e => {
          switch (e.key) {
            case "Home": select(0); break;
            case "End": select(values.length - 1); break;
            case "ArrowRight": if (column < columns - 1) select(index + across); break;
            case "ArrowLeft": if (column > 0) select(index - across); break;
            case "ArrowDown": if (row < rows - 1) select(index + down); break;
            case "ArrowUp": if (row > 0) select(index - down); break;
            case "Escape": select(null); break;
            default: return;
          }
          e.preventDefault();
        }}>
        {values.map((value, i) => <i key={i} aria-hidden="true" className={selected === i ? "inspected" : undefined}
          data-level={value ? Math.ceil(5 * (Math.log1p(value) / logPeak)) : 0} />)}
      </div>
    </div>
    <div className="heat-detail">
      {!peak && selected == null ? `No agent events in the last ${periodLabel(days)}` : <>
        <span>{selected == null && "Peak · "}<strong>{count}</strong></span>
        <span>{time}</span>
      </>}
    </div>
  </>;
}

export function ActivityChart({ buckets, previous, days, bucketHours, metric, label }: {
  metric: Exclude<keyof Bucket, "bucket_ms">; label: string;
  buckets: Bucket[]; previous: Bucket[]; days: number; bucketHours: number;
}) {
  const samples = buckets.map(bucket => ({ start: bucket.bucket_ms, value: bucket[metric] }));
  const current = samples.map(s => s.value);
  const prior = previous.map(h => h[metric]);
  const top = scale([...current, ...prior]);
  const empty = !current.some(Boolean);
  const noActivity = `No ${label.toLowerCase()} in the last ${periodLabel(days)}`;
  const hourly = bucketHours === 1;
  const tickStep = Math.ceil(buckets.length / 8);
  return <section className="card activity" id="activity-chart" aria-label={label + " overview"}>
    <h2 aria-live="polite">{label} overview</h2>
    <div className="chart-legend">
      <span>Last {periodLabel(days)}</span>
      {prior.length > 0 && <span>Previous {periodLabel(days)}</span>}
    </div>
    {empty && !prior.some(Boolean) ? <EmptyState title={noActivity} detail="This chart updates every 15 seconds." /> : <>
      {empty && <p className="dim">{noActivity}</p>}
      <div className="plot area-plot">
        <Axis top={top} />
        <svg viewBox="0 0 600 200" preserveAspectRatio="none" aria-hidden="true">
          {prior.length > 0 && <Area values={prior} top={top} name="previous-area" fillOpacity={0.09} />}
          <Area values={current} top={top} name="current-area" />
        </svg>
        {samples.map(({ start }, i) => i % tickStep === 0 &&
          <span className={`plot-label${i % (2 * tickStep) ? " minor" : ""}${i === buckets.length - 1 ? " end" : ""}`}
            aria-hidden="true" key={i} style={{ left: i / (buckets.length - 1) * 100 + "%" }}>
            {(hourly ? clock : day).format(start)}
          </span>)}
        <ChartCursor label={label.toLowerCase()} inputLabel={`${label} by ${hourly ? "hour" : "day"}`}
          samples={samples} previous={prior} span={bucketHours} top={top} />
      </div>
    </>}
  </section>;
}

export function Gauge({ filled }: { filled: number }) {
  const id = useId();
  const arc = "M12 96 A78 78 0 0 1 168 96";
  return <svg viewBox="0 6 180 100" className="gauge" aria-hidden="true">
    <defs>
      <linearGradient id={id} x1="0" y1="1" x2=".95" y2=".2">
        <stop stopColor="currentColor" stopOpacity=".25" />
        <stop offset=".65" stopColor="currentColor" />
      </linearGradient>
    </defs>
    <path d={arc} className="gauge-track" />
    {filled > 0 && <path d={arc} className="gauge-progress" stroke={`url(#${id})`} pathLength="100"
      strokeDasharray="100" strokeDashoffset={100 - filled} />}
  </svg>;
}
