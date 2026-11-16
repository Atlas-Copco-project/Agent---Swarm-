import React, { useEffect, useState } from 'react'
import { usePolling, timeAgo, shortId } from '../hooks.js'
import {
  listExperiments,
  getExperiment,
  createExperiment,
  startExperiment,
  stopExperiment,
  getTelemetry,
  getAudit,
} from '../api.js'

// The five-step pipeline in execution order (plus finalize).
const STEPS = [
  { id: 'plan', label: 'Coordinator', role: 'coordinator', action: 'plan' },
  { id: 'retrieve', label: 'Reader', role: 'reader', action: 'retrieve' },
  { id: 'analyze', label: 'Analyst', role: 'analyst', action: 'analyze' },
  { id: 'write', label: 'Writer', role: 'writer', action: 'write' },
  { id: 'review', label: 'Reviewer', role: 'reviewer', action: 'review' },
  { id: 'finalize', label: 'Finalize', role: 'coordinator', action: 'finalize' },
]

function stepState(actionEvents, step) {
  const matching = actionEvents.filter(
    (e) => e.role === step.role && (e.action || '').startsWith(step.action),
  )
  if (matching.length === 0) return { state: 'pending', count: 0, last: null }
  const last = matching[matching.length - 1]
  const state = last.outcome === 'success' ? 'succeeded' : 'failed'
  return { state, count: matching.length, last }
}

function WorkflowViz({ detail, telemetry }) {
  const actionEvents = (telemetry?.events || [])
    .filter((e) => e.event_type === 'agent_action')
    .slice()
    .reverse()
  const revisionCycles = detail.revision_cycles_used ?? 0

  return (
    <div className="workflow">
      {STEPS.map((step, idx) => {
        const { state, count, last } = stepState(actionEvents, step)
        return (
          <React.Fragment key={step.id}>
            {idx > 0 && <div className="wf-arrow">→</div>}
            <div className={`wf-step wf-${state}`} title={last?.reason || step.action}>
              <div className="wf-label">{step.label}</div>
              <div className="wf-state">{state}</div>
              {step.id === 'write' && revisionCycles > 0 && (
                <div className="wf-loop">↺ {revisionCycles} revision{revisionCycles > 1 ? 's' : ''}</div>
              )}
            </div>
          </React.Fragment>
        )
      })}
    </div>
  )
}

function ExperimentDetail({ id, onBack }) {
  const detail = usePolling(() => getExperiment(id), 2000, [id])
  const telemetry = usePolling(() => getTelemetry(id, null, 300), 2500, [id])
  const audit = usePolling(() => getAudit(id, 100), 3000, [id])
  const [busy, setBusy] = useState(false)

  const d = detail.data
  const status = d?.status

  async function act(fn) {
    setBusy(true)
    try {
      await fn()
    } catch (err) {
      alert(`Action failed: ${err.message}`)
    } finally {
      setBusy(false)
    }
  }

  if (detail.loading && !d) return <p className="muted">Loading experiment…</p>
  if (detail.error) return <p className="error-text">Backend error: {detail.error}</p>

  const report = d.report
  const review = d.review

  return (
    <div className="stack">
      <div className="detail-head">
        <button className="btn btn-ghost" onClick={onBack}>← All experiments</button>
        <span className={`badge badge-${status}`}>{status}</span>
        <span className="mono muted">{d.experiment_id}</span>
        <div className="spacer" />
        {status === 'created' && (
          <button className="btn btn-primary" disabled={busy}
            onClick={() => act(() => startExperiment(d.experiment_id))}>
            ▶ Start
          </button>
        )}
        {(status === 'running' || status === 'created') && (
          <button className="btn btn-danger" disabled={busy}
            onClick={() => act(() => stopExperiment(d.experiment_id))}>
            ■ Stop
          </button>
        )}
      </div>

      <section className="card">
        <h3>Objective</h3>
        <p>{d.objective}</p>
        {d.error && <p className="error-text">Error: {d.error}</p>}
        {d.result_summary && <p className="muted">Result: {d.result_summary}</p>}
      </section>

      <section>
        <h3>Workflow</h3>
        <WorkflowViz detail={d} telemetry={telemetry.data} />
        <p className="muted small">
          Revision loop: the Reviewer can reject the report; the Writer revises
          with feedback, bounded by the experiment's revision budget.
        </p>
      </section>

      {report && (
        <section className="card report-card">
          <h3>Final report {review && <span className={`badge badge-${review.verdict === 'approved' ? 'succeeded' : 'failed'}`}>{review.verdict}</span>}</h3>
          <h4>{report.title}</h4>
          {(report.sections_json ? JSON.parse(report.sections_json) : []).map((s, i) => (
            <div key={i}>
              <h5>{s.heading}</h5>
              <p>{s.body}</p>
            </div>
          ))}
          <p><strong>Conclusion:</strong> {report.conclusion}</p>
          {review && review.feedback_json && JSON.parse(review.feedback_json).length > 0 && (
            <div className="feedback-box">
              <strong>Reviewer feedback:</strong>
              <ul>
                {JSON.parse(review.feedback_json).map((f, i) => <li key={i}>{f}</li>)}
              </ul>
            </div>
          )}
        </section>
      )}

      <section className="two-col">
        <div>
          <h3>Execution history</h3>
          <table className="table compact">
            <thead>
              <tr><th>When</th><th>Agent</th><th>Action</th><th>Outcome</th></tr>
            </thead>
            <tbody>
              {(telemetry.data?.events || [])
                .filter((e) => e.event_type === 'agent_action' || e.event_type === 'validation_failure')
                .map((e) => (
                  <tr key={e.event_id}>
                    <td className="muted">{timeAgo(e.timestamp)}</td>
                    <td>{e.role || '—'}</td>
                    <td className="mono">{e.action || '—'}</td>
                    <td>
                      <span className={`badge badge-${e.outcome === 'success' ? 'succeeded' : 'failed'}`}>
                        {e.outcome}
                      </span>
                      {e.reason && <span className="muted small"> {e.reason}</span>}
                    </td>
                  </tr>
                ))}
              {(telemetry.data?.events || []).filter((e) => e.event_type === 'agent_action').length === 0 && (
                <tr><td colSpan="4" className="muted">No agent activity yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <div>
          <h3>Policy decisions (audit)</h3>
          <table className="table compact">
            <thead>
              <tr><th>Decision</th><th>Resource</th><th>Reason</th><th>When</th></tr>
            </thead>
            <tbody>
              {(audit.data?.decisions || []).map((dec) => (
                <tr key={dec.decision_id}>
                  <td><span className={`badge badge-${dec.decision === 'ALLOWED' ? 'succeeded' : 'failed'}`}>{dec.decision}</span></td>
                  <td className="mono">{dec.resource_id || '—'}</td>
                  <td className="muted">{dec.reason || '—'}</td>
                  <td className="muted">{timeAgo(dec.timestamp)}</td>
                </tr>
              ))}
              {(audit.data?.decisions || []).length === 0 && (
                <tr><td colSpan="4" className="muted">No resource access yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}

export default function Experiments() {
  const [selected, setSelected] = useState(null)
  const list = usePolling(() => listExperiments(50), 2500)
  const [objective, setObjective] = useState('')
  const [revisions, setRevisions] = useState(2)
  const [creating, setCreating] = useState(false)
  const [formError, setFormError] = useState(null)

  useEffect(() => {
    const handler = (event) => setSelected(event.detail)
    window.addEventListener('open-experiment', handler)
    return () => window.removeEventListener('open-experiment', handler)
  }, [])

  async function submit(e) {
    e.preventDefault()
    setCreating(true)
    setFormError(null)
    try {
      const created = await createExperiment({ objective, max_revision_cycles: Number(revisions) })
      setObjective('')
      setSelected(created.experiment_id)
    } catch (err) {
      setFormError(err.message)
    } finally {
      setCreating(false)
    }
  }

  if (selected) {
    return <ExperimentDetail id={selected} onBack={() => setSelected(null)} />
  }

  return (
    <div className="stack">
      <section className="card">
        <h2>Create experiment</h2>
        <form className="form-row" onSubmit={submit}>
          <input
            type="text"
            placeholder="Objective, e.g. Analyze doc-quarterly-report for operational risks…"
            value={objective}
            onChange={(e) => setObjective(e.target.value)}
            minLength={3}
            required
          />
          <label className="muted small">
            Revisions
            <input
              type="number"
              min="0"
              max="5"
              value={revisions}
              onChange={(e) => setRevisions(e.target.value)}
            />
          </label>
          <button className="btn btn-primary" type="submit" disabled={creating}>
            {creating ? 'Creating…' : 'Create'}
          </button>
        </form>
        {formError && <p className="error-text">{formError}</p>}
      </section>

      <section>
        <h2>All experiments</h2>
        <table className="table row-clickable">
          <thead>
            <tr><th>Experiment</th><th>Status</th><th>Objective</th><th>Created</th><th>Finished</th></tr>
          </thead>
          <tbody>
            {(list.data?.experiments || []).map((e) => (
              <tr key={e.experiment_id} onClick={() => setSelected(e.experiment_id)}>
                <td className="mono">{shortId(e.experiment_id)}</td>
                <td><span className={`badge badge-${e.status}`}>{e.status}</span></td>
                <td className="truncate">{e.objective}</td>
                <td className="muted">{timeAgo(e.created_at)}</td>
                <td className="muted">{timeAgo(e.finished_at)}</td>
              </tr>
            ))}
            {(list.data?.experiments || []).length === 0 && (
              <tr><td colSpan="5" className="muted">No experiments yet.</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  )
}
