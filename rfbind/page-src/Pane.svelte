<script lang="ts">
  // USB radio receivers: each device rfbind (the companion container) sees at each place, what it is used as (the choices and the settings form are
  // drawn from what rfbind declares), its on and off, its transmit switch (separate, confirmed, recorded), and "Add to rfblur" as a radio.
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import FindPick from './FindPick.svelte'
  let { rfblur }: { rfblur: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => rfblur.api(p, m, b)
  const say = (t: string) => rfblur.say(t)
  const admin = rfblur.me().role === 'admin'
  const STATE: Record<string, string> = { running: 'Running', starting: 'Starting…', stopped: 'Stopped', dark: 'Dark', error: 'Problem' }
  let v = $state<any>(null), err = $state(''), busy = $state(''), logFor = $state(''), lines = $state<string[]>([])
  let edits = $state<Record<string, Record<string, any>>>({})
  const key = (d: any) => `${d.place}/${d.id}`
  const path = (d: any, tail = '') => `/api/rfbind/devices/${encodeURIComponent(d.id)}${tail}`
  const placeOf = (d: any) => v?.places?.find((p: any) => p.id === d.place)
  const sort = sorter<any>('rfbind-devices', {
    place: { label: 'Place', get: (d) => d.place_name },
    device: { label: 'Device', get: (d) => d.name || d.id },
    role: { label: 'Used as', get: (d) => d.role_name || '' },
    state: { label: 'State', get: (d) => (d.on ? d.state : 'off') },
    radio: { label: 'In rfblur', get: (d) => d.radio?.label || '' },
  }, 'place')

  // the plugins a device may be used with and their roles come from the place, in the order it gave them: those that fit for sure first. A role id is not enough
  // (sensors, packet and ships are offered by several plugins), so the plugin is chosen first when there are several, and is always sent with the role.
  let picked = $state<Record<string, string>>({})
  const plugins = (d: any): any[] => d.options || []
  const pluginOf = (d: any) => { const ps = plugins(d); const want = picked[key(d)] || d.plugin; return (ps.find((o: any) => o.plugin === want) || ps[0] || {}).plugin || '' }
  const rolesOf = (d: any) => plugins(d).find((o: any) => o.plugin === pluginOf(d))?.roles || []
  const pluginLabel = (o: any) => (o.fit === 'sure' ? o.plugin_name : o.fit === 'current' ? `${o.plugin_name} (in use, no longer said to fit)` : `${o.plugin_name} (may fit)`)
  const hasRole = (d: any) => !!(d.plugin && d.role && d.role !== 'none')
  const current = (d: any) => (!hasRole(d) ? 'none' : pluginOf(d) === d.plugin ? d.role : '')          // another plugin is looked at: no role of it is chosen yet
  async function run(d: any, fn: () => Promise<any>) {
    busy = key(d)
    try { await fn() } catch (e: any) { say(e?.message || String(e)); load() }
    busy = ''
  }
  async function setRole(d: any, role: string) {
    if (!role || role === current(d)) return
    const plugin = role === 'none' ? '' : pluginOf(d)
    await run(d, async () => { v = await api(path(d), 'PUT', { place: d.place, role, ...(plugin ? { plugin } : {}) }); delete picked[key(d)]; say(`Device ${d.id}: ${role === 'none' ? 'no role' : role}.`) })
  }
  async function rename(d: any, name: string) {
    if (name === (d.name || '')) return
    await run(d, async () => { v = await api(path(d), 'PUT', { place: d.place, name }); say(`Device ${d.id}: named.`) })
  }
  function form(d: any) {
    const e = edits[key(d)] || {}
    return Object.fromEntries((d.settings_form || []).map((s: any) => [s.key, s.key in e ? e[s.key] : (d.settings?.[s.key] ?? s.default)]))
  }
  const setEdit = (d: any, k: string, val: any) => { edits[key(d)] = { ...(edits[key(d)] || {}), [k]: val } }
  async function saveSettings(d: any) {
    await run(d, async () => { v = await api(path(d), 'PUT', { place: d.place, settings: form(d) }); delete edits[key(d)]; say(`Device ${d.id}: settings saved.`) })
  }
  async function keepReceiving(d: any, on: boolean) {
    await run(d, async () => { v = await api(path(d), 'PUT', { place: d.place, receive_in_dark: on }); say(on ? `Device ${d.id}: keeps receiving while dark.` : `Device ${d.id}: stops receiving while dark.`) })
  }
  async function turn(d: any, on: boolean) {
    if (on && d.transmits !== false && !confirm('This role can transmit. Turning the device on starts it listening; it transmits only when transmitting is allowed.')) { load(); return }
    await run(d, async () => { v = await api(path(d), 'PUT', { place: d.place, on, ...(on ? { confirm: true } : {}) }); say(`Device ${d.id}: ${on ? 'on' : 'off'}.`) })
  }
  async function transmit(d: any, on: boolean) {
    let note = ''
    if (on) {
      if (!confirm(`Allow device ${d.id} at ${d.place_name} to transmit?\n\nIt puts the device on the air. Only do this where you may transmit. The change is written to the record.`)) return
      note = prompt('Why? (written to the record, optional)') || ''
    }
    await run(d, async () => { v = await api(path(d, '/transmit'), 'PUT', { place: d.place, on, ...(on ? { confirm: true } : {}), note }); say(`Device ${d.id}: transmitting ${on ? 'allowed' : 'stopped'}.`) })
  }
  async function addRadio(d: any) {
    await run(d, async () => { const out = await api(path(d, `/radio?place=${encodeURIComponent(d.place)}`), 'POST'); v = out.devices; say(`${out.feed ? 'Handed to the plugin ' + (out.feed.label || 'for it') : 'Added to rfblur as ' + (out.radio?.label || 'a radio')}.${out.warning ? ' ' + out.warning : ''}`) })
  }
  async function forget(d: any) {
    if (!confirm(`Forget what was chosen for device ${d.id} at ${d.place_name}?\n\nIts role, settings and name are cleared and it stops. A radio added for it stays and gets no data until you remove it.`)) return
    await run(d, async () => { v = await api(path(d, `?place=${encodeURIComponent(d.place)}&confirm=true`), 'DELETE'); say(`Device ${d.id}: forgotten.`) })
  }
  async function showLog(d: any) {
    if (logFor === key(d)) { logFor = ''; return }
    logFor = key(d)
    lines = (await api(path(d, `/log?place=${encodeURIComponent(d.place)}`)).catch(() => ({ lines: [] }))).lines || []
  }
  async function load() {
    try { v = await api('/api/rfbind'); err = '' } catch (e: any) { err = e?.message || String(e) }
  }
  // The owner's rule: everything on its own. Opening this page adds what every place in "auto" mode reports (rfblur also looks by itself every minute).
  function told(out: any) {
    const parts: string[] = []
    if (out.added?.length) parts.push(`Added to rfblur: ${out.added.join(', ')}.`)
    if (out.removed?.length) parts.push(`Removed from rfblur (no role any more): ${out.removed.join(', ')}.`)
    for (const x of out.skipped || []) parts.push(`${x.device}: ${x.why}`)
    if (out.warning) parts.push(out.warning)
    if (parts.length) say(parts.join(' '))
  }
  async function reconcile() {
    try { const out = await api('/api/rfbind/reconcile', 'POST'); v = out.devices; err = ''; told(out) } catch { await load() }
  }
  async function setMode(p: any, mode: string) {
    busy = 'mode:' + p.id
    try { const out = await api(`/api/rfbind/places/${encodeURIComponent(p.id)}/mode`, 'PUT', { mode }); v = out.devices; told(out) } catch (e: any) { say(e?.message || String(e)); await load() }
    busy = ''
  }
  let timer: any
  onMount(() => { if (admin) reconcile(); else load(); timer = setInterval(() => { if (!busy) load() }, 5000) })
  onDestroy(() => clearInterval(timer))
</script>

<div class="pane">
  <h2>rfbind (externally managed radios)</h2>
  <p class="soft">Receivers and modems that need a program of their own, such as an RTL-SDR or a RockBLOCK, are held by rfbind, a companion container. Choose what each device is used as. It is then added to rfblur by itself, unless the place is set to adding by hand. A device that can transmit listens only until transmitting is allowed for it, here.</p>
  {#if err}
    <p class="bad">{err}</p>
  {:else if !v}
    <p class="soft">Asking rfbind…</p>
  {:else}
    <ul class="places">
      {#each v.places as p (p.id)}
        <li>
          <b>{p.name}</b> <span class="soft" translate="no">{p.host}</span>
          {#if p.ok}
            {#if p.dark} <span class="warn">{p.quiet ? 'dark' : 'dark, still stopping'}</span>{/if}
            {#if admin}<br /><select class="mode" aria-label={`How devices at ${p.name} are added`} value={p.add_mode || 'auto'} disabled={busy === 'mode:' + p.id} onchange={(e) => setMode(p, (e.target as HTMLSelectElement).value)}>
              <option value="auto">Auto-configure all reported rfbind devices</option>
              <option value="manual">Add and configure devices manually</option>
            </select>{/if}
            {#if p.held}<br /><span class="warn">{p.held_by === 'device' ? 'Held dark at the device.' : 'Held dark.'}{#if p.held_note} <span translate="no">{p.held_note}</span>{/if}</span> <span class="small soft">Release the hold under Attach rfbind server, above.</span>{/if}
            {#if p.mode && p.mode !== 'rfblur'}<br /><span class="warn">rfbind is not in rfblur mode: its devices have no stream for rfblur to read.</span>{/if}
            {#if p.trouble}<br /><span class="bad" translate="no">{p.trouble}</span>{/if}
            {#each Object.entries(p.broken || {}) as [name, why]}<br /><span class="warn"><span>{`The plugin ${name} is left out:`}</span> <span translate="no">{why}</span></span>{/each}
            {#if p.remote && !p.tls}<br /><span class="warn">This place is reached over plain http: what a device receives crosses the network without protection.</span>{/if}
          {:else}<br /><span class="bad">{p.error}</span>{/if}
        </li>
      {/each}
    </ul>
    {#each v.places.filter((p: any) => p.ok && p.other?.length) as p (p.id)}
      <p class="small soft"><span>{`Plugged in at ${p.name}, with no plugin for them:`}</span> {#each p.other as o, i}<span translate="no">{o.product || o.id}</span>{i < p.other.length - 1 ? ', ' : ''}{/each}.</p>
    {/each}
    {#if !v.devices.length}<p>No device is plugged in at any place.</p>{:else}
      <div class="row"><SortPick s={sort} /></div>
      <table>
        <thead><tr><SortTh s={sort} key="place" /><SortTh s={sort} key="device" /><SortTh s={sort} key="role" /><SortTh s={sort} key="state" /><SortTh s={sort} key="radio" /><th></th></tr></thead>
        <tbody>
          {#each sort.sort(v.devices) as d (key(d))}
            <tr class:gone={!d.plugged_in}>
              <td><span class="lab">Place</span> {d.place_name}</td>
              <td><span class="lab">Device</span> <span translate="no">{d.id}</span>{#if d.product}<br /><span class="small soft" translate="no">{d.maker} {d.product}</span>{/if}{#if !d.plugged_in}<br /><span class="small warn">not plugged in</span>{/if}
                {#if admin}<br /><input class="name" value={d.name || ''} maxlength="40" placeholder="Name" aria-label="Name" disabled={busy === key(d)} onchange={(e) => rename(d, (e.target as HTMLInputElement).value)} />{:else if d.name}<br />{d.name}{/if}</td>
              <td><span class="lab">Used as</span>
                {#if admin}
                  {#if plugins(d).length > 1}
                    <label class="small">Plugin <select value={pluginOf(d)} disabled={busy === key(d)} onchange={(e) => { picked[key(d)] = (e.target as HTMLSelectElement).value }}>
                      {#each plugins(d) as o (o.plugin)}<option value={o.plugin}>{pluginLabel(o)}</option>{/each}
                    </select></label>
                    {#if plugins(d).find((o: any) => o.plugin === pluginOf(d))?.fit === 'maybe'}<span class="small soft">The plugin may fit this device: check that it does before using it.</span>{/if}
                  {/if}
                  <select value={current(d)} disabled={busy === key(d)} aria-label="Used as" onchange={(e) => setRole(d, (e.target as HTMLSelectElement).value)}>
                    {#if current(d) === ''}<option value="" disabled selected>Choose a role</option>{/if}
                    <option value="none">None (does not run)</option>
                    {#each rolesOf(d) as r}<option value={r.id}>{r.transmits ? `${r.name} (can transmit)` : r.name}</option>{/each}
                  </select>
                {:else}{d.role_name || 'None'}{/if}
                {#if d.protocol}<br /><span class="small soft" translate="no">{d.protocol}</span>{/if}
                {#if d.settings_form?.length}
                  <div class="settings">
                    {#each d.settings_form as s (s.key)}
                      <label class="small">{s.label}
                        {#if s.kind === 'choice' && s.choices.length > 30}
                          <FindPick choices={s.choices} value={form(d)[s.key]} disabled={!admin} label={s.label} onpick={(val) => setEdit(d, s.key, val)} />
                        {:else if s.kind === 'choice'}
                          <select disabled={!admin} value={String(form(d)[s.key])} onchange={(e) => setEdit(d, s.key, s.choices.find((c: any) => String(c[0]) === (e.target as HTMLSelectElement).value)?.[0])}>{#each s.choices as c}<option value={String(c[0])}>{c[1]}</option>{/each}</select>
                        {:else if s.kind === 'bool'}
                          <input type="checkbox" disabled={!admin} checked={!!form(d)[s.key]} onchange={(e) => setEdit(d, s.key, (e.target as HTMLInputElement).checked)} />
                        {:else if s.kind === 'number'}
                          <input type="number" min={s.min} max={s.max} disabled={!admin} value={form(d)[s.key]} onchange={(e) => setEdit(d, s.key, (e.target as HTMLInputElement).valueAsNumber)} />
                        {:else}
                          <input disabled={!admin} value={form(d)[s.key]} onchange={(e) => setEdit(d, s.key, (e.target as HTMLInputElement).value)} />
                        {/if}
                        {#if s.hint}<span class="small soft">{s.hint}</span>{/if}
                      </label>
                    {/each}
                    {#if admin}<button class="small" disabled={busy === key(d) || !edits[key(d)]} onclick={() => saveSettings(d)}>Save settings</button>{/if}
                  </div>
                {/if}
                {#if d.transmits}
                  <div class="small">Transmitting: {#if d.transmit}<b class="warn">allowed</b>{#if d.keyed} (keyed now){/if}{:else}not allowed{/if}
                    {#if admin}{#if d.transmit}<button class="small" disabled={busy === key(d)} onclick={() => transmit(d, false)}>Stop transmitting</button>{:else}<button class="small" disabled={busy === key(d) || !d.on} onclick={() => transmit(d, true)}>Allow transmitting…</button>{/if}{/if}</div>
                {/if}
                {#if admin && d.role && d.role !== 'none' && d.transmits === false}<label class="small"><input type="checkbox" checked={!!d.receive_in_dark} disabled={busy === key(d)} onchange={(e) => keepReceiving(d, (e.target as HTMLInputElement).checked)} /> Keep receiving while dark</label>
                  <div class="small soft">While rfblur is dark this device goes on receiving and its radio stays connected. It cannot transmit. Only for a place on this machine.</div>
                {:else if d.role && d.role !== 'none'}<div class="small soft">{`Receives while rfblur is dark: ${d.receive_in_dark ? 'yes' : 'no'}`}</div>{/if}</td>
              <td><span class="lab">State</span> {#if admin && d.role && d.role !== 'none'}<label class="small"><input type="checkbox" checked={d.on} disabled={busy === key(d)} onchange={(e) => turn(d, (e.target as HTMLInputElement).checked)} /> {d.on ? 'On' : 'Off'}</label><br />{:else}<span class="small">{d.on ? 'On' : 'Off'}</span><br />{/if}{d.on ? STATE[d.state] || d.state : 'Stopped'}{#if d.restarts}<br /><span class="small soft">{`restarted ${d.restarts}×`}</span>{/if}{#if d.note}<br /><span class="small bad" translate="no">{d.note}</span>{/if}{#if d.needs_transmit}<br /><span class="small warn">This modem needs transmitting allowed before it can start. Allowing it lets an incoming ring start a paid exchange.</span>{/if}</td>
              <td><span class="lab">In rfblur</span> {#if d.radio}{d.radio.label}{#if d.radio.note}<br /><span class="small warn">{d.radio.note}</span>{/if}
                {:else if admin && d.role && d.role !== 'none'}<button disabled={busy === key(d) || !!d.add_note || !d.on} onclick={() => addRadio(d)}>Add to rfblur</button>{#if d.add_note}<br /><span class="small soft">{d.add_note}</span>{:else if d.declined}<br /><span class="small soft">Its radio was removed in rfblur, so it is not added by itself.</span>{:else if !d.on}<br /><span class="small soft">Disabled: enable it to add it.</span>{/if}
                {:else}<span class="soft">—</span>{/if}</td>
              <td>{#if admin}<button class="small" onclick={() => showLog(d)}>{logFor === key(d) ? 'Hide log' : 'Log'}</button>{#if d.role && d.role !== 'none'}<button class="small" disabled={busy === key(d)} onclick={() => forget(d)}>Forget</button>{/if}{/if}</td>
            </tr>
            {#if logFor === key(d)}<tr class="logrow"><td colspan="6"><pre translate="no">{lines.join('\n') || 'Nothing yet.'}</pre></td></tr>{/if}
          {/each}
        </tbody>
      </table>
    {/if}
    <p class="small soft">The data of a device reaches rfblur over rfbind's own connection, which rfblur opens with the place's token. It ends when rfblur goes dark (for a place on another machine), when the place is held or the device is disabled. <span translate="no">rfbind {v.version}.</span></p>
  {/if}
</div>

<style>
  .pane { padding: 0.8em; max-width: 64em; }
  table { width: 100%; border-collapse: collapse; } th, td { text-align: left; padding: 0.4em; border-bottom: 1px solid var(--line, #ccc); vertical-align: top; }
  tr.gone { opacity: 0.6; }
  .lab { display: none; }
  .settings { display: grid; gap: 0.3em; margin: 0.3em 0; } .settings label { display: grid; gap: 0.1em; } .name { max-width: 12em; }
  /* a narrow screen: each device is a card (no sideways scrolling), as other lists do */
  @media (max-width: 520px) {
    table, tbody { display: block; } thead { display: none; }
    tr { display: block; margin: 0 0 0.7em; padding: 0.3em 0.5em; border: 1px solid var(--line, #ccc); border-radius: 0.4em; }
    td { display: block; border: 0; padding: 0.25em 0; overflow-wrap: anywhere; }
    td .lab { display: inline-block; min-width: 5.5em; font-size: 0.8em; opacity: 0.7; vertical-align: top; }
    td select, td input:not([type=checkbox]) { max-width: 100%; box-sizing: border-box; }
    tr.logrow { border: 0; padding: 0; } tr.logrow td { padding: 0; }
  }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 20em; overflow: auto; font-size: 0.8em; }
  .mode { max-width: 100%; margin-top: 0.3em; }
  .places { list-style: none; padding: 0; margin: 0 0 0.6em; } .places li { overflow-wrap: anywhere; margin-bottom: 0.4em; }
  .row { margin: 0.3em 0; }
  .bad { color: var(--bad, #c62828); } .warn { color: var(--warn, #b26a00); } .small { font-size: 0.85em; } .soft { opacity: 0.75; }
</style>
