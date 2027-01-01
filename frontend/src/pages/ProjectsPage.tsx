import { useMemo, useState } from "react";
import { Activity, FileDiff, Folder, FolderGit2, GitBranch } from "lucide-react";
import { useResource } from "../api";
import { PeriodControls, useTabIndicator } from "../components/TabIndicator";
import { EmptyState, LoadState, PageHeader, fmtNum, fmtTime } from "../components/ui";
import type { ProjectRecord, ProjectsResponse } from "../types";
import "./projects.css";

type LocationFilter = "all" | "workspace" | "t3" | "external";
type StatusFilter = "all" | "active" | "idle" | "dirty" | "missing";

const periodOptions = [
  { value: 0, label: "All" },
  { value: 1, label: "24h" },
  { value: 7, label: "7d" },
  { value: 30, label: "30d" },
] as const;

const locationTabs: readonly { key: LocationFilter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "workspace", label: "Workspace" },
  { key: "t3", label: "T3 Code" },
  { key: "external", label: "External" },
];

function locationLabel(location: string): string {
  if (location === "workspace") return "workspace";
  if (location === "nested") return "nested";
  if (location === "t3") return "T3";
  return "external";
}

function fmtShortDate(ts?: string | null): string {
  if (!ts) return "No activity";
  return fmtTime(ts);
}

function matchesLocation(project: ProjectRecord, loc: LocationFilter): boolean {
  if (loc === "all") return true;
  if (loc === "workspace") return project.location === "workspace" || project.location === "nested";
  if (loc === "t3") return project.has_t3 || project.location === "t3";
  return project.location === "external";
}

function matchesStatus(project: ProjectRecord, status: StatusFilter): boolean {
  if (status === "all") return true;
  if (status === "dirty") return (project.git?.dirty_count ?? 0) > 0;
  return project.status === status;
}

export function ProjectsPage() {
  const [days, setDays] = useState(0);
  const [query, setQuery] = useState("");
  const [location, setLocation] = useState<LocationFilter>("all");
  const [status, setStatus] = useState<StatusFilter>("all");
  const { data, loading, error, reload } = useResource<ProjectsResponse>(`/api/projects?days=${days}`, undefined, true);
  const locIndicator = useTabIndicator<HTMLDivElement>(location, 'button[aria-pressed="true"]');

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.projects ?? []).filter(p => {
      if (!matchesLocation(p, location)) return false;
      if (!matchesStatus(p, status)) return false;
      if (!q) return true;
      return (
        p.name.toLowerCase().includes(q)
        || p.key.toLowerCase().includes(q)
        || p.path.toLowerCase().includes(q)
        || (p.git?.branch ?? "").toLowerCase().includes(q)
      );
    });
  }, [data, query, location, status]);

  const hasFilters = Boolean(query.trim() || location !== "all" || status !== "all");
  const periodLabel = days === 0 ? "all recorded history" : days === 1 ? "last 24 hours" : `last ${days} days`;

  return (
    <>
      <PageHeader
        title="Projects"
        subtitle={`Inventory across workspace folders, T3 Code projects, and configured roots · ${periodLabel}`}
        actions={
          <PeriodControls
            value={days}
            onChange={setDays}
            loading={loading}
            reload={reload}
            options={periodOptions}
          />
        }
      />

      <LoadState label="projects" loading={loading && !data} error={error} retry={reload} />

      {data && (
        <>
          <div className="projects-kpis" role="group" aria-label="Project summary">
            <div className="card">
              <span className="metric-name">Total projects</span>
              <strong>{fmtNum(data.summary.total)}</strong>
            </div>
            <div className="card">
              <span className="metric-name">Active</span>
              <strong>{fmtNum(data.summary.active)}</strong>
            </div>
            <div className="card">
              <span className="metric-name">Uncommitted Git</span>
              <strong>{fmtNum(data.summary.dirty_git)}</strong>
            </div>
            <div className="card">
              <span className="metric-name">In T3 Code</span>
              <strong>{fmtNum(data.summary.in_t3)}</strong>
            </div>
          </div>

          <section className="card" aria-label="Project filters">
            <div className="project-filters">
              <div className="field">
                <label htmlFor="project-search">Search projects</label>
                <input
                  id="project-search"
                  className="input"
                  type="search"
                  placeholder="Name, path, or branch"
                  value={query}
                  onChange={e => setQuery(e.target.value)}
                />
              </div>
              <div className="field">
                <span className="sr-only">Location filter</span>
                <div className="segmented-tabs project-location-tabs" role="group" aria-label="Project location" ref={locIndicator.containerRef}>
                  <span className="tab-indicator control-indicator" aria-hidden="true" ref={locIndicator.indicatorRef} />
                  {locationTabs.map(tab => (
                    <button
                      key={tab.key}
                      type="button"
                      className="btn btn-sm"
                      aria-pressed={location === tab.key}
                      onClick={() => setLocation(tab.key)}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="field">
                <label htmlFor="project-status">Status</label>
                <select id="project-status" className="select" value={status} onChange={e => setStatus(e.target.value as StatusFilter)}>
                  <option value="all">All statuses</option>
                  <option value="active">Active</option>
                  <option value="idle">Idle</option>
                  <option value="dirty">Uncommitted Git</option>
                  <option value="missing">Missing path</option>
                </select>
              </div>
            </div>
            <div className="filter-foot">
              <span className="muted" role="status">
                {fmtNum(filtered.length)} of {fmtNum(data.summary.total)} {data.summary.total === 1 ? "project" : "projects"}
                {data.summary.missing > 0 ? ` · ${fmtNum(data.summary.missing)} missing path` : ""}
              </span>
              <button
                type="button"
                className="btn btn-sm"
                disabled={!hasFilters}
                onClick={() => { setQuery(""); setLocation("all"); setStatus("all"); }}
              >
                Clear filters
              </button>
            </div>
          </section>

          {filtered.length === 0 ? (
            <section className="card">
              <EmptyState
                title={hasFilters ? "No matching projects" : "No projects discovered"}
                detail={hasFilters ? "Clear the filters or try a different search." : "Add directories under your workspace or configure MUXCEUS_PROJECT_ROOTS."}
              />
            </section>
          ) : (
            <div className="projects-grid">
              {filtered.map(project => {
                const Icon = project.git?.is_repo ? FolderGit2 : Folder;
                const statusTone = project.status === "active" ? "emerald" : project.status === "missing" ? "rose" : "slate";
                const dirty = project.git?.dirty_count ?? 0;
                const liveHref = `#live?project=${encodeURIComponent(project.filter_key)}`;
                const filesHref = `#files?project=${encodeURIComponent(project.filter_key)}`;
                return (
                  <article key={project.path} className="card project-card">
                    <div className="project-card-head">
                      <div className="project-card-title">
                        <Icon size={18} aria-hidden="true" />
                        <h2 title={project.name}>{project.name}</h2>
                      </div>
                      <div className="project-badges">
                        <span className="badge badge-slate">{locationLabel(project.location)}</span>
                        <span className={`badge badge-${statusTone}`}>{project.status}</span>
                      </div>
                    </div>

                    <p className="project-path" title={project.path}>{project.path}</p>

                    <div className="project-git">
                      {project.git?.is_repo ? (
                        <>
                          <span className="project-git-branch">
                            <GitBranch size={13} aria-hidden="true" />
                            <span>{project.git.branch || "detached"}</span>
                          </span>
                          {dirty > 0 ? (
                            <span className="badge badge-amber">{fmtNum(dirty)} dirty</span>
                          ) : (
                            <span className="dim">clean</span>
                          )}
                        </>
                      ) : (
                        <span className="dim">{project.exists ? "Not a git repo" : "Folder missing on disk"}</span>
                      )}
                    </div>

                    <dl className="project-stats">
                      <div>
                        <dt>Events</dt>
                        <dd>{fmtNum(project.events)}</dd>
                      </div>
                      <div>
                        <dt>File changes</dt>
                        <dd>{fmtNum(project.file_changes)}</dd>
                      </div>
                      <div>
                        <dt>Last activity</dt>
                        <dd>{fmtShortDate(project.last_activity_ts || project.git?.last_commit_at)}</dd>
                      </div>
                    </dl>

                    <div className="project-card-foot">
                      <span className="project-sources">{project.sources.join(" · ")}</span>
                      <div className="project-card-links">
                        <a className="btn btn-sm" href={liveHref} aria-label={`View events for ${project.name}`}>
                          <Activity size={13} aria-hidden="true" /> Events
                        </a>
                        <a className="btn btn-sm" href={filesHref} aria-label={`View files for ${project.name}`}>
                          <FileDiff size={13} aria-hidden="true" /> Files
                        </a>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}

          {data.summary.system_buckets > 0 && (
            <p className="dim projects-note">
              {fmtNum(data.summary.system_buckets)} system {data.summary.system_buckets === 1 ? "bucket" : "buckets"} ({fmtNum(data.summary.system_events)} events from agent state/config directories such as hermes, t3-code, and .gemini) are excluded from the project catalog.
            </p>
          )}
        </>
      )}
    </>
  );
}
