import { useState } from "react";
import { Lock, Search } from "lucide-react";
import { apiFetch, errorMessage, useResource } from "../api";
import {
  BusyLabel, ConfidenceBadge, DiffViewer, EmptyState, LoadState, Modal, PageHeader, RefreshButton,
  fmtBytes, fmtNum, fmtTime,
} from "../components/ui";
import type { FileChangeRecord, SnapshotStats } from "../types";

interface FileHistory {
  changes: FileChangeRecord[];
  projects: string[];
  snapshots: SnapshotStats;
  watch_root?: string;
}

interface RollbackPreview {
  can_rollback: boolean;
  strategy: string;
  reason: string;
  diff: string;
  file_change: FileChangeRecord;
}

const emptyFilters = { q: "", project: "", op: "", confidence: "" };
const limit = 120;

function canPreview(file: FileChangeRecord) {
  return !file.is_sensitive && !file.rolled_back_at && Boolean(file.snapshot_id || file.is_git_repo);
}

function RollbackDialog({ file, close, reload }: {
  file: FileChangeRecord;
  close: () => void;
  reload: () => void;
}) {
  const url = `/api/files/${file.id}/rollback`;
  const preview = useResource<RollbackPreview>(`${url}-preview`);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);
  const { data } = preview;
  const allowed = data?.can_rollback && !preview.error && !preview.loading && !result;
  const label = data?.strategy === "snapshot_delete" ? "Delete file"
    : data?.strategy === "git_checkout" ? "Restore from Git" : "Restore snapshot";

  async function confirm() {
    if (!allowed || busy) return;
    setBusy(true);
    try {
      const response = await apiFetch<{ message: string }>(url, { method: "POST" });
      setResult({ ok: true, message: response.message });
    } catch (error) {
      setResult({ ok: false, message: errorMessage(error) });
    } finally {
      setBusy(false);
      reload();
    }
  }

  const title = result ? (result.ok ? "Rollback complete" : "Could not confirm rollback")
    : data && !data.can_rollback ? "Rollback unavailable" : "Review rollback";

  return (
    <Modal title={title} onClose={close} busy={busy} footer={<>
      <button className="btn" onClick={close} disabled={busy}>{allowed ? "Cancel" : "Done"}</button>
      {allowed && <button className="btn btn-danger" onClick={confirm} disabled={busy}>
        <BusyLabel pending={busy ? "Working…" : undefined}>{label}</BusyLabel>
      </button>}
    </>}>
      <p className="mono">{file.file_path}</p>
      {result ? (
        <div className={`alert ${result.ok ? "alert-ok" : "alert-error"}`} role={result.ok ? "status" : "alert"}>
          {result.message}
        </div>
      ) : (
        <>
          <LoadState label="rollback preview" loading={preview.loading} error={preview.error} retry={preview.reload} />
          {data && (
            <>
              <p>{data.reason}</p>
              {allowed && (
                <>
                  {data.strategy === "git_checkout" && <p className="muted">Current changes relative to Git HEAD</p>}
                  <DiffViewer diff={data.diff} />
                </>
              )}
            </>
          )}
        </>
      )}
    </Modal>
  );
}

export function FilesRollbackPage({ initialProject = "" }: { initialProject?: string }) {
  const [path, setPath] = useState("");
  const [filters, setFilters] = useState({ ...emptyFilters, project: initialProject });
  const [selected, setSelected] = useState<{ file: FileChangeRecord; mode: "details" | "rollback" } | null>(null);
  const params = new URLSearchParams({ limit: String(limit) });
  for (const [name, value] of Object.entries(filters)) {
    if (value) params.set(name, value);
  }
  const { data, error, loading, reload } = useResource<FileHistory>(`/api/files?${params}`);
  const snapshots = data?.snapshots;
  const filtered = Object.values(filters).some(Boolean);
  const projects = new Set(data?.projects);
  if (filters.project) projects.add(filters.project);
  const file = selected?.file;

  function search() {
    const q = path.trim();
    if (q === filters.q) reload();
    else setFilters({ ...filters, q });
  }

  function clear() {
    setPath("");
    setFilters(emptyFilters);
  }

  const watchRoot = data?.watch_root;
  return (
    <>
      <PageHeader
        title="Files & rollback"
        subtitle={snapshots
          ? `${fmtNum(snapshots.count)} ${snapshots.count === 1 ? "snapshot" : "snapshots"} · ${fmtBytes(snapshots.total_gz_bytes)} / ${fmtBytes(snapshots.quota_bytes)}`
          : watchRoot ? `File history under ${watchRoot}` : "File history"}
        actions={<RefreshButton loading={loading} onClick={search} />}
      />

      <section className="card" aria-label="File filters">
        <form className="filters" onSubmit={e => { e.preventDefault(); search(); }}>
          <div className="field">
            <label htmlFor="file-path">File path</label>
            <input id="file-path" className="input" type="search" placeholder="Path or filename" value={path}
              onChange={e => {
                setPath(e.target.value);
                if (!e.target.value) setFilters({ ...filters, q: "" });
              }} />
          </div>
          <div className="field">
            <label htmlFor="file-project">Project</label>
            <select id="file-project" className="select" value={filters.project} title={filters.project || undefined}
              onChange={e => setFilters({ ...filters, project: e.target.value, q: path.trim() })}>
              <option value="">All</option>
              {[...projects].filter(Boolean).map(p => <option key={p}>{p}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="file-op">Operation</label>
            <select id="file-op" className="select" value={filters.op}
              onChange={e => setFilters({ ...filters, op: e.target.value, q: path.trim() })}>
              <option value="">All</option>
              <option value="create">Create</option>
              <option value="modify">Modify</option>
              <option value="delete">Delete</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="file-confidence">Confidence</label>
            <select id="file-confidence" className="select" value={filters.confidence}
              onChange={e => setFilters({ ...filters, confidence: e.target.value, q: path.trim() })}>
              <option value="">All</option>
              <option value="exact">Path match</option>
              <option value="inferred">Inferred</option>
              <option value="unknown">Unknown</option>
            </select>
          </div>
          <button className="btn btn-primary" type="submit"><Search size={16} aria-hidden="true" />Search</button>
        </form>
        <div className="filter-foot">
          <span className="muted" role="status">
            {data && (data.changes.length === limit ? `Latest ${limit} changes`
              : `${fmtNum(data.changes.length)} ${data.changes.length === 1 ? "change" : "changes"}`)}
            {data && (filters.q ? ` matching “${filters.q}”` : watchRoot ? ` under ${watchRoot}` : "")}
          </span>
          <button className="btn btn-sm" onClick={clear} disabled={!filtered && !path}>Clear filters</button>
        </div>
      </section>

      <LoadState label="file changes" loading={loading && !data} error={error} retry={reload} />
      {data && (
        <section className="card">
          {!data.changes.length ? (
            <EmptyState
              title={filtered ? "No matching file changes" : "No file changes recorded"}
              detail={filtered ? "Clear the filters or try another path." : "Check file tracking in Settings or refresh after a file changes."}
            />
          ) : (
            <div className="table-wrap">
              <table className="responsive file-history" aria-label="File changes">
                <thead>
                  <tr>
                    <th>File</th><th>Operation</th><th>Time</th><th>Actor</th><th>Size after</th><th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {data.changes.map(change => {
                    const tone = change.op === "delete" ? "rose" : change.op === "create" ? "emerald" : "slate";
                    const view = !change.is_sensitive && change.diff_summary ? "View diff" : "Details";
                    return (
                      <tr key={change.id}>
                        <td data-label="File">
                          <div>
                            <div className="mono">{change.file_path}</div>
                            {change.project && <div className="muted">{change.project}</div>}
                            {!!change.is_sensitive && <span className="badge badge-amber"><Lock size={12} aria-hidden="true" /> Metadata only</span>}
                          </div>
                        </td>
                        <td data-label="Operation">
                          <div>
                            <span className={`badge badge-${tone}`}>{change.op}</span>
                            {change.rolled_back_at && <div className="muted">Rolled back</div>}
                          </div>
                        </td>
                        <td data-label="Time" className="event-time">{fmtTime(change.ts)}</td>
                        <td data-label="Actor">
                          <div>
                            <div>{change.actor}</div>
                            <span className="nowrap"><span className="sr-only">Confidence </span><ConfidenceBadge confidence={change.confidence === "exact" ? "Path match" : change.confidence} /></span>
                          </div>
                        </td>
                        <td data-label="Size after" className="muted">{fmtBytes(change.size_after)}</td>
                        <td data-label="Actions">
                          <div className="actions">
                            <button className="btn btn-sm" aria-label={`${view} for ${change.file_path}`}
                              onClick={() => setSelected({ file: change, mode: "details" })}>{view}</button>
                            {canPreview(change) && (
                              <button className="btn btn-sm" aria-label={`Roll back ${change.file_path}`}
                                disabled={loading || !!error} onClick={() => setSelected({ file: change, mode: "rollback" })}>
                                Roll back
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {file && selected?.mode === "details" && (
        <Modal title="Change details" onClose={() => setSelected(null)}>
          <p className="mono">{file.file_path}</p>
          <p className="muted">{fmtTime(file.ts)} · {file.op} · {file.actor} ({file.confidence === "exact" ? "path match" : file.confidence})</p>
          <p>Size before {fmtBytes(file.size_before)} · Size after {fmtBytes(file.size_after)}</p>
          {file.rolled_back_at && <p>Rolled back {fmtTime(file.rolled_back_at)}</p>}
          {file.is_sensitive ? <p>Only metadata is available for this sensitive file.</p> : <DiffViewer diff={file.diff_summary} />}
        </Modal>
      )}
      {file && selected?.mode === "rollback" && (
        <RollbackDialog file={file} close={() => setSelected(null)} reload={reload} />
      )}
    </>
  );
}
