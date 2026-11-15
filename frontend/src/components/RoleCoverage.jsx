import { roleCoverageRows } from '../utils/roleCoverage'

// Planned vs counted per role (B25). Counts come from the local card reader
// (collection_pool.classify), not from the search that drafted the cards, so a short row
// can be the reader missing a card; the drafted-but-not-read names are listed so the
// disagreement can be checked by hand instead of believed.
export default function RoleCoverage({ roles }) {
  const rows = roleCoverageRows(roles)
  if (!rows.length) return null
  const hasPlan = rows.some(r => r.planned !== null)
  return (
    <div style={{ marginTop: 10 }} data-testid="role-coverage">
      <div style={{ fontSize: 12, fontWeight: 700, color: '#d6d3d1', marginBottom: 4 }}>
        Roles {hasPlan ? '(planned vs counted)' : '(counted)'}
      </div>
      <table style={{ fontSize: 12, borderCollapse: 'collapse', width: '100%' }}>
        <tbody>
          {rows.map(r => (
            <tr key={r.role} style={{ verticalAlign: 'top' }}>
              <td style={{ padding: '1px 8px 1px 0', color: '#a8a29e', whiteSpace: 'nowrap' }}>{r.label}</td>
              <td style={{ padding: '1px 0', color: r.short ? '#fbbf24' : '#d6d3d1' }}>
                {r.planned !== null ? `${r.got} of ${r.planned}` : r.got}
                {r.short && <span style={{ fontWeight: 700 }}> · short</span>}
                {r.offRole.length > 0 && (
                  <div style={{ fontSize: 11, color: '#78716c' }}>
                    Drafted for this role, not read as it: {r.offRole.join(', ')}
                  </div>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {hasPlan && (
        <div style={{ fontSize: 11, color: '#78716c', marginTop: 4 }}>
          Counted by Myth Forge's card reader, not by the search that drafted them. A short
          role can be the reader missing a card (it counts protection only when it is given
          to another permanent, so counterspells read as off-role).
        </div>
      )}
    </div>
  )
}
