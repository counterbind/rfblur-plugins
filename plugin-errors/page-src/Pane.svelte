<script lang="ts">
  // The Plugin errors plugin's pane: what goes wrong in plugins, as it happens. The server tells the page only that
  // something arrived; the page then asks for it (GET /api/plugin-errors?after=), so the list moves without a reload.
  // Events that are the same and come one after the other are one row with a count. Everything shown can be
  // filtered, sorted by any column, paused, copied and downloaded as text, CSV or JSON.
  // (a plugin: it reaches rfblur only through `rfblur`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { collapse, matches, asText, asCsv, asJson, rowText, perPlugin, said, startOver, LEVELS, KINDS, type Ev, type Row } from './rows'
  let { rfblur }: { rfblur: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => rfblur.api(p, m, b)
  const say = (t: string) => rfblur.say(t)
  // the person's own date and clock, with the seconds: errors come many to the minute
  const stamp = (t: number) => rfblur.format.date(t) + ' ' + String(rfblur.format.time(t)).replace(/(\d{1,2}:\d{2})/, '$1:' + String(Math.floor(t) % 60).padStart(2, '0'))
  const admin = rfblur.me().role === 'admin', may = admin        // as rfblur's own log: administrators only
  const KEEP = 2000

  let events = $state<Ev[]>([]), waiting = $state<Ev[]>([]), paused = $state(false), canClear = $state(false), detail = $state(true), loaded = $state(false)
  let open = $state<Record<number, boolean>>({}), confirming = $state(false)
  let last = 0, run = '', busy = false, again = false, wait: ReturnType<typeof setTimeout> | undefined

  // what is shown: kept in this browser, as the sort order is
  let kept: any = {}
  try { kept = JSON.parse(localStorage.getItem('rfblur-plugin-errors-show') || '{}') || {} } catch { /* start fresh */ }
  let plugin = $state(typeof kept.plugin === 'string' ? kept.plugin : ''), level = $state(LEVELS.includes(kept.level) ? kept.level : 'debug')
  let kind = $state(KINDS.includes(kept.kind) ? kept.kind : ''), find = $state(typeof kept.q === 'string' ? kept.q : '')
  $effect(() => { try { localStorage.setItem('rfblur-plugin-errors-show', JSON.stringify({ plugin, level, kind, q: find })) } catch { /* private window: not kept */ } })

  async function load() {
    if (!may) return
    if (busy) { again = true; return }
    busy = true
    try {
      let out = await api('/api/plugin-errors?after=' + last)
      if (startOver({ run, last }, out)) {     // the server started again: its list began again, and so does this one
        events = []; waiting = []; open = {}; last = 0
        out = await api('/api/plugin-errors?after=0')
      }
      run = out.run || run
      canClear = !!out.can_clear; detail = out.detail !== false
      const more: Ev[] = out.events || []
      if (more.length) {
        last = more[more.length - 1].n
        if (paused) waiting = [...waiting, ...more].slice(-KEEP)
        else events = [...events, ...more].slice(-KEEP)
      }
    } catch (e: any) { if (!loaded) say(e?.message || String(e)) }
    busy = false; loaded = true
    if (again) { again = false; load() }
  }
  const soon = () => { clearTimeout(wait); wait = setTimeout(load, 150) }
  let offs: any[] = []
  onMount(() => {
    load()
    offs = [rfblur.on('changed', soon), rfblur.on('cleared', () => { events = []; waiting = []; open = {} }), rfblur.on('granted', load)]
  })
  onDestroy(() => { clearTimeout(wait); for (const off of offs) if (typeof off === 'function') off() })

  function resume() { events = [...events, ...waiting].slice(-KEEP); waiting = []; paused = false }

  // rows: the same event again and again is one row; then what was asked for; then the order chosen
  const all = $derived(collapse(events))
  const plugins = $derived([...new Set([...events.map((e) => e.plugin), ...(plugin ? [plugin] : [])])].sort((a, b) => a.localeCompare(b)))
  const shown = $derived(all.filter((r) => matches(r, { plugin, level, kind, q: find })))
  const RANK: Record<string, number> = { debug: 0, info: 1, warning: 2, error: 3 }
  const s = sorter<Row>('plugin-errors', {
    t: { label: 'Time', get: (r) => r.t, kind: 'time' },
    plugin: { label: 'Plugin', get: (r) => r.plugin },
    level: { label: 'Level', get: (r) => RANK[r.level] ?? 99, kind: 'number' },
    kind: { label: 'Kind', get: (r) => r.kind },
    where: { label: 'Where', get: (r) => r.where },
    text: { label: 'Text', get: (r) => said(r) },
    count: { label: 'Times', get: (r) => r.count, kind: 'number' },
  }, 't', 'desc')
  const rows = $derived(s.sort(shown))
  // how many each plugin had since this page was opened (or the list was cleared)
  const tally = sorter<{ plugin: string; count: number }>('plugin-errors-counts', {
    count: { label: 'Events', get: (x) => x.count, kind: 'number' },
    plugin: { label: 'Plugin', get: (x) => x.plugin },
  }, 'count', 'desc')
  const counts = $derived(tally.sort(perPlugin(events)))

  function save(name: string, text: string, type: string) {
    if (!rows.length) { say('Nothing to download.'); return }
    if (typeof rfblur.download === 'function') { rfblur.download(name, text, type); return }
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name; a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 10000)
  }
  async function copy(r: Row) {
    try { await navigator.clipboard.writeText(rowText(r)); say('Copied.') } catch { say('Select the text and copy it.') }
  }
  async function clearServer() {
    confirming = false
    try { await api('/api/plugin-errors/clear', 'POST', { confirm: true }); events = []; waiting = []; open = {}; say('The errors kept on the server were cleared.') } catch (e: any) { say(e?.message || String(e)) }
  }
  async function testError() {
    try { await api('/api/plugin-errors/test', 'POST', {}); say('A test error was made.') } catch (e: any) { say(e?.message || String(e)) }
  }
</script>

<div class="page">
  <h2>Plugin errors</h2>
  <p class="small soft">Errors from plugins as they happen, for testing a plugin: exceptions, skipped message stages, refused calls, health changes, and plugin processes that stopped. The server keeps the last 2,000 in memory. Text that looks like a key or a password is replaced, but error text can still include messages or request content the failing plugin was handling.</p>

  {#if !may}
    <p class="card">Only administrators can see plugin errors.</p>
  {:else}
    <div class="card">
      <div class="row wrap">
        <label>Plugin<select bind:value={plugin}><option value="">All plugins</option>{#each plugins as p (p)}<option value={p} translate="no">{p}</option>{/each}</select></label>
        <label>Level<select bind:value={level}><option value="debug">All</option><option value="info">Info and above</option><option value="warning">Warnings and errors</option><option value="error">Errors only</option></select></label>
        <label>Kind<select bind:value={kind}><option value="">All kinds</option>{#each KINDS as k (k)}<option value={k} translate="no">{k}</option>{/each}</select></label>
        <label>Text<input type="search" bind:value={find} placeholder="Filter by text" /></label>
      </div>
      <div class="row wrap tools">
        {#if paused}<button class="primary" onclick={resume}>Resume</button><span class="small">Paused. <b>{waiting.length}</b> <span>arrived since</span></span>
        {:else}<button onclick={() => (paused = true)} title="Stops the list moving. New errors are counted and shown when you resume.">Pause</button>{/if}
        <span class="narrow"><SortPick {s} /></span>
        <button onclick={() => save('plugin-errors.txt', asText(rows), 'text/plain')}>Download as text</button>
        <button onclick={() => save('plugin-errors.csv', asCsv(rows), 'text/csv')}>Download as CSV</button>
        <button onclick={() => save('plugin-errors.json', asJson(rows), 'application/json')}>Download as JSON</button>
        <button onclick={() => { events = []; waiting = []; open = {} }} title="Empties this list on this page only. The server keeps its errors.">Clear this view</button>
        {#if admin && canClear}<button class="danger" onclick={() => (confirming = true)}>Clear the errors kept on the server</button>{/if}
        {#if admin}<button onclick={testError} title="Raises a harmless error inside this plugin, so you can see this page working. It does nothing else.">Make a test error</button>{/if}
      </div>
      {#if confirming}
        <div class="card" role="alertdialog" aria-label="Clear the errors kept on the server">
          <p>This removes every plugin error kept on the server. It cannot be undone. The server log keeps its lines.</p>
          <div class="row wrap"><button class="danger" onclick={clearServer}>Clear the errors kept on the server</button><button onclick={() => (confirming = false)}>Cancel</button></div>
        </div>
      {/if}
      {#if !detail}<p class="small soft">The error text and traces are hidden: this plugin may not read them. An administrator can allow it under this plugin's permissions in the Plugin manager. <button class="link" onclick={() => rfblur.open({ permissions: true })}>Open its permissions</button></p>{/if}
      {#if !canClear}<p class="small soft">This plugin may not clear the errors kept on the server. <button class="link" onclick={() => rfblur.open({ permissions: true })}>Open its permissions</button></p>{/if}
    </div>

    {#if counts.length}
      <div class="card">
        <div class="row wrap"><h3 class="grow">Since this page was opened</h3><SortPick s={tally} /></div>
        <div class="chips">{#each counts as c (c.plugin)}<button class="chip" class:on={plugin === c.plugin} onclick={() => (plugin = plugin === c.plugin ? '' : c.plugin)} title="Show only this plugin"><span translate="no">{c.plugin}</span> <b>{c.count}</b></button>{/each}</div>
      </div>
    {/if}

    <div class="card list">
      <p class="small soft"><b>{rows.length}</b> <span>shown</span> · <b>{all.length}</b> <span>in this view</span></p>
      <table>
        <thead><tr><SortTh {s} key="t" /><SortTh {s} key="plugin" /><SortTh {s} key="level" /><SortTh {s} key="kind" /><SortTh {s} key="where" /><SortTh {s} key="text" /><SortTh {s} key="count" /></tr></thead>
        <tbody>
          {#each rows as r (r.n)}
            <tr class={'ev ' + r.level} class:open={open[r.n]} onclick={() => (open[r.n] = !open[r.n])} tabindex="0" onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open[r.n] = !open[r.n] } }} aria-expanded={!!open[r.n]}>
              <td><span class="lab">Time</span>{stamp(r.t)}</td>
              <td><span class="lab">Plugin</span><span translate="no">{r.plugin}</span></td>
              <td><span class="lab">Level</span><span class="lv" translate="no">{r.level}</span></td>
              <td><span class="lab">Kind</span><span translate="no">{r.kind}</span></td>
              <td class="brk"><span class="lab">Where</span><span translate="no">{r.where}</span></td>
              <td class="brk"><span class="lab">Text</span><span translate="no">{said(r)}</span></td>
              <td class:none={r.count < 2}><span class="lab">Times</span>{r.count > 1 ? r.count : ''}</td>
            </tr>
            {#if open[r.n]}
              <tr class="more"><td colspan="7">
                {#if r.count > 1}<p class="small"><span>Repeated</span> <b>{r.count}</b> <span>times, first at</span> {stamp(r.first)}</p>{/if}
                {#if r.raw && !r.text}<p class="small soft">The error text is hidden.</p>{/if}
                {#if r.trace.length}<pre translate="no">{r.trace.map((f) => 'at ' + f).join('\n')}</pre>{:else if r.at}<pre translate="no">at {r.at}</pre>{:else if r.kind === 'exception'}<p class="small soft">No trace: nothing of it was inside the plugin's own code.</p>{/if}
                <button onclick={() => copy(r)} title="Copies this row with its trace, for a bug report.">Copy</button>
              </td></tr>
            {/if}
          {:else}
            <tr><td colspan="7" class="soft">{loaded ? (all.length ? 'No errors match the filters.' : 'No plugin errors yet.') : 'Loading…'}</td></tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 80em; min-width: 0; }
  .wrap { flex-wrap: wrap; align-items: flex-end; gap: 0.5em; } .card label { margin: 0; min-width: 9em; } .tools { margin-top: 0.6em; align-items: center; }
  h3 { margin: 0; flex: 1 1 12em; }
  .narrow, .lab { display: none; }
  .chips { display: flex; flex-wrap: wrap; gap: 0.4em; margin-top: 0.5em; }
  .chip { border: 1px solid var(--line); border-radius: 1em; padding: 0.15em 0.7em; background: var(--bg); color: var(--ink); } .chip.on { border-color: var(--accent); color: var(--accent); }
  .list { min-width: 0; overflow-x: auto; flex: none; }     /* never squeezed by the cards above it: the page scrolls */
  table { border-collapse: collapse; width: 100%; } table :global(th) { text-align: left; font-weight: normal; color: var(--soft); font-size: 0.85em; }
  td, table :global(th) { padding: 0.3em 0.7em 0.3em 0; vertical-align: top; }
  .ev { cursor: pointer; border-top: 1px solid var(--line); } .ev td { white-space: nowrap; } .ev td.brk { white-space: normal; word-break: break-word; min-width: 8em; }
  .ev.open td.brk { white-space: pre-wrap; }
  .lv { text-transform: uppercase; font-weight: 600; font-size: 0.85em; }
  .error .lv { color: var(--bad); } .warning .lv { color: color-mix(in srgb, var(--ok) 40%, var(--bad)); }
  .more td { padding-bottom: 0.8em; }
  pre { margin: 0.3em 0; white-space: pre-wrap; word-break: break-word; font-size: 0.85em; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline; }
  /* a narrow screen: each row is a small stack, with the column's name before its value */
  @media (max-width: 720px) {
    .page { padding: 0.6em; }
    .narrow { display: inline-flex; }
    thead { display: none; }
    table, tbody, tr, td { display: block; width: 100%; box-sizing: border-box; }
    .ev { padding: 0.4em 0; } .ev td { white-space: normal; word-break: break-word; padding: 0.05em 0; }
    .ev td.none { display: none; }
    .lab { display: inline; color: var(--soft); font-size: 0.85em; margin-right: 0.5em; }
    .card label { min-width: 0; flex: 1 1 8em; } .card label :global(select), .card label input { width: 100%; }
  }
</style>
