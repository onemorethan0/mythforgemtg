// Role coverage (B25): stats.roles from role_coverage.py -> rows for the Deck stats panel.
// Pure, so it is unit-tested without rendering.

export const ROLE_LABELS = {
  ramp: 'Ramp',
  draw: 'Card draw',
  removal: 'Removal',
  wipe: 'Board wipes',
  protection: 'Protection',
  finisher: 'Finishers',
}

const ORDER = Object.keys(ROLE_LABELS)

// One row per role. `planned` is null for a list the builder did not make (an import):
// then there is nothing to be short against, only the count.
export function roleCoverageRows(roles) {
  if (!roles || !roles.counts) return []
  const planned = roles.planned || null
  const offRole = roles.off_role || {}
  const readAs = roles.read_as || {}
  // "Chandra's Ignition (Board wipes)": what the reader DOES see, or "no role".
  const describe = n => {
    const as = (readAs[n] || []).map(x => ROLE_LABELS[x] || x)
    return readAs[n] ? `${n} (${as.length ? as.join(', ') : 'no role'})` : n
  }
  return ORDER.filter(r => r in roles.counts).map(r => {
    const want = planned && typeof planned[r] === 'number' ? planned[r] : null
    const got = roles.counts[r] ?? 0
    return {
      role: r,
      label: ROLE_LABELS[r],
      planned: want,
      got,
      short: want !== null && got < want,
      offRole: (offRole[r] || []).map(describe),
    }
  })
}

export function shortRoles(roles) {
  return roleCoverageRows(roles).filter(r => r.short)
}

// "2 roles short: Protection, Board wipes", or null when nothing is short.
export function roleSummary(roles) {
  const short = shortRoles(roles)
  if (!short.length) return null
  return `${short.length} role${short.length === 1 ? '' : 's'} short: ${short.map(r => r.label).join(', ')}`
}
