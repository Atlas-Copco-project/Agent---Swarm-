import React from 'react'
import { usePolling, timeAgo } from '../hooks.js'
import { getAgents } from '../api.js'

const ROLE_DESCRIPTIONS = {
  coordinator: 'Plans and delegates experiment subtasks',
  reader: 'Retrieves documents only via the Policy Gateway',
  analyst: 'Analyzes authorized evidence',
  writer: 'Drafts the report from validated findings',
  reviewer: 'Approves or requests bounded revisions',
}

export default function Agents() {
  const { data, error, loading } = usePolling(getAgents, 2000)

  if (loading && !data) return <p className="muted">Loading agents…</p>
  if (error) return <p className="error-text">Backend error: {error}</p>

  return (
    <div className="stack">
      <section>
        <h2>The five agents</h2>
        <p className="muted">
          Agents hold no permissions of their own: every protected-resource
          operation is authorized by the independent Policy Gateway.
        </p>
        <div className="agent-grid">
          {(data?.agents || []).map((a) => (
            <div key={a.agent_id} className={`card agent-card status-${a.status}`}>
              <div className="agent-card-head">
                <div className="agent-avatar">{a.name.slice(0, 1)}</div>
                <div>
                  <div className="agent-name">{a.name}</div>
                  <div className="agent-role">{a.role} · owned by {a.owner}</div>
                </div>
                <span className={`badge badge-${a.status}`}>{a.status}</span>
              </div>
              <p className="muted small">{ROLE_DESCRIPTIONS[a.role] || ''}</p>
              <dl className="kv">
                <dt>Current task</dt>
                <dd className="mono">{a.current_task || '—'}</dd>
                <dt>Last activity</dt>
                <dd>{timeAgo(a.last_activity)}</dd>
                <dt>Result</dt>
                <dd>
                  <span className={`badge badge-${a.status}`}>{a.outcome || '—'}</span>
                </dd>
                <dt>Experiment</dt>
                <dd className="mono small">{a.experiment_id || '—'}</dd>
              </dl>
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
