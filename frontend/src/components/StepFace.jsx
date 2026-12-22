import { useState, useEffect, useRef } from 'react'
import ManaCost from './ManaCost'
import AdvancedPanel from './AdvancedPanel'

const MAX_COMMANDER_PHOTOS = 5
const MAX_CREW_PHOTOS      = 10

const FACE_METHOD_INFO = {
  'PuLID FLUX (high quality)': { color: '#4ade80', badge: 'PuLID',   desc: 'Best quality — face identity deeply embedded into every generation.' },
  'IP-Adapter FaceID (SDXL)':  { color: '#a3e635', badge: 'FaceID',  desc: 'Great quality face conditioning for SDXL checkpoints.' },
  'FLUX 3 Klein reference photo': { color: '#22d3ee', badge: 'Klein', desc: 'Klein looks at the photo and draws the person in the deck\'s art style.' },
  'ReActor face swap':          { color: '#eab308', badge: 'ReActor', desc: 'Reliable face swap applied after generation. Works with any model.' },
  'not available':              { color: '#78716c', badge: 'None',    desc: 'No face nodes detected — see setup guide below.' },
}

// ── Shared drop-zone + thumbnail grid component ───────────────────────────────
function PhotoPicker({ photos, setPhotos, maxPhotos, inputRef, accentColor = '#eab308', primaryBadge = 'primary' }) {
  const [dragging, setDragging] = useState(false)

  function addFiles(fileList) {
    const incoming = Array.from(fileList)
      .filter(f => f.type.startsWith('image/'))
      .slice(0, maxPhotos - photos.length)
    if (!incoming.length) return
    setPhotos(prev => [...prev, ...incoming.map(f => ({ file: f, url: URL.createObjectURL(f) }))].slice(0, maxPhotos))
  }
  function removePhoto(idx) {
    setPhotos(prev => { URL.revokeObjectURL(prev[idx].url); return prev.filter((_, i) => i !== idx) })
  }
  const onDrop = e => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files) }

  return (
    <div>
      {photos.length < maxPhotos && (
        <div
          style={{
            border: `2px dashed ${dragging ? accentColor : '#44403c'}`,
            borderRadius: 12, padding: '28px 16px', textAlign: 'center',
            cursor: 'pointer', background: dragging ? '#1c1400' : '#0c0a09',
            transition: 'all 0.2s',
          }}
          onDrop={onDrop}
          onDragOver={e => { e.preventDefault(); setDragging(true) }}
          onDragLeave={() => setDragging(false)}
          onClick={() => inputRef.current?.click()}
        >
          <div style={{ fontSize: 32, marginBottom: 8 }}>📷</div>
          <div style={{ fontSize: 13, color: '#a8a29e', marginBottom: 3 }}>
            {dragging ? 'Drop photos here' : 'Drag & drop photos here'}
          </div>
          <div style={{ fontSize: 11, color: '#57534e', marginBottom: 10 }}>
            JPG, PNG, WebP · up to {maxPhotos} photo{maxPhotos !== 1 ? 's' : ''}
          </div>
          <button
            style={{ padding: '6px 16px', background: 'none', border: '1px solid #44403c', borderRadius: 8, color: '#a8a29e', cursor: 'pointer', fontSize: 12, fontFamily: 'inherit' }}
            onClick={e => { e.stopPropagation(); inputRef.current?.click() }}
          >Browse files</button>
        </div>
      )}

      {photos.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(90px, 1fr))', gap: 8, marginTop: 12 }}>
          {photos.map((p, i) => (
            <div key={p.url} style={{ position: 'relative', aspectRatio: '1', borderRadius: 8, overflow: 'hidden', background: '#0c0a09' }}>
              <img src={p.url} alt={`Photo ${i+1}`} style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
              {i === 0 && (
                <span style={{ position: 'absolute', bottom: 4, left: 4, fontSize: 9, padding: '2px 5px', borderRadius: 5, background: `${accentColor}88`, color: accentColor, border: `1px solid ${accentColor}44` }}>
                  {primaryBadge}
                </span>
              )}
              <button
                onClick={() => removePhoto(i)}
                style={{ position: 'absolute', top: 3, right: 3, width: 20, height: 20, borderRadius: '50%', background: '#0c0a09cc', border: '1px solid #44403c', color: '#a8a29e', fontSize: 12, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: 'inherit', lineHeight: 1 }}
              >×</button>
            </div>
          ))}
          {photos.length < maxPhotos && (
            <div
              onClick={() => inputRef.current?.click()}
              style={{ aspectRatio: '1', borderRadius: 8, border: '2px dashed #44403c', display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer', fontSize: 24, color: '#44403c' }}
            >+</div>
          )}
        </div>
      )}

      <input ref={inputRef} type="file" accept="image/*" multiple style={{ display: 'none' }} onChange={e => addFiles(e.target.files)} />
    </div>
  )
}

function GenderPicker({ value, onChange, label = "Person's sex:" }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 14 }}>
      <span style={{ fontSize: 12, color: '#a8a29e', flexShrink: 0 }}>{label}</span>
      <div style={{ display: 'flex', gap: 6 }}>
        {[{ key: 'female', label: '♀ Female' }, { key: 'male', label: '♂ Male' }, { key: 'either', label: '⊕ Either' }].map(({ key, label: lbl }) => (
          <button key={key} onClick={() => onChange(key)} style={{
            padding: '5px 12px', borderRadius: 8, fontSize: 12, cursor: 'pointer', fontFamily: 'inherit',
            border:      value === key ? '1px solid #eab308' : '1px solid #44403c',
            background:  value === key ? '#eab30820' : 'none',
            color:       value === key ? '#eab308' : '#78716c',
          }}>{lbl}</button>
        ))}
      </div>
    </div>
  )
}

// ── Cast panel (non-Commander imports: assign people → specific cards) ─────────
const PERSON_COLORS = ['#4ade80', '#60a5fa', '#f472b6', '#fbbf24', '#a78bfa', '#fb7185',
                       '#34d399', '#f59e0b', '#22d3ee', '#c084fc']

function CastPanel({ importCards, crewPhotos, setCrewPhotos, crewRef, crewGender, onCrewGenderChange, assignments, setAssignments, assignedCount }) {
  const [filter, setFilter] = useState('')
  const people = crewPhotos.map((p, i) => ({ idx: i, url: p.url, color: PERSON_COLORS[i % PERSON_COLORS.length] }))

  function assign(cardName, idx) {
    setAssignments(prev => {
      const next = { ...prev }
      if (idx === '' || idx == null) delete next[cardName]
      else next[cardName] = Number(idx)
      return next
    })
  }
  function bulkClear() { setAssignments({}) }

  const shown = importCards.filter(c => !filter.trim() ||
    (c.name || '').toLowerCase().includes(filter.trim().toLowerCase()))

  return (
    <div style={{ marginBottom: 16 }}>
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12 }}>
        <span style={{ fontSize: 20 }}>🎬</span>
        <div>
          <div style={{ fontSize: 15, fontWeight: 700, color: '#4ade80' }}>Cast your deck</div>
          <div style={{ fontSize: 12, color: '#78716c' }}>
            Not a Commander deck — assign your people to the exact cards they should appear on.
          </div>
        </div>
      </div>

      {/* People uploader */}
      <div style={{ background: '#1c1917', border: '1px solid #292524', borderRadius: 16, padding: 18, marginBottom: 14 }}>
        <div style={{ fontSize: 13, fontWeight: 700, color: '#a8a29e', marginBottom: 6 }}>
          1 · Add the people {crewPhotos.length > 0 && <span style={{ color: '#4ade80' }}>({crewPhotos.length})</span>}
        </div>
        <p style={{ fontSize: 12, color: '#78716c', lineHeight: 1.6, margin: '0 0 12px' }}>
          Each photo is one person. They'll show up as <strong style={{ color: '#a8a29e' }}>Person&nbsp;1</strong>,
          <strong style={{ color: '#a8a29e' }}> Person&nbsp;2</strong>, … below — pick who goes on which card.
        </p>
        <PhotoPicker photos={crewPhotos} setPhotos={setCrewPhotos} maxPhotos={MAX_CREW_PHOTOS} inputRef={crewRef} accentColor='#4ade80' primaryBadge='person 1' />
        {people.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 12 }}>
            {people.map(p => (
              <span key={p.idx} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, padding: '3px 9px', borderRadius: 20, background: `${p.color}18`, color: p.color, border: `1px solid ${p.color}44` }}>
                <img src={p.url} alt="" style={{ width: 18, height: 18, borderRadius: '50%', objectFit: 'cover' }} />
                Person {p.idx + 1}
              </span>
            ))}
          </div>
        )}
        <GenderPicker value={crewGender} onChange={onCrewGenderChange} label="Sex:" />
      </div>

      {/* Card assignment grid */}
      <div style={{ background: '#1c1917', border: '1px solid #292524', borderRadius: 16, padding: 18 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10, flexWrap: 'wrap' }}>
          <div style={{ fontSize: 13, fontWeight: 700, color: '#a8a29e' }}>
            2 · Assign people to cards
          </div>
          <span style={{ fontSize: 11.5, color: '#4ade80' }}>{assignedCount} assigned</span>
          {assignedCount > 0 && (
            <button onClick={bulkClear} style={{ marginLeft: 'auto', fontSize: 11, padding: '3px 10px', borderRadius: 8, background: 'none', border: '1px solid #44403c', color: '#a8a29e', cursor: 'pointer', fontFamily: 'inherit' }}>
              Clear all
            </button>
          )}
        </div>
        {people.length === 0 ? (
          <div style={{ fontSize: 12.5, color: '#78716c', padding: '14px 0', textAlign: 'center' }}>
            Add at least one person above to start assigning.
          </div>
        ) : (
          <>
            <input
              value={filter}
              onChange={e => setFilter(e.target.value)}
              placeholder={`Filter ${importCards.length} cards…`}
              style={{ width: '100%', boxSizing: 'border-box', padding: '8px 12px', marginBottom: 10, borderRadius: 8, background: '#0c0a09', border: '1px solid #44403c', color: '#e7e5e4', fontSize: 13, fontFamily: 'inherit' }}
            />
            <div style={{ maxHeight: 340, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 4 }}>
              {shown.map(c => {
                const cur = assignments[c.name]
                const col = cur != null && cur !== '' ? PERSON_COLORS[Number(cur) % PERSON_COLORS.length] : '#44403c'
                return (
                  <div key={c.name} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '6px 8px', borderRadius: 8, background: '#0c0a09', borderLeft: `3px solid ${col}` }}>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 12.5, color: '#e7e5e4', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.name}</div>
                      <div style={{ fontSize: 10.5, color: '#57534e', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.type_line}</div>
                    </div>
                    <select
                      value={cur == null ? '' : String(cur)}
                      onChange={e => assign(c.name, e.target.value)}
                      style={{ flexShrink: 0, padding: '5px 8px', borderRadius: 7, background: '#1c1917', border: `1px solid ${col}66`, color: cur != null && cur !== '' ? col : '#a8a29e', fontSize: 12, fontFamily: 'inherit', cursor: 'pointer' }}
                    >
                      <option value="">— none —</option>
                      {people.map(p => <option key={p.idx} value={p.idx}>Person {p.idx + 1}</option>)}
                    </select>
                  </div>
                )
              })}
              {shown.length === 0 && (
                <div style={{ fontSize: 12, color: '#78716c', padding: '10px 0', textAlign: 'center' }}>No cards match “{filter}”.</div>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  )
}

// ── Main component ────────────────────────────────────────────────────────────
export default function StepFace({ commander, faceGender, onGenderChange, crewGender, onCrewGenderChange, isCommanderDeck = true, importCards = [], onNext, onSkip, onBack, genSettings }) {
  const [cmdPhotos,  setCmdPhotos]  = useState([])
  const [crewPhotos, setCrewPhotos] = useState([])
  const [uploading,  setUploading]  = useState(false)
  const [error,      setError]      = useState('')
  const [faceMethod, setFaceMethod] = useState(null)
  const [comfyOffline, setComfyOffline] = useState(false)
  // Non-commander decks: {cardName: personIndex} into crewPhotos.
  const [assignments, setAssignments] = useState({})

  // "Cast" mode = an imported non-Commander deck where the user assigns specific
  // uploaded people to specific cards instead of the commander/crew round-robin.
  const castMode = !isCommanderDeck && importCards.length > 0

  const cmdRef  = useRef()
  const crewRef = useRef()

  // In cast mode the only photos are the "people" (reusing the crew uploader);
  // a deck is ready to continue once at least one card has a person assigned.
  const assignedCount = Object.values(assignments).filter(v => v != null && v !== '').length
  const hasAny      = castMode
    ? (crewPhotos.length > 0 && assignedCount > 0)
    : (cmdPhotos.length > 0 || crewPhotos.length > 0)
  const methodInfo  = FACE_METHOD_INFO[faceMethod] || FACE_METHOD_INFO['not available']
  const noFaceNodes = faceMethod === 'not available' || faceMethod === null

  // Drop assignments that point at a person who was since removed. Adjusted during render
  // when the crew count changes (React's documented replacement for a syncing effect); NOT
  // derived at read time, which would let an old assignment re-point at a newly added person.
  const [prunedForLen, setPrunedForLen] = useState(crewPhotos.length)
  if (prunedForLen !== crewPhotos.length) {
    setPrunedForLen(crewPhotos.length)
    setAssignments(prev => {
      const next = {}
      for (const [card, idx] of Object.entries(prev)) {
        if (idx != null && idx !== '' && Number(idx) < crewPhotos.length) next[card] = idx
      }
      return next
    })
  }

  useEffect(() => {
    fetch('/api/face-method').then(r => r.ok ? r.json() : null).then(d => {
      if (!d) return
      if (d.comfyui_offline && !d.has_klein) setComfyOffline(true)
      if (d.face_method)     setFaceMethod(d.face_method)
    }).catch(() => {})
  }, [])

  async function uploadGroup(photos, label) {
    if (!photos.length) return null
    const form = new FormData()
    photos.forEach(p => form.append('files', p.file))
    let res
    try {
      res = await fetch('/api/upload-face', { method: 'POST', body: form })
    } catch (netErr) {
      throw new Error(`${label} upload failed — could not reach server: ${netErr.message}`, { cause: netErr })
    }
    if (!res.ok) {
      let detail = `HTTP ${res.status}`
      try { const e = await res.json(); if (e.detail) detail = e.detail } catch {}
      throw new Error(`${label} upload failed: ${detail}`)
    }
    const data = await res.json()
    if (data.face_method) setFaceMethod(data.face_method)
    return data.face_key
  }

  async function handleContinue() {
    if (!hasAny) return
    setUploading(true)
    setError('')
    try {
      if (castMode) {
        // People are uploaded as the crew group; assignments index into them.
        const crewKey = await uploadGroup(crewPhotos, 'People photos')
        // Normalize {cardName: idx} → numeric indices, dropping empties.
        const map = {}
        for (const [card, idx] of Object.entries(assignments)) {
          if (idx != null && idx !== '') map[card] = Number(idx)
        }
        onNext(null, faceMethod, 'either', crewKey, crewGender, map)
        return
      }
      // Upload sequentially so errors are attributed to the right group
      const faceKey = await uploadGroup(cmdPhotos, 'Commander photos')
      const crewKey = await uploadGroup(crewPhotos, 'Crew photos')
      onNext(faceKey, faceMethod, faceGender, crewKey, crewGender, {})
    } catch (err) {
      setError(err.message)
      setUploading(false)
    }
  }

  return (
    <div style={{ maxWidth: 780, width: '100%', marginTop: 16 }}>

      {/* Commander chip (commander decks only) */}
      {!castMode && (
      <div style={{ display: 'flex', alignItems: 'center', gap: 14, background: '#1c1917', border: '1px solid #292524', borderRadius: 12, padding: '12px 18px', marginBottom: 20 }}>
        {commander.image_url
          ? <img src={commander.image_url} alt={commander.name} style={{ width: 44, height: 44, borderRadius: 6, objectFit: 'cover' }} />
          : <div style={{ width: 44, height: 44, borderRadius: 6, background: '#292524', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#57534e' }}>?</div>
        }
        <div>
          <div style={{ fontSize: 14, fontWeight: 700, color: '#f5f5f4' }}>{commander.name} <ManaCost cost={commander.mana_cost} size={14} /></div>
          <div style={{ fontSize: 11, color: '#78716c' }}>{commander.type_line}</div>
        </div>
      </div>
      )}

      {/* ── Cast mode: assign uploaded people to specific cards ── */}
      {castMode && (
        <CastPanel
          importCards={importCards}
          crewPhotos={crewPhotos} setCrewPhotos={setCrewPhotos}
          crewRef={crewRef}
          crewGender={crewGender} onCrewGenderChange={onCrewGenderChange}
          assignments={assignments} setAssignments={setAssignments}
          assignedCount={assignedCount}
        />
      )}

      {/* Two-column layout (commander decks) */}
      {!castMode && (
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, marginBottom: 16 }}>

        {/* ── Commander face card ── */}
        <div style={{ background: '#1c1917', border: '1px solid #292524', borderRadius: 16, padding: 22 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <span style={{ fontSize: 20 }}>👑</span>
            <div>
              <div style={{ fontSize: 15, fontWeight: 700, color: '#eab308' }}>Commander Portrait</div>
              <div style={{ fontSize: 11, color: '#57534e' }}>optional</div>
            </div>
            {cmdPhotos.length > 0 && (
              <span style={{ marginLeft: 'auto', fontSize: 11, padding: '2px 8px', borderRadius: 10, background: '#eab30820', color: '#eab308', border: '1px solid #eab30844' }}>
                {cmdPhotos.length} photo{cmdPhotos.length !== 1 ? 's' : ''}
              </span>
            )}
          </div>
          <p style={{ fontSize: 12, color: '#78716c', lineHeight: 1.6, marginBottom: 14, margin: '0 0 14px' }}>
            Photos of <strong style={{ color: '#a8a29e' }}>one person</strong>. Their face will appear on the commander card and similar humanoid cards.
          </p>
          <PhotoPicker photos={cmdPhotos} setPhotos={setCmdPhotos} maxPhotos={MAX_COMMANDER_PHOTOS} inputRef={cmdRef} accentColor='#eab308' primaryBadge='primary' />
          <GenderPicker value={faceGender} onChange={onGenderChange} label="Sex:" />
        </div>

        {/* ── Crew faces card ── */}
        <div style={{ background: '#1c1917', border: '1px solid #292524', borderRadius: 16, padding: 22 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <span style={{ fontSize: 20 }}>👥</span>
            <div>
              <div style={{ fontSize: 15, fontWeight: 700, color: '#4ade80' }}>Crew Portraits</div>
              <div style={{ fontSize: 11, color: '#57534e' }}>optional</div>
            </div>
            {crewPhotos.length > 0 && (
              <span style={{ marginLeft: 'auto', fontSize: 11, padding: '2px 8px', borderRadius: 10, background: '#4ade8020', color: '#4ade80', border: '1px solid #4ade8044' }}>
                {crewPhotos.length} photo{crewPhotos.length !== 1 ? 's' : ''}
              </span>
            )}
          </div>
          <p style={{ fontSize: 12, color: '#78716c', lineHeight: 1.6, marginBottom: 14, margin: '0 0 14px' }}>
            Photos of <strong style={{ color: '#a8a29e' }}>different people</strong>. Each photo is a separate person — they're distributed round-robin across warrior, wizard, and other humanoid creature cards.
          </p>
          <PhotoPicker photos={crewPhotos} setPhotos={setCrewPhotos} maxPhotos={MAX_CREW_PHOTOS} inputRef={crewRef} accentColor='#4ade80' primaryBadge='person 1' />
          <GenderPicker value={crewGender} onChange={onCrewGenderChange} label="Sex:" />
        </div>
      </div>
      )}

      {/* Face method status */}
      {faceMethod && (
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, padding: '12px 16px', borderRadius: 10, border: '1px solid #292524', background: '#0c0a09', marginBottom: 14 }}>
          <div style={{ width: 10, height: 10, borderRadius: '50%', background: methodInfo.color, marginTop: 4, flexShrink: 0 }} />
          <div>
            <div style={{ fontSize: 13, fontWeight: 700, color: '#f5f5f4', marginBottom: 2 }}>
              Face engine: {faceMethod}
              <span style={{ marginLeft: 8, fontSize: 10, padding: '2px 7px', borderRadius: 10, background: `${methodInfo.color}22`, color: methodInfo.color, border: `1px solid ${methodInfo.color}44` }}>
                {methodInfo.badge}
              </span>
            </div>
            <div style={{ fontSize: 12, color: '#78716c' }}>{methodInfo.desc}</div>
          </div>
        </div>
      )}

      {/* ComfyUI offline notice */}
      {noFaceNodes && comfyOffline && (
        <div style={{ padding: '12px 16px', borderRadius: 10, background: '#0a0800', border: '1px solid #44403c33', marginBottom: 14 }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: '#78716c', marginBottom: 4, textTransform: 'uppercase', letterSpacing: '0.08em' }}>⚠ ComfyUI is not running</div>
          <div style={{ fontSize: 12, color: '#57534e', lineHeight: 1.6 }}>
            Face reference requires ComfyUI. You can still upload photos now — they'll be used once ComfyUI is running.
          </div>
        </div>
      )}

      {/* Setup guide */}
      {noFaceNodes && !comfyOffline && faceMethod !== null && (
        <div style={{ padding: '14px 16px', borderRadius: 10, background: '#0a0800', border: '1px solid #44403c33', marginBottom: 14 }}>
          <div style={{ fontSize: 11, fontWeight: 700, color: '#78716c', marginBottom: 8, letterSpacing: '0.1em', textTransform: 'uppercase' }}>Install a face engine for best results</div>
          <div style={{ fontSize: 12, color: '#a8a29e', marginBottom: 4 }}><strong>Option 1 — PuLID (recommended for FLUX):</strong></div>
          <div style={{ fontSize: 12, color: '#57534e', lineHeight: 1.6, marginBottom: 2 }}>1. ComfyUI Manager → Install Custom Nodes → <span style={{ fontFamily: 'monospace', color: '#a8a29e', background: '#1c1917', padding: '1px 4px', borderRadius: 3 }}>ComfyUI_PuLID_Flux</span></div>
          <div style={{ fontSize: 12, color: '#57534e', lineHeight: 1.6, marginBottom: 8 }}>2. Download <span style={{ fontFamily: 'monospace', color: '#a8a29e', background: '#1c1917', padding: '1px 4px', borderRadius: 3 }}>pulid_flux_v0.9.1.safetensors</span> → <span style={{ fontFamily: 'monospace', color: '#a8a29e', background: '#1c1917', padding: '1px 4px', borderRadius: 3 }}>ComfyUI/models/pulid/</span></div>
          <div style={{ fontSize: 12, color: '#a8a29e', marginBottom: 4 }}><strong>Option 2 — ReActor (easiest, any model):</strong></div>
          <div style={{ fontSize: 12, color: '#57534e', lineHeight: 1.6 }}>ComfyUI Manager → Install Custom Nodes → <span style={{ fontFamily: 'monospace', color: '#a8a29e', background: '#1c1917', padding: '1px 4px', borderRadius: 3 }}>ComfyUI-ReActor</span> → restart ComfyUI</div>
        </div>
      )}

      {/* Tips */}
      {hasAny && (
        <div style={{ padding: '10px 14px', borderRadius: 8, background: '#1c1400', border: '1px solid #eab30833', marginBottom: 14 }}>
          <div style={{ fontSize: 12, color: '#a16207', lineHeight: 1.6 }}>
            💡 <strong>Best results:</strong> Clear, front-facing photos with good lighting. Multiple photos of the same person improve consistency. Each crew photo = one person who'll appear on creature cards.
          </div>
        </div>
      )}

      {error && (
        <div style={{ padding: '10px 14px', borderRadius: 8, background: '#1a0505', border: '1px solid #ef444433', fontSize: 13, color: '#ef4444', marginBottom: 14 }}>
          {error}
        </div>
      )}

      {genSettings && <AdvancedPanel step="face" settings={genSettings} />}

      {/* Footer */}
      <div style={{ display: 'flex', gap: 12, justifyContent: 'flex-end', marginTop: 16 }}>
        <button style={{ padding: '10px 22px', background: 'none', border: '1px solid #44403c', borderRadius: 10, color: '#a8a29e', cursor: 'pointer', fontFamily: 'inherit' }} onClick={onBack} disabled={uploading}>
          ← Back
        </button>
        <button style={{ padding: '10px 22px', background: 'none', border: '1px solid #44403c', borderRadius: 10, color: '#78716c', cursor: 'pointer', fontFamily: 'inherit' }} onClick={() => onSkip()} disabled={uploading}>
          Skip (no photos)
        </button>
        <button
          style={{ padding: '10px 28px', background: hasAny && !uploading ? 'linear-gradient(180deg,#eab308,#a16207)' : '#292524', border: 'none', borderRadius: 10, color: hasAny && !uploading ? '#0c0a09' : '#57534e', fontWeight: 700, cursor: hasAny && !uploading ? 'pointer' : 'not-allowed', fontFamily: 'inherit', fontSize: 14, opacity: uploading ? 0.6 : 1 }}
          disabled={!hasAny || uploading}
          onClick={handleContinue}
        >
          {uploading ? 'Uploading…' : castMode
            ? (hasAny ? `Assign & continue (${assignedCount} card${assignedCount !== 1 ? 's' : ''}) →` : 'Assign a person to continue →')
            : hasAny
              ? `Use Photos (${[cmdPhotos.length && `👑 ${cmdPhotos.length}`, crewPhotos.length && `👥 ${crewPhotos.length}`].filter(Boolean).join(' + ')}) →`
              : 'Continue →'}
        </button>
      </div>
    </div>
  )
}
