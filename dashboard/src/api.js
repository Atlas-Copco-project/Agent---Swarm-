// API client for the AgentSwarm backend.
// In dev, /api is proxied by Vite to the FastAPI server; in production the
// built dashboard is served by the same backend, so relative URLs work.

const BASE = import.meta.env.VITE_API_BASE || ''

async function request(path, options = {}) {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (body && body.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail)
  }
  if (response.status === 204) return null
  return response.json()
}

export const getHealth = () => request('/api/health')
export const getDashboard = () => request('/api/dashboard')
export const getAgents = () => request('/api/agents')

export const listExperiments = (limit = 50) =>
  request(`/api/experiments?limit=${limit}`)
export const getExperiment = (id) => request(`/api/experiments/${id}`)
export const createExperiment = (payload) =>
  request('/api/experiments', { method: 'POST', body: JSON.stringify(payload) })
export const startExperiment = (id) =>
  request(`/api/experiments/${id}/start`, { method: 'POST' })
export const stopExperiment = (id) =>
  request(`/api/experiments/${id}/stop`, { method: 'POST' })

export const getTelemetry = (experimentId = null, eventType = null, limit = 200) => {
  const params = new URLSearchParams({ limit: String(limit) })
  if (experimentId) params.set('experiment_id', experimentId)
  if (eventType) params.set('event_type', eventType)
  return request(`/api/telemetry?${params.toString()}`)
}

export const getAudit = (experimentId = null, limit = 200) => {
  const params = new URLSearchParams({ limit: String(limit) })
  if (experimentId) params.set('experiment_id', experimentId)
  return request(`/api/audit?${params.toString()}`)
}

export const getIncidents = (experimentId = null, status = null) => {
  const params = new URLSearchParams()
  if (experimentId) params.set('experiment_id', experimentId)
  if (status) params.set('status', status)
  const qs = params.toString()
  return request(`/api/incidents${qs ? `?${qs}` : ''}`)
}
export const resolveIncident = (incidentId) =>
  request(`/api/incidents/${incidentId}/resolve`, {
    method: 'POST',
    body: JSON.stringify({ note: 'resolved from dashboard' }),
  })
