// What the Plugin errors pane works out from the events, apart from the page so it can be tested by itself
// (tests/rows.test.mjs): rows with counts, the filters, the three downloads, the text of one row, and when to start over.
//
// An event: where it happened, rfblur's own words for it (what), the exception's type and the place in the plugin's
// code (at). text (what the exception said, the error output) and trace come only when this plugin may read them
// (logs:detail); raw says there is such a text, shown or not.
export type Ev = { n: number; t: number; plugin: string; level: string; kind: string; where: string; what?: string; type?: string; at?: string; text: string; trace: string[]; count: number; raw?: boolean }
export type Row = Ev & { first: number; lastN: number; what: string; type: string; at: string; raw: boolean }
export type Show = { plugin: string; level: string; kind: string; q: string }

export const LEVELS = ['debug', 'info', 'warning', 'error']
export const KINDS = ['exception', 'stage_skipped', 'refused', 'health', 'crashed', 'restarted', 'stderr', 'limit']

/** What a row says, in one line: rfblur's words, the exception's type, and what it said when that is here. */
export function said(r: { what?: string; type?: string; text?: string }): string {
  const head = [r.what, r.type].filter(Boolean).join(' ')
  return head && r.text ? head + ': ' + r.text : head || r.text || ''
}

const same = (a: Row, b: Row) => a.plugin === b.plugin && a.level === b.level && a.kind === b.kind && a.where === b.where && said(a) === said(b) && a.at === b.at && a.trace.join('\n') === b.trace.join('\n')

/** Events in the order they came, with the same event again and again as one row: its count is the sum, its time
 *  the last one's, `first` the first one's. A "limit" event (lines left out) is never joined: its count is its own. */
export function collapse(events: readonly Ev[]): Row[] {
  const out: Row[] = []
  for (const e of events) {
    const prev = out[out.length - 1]
    const trace = Array.isArray(e.trace) ? e.trace : []
    const ev: Row = { ...e, what: e.what || '', type: e.type || '', at: e.at || '', raw: !!e.raw, text: e.text || '', trace, count: Math.max(1, e.count || 1), first: e.t, lastN: e.n }
    if (prev && e.kind !== 'limit' && same(prev, ev)) { prev.count += ev.count; prev.t = e.t; prev.lastN = e.n }
    else out.push(ev)
  }
  return out
}

/** Whether a row is of the plugin, at or above the level, of the kind and with the words asked for. A level this
 *  page does not know (a later server) is shown, never hidden. */
export function matches(r: Row, show: Show): boolean {
  if (show.plugin && r.plugin !== show.plugin) return false
  if (LEVELS.includes(r.level) && LEVELS.indexOf(r.level) < Math.max(0, LEVELS.indexOf(show.level))) return false
  if (show.kind && r.kind !== show.kind) return false
  const q = show.q.trim().toLowerCase()
  return !q || [r.plugin, r.where, said(r), r.at, ...r.trace].some((x) => x.toLowerCase().includes(q))
}

/** How many events each plugin had (a row of the same event many times counts each). */
export function perPlugin(events: readonly Ev[]): { plugin: string; count: number }[] {
  const by = new Map<string, number>()
  for (const e of events) by.set(e.plugin, (by.get(e.plugin) || 0) + Math.max(1, e.count || 1))
  return [...by].map(([plugin, count]) => ({ plugin, count }))
}

/** Whether the page must forget what it has and read from the beginning: the server started again (another run), or
 *  its newest number is below the one the page holds. mine.run is '' until the first answer. */
export function startOver(mine: { run: string; last: number }, got: { run?: string; last?: number }): boolean {
  if (mine.run && got.run && got.run !== mine.run) return true
  return typeof got.last === 'number' && got.last < mine.last
}

const iso = (t: number) => new Date(t * 1000).toISOString().replace(/\.\d+Z$/, 'Z')
const frames = (r: Row) => (r.trace.length ? r.trace : r.at ? [r.at] : [])

/** One row for pasting into a bug report. */
export function rowText(r: Row): string {
  return [`Plugin: ${r.plugin}`, `Time: ${iso(r.t)}`, `Level: ${r.level}`, `Kind: ${r.kind}`, `Where: ${r.where}`, `Text: ${said(r)}`,
    ...(r.raw && !r.text ? ['(The error text is not shown: this plugin may not read it.)'] : []),
    ...(r.count > 1 ? [`Repeated: ${r.count} times, first at ${iso(r.first)}`] : []),
    ...(frames(r).length ? ['Trace:', ...frames(r).map((f) => '  at ' + f)] : [])].join('\n') + '\n'
}

export function asText(rows: readonly Row[]): string {
  return rows.map((r) => `${iso(r.t)} ${r.level} ${r.plugin} ${r.kind}${r.where ? ' ' + r.where : ''}: ${said(r).replace(/\r?\n/g, '\n\t| ')}${r.count > 1 ? ` (${r.count} times)` : ''}\n` + frames(r).map((f) => '  at ' + f + '\n').join('')).join('')
}

// no formulas in a spreadsheet: text one would run starts with a quote mark
const cell = (v: unknown) => { let x = String(v ?? ''); if (/^[=+\-@\t\r]/.test(x)) x = "'" + x; return '"' + x.replace(/"/g, '""') + '"' }

export function asCsv(rows: readonly Row[]): string {
  return 'time_utc,plugin,level,kind,where,what,type,text,count,first_time_utc,at,trace\r\n'
    + rows.map((r) => [iso(r.t), r.plugin, r.level, r.kind, r.where, r.what, r.type, r.text, r.count, iso(r.first), r.at, r.trace.join(' | ')].map(cell).join(',') + '\r\n').join('')
}

export function asJson(rows: readonly Row[]): string {
  return JSON.stringify(rows.map((r) => ({ time: iso(r.t), first_time: iso(r.first), plugin: r.plugin, level: r.level, kind: r.kind, where: r.where, what: r.what, type: r.type, at: r.at, text: r.text, text_shown: !r.raw || !!r.text, count: r.count, trace: r.trace })), null, 1) + '\n'
}
