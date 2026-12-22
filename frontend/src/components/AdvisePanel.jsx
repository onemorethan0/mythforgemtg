import { useEffect, useRef, useState } from 'react'
import CardHover from './CardHover'
import { tracked } from '../utils/jobs'

// "Suggest upgrades from my collection" (Myth Suite C4 advisor): asks MythGauntlet
// which OWNED cards measurably improve the deck — every suggestion is an ablation
// re-simulation delta, never popularity. (Drafted by local LLM from spec, reviewed:
// the draft's idle state returned an EMPTY div — the feature rendered nothing until
// you were already loading — and the delta chip stacked under the numbers.)
export default function AdvisePanel({ jobId, onApplied }) {
  const [phase, setPhase] = useState('idle')
  const [result, setResult] = useState(null)
  const [errMsg, setErrMsg] = useState('')
  const [axis, setAxis] = useState('')
  const [applying, setApplying] = useState('')   // add-name of the in-flight swap
  const [applied, setApplied] = useState(null)   // the applied suggestion {add, cut, ...}
  const [applyErr, setApplyErr] = useState('')
  const [elapsedS, setElapsedS] = useState(0)

  // Both `applySwap` and `run` fire off a button click, not mount, so (unlike
  // RecentDecks.jsx's effect-scoped `let cancelled`) the flag needs to outlive that
  // call in a ref; an unmount-only effect flips it. `run`'s re-simulation is a
  // background job the panel polls (measured 2026-08-26: the real ablation pass can
  // take several MINUTES, not seconds — see the elapsed-time readout below), long
  // enough to outlive the panel if the user navigates away mid-run.
  const cancelledRef = useRef(false)
  const searchRef = useRef({ id: null, stopped: false })   // the running search, for Cancel
  useEffect(() => () => { cancelledRef.current = true }, [])

  async function applySwap(s) {
    if (applying || applied) return
    setApplying(s.add); setApplyErr('')
    try {
      const response = await fetch(`/api/deck/${jobId}/apply-swap`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // Each suggestion carries its OWN cut (cut_pool>1) — use it, not a global cut.
        body: JSON.stringify({ add: s.add, cut: s.cut }),
      })
      if (response.ok) {
        const updated = await response.json()
        if (cancelledRef.current) return
        setApplied(s)
        onApplied?.(updated)   // App swaps in the modified deck; measure resets
      } else {
        let d = 'HTTP ' + response.status
        try { d = (await response.json()).detail || d } catch {}
        if (cancelledRef.current) return
        setApplyErr(d)
      }
    } catch {
      if (cancelledRef.current) return
      setApplyErr('Server unreachable')
    }
    if (cancelledRef.current) return
    setApplying('')
  }

  // Started, not run() to completion — the actual simulation is a background job
  // (server.py's `advise_deck`/`advise_status`), because the real ablation pass can run
  // several minutes past what any synchronous HTTP request should hold open. Poll every
  // 3s; `elapsedS` drives the honest "how much longer" readout below.
  function run() {
    if (phase === 'loading') return undefined
    return tracked('Upgrade search', { typical: 'about 6 minutes' }, runInner)
  }

  async function runInner() {
    setPhase('loading')
    setElapsedS(0)
    searchRef.current = { id: null, stopped: false }
    const startedAt = Date.now()
    try {
      const response = await fetch(`/api/deck/${jobId}/advise`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ axis: axis || null }),
      })
      if (!response.ok) {
        let d = 'HTTP ' + response.status
        try { d = (await response.json()).detail || d } catch {}
        if (cancelledRef.current) return
        setErrMsg(d)
        setPhase('error')
        return
      }
      const { job_id: adviseJobId } = await response.json()
      searchRef.current.id = adviseJobId
      while (true) {
        if (cancelledRef.current || searchRef.current.stopped) return
        setElapsedS(Math.round((Date.now() - startedAt) / 1000))
        await new Promise(r => setTimeout(r, 3000))
        if (cancelledRef.current) return
        const poll = await fetch(`/api/deck/advise/${adviseJobId}`)
        if (!poll.ok) {
          if (cancelledRef.current) return
          setErrMsg('HTTP ' + poll.status)
          setPhase('error')
          return
        }
        const data = await poll.json()
        if (cancelledRef.current) return
        if (data.status === 'done') {
          setResult(data.result)
          setPhase('done')
          return
        }
        if (data.status === 'cancelled') {
          setPhase('idle')
          return
        }
        if (data.status === 'error') {
          setErrMsg(data.detail || 'Advisor failed')
          setPhase('error')
          return
        }
        // status === 'running' — keep polling.
      }
    } catch {
      if (cancelledRef.current) return
      setErrMsg('Strength API unreachable')
      setPhase('error')
    }
  }

  // Stops the search for real: the engine drops its queued work (see POST .../cancel), so the
  // machine is free again within one analysis rather than when the whole search finishes.
  async function stop() {
    const cur = searchRef.current
    cur.stopped = true
    setPhase('idle')
    if (cur.id) {
      try { await fetch(`/api/deck/advise/${cur.id}/cancel`, { method: 'POST' }) } catch { /* engine down: nothing left to stop */ }
    }
  }

  // Plain function (not a nested component) so re-renders don't remount the select.
  const idleRow = (busy = false) => (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      {!busy && (
        <select
          value={axis}
          onChange={e => setAxis(e.target.value)}
          aria-label="Target axis"
          style={{
            padding: '6px 10px', borderRadius: 8, border: '1px solid #292524',
            background: '#1c1917', color: '#a8a29e', fontSize: 12, fontFamily: 'inherit',
          }}
        >
          <option value="">Weakest axis (auto)</option>
          <option value="consistency">Consistency</option>
          <option value="speed">Speed</option>
          <option value="resilience">Resilience</option>
          <option value="interaction">Interaction</option>
          <option value="ceiling">Ceiling</option>
          <option value="clock">Clock (how early it kills)</option>
        </select>
      )}
      <button
        onClick={run}
        disabled={busy}
        title="Test cards you own against this deck by re-simulation (MythGauntlet ablation advisor)"
        style={{
          padding: '7px 16px', borderRadius: 8, border: '1px solid #a16207',
          background: '#1c1408', color: '#eab308', fontWeight: 600, fontSize: 13,
          cursor: busy ? 'default' : 'pointer', fontFamily: 'inherit',
          opacity: busy ? 0.6 : 1,
        }}
      >
        {busy ? '⏳ Testing owned cards…' : '🧭 Suggest upgrades'}
      </button>
      {busy && (
        <button
          onClick={stop}
          title="Stop the search now and free the engine"
          style={{
            padding: '7px 12px', borderRadius: 8, border: '1px solid #44403c',
            background: 'transparent', color: '#d6d3d1', fontSize: 12.5,
            cursor: 'pointer', fontFamily: 'inherit',
          }}
        >
          Cancel
        </button>
      )}
      {busy && (
        <span style={{ fontSize: 11, color: '#78716c' }}>
          {/* Measured 2026-10-23 after the tags.analyze memo: 75-90 s for a real 99-card
              deck (it was ~10 minutes, then past the 900 s timeout). Still a count-up, not
              a promise - a busy GPU box or a resilience target makes it longer. */}
          re-simulating the deck once per owned candidate — usually a minute or two
          {elapsedS > 0 ? ` (${elapsedS}s elapsed)` : ''}
        </span>
      )}
    </div>
  )

  return (
    <div style={{ marginTop: 8 }}>
      {phase === 'idle' && idleRow()}
      {phase === 'loading' && idleRow(true)}
      {phase === 'error' && (
        <>
          {idleRow()}
          <div style={{
            fontSize: 12, color: '#fca5a5', background: '#1c0a0a',
            border: '1px solid #7f1d1d', borderRadius: 8, padding: '8px 12px', marginTop: 8,
          }}>
            {errMsg}
          </div>
        </>
      )}
      {phase === 'done' && result && (
        <>
          <div style={{
            background: '#0c0a09', border: '1px solid #a1620744',
            borderLeft: '3px solid #a16207', borderRadius: 10, padding: 14,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontWeight: 700, fontSize: 13, color: '#d6d3d1' }}>Upgrade advisor</span>
              <span style={{
                fontSize: 10.5, padding: '1px 8px', borderRadius: 20,
                background: '#a1620722', color: '#eab308', border: '1px solid #a16207',
              }}>
                measured, not popularity
              </span>
            </div>
            <div style={{ fontSize: 11.5, color: '#a8a29e', margin: '6px 0' }}>
              {(result.searched_axis_labels || []).length > 1
                ? <>Searched your weakest axes: {result.searched_axis_labels.join(', ')} — each swap names the one it improves</>
                : <>Target: {result.axis_label} — deck baseline {Math.round(result.baseline)}/100</>}
            </div>
            <div style={{ fontSize: 11, color: '#78716c', marginBottom: 8 }}>
              Each row: <span style={{ color: '#fca5a5' }}>cut ✕</span> → <span style={{ color: '#86efac' }}>add ✓</span>, with the measured axis gain.
            </div>
            {result.suggestions.length > 0 && result.headline && (
              <div style={{ fontSize: 12, color: '#fcd34d', background: 'rgba(120,53,15,0.25)',
                            border: '1px solid rgba(252,211,77,0.35)', borderRadius: 6,
                            padding: '8px 10px', marginBottom: 8 }}>
                {result.headline}
              </div>
            )}
            {result.suggestions.length > 0 ? (
              result.suggestions.map((s, i) => (
                <div
                  key={s.add}
                  style={{
                    padding: '7px 8px', borderRadius: 6,
                    background: i % 2 === 0 ? '#1c1917' : 'transparent',
                    opacity: applied && applied.add !== s.add ? 0.45 : 1,
                  }}
                >
                 <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
                  {/* The swap, spelled out: OUT card → IN card (hover a name for its image) */}
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0, flex: 1 }}>
                    <CardHover name={s.cut} style={{
                      fontSize: 12, color: '#fca5a5', textDecoration: 'line-through',
                      whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
                      maxWidth: '42%', display: 'inline-block', verticalAlign: 'bottom',
                    }}>✕ {s.cut}</CardHover>
                    <span style={{ fontSize: 13, color: '#78716c' }}>→</span>
                    <CardHover name={s.add} style={{
                      fontSize: 12.5, fontWeight: 700, color: '#86efac',
                      whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
                      display: 'inline-block', verticalAlign: 'bottom',
                    }}>✓ {s.add}</CardHover>
                  </span>
                  <span style={{ display: 'flex', alignItems: 'center', flexShrink: 0 }}>
                    <span style={{ fontSize: 11.5, color: '#a8a29e' }}>
                      {(result.searched_axis_labels || []).length > 1 && s.axis_label ? `${s.axis_label} ` : ''}
                      {Math.round(s.before)} → {Math.round(s.after)}
                    </span>
                    <span style={{
                      fontSize: 11, fontWeight: 700, padding: '1px 7px', borderRadius: 12,
                      background: '#14532d', color: '#86efac', marginLeft: 8,
                    }}>
                      +{s.delta.toFixed(1)}
                    </span>
                    {applied && applied.add === s.add ? (
                      <span style={{
                        fontSize: 11, fontWeight: 700, padding: '2px 10px', borderRadius: 8,
                        marginLeft: 8, background: '#14532d22', color: '#4ade80',
                        border: '1px solid #166534',
                      }}>
                        ✓ Applied
                      </span>
                    ) : (
                      <button
                        onClick={() => applySwap(s)}
                        disabled={!!applying || !!applied}
                        title={`Swap out ${s.cut} for ${s.add} in this deck, then re-measure`}
                        style={{
                          fontSize: 11, fontWeight: 700, padding: '2px 10px', borderRadius: 8,
                          marginLeft: 8, cursor: (applying || applied) ? 'default' : 'pointer',
                          background: '#0c1a0c', color: '#86efac', border: '1px solid #166534',
                          fontFamily: 'inherit', opacity: (applying || applied) ? 0.5 : 1,
                        }}
                      >
                        {applying === s.add ? '…' : 'Apply'}
                      </button>
                    )}
                  </span>
                 </div>
                 {/* The swap split against an empty slot (add - cut = net), so a gain that is
                     mostly "the cut was doing little" reads differently from a strong add. */}
                 {s.add_value != null && s.cut_value != null && (
                   <div style={{ fontSize: 10.5, color: '#78716c', marginTop: 2, paddingLeft: 2 }}>
                     {s.add} alone: {s.add_value >= 0 ? '+' : ''}{s.add_value} · {s.cut} was
                     worth {s.cut_value >= 0 ? '+' : ''}{s.cut_value} ({s.axis_label || result.axis_label})
                   </div>
                 )}
                 {/* What the swap gives up on OTHER axes. The engine only reports swaps that
                     leave the deck better overall, but a net gain can still carry a real
                     cost - say it, so the trade is the user's call. */}
                 {s.costs && Object.keys(s.costs).length > 0 && (
                   <div style={{ fontSize: 10.5, color: '#fbbf24', marginTop: 2, paddingLeft: 2 }}>
                     Trade-off: {Object.entries(s.costs)
                       .map(([ax, d]) => `${ax[0].toUpperCase()}${ax.slice(1)} ${d}`)
                       .join(' · ')} — still a net gain for the deck
                   </div>
                 )}
                 {s.reason && (
                   <div
                     style={{ fontSize: 11, color: '#a8a29e', marginTop: 3, paddingLeft: 2 }}
                     title={
                       // `reason_template` is only present when an LLM-narrated `reason`
                       // replaced it (gate.py::_narrate_suggestions) — the deterministic,
                       // strictly-measured sentence the prose was written from and checked
                       // against. Surfacing it on hover is the same "show your work" move
                       // as `bracket_reasons`/`tool_trace`: the prose reads better, but the
                       // measured claim underneath it is always one hover away.
                       s.reason_template && s.reason_template !== s.reason
                         ? `Measured: ${s.reason_template}` : undefined
                     }
                   >
                     {s.reason}
                   </div>
                 )}
                </div>
              ))
            ) : (
              <div style={{ fontSize: 12, color: '#a8a29e' }}>
                No owned card improved {(result.searched_axis_labels || []).length > 1
                  ? result.searched_axis_labels.join(', ').replace(/, ([^,]*)$/, ' or $1')
                  : result.axis_label} by at least{' '}
                {(result.min_delta ?? 1).toFixed(1)} pts — evaluated {result.evaluated} of{' '}
                {result.candidates_that_fit} that fit this deck's colors.
                <div style={{ fontSize: 11, color: '#78716c', marginTop: 4 }}>
                  Smaller gains are simulation noise, so they're filtered out rather than
                  padding the list. For cards that fill a gap instead, ask the Deck Mentor
                  “How can I improve this deck?”
                </div>
              </div>
            )}
            {applyErr && (
              <div style={{
                fontSize: 11.5, color: '#fca5a5', background: '#1c0a0a',
                border: '1px solid #7f1d1d', borderRadius: 8, padding: '6px 10px', marginTop: 8,
              }}>
                Swap failed: {applyErr}
              </div>
            )}
            {applied && (
              <div style={{
                fontSize: 11.5, color: '#86efac', background: '#0c1a0c',
                border: '1px solid #166534', borderRadius: 8, padding: '6px 10px', marginTop: 8,
              }}>
                Swapped in <b>{applied.add}</b> for <b>{applied.cut}</b>. The deck changed, so hit
                {' '}<b>Measure strength</b> above to see the new profile — the other
                suggestions assumed the old list, so re-run the advisor for fresh ones.
              </div>
            )}
            <div style={{ fontSize: 10, color: '#57534e', marginTop: 8 }}>
              collection: {result.collection_source} · engine v{result.engine_version}
            </div>
          </div>
          <button
            onClick={() => { setPhase('idle'); setApplied(null); setApplyErr('') }}
            style={{
              background: 'none', border: '1px solid #292524', color: '#78716c',
              fontSize: 12, padding: '6px 14px', borderRadius: 8, marginTop: 8,
              cursor: 'pointer', fontFamily: 'inherit',
            }}
          >
            ↻ Try another axis
          </button>
        </>
      )}
    </div>
  )
}
