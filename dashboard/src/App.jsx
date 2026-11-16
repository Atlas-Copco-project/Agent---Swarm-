import React, { useState } from 'react'
import { usePolling, timeAgo } from './hooks.js'
import Overview from './components/Overview.jsx'
import Experiments from './components/Experiments.jsx'
import Agents from './components/Agents.jsx'
import Security from './components/Security.jsx'
import { getHealth } from './api.js'

const TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'experiments', label: 'Experiments' },
  { id: 'agents', label: 'Agents' },
  { id: 'security', label: 'Security' },
]

export default function App() {
  const [tab, setTab] = useState('overview')
  const health = usePolling(getHealth, 10000)

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">AS</span>
          <div>
            <h1>AgentSwarm</h1>
            <p className="brand-sub">LLM-Based Safe Simulation &amp; Defense</p>
          </div>
        </div>
        <nav className="tabs">
          {TABS.map((t) => (
            <button
              key={t.id}
              className={`tab ${tab === t.id ? 'active' : ''}`}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </nav>
        <div className={`conn ${health.data ? 'ok' : 'down'}`}>
          {health.data ? 'backend online' : 'backend offline'}
        </div>
      </header>
      <main className="content">
        {tab === 'overview' && <Overview onOpenExperiment={(id) => { setTab('experiments'); window.dispatchEvent(new CustomEvent('open-experiment', { detail: id })) }} />}
        {tab === 'experiments' && <Experiments />}
        {tab === 'agents' && <Agents />}
        {tab === 'security' && <Security />}
      </main>
      <footer className="footer">
        <span>Defensive simulation on synthetic resources only.</span>
        <span>Application-level sandbox — not an OS security boundary.</span>
      </footer>
    </div>
  )
}
