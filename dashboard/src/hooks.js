import { useCallback, useEffect, useRef, useState } from 'react'

// Poll an async API call on an interval; keeps data fresh across all views.
export function usePolling(fetcher, intervalMs = 2500, deps = []) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const mounted = useRef(true)

  const refresh = useCallback(async () => {
    try {
      const result = await fetcher()
      if (mounted.current) {
        setData(result)
        setError(null)
      }
    } catch (err) {
      if (mounted.current) setError(err.message)
    } finally {
      if (mounted.current) setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  useEffect(() => {
    mounted.current = true
    setLoading(true)
    refresh()
    const timer = setInterval(refresh, intervalMs)
    return () => {
      mounted.current = false
      clearInterval(timer)
    }
  }, [refresh, intervalMs])

  return { data, error, loading, refresh }
}

export function timeAgo(isoString) {
  if (!isoString) return '—'
  const then = new Date(isoString).getTime()
  if (Number.isNaN(then)) return isoString
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000))
  if (seconds < 60) return `${seconds}s ago`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}

export function shortId(id) {
  if (!id) return '—'
  return id.length > 14 ? `${id.slice(0, 14)}…` : id
}
