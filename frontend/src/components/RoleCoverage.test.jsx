import { describe, it, expect } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import RoleCoverage from './RoleCoverage'

// The stats.roles block a live Krenko build returned from /api/deck/generate-list (2026-11-15).
const krenko = {
  counts: { ramp: 21, draw: 12, removal: 6, wipe: 2, protection: 5, finisher: 3 },
  planned: { ramp: 10, draw: 10, removal: 7, wipe: 4, protection: 3, finisher: 3 },
  short: [{ role: 'removal', planned: 7, got: 6 }, { role: 'wipe', planned: 4, got: 2 }],
  off_role: { removal: ["Conjurer's Closet", "Chandra's Ignition"], wipe: ['Balefire Dragon'] },
}

describe('RoleCoverage', () => {
  it('shows planned vs counted, marks short roles and names the off-role cards', () => {
    const html = renderToStaticMarkup(<RoleCoverage roles={krenko} />)
    expect(html).toContain('planned vs counted')
    expect(html).toContain('6 of 7')
    expect(html).toContain('2 of 4')
    expect((html.match(/· short/g) || []).length).toBe(2)
    expect(html).toContain('Conjurer&#x27;s Closet')
    expect(html).toContain('card reader')            // the two-judges caveat is shown
  })

  it('an import shows counts only, with no caveat and nothing short', () => {
    const html = renderToStaticMarkup(<RoleCoverage roles={{ counts: krenko.counts }} />)
    expect(html).toContain('Roles (counted)')
    expect(html).not.toContain('short')
    expect(html).not.toContain('card reader')
  })

  it('renders nothing without a block', () => {
    expect(renderToStaticMarkup(<RoleCoverage roles={undefined} />)).toBe('')
  })
})
