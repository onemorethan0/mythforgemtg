import { describe, it, expect } from 'vitest'
import { roleCoverageRows, shortRoles, roleSummary } from './roleCoverage'

const built = {
  counts: { ramp: 17, draw: 9, removal: 7, wipe: 1, protection: 0, finisher: 4 },
  planned: { ramp: 10, draw: 10, removal: 7, wipe: 4, protection: 3, finisher: 3 },
  drafted: { protection: ['Counterspell', 'Swan Song', 'Heroic Intervention'] },
  off_role: { protection: ['Counterspell', 'Swan Song'] },
}

describe('roleCoverageRows', () => {
  it('orders roles and flags short ones against the plan', () => {
    const rows = roleCoverageRows(built)
    expect(rows.map(r => r.role)).toEqual(['ramp', 'draw', 'removal', 'wipe', 'protection', 'finisher'])
    expect(rows.filter(r => r.short).map(r => r.role)).toEqual(['draw', 'wipe', 'protection'])
    expect(rows.find(r => r.role === 'ramp').short).toBe(false)   // over plan is not short
    expect(rows.find(r => r.role === 'protection').offRole).toEqual(['Counterspell', 'Swan Song'])
  })

  it('says what an off-role card is read as', () => {
    const rows = roleCoverageRows({
      ...built,
      off_role: { removal: ["Chandra's Ignition", "Conjurer's Closet"] },
      read_as: { "Chandra's Ignition": ['wipe'], "Conjurer's Closet": [] },
    })
    expect(rows.find(r => r.role === 'removal').offRole)
      .toEqual(["Chandra's Ignition (Board wipes)", "Conjurer's Closet (no role)"])
  })

  it('an import has counts and no plan, so nothing is short', () => {
    const rows = roleCoverageRows({ counts: built.counts })
    expect(rows.every(r => r.planned === null && !r.short)).toBe(true)
    expect(roleSummary({ counts: built.counts })).toBeNull()
  })

  it('handles missing or empty blocks', () => {
    expect(roleCoverageRows(undefined)).toEqual([])
    expect(roleCoverageRows({})).toEqual([])
    expect(shortRoles(null)).toEqual([])
  })
})

describe('roleSummary', () => {
  it('names the short roles', () => {
    expect(roleSummary(built)).toBe('3 roles short: Card draw, Board wipes, Protection')
  })
})
