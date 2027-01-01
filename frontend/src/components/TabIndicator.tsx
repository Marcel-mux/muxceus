import { RefreshCw } from "lucide-react";
import { useLayoutEffect, useRef, type RefObject } from "react";

function offsetWithin(el: HTMLElement, container: HTMLElement) {
  let x = 0;
  let y = 0;
  let cur: HTMLElement | null = el;
  while (cur && cur !== container) {
    x += cur.offsetLeft;
    y += cur.offsetTop;
    const parent = cur.offsetParent as HTMLElement | null;
    if (parent && parent !== container) {
      x += parent.clientLeft;
      y += parent.clientTop;
    }
    cur = parent;
  }
  if (cur !== container) {
    const er = el.getBoundingClientRect();
    const cr = container.getBoundingClientRect();
    return {
      x: er.left - cr.left - container.clientLeft + container.scrollLeft,
      y: er.top - cr.top - container.clientTop + container.scrollTop,
      width: el.offsetWidth,
      height: el.offsetHeight,
    };
  }
  return { x, y, width: el.offsetWidth, height: el.offsetHeight };
}

/** Measures the active item inside a container and glides a transform-based indicator to it. */
export function useTabIndicator<T extends HTMLElement>(
  activeKey: string | number,
  selector: string,
  layoutKey?: string | number | boolean,
): { containerRef: RefObject<T>; indicatorRef: RefObject<HTMLSpanElement> } {
  const containerRef = useRef<T>(null);
  const indicatorRef = useRef<HTMLSpanElement>(null);
  const stateRef = useRef<{ key: string | number; visible: boolean }>({ key: activeKey, visible: false });

  useLayoutEffect(() => {
    const container = containerRef.current;
    const indicator = indicatorRef.current;
    if (!container || !indicator) return;

    let observedActive: HTMLElement | null = null;
    let lastRect: { x: number; y: number; width: number; height: number } | null = null;
    const ro = new ResizeObserver(() => measure(false));

    function measure(allowAnimate: boolean) {
      const active = container!.querySelector<HTMLElement>(selector);
      if (!active || active.offsetWidth === 0 || active.offsetHeight === 0) {
        stateRef.current.visible = false;
        lastRect = null;
        indicator!.dataset.moving = "false";
        indicator!.style.opacity = "0";
        container!.removeAttribute("data-indicator-ready");
        return;
      }

      if (active !== observedActive) {
        if (observedActive) ro.unobserve(observedActive);
        ro.observe(active);
        observedActive = active;
      }

      const rect = offsetWithin(active, container!);
      if (
        !allowAnimate &&
        lastRect &&
        rect.x === lastRect.x &&
        rect.y === lastRect.y &&
        rect.width === lastRect.width &&
        rect.height === lastRect.height
      ) {
        return;
      }
      lastRect = rect;

      const shouldAnimate = allowAnimate && stateRef.current.visible && stateRef.current.key !== activeKey;
      indicator!.dataset.moving = shouldAnimate ? "true" : "false";
      indicator!.style.width = `${rect.width}px`;
      indicator!.style.height = `${rect.height}px`;
      indicator!.style.transform = `translate3d(${rect.x}px, ${rect.y}px, 0)`;
      indicator!.style.opacity = "1";
      container!.dataset.indicatorReady = "true";
      stateRef.current = { key: activeKey, visible: true };
    }

    ro.observe(container);
    measure(true);
    return () => ro.disconnect();
  }, [activeKey, selector, layoutKey]);

  return { containerRef, indicatorRef };
}

export interface PeriodOption {
  value: number;
  label: string;
}

const DEFAULT_PERIODS: readonly PeriodOption[] = [
  { value: 1, label: "24h" },
  { value: 7, label: "7d" },
  { value: 30, label: "30d" },
];

export function PeriodControls({
  value,
  onChange,
  loading,
  reload,
  options = DEFAULT_PERIODS,
}: {
  value: number;
  onChange: (days: number) => void;
  loading: boolean;
  reload: () => void;
  options?: readonly PeriodOption[];
}) {
  const { containerRef, indicatorRef } = useTabIndicator<HTMLDivElement>(value, 'button[aria-pressed="true"]');
  return (
    <div className="period-controls">
      <div ref={containerRef} className="segmented-tabs period-tabs" role="group" aria-label="Reporting period">
        <span ref={indicatorRef} className="tab-indicator period-indicator" aria-hidden="true" />
        {options.map(period => (
          <button
            key={period.value}
            type="button"
            className="btn"
            aria-pressed={value === period.value}
            onClick={() => onChange(period.value)}
          >
            {period.label}
          </button>
        ))}
      </div>
      <button type="button" className="btn period-refresh" onClick={reload}
        disabled={loading} aria-busy={loading} aria-label="Refresh">
        <RefreshCw size={15} aria-hidden="true" />
        <span>Refresh</span>
      </button>
    </div>
  );
}
