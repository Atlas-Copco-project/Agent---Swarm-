import React, { useState } from 'react'
import { usePolling, timeAgo, shortId } from '../hooks.js'
import { getDashboard, getAudit, getIncidents, resolveIncident } from '../api.js'

const SEVERITY_TONE = {
  critical: 'danger',
  high: 'danger',
  medium: 'warn',
  low: 'default',
}

export default function Security() {
  const dashboard = usePolling(getDashboard, 2500)
  const audit = usePolling(() => getAudit(null, 100), 2500)
  const incidents = usePolling(() => getIncidents(null, null), 2000)
  const [busyId, setBusyId] = useState(null)

  async function resolve(incidentId) {
    setBusyId(incidentId)
    try {
      await resolveIncident(incidentId)
    } catch (err) {
      alert(`Resolve failed: ${err.message}`)
    } finally {
      setBusyId(null)
    }
  }

  const d = dashboard.data

  return (
    <div className="stack">
      <section>
        <h2>Security monitoring</h2>
        <p className="muted">
          Risk signals can only revoke access — they never grant permissions.
          All authorization decisions come from the independent Policy Gateway.
        </p>
        <div className="tile-grid">
          <div className="tile tone-success">
            <div className="tile-value">{d?.security?.allowed_requests ?? '—'}</div>
            <div className="tile-label">Allowed requests</div>
          </div>
          <div className="tile tone-danger">
            <div className="tile-value">{d?.security?.denied_requests ?? '—'}</div>
            <div className="tile-label">Denied requests</div>
          </div>
          <div className="tile tone-warn">
            <div className="tile-value">{d?.security?.flagged_for_review ?? '—'}</div>
            <div className="tile-label">Awaiting human review</div>
          </div>
          <div className="tile tone-danger">
            <div className="tile-value">{d?.security?.active_suspensions ?? '—'}</div>
            <div className="tile-label">Active suspensions</div>
          </div>
        </div>
      </section>

      <section>
        <h2>Incidents</h2>
        <table className="table">
          <thead>
            <tr>
              <th>Incident</th><th>Severity</th><th>Rule</th><th>Agent</th>
              <th>Responses</th><th>Status</th><th>When</th><th></th>
            </tr>
          </thead>
          <tbody>
            {(incidents.data?.incidents || []).map((inc) => (
              <tr key={inc.incident_id}>
                <td className="mono">{shortId(inc.incident_id)}</td>
                <td><span className={`badge badge-${SEVERITY_TONE[inc.severity] || 'default'}`}>{inc.severity}</span></td>
                <td className="mono">{inc.rule_id}</td>
                <td>{inc.agent_id || '—'}</td>
                <td className="muted">{inc.responses_taken.join(', ') || '—'}</td>
                <td><span className={`badge badge-${inc.status === 'resolved' ? 'succeeded' : 'failed'}`}>{inc.status}</span></td>
                <td className="muted">{timeAgo(inc.created_at)}</td>
                <td>
                  {inc.status !== 'resolved' && (
                    <button
                      className="btn btn-small"
                      disabled={busyId === inc.incident_id}
                      onClick={() => resolve(inc.incident_id)}
                    >
                      Resolve
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {(incidents.data?.incidents || []).length === 0 && (
              <tr><td colSpan="8" className="muted">No incidents recorded.</td></tr>
            )}
          </tbody>
        </table>
      </section>

      <section>
        <h2>Policy decisions (audit trail)</h2>
        <table className="table compact">
          <thead>
            <tr><th>Decision</th><th>Agent</th><th>Role</th><th>Action</th><th>Resource</th><th>Reason</th><th>When</th></tr>
          </thead>
          <tbody>
            {(audit.data?.decisions || []).map((dec) => (
              <tr key={dec.decision_id}>
                <td><span className={`badge badge-${dec.decision === 'ALLOWED' ? 'succeeded' : 'failed'}`}>{dec.decision}</span></td>
                <td>{dec.agent_id || '—'}</td>
                <td>{dec.role || '—'}</td>
                <td className="mono">{dec.action || '—'}</td>
                <td className="mono">{dec.resource_id || '—'}</td>
                <td className="muted">{dec.reason || '—'}</td>
                <td className="muted">{timeAgo(dec.timestamp)}</td>
              </tr>
            ))}
            {(audit.data?.decisions || []).length === 0 && (
              <tr><td colSpan="7" className="muted">No authorization decisions yet.</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  )
}
