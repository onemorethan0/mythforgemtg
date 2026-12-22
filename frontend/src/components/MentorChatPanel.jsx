import { useState, useRef, useEffect } from 'react'

// Deck Mentor (docs/SPEC_deck_mentor.md, Phase 2) — ask a free-form question about this
// deck, a card, or a rule. Every reply from the engine already passed the claim-budget
// gate (mentor.gate) before it left the server; `gated: false` on a message means the
// gate rejected every drafted answer and this is the model's honest "I'm not sure"
// fallback, not a claim that slipped past a check. Rendered visibly differently on
// purpose — the whole point of the gate is that a user must never have to guess which
// answers were verified, so an unverified one cannot be allowed to look equally
// confident as a verified one.

const boxStyle = {
  marginTop: 8, borderRadius: 10, border: '1px solid #292524', background: '#0c0a09',
  overflow: 'hidden',
}

// Plain-English label for one logged tool call (mentor.tools) — the whole point of the
// claim-budget gate is that an answer is checked against real lookups before it ships, so
// showing WHICH lookups is the natural trust-building follow-through: the engine already
// logs this on every turn (see the vote() comment below), it just never reached the UI.
const COACH_TOPICS = {
  improve: 'what to improve', weakness: 'what beats this deck', combos: 'combos',
  howto: 'how to play it', bracket: 'bracket fit', overview: 'overview', trouble: 'your problem',
}
const TOOL_LABELS = {
  lookup_card: (a) => `Looked up card: ${a?.name ?? '?'}`,
  lookup_rulings: (a) => `Checked rulings: ${a?.name ?? '?'}`,
  search_rules: (a) => `Searched the rules: "${a?.query ?? '?'}"`,
  get_rule: (a) => `Read rule ${a?.number ?? '?'}`,
  get_deck_stats: () => 'Read this deck’s stats',
  assess_card: (a) => `Measured impact of: ${a?.name ?? '?'}`,
  check_legality: (a) => `Checked legality: ${a?.name ?? '?'}`,
  card_castability: (a) => `Checked castability: ${a?.name ?? '?'}${a?.turn ? ` on turn ${a.turn}` : ''}`,
  get_card_verdicts: () => 'Measured strong and weak cards',
  deck_coach: (a) => `Worked out advice${a?.topic ? ` (${COACH_TOPICS[a.topic] ?? a.topic})` : ''}`,
  get_scouting_report: () => 'Scouting report',
  get_bracket_estimate: () => 'Ran a bracket estimate',
  get_power_profile: (a) => (a?.compare_bracket
    ? `Read this deck’s power profile (vs bracket ${a.compare_bracket})`
    : 'Read this deck’s power profile'),
  list_deck_cards: (a) => `Listed the deck’s cards${a?.role ? ` (${a.role})` : ''}`,
  removal_coverage: () => 'Checked what the removal can and can’t answer',
  diagnose_axis: (a) => `Diagnosed why ${a?.axis ?? 'an axis'} scores what it does`,
  suggest_swap: (a) => `Looked for a swap${a?.axis ? ` (${a.axis})` : ''}`,
  get_measured_swaps: (a) => `Read the full swap search${a?.axis ? ` (${a.axis})` : ''}`,
  suggest_role_swap: (a) => `Looked for a swap that adds ${a?.role ?? 'the most-needed role'}`,
}
const toolLabel = (t) => (TOOL_LABELS[t.tool]?.(t.args) ?? `${t.tool}(${JSON.stringify(t.args)})`)

// Quick-start prompts shown before the first message. The panel used to open on a blank
// input with only a placeholder hint, and real usage stayed near zero (checked directly:
// data/mentor_transcripts.jsonl held 3 logged turns and 0 feedback records three weeks
// after the campaign that built this panel) -- a one-click question is a much lower bar
// than composing one from scratch, and each of these exercises a distinct tool so a first
// click actually shows what the mentor can do rather than just answering one thing well.
const STARTER_PROMPTS = [
  'How can I improve this deck?',
  'What is my deck weak against?',
  'How do I play this deck?',
  'What are my strongest combos?',
  'Is this deck right for a bracket 2 table?',
  'What does this deck do well and poorly?',
  'How could I make it faster or more resilient?',
]

export default function MentorChatPanel({ jobId }) {
  // Defaults open (was `false`) -- collapsed-by-default next to four other collapsed
  // panels (Measure/Advise/CardImpact/Duel) meant a real conversation required a user to
  // notice, expand, AND compose a question before this feature did anything for them.
  const [open, setOpen] = useState(true)
  const [messages, setMessages] = useState([])   // [{role, content, gated, turnId, feedback}]
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [errMsg, setErrMsg] = useState('')
  const scrollRef = useRef(null)
  // React state (`busy`) updates asynchronously -- a fast double-Enter/double-click can
  // fire `ask()` twice before the first `setBusy(true)` has re-rendered, so `busy` alone
  // doesn't guard against it. `busyRef` is set synchronously at the very top of `ask()`,
  // before any `await`, so the second call sees the in-flight flag immediately regardless
  // of render timing.
  const busyRef = useRef(false)
  // D2: full swap searches the user started from a reply's "Run full swap search" button,
  // keyed by axis: {phase: 'running'|'done'|'error', elapsedS, detail}. The mentor's
  // get_measured_swaps tool only ever READS a cached search (the Advise job writes it), so
  // when it reports `available: false` the reply offers to run one.
  const [swapRuns, setSwapRuns] = useState({})
  const unmountedRef = useRef(false)
  useEffect(() => () => { unmountedRef.current = true }, [])

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [messages, busy])

  async function ask(e, overrideText) {
    e?.preventDefault?.()
    const question = (overrideText ?? input).trim()
    if (!question || busyRef.current) return
    busyRef.current = true
    setBusy(true); setErrMsg('')
    const history = messages.map(({ role, content }) => ({ role, content }))
    const next = [...messages, { role: 'user', content: question }]
    setMessages(next)
    setInput('')
    try {
      const r = await fetch(`/api/deck/${jobId}/mentor`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question, history }),
      })
      if (r.ok) {
        const body = await r.json()
        setMessages(m => [...m, {
          role: 'assistant', content: body.reply, gated: body.gated,
          turnId: body.turn_id, feedback: null, toolTrace: body.tool_trace,
        }])
      } else {
        let d = `HTTP ${r.status}`
        try { d = (await r.json()).detail || d } catch { /* keep the status */ }
        setErrMsg(d)
      }
    } catch {
      setErrMsg('Strength API unreachable — is Myth Forge running via manage.bat?')
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  // Same background job the Advise panel starts: POST /advise returns a job id at once, then
  // poll GET /advise/{id} (the real search takes minutes). Caching into deck.json happens
  // server-side when the job finishes; the user then just asks again.
  async function runFullSwapSearch(axis) {
    if (swapRuns[axis]?.phase === 'running') return
    const set = (v) => { if (!unmountedRef.current) setSwapRuns(r => ({ ...r, [axis]: v })) }
    set({ phase: 'running', elapsedS: 0 })
    let polls = 0
    try {
      const r = await fetch(`/api/deck/${jobId}/advise`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ axis, narrate: false }),
      })
      if (!r.ok) {
        let d = `HTTP ${r.status}`
        try { d = (await r.json()).detail || d } catch { /* keep the status */ }
        set({ phase: 'error', detail: d })
        return
      }
      const { job_id: adviseJobId } = await r.json()
      while (!unmountedRef.current) {
        await new Promise(res => setTimeout(res, 3000))
        const poll = await fetch(`/api/deck/advise/${adviseJobId}`)
        if (!poll.ok) { set({ phase: 'error', detail: `HTTP ${poll.status}` }); return }
        const data = await poll.json()
        if (data.status === 'done') { set({ phase: 'done' }); return }
        if (data.status === 'error') { set({ phase: 'error', detail: data.detail || 'Search failed' }); return }
        set({ phase: 'running', elapsedS: ++polls * 3 })
      }
    } catch {
      set({ phase: 'error', detail: 'Strength API unreachable' })
    }
  }

  // Thumbs up/down (docs/SPEC_deck_mentor.md, Phase 3 prerequisite): the engine already
  // logs every turn's tool trace and gate verdict, but "gated: true" only means no
  // fabrication was CAUGHT, not that the answer was actually good. This is how a human
  // approval signal gets attached to a turn_id, which is what a future distillation pass
  // needs alongside the logged transcript to build a training corpus.
  async function vote(index, rating) {
    const msg = messages[index]
    if (!msg?.turnId || msg.feedback) return   // no turn_id (older message) or already voted
    setMessages(m => m.map((x, i) => i === index ? { ...x, feedback: rating } : x))
    try {
      await fetch(`/api/deck/${jobId}/mentor/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ turn_id: msg.turnId, rating }),
      })
    } catch {
      // Best-effort — a failed feedback POST shouldn't disrupt the conversation. The vote
      // stays reflected in the UI even if it didn't reach the server; not worth an error
      // banner over a thumbs-up.
    }
  }

  return (
    <div style={boxStyle}>
      <button
        onClick={() => setOpen(o => !o)}
        style={{
          width: '100%', display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '10px 14px', background: 'transparent', border: 'none', cursor: 'pointer',
          color: '#f5f5f4', fontSize: 13, fontWeight: 600, fontFamily: 'inherit',
        }}
      >
        <span>🧙 Ask the Mentor</span>
        <span style={{ color: '#78716c', fontSize: 11 }}>{open ? '▲ hide' : '▼ ask a question about this deck'}</span>
      </button>

      {open && (
        <div style={{ padding: '0 14px 14px' }}>
          <div style={{ color: '#78716c', fontSize: 11, marginBottom: 8, lineHeight: 1.5 }}>
            Ask about your curve, a specific card, a swap, or a rule. Every answer is checked
            against real tool lookups before it's shown — an answer marked{' '}
            <span style={{ color: '#eab308' }}>⚠ unverified</span> means the mentor couldn't
            confirm it precisely enough and is telling you so rather than guessing.
          </div>

          {messages.length === 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
              {STARTER_PROMPTS.map((p) => (
                <button
                  key={p}
                  type="button"
                  disabled={busy}
                  onClick={() => ask(undefined, p)}
                  style={{
                    padding: '5px 10px', borderRadius: 999, border: '1px solid #292524',
                    background: '#0c0a09', color: '#a8a29e', fontSize: 11.5,
                    cursor: busy ? 'default' : 'pointer', fontFamily: 'inherit',
                  }}
                >
                  {p}
                </button>
              ))}
            </div>
          )}

          {messages.length > 0 && (
            <div
              ref={scrollRef}
              style={{
                maxHeight: 320, overflowY: 'auto', display: 'flex', flexDirection: 'column',
                gap: 8, marginBottom: 10, paddingRight: 2,
              }}
            >
              {messages.map((m, i) => (
                <div
                  key={i}
                  style={{
                    alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
                    maxWidth: '88%',
                    padding: '8px 12px', borderRadius: 10, fontSize: 13, lineHeight: 1.5,
                    background: m.role === 'user' ? '#1c1917'
                      : m.gated === false ? '#1c1408' : '#0c1f12',
                    border: `1px solid ${m.role === 'user' ? '#292524'
                      : m.gated === false ? '#a16207' : '#166534'}`,
                    color: '#f5f5f4', whiteSpace: 'pre-wrap',
                  }}
                >
                  {m.role === 'assistant' && m.gated === false && (
                    <div style={{ color: '#eab308', fontSize: 11, fontWeight: 600, marginBottom: 4 }}>
                      ⚠ unverified — couldn't confirm this precisely
                    </div>
                  )}
                  {m.content}
                  {m.role === 'assistant' && m.toolTrace?.length > 0 && (
                    <details style={{ marginTop: 6 }}>
                      <summary style={{ fontSize: 10.5, color: '#78716c', cursor: 'pointer', userSelect: 'none' }}>
                        🔍 Checked {m.toolTrace.length} source{m.toolTrace.length === 1 ? '' : 's'}
                      </summary>
                      <ul style={{ margin: '4px 0 0', paddingLeft: 16 }}>
                        {m.toolTrace.map((t, ti) => (
                          <li key={ti} style={{ fontSize: 10.5, color: '#a8a29e', lineHeight: 1.5 }}>{toolLabel(t)}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                  {m.role === 'assistant' && (m.toolTrace || [])
                    .filter(t => t.tool === 'get_measured_swaps' && t.available === false && t.args?.axis)
                    .map(t => t.args.axis)
                    .filter((ax, ai, all) => all.indexOf(ax) === ai)
                    .map(ax => {
                      const run = swapRuns[ax]
                      return (
                        <div key={ax} style={{ marginTop: 8, fontSize: 11.5 }}>
                          {(!run || run.phase === 'error') && (
                            <button
                              type="button"
                              onClick={() => runFullSwapSearch(ax)}
                              title="Test cards you own against this deck by re-simulation; takes a few minutes"
                              style={{
                                padding: '5px 12px', borderRadius: 8, border: '1px solid #a16207',
                                background: '#1c1408', color: '#eab308', fontWeight: 600,
                                fontSize: 11.5, cursor: 'pointer', fontFamily: 'inherit',
                              }}
                            >
                              Run full swap search ({ax})
                            </button>
                          )}
                          {run?.phase === 'running' && (
                            <span style={{ color: '#a8a29e' }}>
                              ⏳ Running the full swap search ({ax}) — takes a few minutes
                              {run.elapsedS > 0 ? ` (${run.elapsedS}s elapsed)` : ''}…
                            </span>
                          )}
                          {run?.phase === 'done' && (
                            <span style={{ color: '#86efac' }}>
                              ✓ Full swap search ({ax}) finished — ask your question again to see the measured swaps.
                            </span>
                          )}
                          {run?.phase === 'error' && (
                            <div style={{ color: '#fca5a5', marginTop: 4 }}>{run.detail}</div>
                          )}
                        </div>
                      )
                    })}
                  {m.role === 'assistant' && m.turnId && (
                    <div style={{ display: 'flex', gap: 4, marginTop: 6 }}>
                      <button
                        onClick={() => vote(i, 'up')}
                        disabled={!!m.feedback}
                        title="This answer was helpful"
                        style={{
                          border: 'none', background: 'transparent', fontSize: 12,
                          cursor: m.feedback ? 'default' : 'pointer',
                          opacity: m.feedback && m.feedback !== 'up' ? 0.35 : 1,
                          filter: m.feedback === 'up' ? 'none' : 'grayscale(1)',
                        }}
                      >
                        👍
                      </button>
                      <button
                        onClick={() => vote(i, 'down')}
                        disabled={!!m.feedback}
                        title="This answer was wrong or unhelpful"
                        style={{
                          border: 'none', background: 'transparent', fontSize: 12,
                          cursor: m.feedback ? 'default' : 'pointer',
                          opacity: m.feedback && m.feedback !== 'down' ? 0.35 : 1,
                          filter: m.feedback === 'down' ? 'none' : 'grayscale(1)',
                        }}
                      >
                        👎
                      </button>
                    </div>
                  )}
                </div>
              ))}
              {busy && (
                <div style={{
                  alignSelf: 'flex-start', color: '#78716c', fontSize: 12, padding: '4px 12px',
                }}>
                  thinking…
                </div>
              )}
            </div>
          )}

          {errMsg && (
            <div style={{
              marginBottom: 10, padding: '9px 12px', borderRadius: 8,
              background: '#1f0c0c', border: '1px solid #7f1d1d', color: '#fca5a5', fontSize: 12,
            }}>
              {errMsg}
            </div>
          )}

          <form onSubmit={ask} style={{ display: 'flex', gap: 8 }}>
            <input
              type="text"
              value={input}
              onChange={e => setInput(e.target.value)}
              placeholder="e.g. Why does my curve feel bad?"
              aria-label="Ask the Deck Mentor"
              maxLength={2000}
              style={{
                flex: 1, padding: '8px 12px', borderRadius: 8,
                border: '1px solid #292524', background: '#0c0a09', color: '#f5f5f4',
                fontSize: 13, fontFamily: 'inherit', outline: 'none',
              }}
            />
            <button
              type="submit"
              disabled={busy || !input.trim()}
              style={{
                padding: '8px 16px', borderRadius: 8, border: '1px solid #a16207',
                background: '#1c1408', color: '#eab308', fontWeight: 600, fontSize: 13,
                cursor: busy || !input.trim() ? 'default' : 'pointer', fontFamily: 'inherit',
                opacity: busy || !input.trim() ? 0.5 : 1,
              }}
            >
              {busy ? '…' : 'Ask'}
            </button>
          </form>
        </div>
      )}
    </div>
  )
}
