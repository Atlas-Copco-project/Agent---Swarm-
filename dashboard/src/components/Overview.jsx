import React from 'react'
import { usePolling, timeAgo, shortId } from '../hooks.js'
import { getDashboard, getAgents, listExperiments, getAudit } from '../api.js'

function Tile({ label, value, tone = 'default' }) {
  return (
    <div className={`tile tone-${tone}`}>
      <div className="tile-value">{value ?? '—'}</div>
      <div className="tile-label">{label}</div>
    </div>
  )
}

export default function Overview({ onOpenExperiment }) {
  const dashboard = usePolling(getDashboard, 2500)
  const agents = usePolling(getAgents, 3000)
  const experiments = usePolling(() => listExperiments(8), 3000)
  const audit = usePolling(() => getAudit(null, 8), 3000)

  if (dashboard.loading && !dashboard.data) return <p className="muted">Loading overview…</p>
  if (dashboard.error) return <p className="error-text">Backend error: {dashboard.error}</p>
  const d = dashboard.data

  return (
    <div className="stack">
      <section>
        <h2>Simulation overview</h2>
        <div className="tile-grid">
          <Tile label="Total experiments" value={d.total_experiments} />
          <Tile label="Running" value={d.running} tone="accent" />
          <Tile label="Completed" value={d.completed} tone="success" />
          <Tile label="Failed" value={d.failed} tone="danger" />
          <Tile label="Stopped" value={d.stopped} tone="warn" />
          <Tile label="Security incidents" value={d.incidents} tone="danger" />
        </div>
      </section>

      <section>
        <h2>Security posture</h2>
        <div className="tile-grid">
          <Tile label="Allowed requests" value={d.security?.allowed_requests} tone="success" />
          <Tile label="Denied requests" value={d.security?.denied_requests} tone="danger" />
          <Tile label="Open incidents" value={d.security?.open_incidents} tone="warn" />
          <Tile label="Awaiting review" value={d.security?.flagged_for_review} tone="warn" />
          <Tile label="Active suspensions" value={d.security?.active_suspensions} tone="danger" />
        </div>
      </section>

      <section className="two-col">
        <div>
          <h2>Agent activity</h2>
          <div className="agent-strip">
            {(agents.data?.agents || []).map((a) => (
              <div key={a.agent_id} className={`agent-chip status-${a.status}`}>
                <span className="agent-name">{a.name}</span>
                <span className="agent-role">{a.role}</span>
                <span className={`badge badge-${a.status}`}>{a.status}</span>
                <span className="muted small">{a.current_task || 'idle'}</span>
              </div>
            ))}
          </div>
        </div>
        <div>
          <h2>Latest policy decisions</h2>
          <table className="table">
            <thead>
              <tr><th>Decision</th><th>Agent</th><th>Resource</th><th>When</th></tr>
            </thead>
            <tbody>
              {(audit.data?.decisions || []).map((dec) => (
                <tr key={dec.decision_id}>
                  <td><span className={`badge badge-${dec.decision === 'ALLOWED' ? 'succeeded' : 'failed'}`}>{dec.decision}</span></td>
                  <td>{dec.agent_id || '—'}</td>
                  <td>{dec.resource_id || '—'}</td>
                  <td className="muted">{timeAgo(dec.timestamp)}</td>
                </tr>
              ))}
              {(audit.data?.decisions || []).length === 0 && (
                <tr><td colSpan="4" className="muted">No policy decisions yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h2>Recent experiments</h2>
        <table className="table">
          <thead>
            <tr><th>Experiment</th><th>Status</th><th>Objective</th><th>Created</th></tr>
          </thead>
          <tbody>
            {(experiments.data?.experiments || []).map((e) => (
              <tr key={e.experiment_id} className="row-link" onClick={() => onOpenExperiment(e.experiment_id)}>
                <td className="mono">{shortId(e.experiment_id)}</td>
                <td><span className={`badge badge-${e.status}`}>{e.status}</span></td>
                <td className="truncate">{e.objective}</td>
                <td className="muted">{timeAgo(e.created_at)}</td>
              </tr>
            ))}
            {(experiments.data?.experiments || []).length === 0 && (
              <tr><td colSpan="4" className="muted">No experiments yet — create one in the Experiments tab.</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  )
}
