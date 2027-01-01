<script lang="ts">
  // After-action review: choose an incident of rfblur's incident record, read its own start and end (and every correction of them), the counts,
  // the photos and its timeline (filtered by type, person, team, radio and words), and open its record as JSON Lines or as a printable page.
  // Nothing here writes: the incident record is added to and never changed.
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { rfblur, api, attempt, admin }: { rfblur: any; api: any; attempt: any; admin: boolean } = $props()
  const clock = (t: number | null) => (t ? rfblur.format.clock(t) : '—')
  const KIND: Record<string, string> = { emergency: 'Emergency report', manual: 'Opened by a person', teams: 'Teams and incidents' }
  const kindWord = (k: string) => KIND[k] || k
  const span = (s: number | null) => {
    if (s == null) return '—'
    const m = Math.round(s / 60), h = Math.floor(m / 60)
    return h ? `${h} h ${m % 60} min` : `${m} min`
  }

  let list = $state<any>(null), data = $state<any>(null), chosen = $state<number | null>(null)
  let type = $state(''), person = $state(''), team = $state(''), radio = $state(''), words = $state('')
  async function loadList() { list = await attempt(() => api('/api/teams/review')) }
  loadList()
  async function open(id: number) {
    chosen = id
    type = person = team = radio = words = ''
    await load()
  }
  async function load() {
    if (chosen == null) return
    const q = new URLSearchParams({ limit: '1000' })
    for (const [k, v] of [['types', type], ['person', person], ['team', team], ['radio', radio], ['q', words]]) if (v) q.set(k, v)
    data = await attempt(() => api(`/api/teams/review/${chosen}?${q}`))
  }
  let timer: any = null
  function later() { clearTimeout(timer); timer = setTimeout(load, 300) }

  const pick = sorter<any>('teams-review-pick', {
    title: { label: 'Incident', get: (i) => i.title },
    kind: { label: 'Kind', get: (i) => kindWord(i.kind) },
    state: { label: 'State', get: (i) => i.state },
    started: { label: 'Started', get: (i) => i.started, kind: 'time' },
    ended: { label: 'Ended', get: (i) => i.ended, kind: 'time' },
    messages: { label: 'Messages', get: (i) => i.messages, kind: 'number' },
  }, 'started', 'desc')
  const lines = sorter<any>('teams-review-timeline', {
    t: { label: 'Time', get: (e) => e.t, kind: 'time' },
    label: { label: 'What', get: (e) => e.label },
    who: { label: 'Who', get: (e) => who(e) },
    detail: { label: 'Details', get: (e) => about(e) },
  }, 't', 'asc')
  const fixes = sorter<any>('teams-review-fixes', {
    t: { label: 'When', get: (c) => c.t, kind: 'time' },
    who: { label: 'Who', get: (c) => c.who },
    field: { label: 'What', get: (c) => FIELD[c.field] },
    old: { label: 'Was', get: (c) => c.old, kind: 'time' },
    new: { label: 'Now', get: (c) => c.new, kind: 'time' },
  }, 't', 'asc')
  const photos = sorter<any>('teams-review-photos', {
    t: { label: 'Added', get: (f) => f.t, kind: 'time' },
    by: { label: 'By', get: (f) => f.by },
    size: { label: 'Size', get: (f) => f.size, kind: 'number' },
  }, 't', 'asc')
  const FIELD: Record<string, string> = { started_t: 'Start', ended_t: 'End' }
  const who = (e: any) => e.detail?.who || e.detail?.from_name || e.detail?.person || (e.actor || '').replace(/^plugin:/, '')
  function about(e: any): string {
    const d = e.detail || {}, s = e.sealed
    const w = s && typeof s === 'object' ? (s.text || s.words || s.title || s.note || s.where || '') : typeof s === 'string' ? s : ''
    if (e.locked) return 'The words are locked.'
    if (e.what === 'incident.dates_corrected') return `${FIELD[d.field] || d.field}: ${clock(d.old)} → ${clock(d.new)}`
    if (e.what === 'incident.position') return `${d.lat}, ${d.lon}`
    if (e.what === 'incident.message_taken_back') return `The sender took message ${d.message_id} back at ${clock(d.taken_back_t)}.`
    if (w) return e.taken_back_t ? `${w} (taken back by the sender at ${clock(e.taken_back_t)})` : w
    return Object.entries(d).filter(([k, v]) => v !== '' && v != null && k !== 'auto' && k !== 'made_t' && k !== 'iprev').map(([k, v]) => `${k}: ${v}`).join(', ')
  }
</script>

<div class="card">
  <h3>After-action review</h3>
  {#if !list}<p class="soft">Loading…</p>
  {:else if !list.allowed}<p class="soft">Allow this plugin to read incidents (its permissions) to review them here.</p>
  {:else}
    {#if !list.writing}<p class="soft small">This plugin may not write to the incident record, so its own incidents are not in it. Allow incidents:write in its permissions to put them there.</p>{/if}
    {#if list.incidents.length > 1}<div class="row phone"><span class="grow"></span><SortPick s={pick} /></div>{/if}
    {#if list.incidents.length}
      <table class="rv">
        <thead><tr><SortTh s={pick} key="title" /><SortTh s={pick} key="kind" /><SortTh s={pick} key="state" /><SortTh s={pick} key="started" /><SortTh s={pick} key="ended" /><SortTh s={pick} key="messages" /></tr></thead>
        <tbody>{#each pick.sort(list.incidents) as i (i.id)}
          <tr class:on={chosen === i.id} onclick={() => open(i.id)}>
            <td data-l="Incident"><button class="link" onclick={(e) => { e.stopPropagation(); open(i.id) }} translate="no">{i.title}</button></td>
            <td data-l="Kind">{kindWord(i.kind)}</td><td data-l="State">{i.state === 'open' ? 'Open' : 'Closed'}</td>
            <td data-l="Started">{clock(i.started)}</td><td data-l="Ended">{i.ended ? clock(i.ended) : '—'}</td><td data-l="Messages">{i.messages}</td></tr>
        {/each}</tbody>
      </table>
    {:else}<p class="soft">No incidents are in the incident record yet.</p>{/if}
    {#if list.not_in_record?.length}
      <p class="small soft">Not in the incident record yet (this plugin may not write there): <span translate="no">{list.not_in_record.map((i: any) => i.title).join(', ')}</span></p>
    {/if}
  {/if}
</div>

{#if data}
  {@const h = data.incident}
  <div class="card">
    <div class="row wrap"><strong class="big grow" translate="no">{h.title}</strong><span class="soft">{h.state === 'open' ? 'Open' : 'Closed'} · {kindWord(h.kind)}</span></div>
    <div class="facts">
      <div><span class="soft">Started (the incident's own time)</span><br />{clock(h.started)}{#if !h.started_stated}<span class="soft small"> (not stated: when it was opened here)</span>{/if}</div>
      <div><span class="soft">Ended (the incident's own time)</span><br />{h.ended ? clock(h.ended) : h.state === 'open' ? 'Still open' : 'Not stated'}</div>
      <div><span class="soft">Opened here</span><br />{clock(h.opened_t)} · <span translate="no">{h.opened_by}</span></div>
      <div><span class="soft">Closed here</span><br />{h.closed_t ? clock(h.closed_t) : '—'}{#if h.closed_by} · <span translate="no">{h.closed_by}</span>{/if}</div>
    </div>
    {#if h.summary}<p translate="no">{h.summary}</p>{/if}
    {#if data.record && !data.record.recording}<p class="warn">{data.record.says}</p>{/if}
    <div class="counts">
      <div><strong>{data.counts.messages}</strong><span>Messages</span></div>
      <div><strong>{data.counts.people}</strong><span>People involved</span></div>
      <div><strong>{span(data.counts.first_acknowledgement_s)}</strong><span>Time to the first acknowledgement</span></div>
      <div><strong>{span(data.counts.duration_s)}</strong><span>Duration</span></div>
      <div><strong>{data.counts.entries}</strong><span>Entries in the timeline</span></div>
    </div>
    {#if admin}
      <div class="row wrap">
        <a class="btn" href={data.links.jsonl} download>Download the record of this incident (JSON Lines)</a>
        <a class="btn" href={data.links.printable} target="_blank" rel="noopener">Open the printable review page</a>
      </div>
    {:else}<p class="small soft">An administrator can download the record of this incident and open its printable page.</p>{/if}
  </div>

  {#if data.corrections.length}
    <div class="card">
      <div class="row wrap"><h3 class="grow" style="margin:0">Corrections of the incident's own start and end</h3>{#if data.corrections.length > 1}<span class="phone"><SortPick s={fixes} /></span>{/if}</div>
      <table class="rv"><thead><tr><SortTh s={fixes} key="t" /><SortTh s={fixes} key="who" /><SortTh s={fixes} key="field" /><SortTh s={fixes} key="old" /><SortTh s={fixes} key="new" /></tr></thead>
        <tbody>{#each fixes.sort(data.corrections) as c (c.id)}<tr><td data-l="When">{clock(c.t)}</td><td data-l="Who" translate="no">{c.who}</td><td data-l="What">{FIELD[c.field] || c.field}</td><td data-l="Was">{c.old ? clock(c.old) : 'Not known'}</td><td data-l="Now">{c.new ? clock(c.new) : 'Not known'}</td></tr>{/each}</tbody></table>
    </div>
  {/if}

  <div class="card">
    <div class="row wrap"><h3 class="grow" style="margin:0">Timeline</h3>{#if data.entries.length > 1}<span class="phone"><SortPick s={lines} /></span>{/if}</div>
    <div class="filters">
      <label>Type<select bind:value={type} onchange={load}><option value="">All</option>{#each data.filters.types as t (t)}<option value={t}>{t.replace('incident.plugin.', '').replace('incident.', '')}</option>{/each}</select></label>
      <label>Person<select bind:value={person} onchange={load}><option value="">All</option>{#each data.filters.people as p (p)}<option value={p}>{p}</option>{/each}</select></label>
      <label>Team<select bind:value={team} onchange={load}><option value="">All</option>{#each data.filters.teams as t (t)}<option value={t}>{t}</option>{/each}</select></label>
      <label>Radio<select bind:value={radio} onchange={load}><option value="">All</option>{#each data.filters.radios as r (r)}<option value={r}>{r}</option>{/each}</select></label>
      <label>Search<input bind:value={words} oninput={later} placeholder="Words in the timeline" /></label>
    </div>
    {#if !data.words}<p class="small soft">The words of messages and notes are not shown: allow this plugin to read messages (its permissions) to see them.</p>{/if}
    {#if data.entries.length}
      <table class="rv"><thead><tr><SortTh s={lines} key="t" /><SortTh s={lines} key="label" /><SortTh s={lines} key="who" /><SortTh s={lines} key="detail" /></tr></thead>
        <tbody>{#each lines.sort(data.entries) as e (e.seq)}<tr><td data-l="Time">{clock(e.t)}</td><td data-l="What">{e.label}</td><td data-l="Who" translate="no">{who(e)}</td><td data-l="Details" translate="no">{about(e)}</td></tr>{/each}</tbody></table>
      {#if data.shown > data.entries.length}<p class="small soft">{`Showing ${data.entries.length} of ${data.shown} entries. Narrow the filters, or download the whole record.`}</p>{/if}
    {:else}<p class="soft">Nothing matches.</p>{/if}
  </div>

  <div class="card">
    <h3>Photos</h3>
    {#if data.files.length}
      <div class="row phone"><span class="grow"></span><SortPick s={photos} /></div>
      <div class="pics">{#each photos.sort(data.files) as f (f.hash)}
        {#if (f.type || '').startsWith('image/')}<figure><img src={'/api/attachments/' + f.hash} alt={`Photo added ${clock(f.t)}`} loading="lazy" /><figcaption class="small soft">{clock(f.t)} · <span translate="no">{f.by}</span></figcaption></figure>
        {:else}<p class="small"><a href={'/api/attachments/' + f.hash} download>{`File added ${clock(f.t)}`}</a></p>{/if}
      {/each}</div>
    {:else}<p class="soft">No photos were added to this incident.</p>{/if}
  </div>

  <div class="card">
    <h3>Map of positions</h3>
    <p class="soft">{data.map.why}</p>
  </div>

  {#if data.before_the_record.length}
    <div class="card">
      <h3>Log lines kept before the incident record</h3>
      <p class="small soft">These lines were written before this incident was moved into the incident record, so they are kept here only.</p>
      <table class="rv"><tbody>{#each data.before_the_record as l, n (n)}<tr><td data-l="Time">{clock(l.t)}</td><td data-l="Activity" translate="no">{l.text}</td><td data-l="By" translate="no">{l.who || (l.auto ? 'rfblur' : '')}</td></tr>{/each}</tbody></table>
    </div>
  {/if}
{/if}

<style>
  .rv { width: 100%; border-collapse: collapse; } .rv td, .rv :global(th) { padding: 0.35em 0.4em; border-top: 1px solid var(--line); text-align: left; vertical-align: top; overflow-wrap: anywhere; }
  .rv tbody tr:has(.link) { cursor: pointer; } .rv tr.on td { background: color-mix(in srgb, var(--accent) 14%, transparent); }
  .link { border: 0; background: none; padding: 0; font: inherit; color: var(--accent); text-align: left; cursor: pointer; }
  .facts, .counts, .filters { display: grid; grid-template-columns: repeat(auto-fill, minmax(12em, 1fr)); gap: 0.6em; margin: 0.6em 0; } .filters label { display: flex; flex-direction: column; gap: 0.2em; min-width: 0; }
  .filters select, .filters input { max-width: 100%; }
  .counts div { display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 6px; padding: 0.4em 0.6em; } .counts strong { font-size: 1.15em; }
  .warn { border: 1px solid #b91c1c; border-radius: 6px; padding: 0.4em 0.6em; }
  .btn { display: inline-block; padding: 0.4em 0.8em; border: 1px solid var(--line); border-radius: 6px; text-decoration: none; color: inherit; }
  .pics { display: grid; grid-template-columns: repeat(auto-fill, minmax(10em, 1fr)); gap: 0.6em; } .pics img { max-width: 100%; height: auto; } .pics figure { margin: 0; min-width: 0; }
  .big { font-size: 1.15em; } .phone { display: none; }
  @media (max-width: 640px) {
    .phone { display: flex; }
    .rv thead { display: none; } .rv, .rv tbody, .rv tr, .rv td { display: block; width: 100%; box-sizing: border-box; }
    .rv tr { border-top: 1px solid var(--line); padding: 0.3em 0; } .rv td { border: 0; padding: 0.1em 0.2em; } .rv td::before { content: attr(data-l) ': '; color: var(--soft, #6b7280); font-size: 0.85em; }
  }
</style>
