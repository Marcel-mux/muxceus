import { useLayoutEffect, useId, useRef, type ReactNode } from "react";
import { Brand } from "./Brand";
import "./loading.css";
import { CircleAlert, RefreshCw, X } from "lucide-react";

const dateFormat = new Intl.DateTimeFormat("en-GB", {
  month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
});

export function fmtTime(ts?: string | null) {
  if (!ts) return "–";
  const date = new Date(ts);
  return Number.isNaN(date.getTime()) ? ts : dateFormat.format(date);
}

export function fmtBytes(bytes?: number | null, gbFractionDigits = 2): string {
  if (bytes == null || bytes < 0) return "–";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(gbFractionDigits)} GB`;
}

export function fmtNum(n?: number | null) {
  return (n ?? 0).toLocaleString("en-US");
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return (
    <header className="page-header">
      <div><h1>{title}</h1>{subtitle && <p className="muted">{subtitle}</p>}</div>
      {actions && <div className="actions">{actions}</div>}
    </header>
  );
}

function LoadingMark() {
  return <span className="loading-mark" aria-hidden="true"><Brand markOnly /></span>;
}

// Reserve the original button label's footprint while the mark is showing.
export function BusyLabel({ pending, children }: { pending?: string; children: ReactNode }) {
  if (!pending) return <>{children}</>;
  return <>
    <span className="busy-placeholder" aria-hidden="true">{children}</span>
    <span className="sr-only">{pending}</span>
    <LoadingMark />
  </>;
}

export function RefreshButton({ loading, onClick }: { loading: boolean; onClick: () => void }) {
  return (
    <button type="button" className="btn refresh" onClick={onClick} disabled={loading} aria-label={loading ? "Updating…" : "Refresh"}>
      <BusyLabel pending={loading ? "Updating…" : undefined}>
        <RefreshCw size={15} aria-hidden="true" /> <span className="refresh-label">Refresh</span>
      </BusyLabel>
    </button>
  );
}

export function LoadState({ loading, error, retry, label }: {
  loading: boolean; error: string; retry: () => void; label: string;
}) {
  if (error) return (
    <div className="alert alert-error" role="alert">
      <CircleAlert size={16} aria-hidden="true" />
      <span>Could not load {label}. {error}</span>
      <button className="btn btn-sm" onClick={retry}>Try again</button>
    </div>
  );
  return loading ? (
    <div className="loading-state" role="status">
      <LoadingMark />
      <span className="sr-only">Loading {label}…</span>
    </div>
  ) : null;
}

export function EmptyState({ title, detail }: { title: string; detail?: string }) {
  return <div className="empty-state"><strong>{title}</strong>{detail && <p className="muted">{detail}</p>}</div>;
}

export function SeverityBadge({ severity }: { severity: string }) {
  const color = severity === "critical" ? "rose" : severity === "warning" ? "amber" : "slate";
  return <span className={`badge badge-${color}`}>{severity}</span>;
}

export function ConfidenceBadge({ confidence }: { confidence?: string | null }) {
  return <span className="muted confidence">{confidence || "Unknown"}</span>;
}

export function DiffViewer({ diff }: { diff?: string | null }) {
  if (!diff?.trim()) return <p className="muted">No diff was captured for this change.</p>;
  return (
    <div className="diff-box" tabIndex={0} role="region" aria-label="File differences">
      {diff.split("\n").map((line, i) => {
        const kind = /^(\+\+\+|---)/.test(line) ? "meta" : line.startsWith("@@") ? "hunk"
          : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "";
        return <div key={i} className={`diff-line diff-${kind}`}>{line || " "}</div>;
      })}
    </div>
  );
}

export function useModalDialog() {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return ref;
}

interface ModalProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  busy?: boolean;
}

export function Modal({ title, onClose, children, footer, busy }: ModalProps) {
  const ref = useModalDialog();
  const heading = useId();
  return (
    <dialog className="modal-card" aria-labelledby={heading} ref={ref}
      onCancel={e => { e.preventDefault(); if (!busy) onClose(); }}
      onClick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div className="modal-content">
        <div className="card-header">
          <h2 id={heading}>{title}</h2>
          {!busy && <button className="icon-btn" type="button" onClick={onClose} aria-label="Close"><X size={18} /></button>}
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-footer">{footer}</div>}
      </div>
    </dialog>
  );
}

export function ConfirmModal({
  open, title, description, danger, confirmLabel = "Confirm", busy = false, children, onConfirm, onCancel,
}: {
  open: boolean;
  title: string;
  description: string;
  danger?: boolean;
  confirmLabel?: string;
  busy?: boolean;
  children?: ReactNode;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  if (!open) return null;
  return (
    <Modal title={title} busy={busy} onClose={onCancel} footer={<>
      <button type="button" className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
      <button type="button" className={`btn ${danger ? "btn-danger" : "btn-primary"}`} onClick={onConfirm} disabled={busy}>
        <BusyLabel pending={busy ? "Working…" : undefined}>{confirmLabel}</BusyLabel>
      </button>
    </>}>
      <p>{description}</p>
      {children}
    </Modal>
  );
}
