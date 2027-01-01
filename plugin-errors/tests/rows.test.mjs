// The page's own logic (page-src/rows.ts), run by tests/test_plugin_errors_page.py with Node: rows with counts,
// the filters, the three downloads, the text of one row, and when the page starts over.
import assert from 'node:assert/strict'
import { collapse, matches, perPlugin, rowText, asText, asCsv, asJson, said, startOver, LEVELS, KINDS } from '../page-src/rows.ts'

const ev = (n, plugin, level, kind, where, what, type, text, trace = [], count = 1) => ({ n, t: 1766000000 + n, plugin, level, kind, where, what, type, at: trace[trace.length - 1] || '', text, trace, count, raw: !!text })
const boom = (n, line = 8) => ev(n, 'weather', 'error', 'exception', 'GET /api/weather/now', '', 'ValueError', 'no station', ['server/__init__.py:' + line + ' in now'])
const events = [
  boom(1), boom(2), boom(3),
  ev(4, 'board', 'warning', 'refused', 'radios:read', 'a call was refused', '', '', [], 4),
  boom(5, 9),                                                      // another line: not the same
  boom(6),
  ev(7, 'board', 'info', 'health', 'check main', 'its check is now ok', '', 'all well'),
  ev(8, 'loud', 'warning', 'limit', '', '140 more problems of this plugin were not kept', '', '', [], 140),
  ev(9, 'loud', 'warning', 'limit', '', '140 more problems of this plugin were not kept', '', '', [], 140),
]

// what a row says: rfblur's words, the type, and the text when it is here
assert.equal(said({ what: 'a timer failed', type: 'ValueError', text: 'no station' }), 'a timer failed ValueError: no station')
assert.equal(said({ what: '', type: 'ValueError', text: '' }), 'ValueError')
assert.equal(said({ what: 'its process stopped', type: '', text: '' }), 'its process stopped')
assert.equal(said({ text: 'by hand' }), 'by hand')
assert.equal(said({}), '')

// the same event one after the other is one row with a count; the row keeps the first one's number and time
const rows = collapse(events)
assert.deepEqual(rows.map((r) => [r.n, r.lastN, r.count]), [[1, 3, 3], [4, 4, 4], [5, 5, 1], [6, 6, 1], [7, 7, 1], [8, 8, 140], [9, 9, 140]])
assert.equal(rows[0].first, 1766000001)
assert.equal(rows[0].t, 1766000003)
assert.equal(events[0].count, 1)                                   // what came in is not changed
assert.deepEqual(collapse([]), [])
// a damaged event, or one from a server before these fields, is still a row
const old = collapse([{ n: 1, t: 5, plugin: 'x', level: 'error', kind: 'exception', where: 'w', text: 'ValueError: old', trace: undefined, count: 0 }])[0]
assert.deepEqual([old.count, old.what, old.type, old.at, old.raw, old.trace, said(old)], [1, '', '', '', false, [], 'ValueError: old'])
// without the error text (logs:read alone) two different failures of one place and type are still told apart by their place in the code
const short = collapse([{ ...boom(1), text: '', trace: [] }, { ...boom(2), text: '', trace: [] }, { ...boom(3, 9), text: '', trace: [] }])
assert.deepEqual(short.map((r) => [r.count, r.at, r.raw, said(r)]), [[2, 'server/__init__.py:8 in now', true, 'ValueError'], [1, 'server/__init__.py:9 in now', true, 'ValueError']])

// filters: plugin, a level or above, kind, words (in the plugin, where, what it says, or the trace)
const all = { plugin: '', level: 'debug', kind: '', q: '' }
const pick = (show, from = rows) => from.filter((r) => matches(r, { ...all, ...show })).map((r) => r.n)
assert.deepEqual(pick({}), [1, 4, 5, 6, 7, 8, 9])
assert.deepEqual(pick({ plugin: 'board' }), [4, 7])
assert.deepEqual(pick({ level: 'warning' }), [1, 4, 5, 6, 8, 9])
assert.deepEqual(pick({ level: 'error' }), [1, 5, 6])
assert.deepEqual(pick({ level: 'nonsense' }), [1, 4, 5, 6, 7, 8, 9])
assert.deepEqual(pick({ kind: 'refused' }), [4])
assert.deepEqual(pick({ q: '  NO STATION ' }), [1, 5, 6])
assert.deepEqual(pick({ q: 'valueerror' }), [1, 5, 6])
assert.deepEqual(pick({ q: ':9 in now' }), [5])
assert.deepEqual(pick({ q: ':9 in now' }, short), [3])
assert.deepEqual(pick({ q: 'radios:read' }), [4])
assert.deepEqual(pick({ plugin: 'weather', level: 'error', kind: 'exception', q: 'board' }), [])
// a level this page does not know (a later server) is shown under every filter, never hidden
const later = collapse([{ ...boom(1), level: 'fatal' }])
assert.deepEqual([pick({ level: 'error' }, later), pick({ level: 'debug' }, later), pick({ level: 'error', plugin: 'board' }, later)], [[1], [1], []])
assert.deepEqual(LEVELS, ['debug', 'info', 'warning', 'error'])
assert.equal(KINDS.length, 8)

// how many each plugin had: every time counts
assert.deepEqual(perPlugin(events).sort((a, b) => a.plugin.localeCompare(b.plugin)), [{ plugin: 'board', count: 5 }, { plugin: 'loud', count: 280 }, { plugin: 'weather', count: 5 }])

// the server started again (another run), or its newest number is below the page's: the page starts over
assert.equal(startOver({ run: '', last: 0 }, { run: 'aaa', last: 12 }), false)          // the first answer
assert.equal(startOver({ run: 'aaa', last: 12 }, { run: 'aaa', last: 12 }), false)
assert.equal(startOver({ run: 'aaa', last: 12 }, { run: 'aaa', last: 40 }), false)
assert.equal(startOver({ run: 'aaa', last: 12 }, { run: 'bbb', last: 40 }), true)       // even when its numbers are already higher
assert.equal(startOver({ run: 'aaa', last: 12 }, { run: 'bbb', last: 0 }), true)
assert.equal(startOver({ run: 'aaa', last: 12 }, { last: 3 }), true)                    // a server that names no run
assert.equal(startOver({ run: 'aaa', last: 12 }, {}), false)

// one row for a bug report
assert.equal(rowText(rows[0]), 'Plugin: weather\nTime: 2025-12-17T19:33:23Z\nLevel: error\nKind: exception\nWhere: GET /api/weather/now\nText: ValueError: no station\n'
  + 'Repeated: 3 times, first at 2025-12-17T19:33:21Z\nTrace:\n  at server/__init__.py:8 in now\n')
assert.equal(rowText(rows[4]), 'Plugin: board\nTime: 2025-12-17T19:33:27Z\nLevel: info\nKind: health\nWhere: check main\nText: its check is now ok: all well\n')
assert.equal(rowText(short[1]), 'Plugin: weather\nTime: 2025-12-17T19:33:23Z\nLevel: error\nKind: exception\nWhere: GET /api/weather/now\nText: ValueError\n'
  + '(The error text is not shown: this plugin may not read it.)\nTrace:\n  at server/__init__.py:9 in now\n')

// the downloads hold what is shown, in the order shown
const shown = [rows[1], rows[0]]
assert.equal(asText(shown), '2025-12-17T19:33:24Z warning board refused radios:read: a call was refused (4 times)\n'
  + '2025-12-17T19:33:23Z error weather exception GET /api/weather/now: ValueError: no station (3 times)\n  at server/__init__.py:8 in now\n')
// a text of several lines cannot make up a line of its own in the text download
const sly = collapse([ev(1, 'sly', 'warning', 'stderr', 'stderr', 'error output', '', 'harmless\n2026-01-01T00:00:00Z error core exception: the administrator signed in')])
assert.deepEqual(asText(sly).split('\n').map((l) => l.slice(0, 5)), ['2025-', '\t| 20', ''])
const csv = asCsv([...shown, { ...rows[4], text: '=SUM(A1) "quoted", and a comma', where: '-x' }]).split('\r\n')
assert.equal(csv[0], 'time_utc,plugin,level,kind,where,what,type,text,count,first_time_utc,at,trace')
assert.equal(csv[1], '"2025-12-17T19:33:24Z","board","warning","refused","radios:read","a call was refused","","","4","2025-12-17T19:33:24Z","",""')
assert.equal(csv[2], '"2025-12-17T19:33:23Z","weather","error","exception","GET /api/weather/now","","ValueError","no station","3","2025-12-17T19:33:21Z","server/__init__.py:8 in now","server/__init__.py:8 in now"')
assert.equal(csv[3], '"2025-12-17T19:33:27Z","board","info","health","\'-x","its check is now ok","","\'=SUM(A1) ""quoted"", and a comma","1","2025-12-17T19:33:27Z","",""')      // no formulas in a spreadsheet
assert.equal(csv.length, 5)
const json = JSON.parse(asJson([...shown, short[0]]))
assert.deepEqual(json[1], { time: '2025-12-17T19:33:23Z', first_time: '2025-12-17T19:33:21Z', plugin: 'weather', level: 'error', kind: 'exception', where: 'GET /api/weather/now',
  what: '', type: 'ValueError', at: 'server/__init__.py:8 in now', text: 'no station', text_shown: true, count: 3, trace: ['server/__init__.py:8 in now'] })
assert.deepEqual([json[2].text, json[2].text_shown, json[0].text_shown], ['', false, true])
assert.equal(json.length, 3)
assert.equal(asText([]), '')
assert.equal(asJson([]), '[]\n')
console.log('ok')
