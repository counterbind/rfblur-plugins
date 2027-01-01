<script lang="ts">
  // The Automation plugin's pane: rules, areas and notification addresses. Administrators only.
  // (a plugin now: it reaches rfblur only through `rfblur`, the page interface, version 2; the radios, channels and
  // nodes it offers come with its own view, as far as its grants allow)
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { rfblur }: { rfblur: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => rfblur.api(path, method, body)
  const say = (t: string) => rfblur.say(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  let v: any = $state(null), edit: any = $state(null), area = $state({ name: '', where: '', radius_m: 500 }), dest = $state({ name: '', url: '' })
  const radios = $derived<any[]>(v?.radios || [])
  const nodeName = (rid: string, id: string) => (v?.nodes?.[rid] || []).find((n: any) => n.id === id)?.name || id
  const admin = rfblur.me().role === 'admin'
  const WHEN: [string, string][] = [['message', 'a message arrives'], ['new_node', 'a node is heard for the first time'], ['enter', 'a node enters an area'], ['leave', 'a node leaves an area'],
    ['battery', 'a node\'s battery falls to a level'], ['reading', 'a node\'s reading goes above or below a value'], ['alert', 'the server raises an operational alert'], ['command', 'someone sends a bot command (a message that starts with !)']]
  // readings radios report (Meshtastic's environment and power sensors); any other name can be typed
  const READINGS: [string, string][] = [['temperature', 'Temperature (°C)'], ['relative_humidity', 'Humidity (%)'], ['voltage', 'Voltage (V)'], ['current', 'Current (mA)'],
    ['barometric_pressure', 'Air pressure (hPa)'], ['lux', 'Light (lux)'], ['iaq', 'Air quality (IAQ)']]
  const ONE_NODE = ['enter', 'leave', 'battery', 'reading']
  // what other plugins add (the extension points trigger and step): one choice each in "When" and "Then", written ext:<plugin>/<id>
  const extras = $derived<{ triggers: any[]; steps: any[] }>(v?.extras || { triggers: [], steps: [] })
  const extKey = (x: any) => 'ext:' + x.plugin + '/' + x.id
  const whenKey = (w: any) => (w.type === 'ext' ? 'ext:' + w.plugin + '/' + w.trigger : w.type)
  const thenKey = (t: any) => (t.type === 'ext' ? 'ext:' + t.plugin + '/' + t.step : t.type)
  const extName = (x: any) => x.plugin_name + ': ' + x.label
  const trigOf = (w: any) => extras.triggers.find((x) => x.plugin === w.plugin && x.id === w.trigger)
  const stepOf = (t: any) => extras.steps.find((x) => x.plugin === t.plugin && x.id === t.step)
  function pickWhen(k: string) {
    if (k.startsWith('ext:')) { const [p, id] = k.slice(4).split('/'); edit.when.type = 'ext'; edit.when.plugin = p; edit.when.trigger = id; if (edit.then.type === 'reply') edit.then.type = 'alert' }
    else { edit.when.type = k; if (k !== 'message' && k !== 'command' && edit.then.type === 'reply') edit.then.type = 'alert'; if (k === 'command' && edit.then.type === 'action') edit.then.type = 'reply' }
  }
  function pickThen(k: string) {
    if (k.startsWith('ext:')) {
      const [p, id] = k.slice(4).split('/'), st = extras.steps.find((x) => x.plugin === p && x.id === id)
      edit.then.type = 'ext'; edit.then.plugin = p; edit.then.step = id
      edit.then.fields = Object.fromEntries((st?.fields || []).map((f: any) => [f.key, f.kind === 'bool' ? false : f.kind === 'choice' ? f.choices[0][0] : f.kind === 'number' ? 0 : '']))
    } else edit.then.type = k
  }
  const THEN: [string, string][] = [['reply', 'answer the sender directly'], ['send', 'send a message'], ['alert', 'show an alert on the page'], ['notify', 'send a notification outside'], ['action', 'run an action of another plugin'], ['set', 'set a variable'], ['list_add', 'add to a list'], ['list_remove', 'remove from a list']]
  const stamp = (t: number) => rfblur.format.date(t) + ' ' + rfblur.format.time(t)
  // "Containing": try the rule's text on a sample message (the plugin's own matcher, so the answer is the rule's)
  let sample = $state(''), tried = $state<any>(null)
  // {match} first, then {1} {2}…, then named groups (an object puts number-like names first by itself)
  const capOrder = (c: Record<string, string>) => Object.entries(c).sort(([a], [b]) => (a === 'match' ? -1 : b === 'match' ? 1 : /^\d+$/.test(a) && /^\d+$/.test(b) ? +a - +b : /^\d+$/.test(a) ? -1 : /^\d+$/.test(b) ? 1 : a.localeCompare(b)))
  async function tryMatch() { tried = await attempt(() => api('/api/automation/match-test', 'POST', { match: edit.when.match, contains: edit.when.contains, text: sample })) }
  async function load() { v = (await attempt(() => api('/api/automation'))) || v; acts = (await api('/api/automation/actions').catch(() => [])) || [] }
  // "Run an action": the actions an administrator allowed Automation to run, each with what it does (its own words) and its effects
  let acts = $state<any[]>([])
  const EFFECT: Record<string, string> = { transmits: 'Sends something over the air', changes_data: 'Changes saved data or settings', network: 'Uses the network', quieter: 'Only reduces what is sent' }
  const actKey = (a: any) => a.plugin + '/' + a.id
  const chosenAct = $derived(edit?.then?.type === 'action' ? acts.find((a: any) => a.plugin === edit.then.plugin && a.id === edit.then.action) : null)
  function pickAct(k: string) {
    const a = acts.find((x: any) => actKey(x) === k)
    edit.then.plugin = a?.plugin || ''; edit.then.action = a?.id || ''
    edit.then.params = Object.fromEntries((a?.params || []).filter((p: any) => p.kind === 'bool' || p.kind === 'choice').map((p: any) => [p.key, p.kind === 'bool' ? false : p.choices[0][0]]))
  }
  const actLabel = (r: any) => { const a = acts.find((x: any) => x.plugin === r.then.plugin && x.id === r.then.action); return a ? a.plugin_name + ': ' + a.label : r.then.plugin + '.' + r.then.action }
  async function put(body: any, done = 'Saved.') { const out = await attempt(() => api('/api/automation', 'PUT', body)); if (out) { v = out; say(done) } return out }
  $effect(() => { if (admin) load() })

  const blank = () => ({ id: '', name: '', on: true, rest_s: 300, when: { type: 'message', radio: '', who: 'all', where: 'any', channel: 0, contains: '', match: 'words', sender: '', area: v?.areas[0]?.id || '', below: 20, key: 'temperature', op: 'above', value: 0, node: '',
      command: '', help: '', usage: '', allow: { mode: 'all', list: v?.lists?.[0]?.name || '', group: '' }, in_list: { name: '', mode: 'in' }, words_list: '', only_if: { var: '', scope: 'shared', op: 'is', value: '' } },
    then: { type: 'reply', text: '', radio: radios[0]?.id || '', channel: 1, peer: '', to: v?.notify[0]?.id || '', target: 'channel', plugin: '', action: '', params: {}, step: '', fields: {}, var: '', scope: 'shared', list: v?.lists?.[0]?.name || '', reply: '' } })
  function open(r?: any) { edit = r ? { ...blank(), ...JSON.parse(JSON.stringify(r)), when: { ...blank().when, match: 'text', ...r.when, allow: { ...blank().when.allow, ...(r.when.allow || {}) }, in_list: { ...blank().when.in_list, ...(r.when.in_list || {}) }, only_if: { ...blank().when.only_if, ...(r.when.only_if || {}) } }, then: { ...blank().then, ...r.then, target: r.then.peer ? 'node' : 'channel' } } : blank() }
  async function saveRule(e: Event) {
    e.preventDefault()
    const r = JSON.parse(JSON.stringify(edit))
    if (r.then.target === 'channel') r.then.peer = ''
    if (!r.when.in_list.name) delete r.when.in_list
    if (!r.when.only_if.var) delete r.when.only_if
    if (!r.when.words_list || r.when.type !== 'message') delete r.when.words_list
    if (r.when.type === 'command' && r.rest_s < 10) r.rest_s = 10
    if (r.then.type === 'ext') r.then.fields = Object.fromEntries(Object.entries(r.then.fields || {}).filter(([, x]) => x !== '' && x !== undefined && x !== null))
    if (r.then.type === 'action') { r.then.text = ''; r.then.params = Object.fromEntries(Object.entries(r.then.params || {}).filter(([, x]) => x !== '' && x !== undefined && x !== null)) }
    const rules = r.id ? v.rules.map((x: any) => (x.id === r.id ? r : x)) : [...v.rules, r]
    if (await put({ rules })) edit = null
  }
  const NEEDS_NODE = ['message', 'command', 'new_node', 'enter', 'leave', 'battery', 'reading']
  // the variables a rule may use: the shared ones, and (once the rule is saved) its own; each as [scope:name, label]
  const varChoices = (r: any): string[][] => (v?.vars || []).filter((x: any) => !x.scope || x.scope === r.id).map((x: any) => [(x.scope ? 'rule' : 'shared') + ':' + x.name, (x.scope ? 'This rule: ' : 'Shared: ') + x.name])
  const privateChannels = (rid: string) => ((radios.find((r: any) => r.id === rid)?.channels || []) as any[]).filter((c) => c.private)
  const areaName = (id: string) => v.areas.find((a: any) => a.id === id)?.name || '?'
  // a rule in words: whole sentences, each with its values in it, so each can be translated as it stands
  function words(r: any): string[] {
    const w = r.when, t = r.then, out: string[] = []
    out.push(w.type === 'message' ? (w.where === 'direct' ? 'Fires on a direct message.' : w.where === 'channel' ? `Fires on a message on channel ${w.channel ?? 0}.` : 'Fires on any message.')
      : w.type === 'new_node' ? 'Fires when a node is heard for the first time.' : w.type === 'enter' ? `Fires when a node enters ${areaName(w.area)}.` : w.type === 'leave' ? `Fires when a node leaves ${areaName(w.area)}.`
      : w.type === 'battery' ? `Fires when a battery falls to ${w.below}%.` : w.type === 'reading' ? (w.op === 'below' ? `Fires when a ${w.key} reading goes below ${w.value}.` : `Fires when a ${w.key} reading goes above ${w.value}.`)
      : w.type === 'command' ? `Answers the command !${w.command}${w.where === 'direct' ? ' sent directly' : w.where === 'channel' ? ` sent on channel ${w.channel ?? 0}` : ''}.`
      : w.type === 'ext' ? (trigOf(w) ? `Fires on the trigger "${extName(trigOf(w))}".` : 'Waits for a trigger that another plugin adds, which is not there now.')
      : 'Fires when the server raises an alert.')
    if (w.radio && w.type !== 'alert') out.push(`Only on ${radios.find((x: any) => x.id === w.radio)?.label || w.radio}.`)
    if (w.type === 'message' && w.contains) out.push(`Only when it contains "${w.contains}".`)
    if (w.type === 'message' && w.sender) out.push(`Only from "${w.sender}".`)
    if (w.node) out.push(`Watches ${nodeName(w.radio, w.node)} only.`)
    if (w.type === 'command' && w.allow?.mode === 'list') out.push(`Only for the nodes in the list ${w.allow.list}.`)
    if (w.type === 'command' && w.allow?.mode === 'ours') out.push('Only for our own nodes and team members.')
    if (w.type === 'command' && w.allow?.mode === 'group') out.push('A group cannot decide who may use a command: choose another option.')
    if (w.in_list) out.push(w.in_list.mode === 'in' ? `Only from nodes in the list ${w.in_list.name}.` : `Only from nodes not in the list ${w.in_list.name}.`)
    if (w.words_list) out.push(`Only when it holds a word of the list ${w.words_list}.`)
    if (w.only_if) out.push(w.only_if.op === 'is' ? `Only while the variable ${w.only_if.var} is ${w.only_if.value}.` : w.only_if.op === 'is_not' ? `Only while the variable ${w.only_if.var} is not ${w.only_if.value}.` : w.only_if.op === 'above' ? `Only while the variable ${w.only_if.var} is above ${w.only_if.value}.` : `Only while the variable ${w.only_if.var} is below ${w.only_if.value}.`)
    out.push(t.type === 'reply' ? 'Answers the sender:' : t.type === 'send' ? (t.peer ? `Sends to ${nodeName(t.radio, t.peer)}:` : 'Sends to a private channel:') : t.type === 'alert' ? 'Shows an alert:' : t.type === 'action' ? `Runs the action "${actLabel(r)}".` : t.type === 'set' ? `Sets the variable ${t.var} to:` : t.type === 'list_add' ? `Adds to the list ${t.list}:` : t.type === 'list_remove' ? `Removes from the list ${t.list}:` : t.type === 'ext' ? (stepOf(t) ? `Runs the step "${extName(stepOf(t))}".` : 'Runs a step that another plugin adds, which is not there now.') : `Notifies ${v.notify.find((n: any) => n.id === t.to)?.name || '?'}:`)
    return out
  }
  async function addArea(e: Event) {
    e.preventDefault()
    const m = area.where.split(/[,\s]+/).filter(Boolean).map(Number)
    if (m.length !== 2 || m.some(isNaN)) return say('Enter the center as latitude, longitude. Example: 46.5, 7.9')
    if (await put({ areas: [...v.areas, { name: area.name, lat: m[0], lon: m[1], radius_m: area.radius_m }] })) area = { name: '', where: '', radius_m: 500 }
  }
  async function addDest(e: Event) { e.preventDefault(); if (await put({ notify: [...v.notify, { name: dest.name, url: dest.url }] })) dest = { name: '', url: '' } }
  const fix = $derived(v?.fix)
  // every list sorts by anything it shows, either way. Rules have no order of their own: every rule that matches fires.
  const ruleSort = sorter<any>('automation-rules', {
    on: { label: 'Enabled', get: (r) => !!r.on, kind: 'flag' },
    name: { label: 'Name', get: (r) => r.name },
    words: { label: 'Description', get: (r) => words(r).join(' ') + ' ' + r.then.text },
  }, 'name')
  const areaSort = sorter<any>('automation-areas', {
    name: { label: 'Name', get: (a) => a.name },
    radius: { label: 'Radius', get: (a) => a.radius_m, kind: 'number' },
    lat: { label: 'Latitude', get: (a) => a.lat, kind: 'number' },
    lon: { label: 'Longitude', get: (a) => a.lon, kind: 'number' },
  }, 'name')
  const notifySort = sorter<any>('automation-notify', { name: { label: 'Name', get: (n) => n.name } }, 'name')
  // what other plugins add, listed in one place: every trigger and every kind of step, sortable by what it shows
  const addedSort = sorter<any>('automation-added', {
    kind: { label: 'Kind', get: (x) => x.kindWord },
    plugin: { label: 'Plugin', get: (x) => x.plugin_name },
    name: { label: 'Name', get: (x) => x.label },
    about: { label: 'What it is', get: (x) => x.about },
  }, 'plugin')
  const added = $derived([...extras.triggers.map((x) => ({ ...x, kindWord: 'Trigger' })), ...extras.steps.map((x) => ({ ...x, kindWord: 'Step' }))])
  // variables and lists: sortable by anything they show
  const ruleName = (id: string) => v.rules.find((r: any) => r.id === id)?.name || '?'
  const VAR_TYPES: [string, string][] = [['text', 'Text'], ['number', 'Number'], ['bool', 'Yes or no'], ['time', 'Time (24 hours)']]
  const typeName = (t: string) => VAR_TYPES.find((x) => x[0] === t)?.[1] || t
  const varSort = sorter<any>('automation-vars', {
    name: { label: 'Name', get: (x) => x.name },
    scope: { label: 'Belongs to', get: (x) => (x.scope ? ruleName(x.scope) : '') },
    type: { label: 'Type', get: (x) => typeName(x.type) },
    value: { label: 'Value', get: (x) => (x.type === 'number' ? Number(x.value) || 0 : x.value), kind: 'text' },
    at: { label: 'Changed', get: (x) => x.at, kind: 'time' },
    by: { label: 'Changed by', get: (x) => x.by || '' },
  }, 'name')
  const listSort = sorter<any>('automation-lists', {
    name: { label: 'Name', get: (x) => x.name },
    kind: { label: 'Holds', get: (x) => x.kind },
    count: { label: 'Items', get: (x) => x.items.length, kind: 'number' },
  }, 'name')
  let nv = $state({ name: '', scope: '', type: 'text', value: '' }), nl = $state({ name: '', kind: 'node' }), vedit: Record<string, string> = $state({}), ledit: Record<string, string> = $state({})
  const vkey = (x: any) => x.scope + ':' + x.name
  async function putVars(vars: any[], done = 'Saved.') { const out = await attempt(() => api('/api/automation/variables', 'PUT', { vars })); if (out) { v = out; say(done) } return out }
  async function putLists(lists: any[], done = 'Saved.') { const out = await attempt(() => api('/api/automation/lists', 'PUT', { lists })); if (out) { v = out; say(done) } return out }
  async function addVar(e: Event) { e.preventDefault(); if (await putVars([...v.vars, { ...nv }], 'Variable added.')) nv = { name: '', scope: '', type: 'text', value: '' } }
  async function addList(e: Event) { e.preventDefault(); if (await putLists([...v.lists, { ...nl, items: [] }], 'List added.')) nl = { name: '', kind: 'node' } }
  const logSort = sorter<any>('automation-log', {
    t: { label: 'Time', get: (l) => l.t, kind: 'time' },
    rule: { label: 'Rule', get: (l) => l.rule },
    what: { label: 'What', get: (l) => l.what },
  }, 't')
</script>

<div class="page">
  <h2>Automation</h2>
  {#if !admin}<p class="soft">An administrator sets up automation.</p>
  {:else if !v}<p class="soft">Loading…</p>
  {:else}
    <p class="small soft">Rules that act by themselves. A rule never fires on what rfblur itself sent or on another feature's commands, answers only the sender directly, and may send only to a private channel or to one node, never onto an open channel. Each rule rests at least a minute after firing; a rule about nodes or messages rests for each node, so each sender is answered, and fires at most 5 times within its rest. While rfblur is dark nothing is sent.</p>
    <div class="card">
      <div class="row head"><h3 class="grow">{`Rules (${v.rules.length} of ${v.limits.rules})`}</h3>{#if v.rules.length}<SortPick s={ruleSort} />{/if}</div>
      {#each ruleSort.sort(v.rules) as r (r.id)}
        <div class="row line"><label class="row pick" title="Enabled"><input type="checkbox" checked={r.on} onchange={async (e) => { const box = e.currentTarget, on = box.checked; if (!(await put({ rules: v.rules.map((x: any) => (x.id === r.id ? { ...x, on } : x)) }, on ? 'Rule enabled.' : 'Rule disabled.'))) box.checked = r.on }} /></label>
          <div class="grow"><strong translate="no">{r.name}</strong><div class="small soft">{#each words(r) as s}<span>{s}</span>{' '}{/each}{#if r.then.type !== 'action' && !(r.then.type === 'ext' && !r.then.text)}<span translate="no">"{r.then.text}"</span>{/if}
            {#if r.when.type === 'command' && v.commands?.[r.when.command] && v.commands[r.when.command] !== 'in force'}<div class="warn" role="status" translate="no">!{r.when.command}: {v.commands[r.when.command]}</div>{/if}</div></div>
          <button onclick={() => open(r)}>Edit</button><button class="danger" onclick={() => { if (confirm(`Delete the rule "${r.name}"?`)) put({ rules: v.rules.filter((x: any) => x.id !== r.id) }, 'Deleted.') }}>Delete</button></div>
      {:else}<p class="soft">No rules yet.</p>{/each}
      {#if !edit}<button class="primary" onclick={() => open()}>New rule</button>
      {:else}
        <form class="rule" onsubmit={saveRule}>
          <label for="rn">Name</label><input id="rn" bind:value={edit.name} maxlength="60" required />
          <label for="rw">When</label>
          <select id="rw" value={whenKey(edit.when)} onchange={(e) => pickWhen(e.currentTarget.value)}>{#each WHEN as [id, t]}<option value={id}>{t}</option>{/each}
            {#if extras.triggers.length}<optgroup label="Added by other plugins">{#each extras.triggers as x (extKey(x))}<option value={extKey(x)} translate="no">{extName(x)}</option>{/each}</optgroup>{/if}
            {#if edit.when.type === 'ext' && !trigOf(edit.when)}<option value={whenKey(edit.when)} translate="no">{edit.when.plugin}.{edit.when.trigger}</option>{/if}</select>
          {#if edit.when.type === 'ext'}<p class="small soft">{trigOf(edit.when)?.about || 'This trigger is not there now: its plugin is off, or no longer adds it. The rule waits until it is.'}</p>{/if}
          {#if edit.when.type !== 'alert' && edit.when.type !== 'ext'}<label for="rr">On radio</label><select id="rr" bind:value={edit.when.radio}><option value="">Any radio</option>{#each radios as r (r.id)}<option value={r.id}>{r.label || r.id}</option>{/each}</select>{/if}
          {#if edit.when.type === 'command'}
            <label for="rcw">Command (without the !)</label><input id="rcw" bind:value={edit.when.command} maxlength="24" required pattern="[a-z][a-z0-9_]*" placeholder="tide" translate="no" />
            <p class="hint">One word of lower-case letters, digits and underscores. Only one rule can answer a word, and no other plugin may answer it too. !help lists the commands. What follows the word is {'{text}'}, up to 200 characters.</p>
            <label for="rch">Help line, shown in !help</label><input id="rch" bind:value={edit.when.help} maxlength="120" placeholder="Say when the tide is high." />
            <label for="rcu">Words that may follow it (optional)</label><input id="rcu" bind:value={edit.when.usage} maxlength="40" placeholder="[place]" translate="no" />
            <label for="rch2">Where it is answered</label><select id="rch2" bind:value={edit.when.where}><option value="any">Direct messages and channels</option><option value="direct">Direct messages only</option><option value="channel">One channel</option></select>
            {#if edit.when.where === 'channel'}<label for="rc2">Channel number</label><input id="rc2" type="number" min="0" max="255" bind:value={edit.when.channel} />{/if}
            <p class="hint">An administrator also chooses, for each radio, where commands are answered (Plugin manager). A reply goes to the person who asked, alone, as an automatic send: it follows the quiet and dark rules, the quotas and the call sign rules, and each person is answered once in a while.</p>
            <label for="rcm">Who may use it</label><select id="rcm" bind:value={edit.when.allow.mode}><option value="all">Everyone</option><option value="list">Nodes in a list</option><option value="ours">Our own nodes and team members</option><option value="group">A group of people (not possible: a node has no account)</option></select>
            {#if edit.when.allow.mode === 'group'}<label for="rcg">Group</label><input id="rcg" bind:value={edit.when.allow.group} maxlength="38" placeholder="group:crew" pattern="group:[A-Za-z0-9_-]+" translate="no" /><p class="hint">A command comes from a radio node, and rfblur cannot tell which account a node belongs to, so a group cannot decide who may use a command. Choose another option.</p>{/if}
            {#if edit.when.allow.mode === 'list'}<label for="rcl">List</label><select id="rcl" bind:value={edit.when.allow.list}>{#each v.lists as l (l.name)}<option value={l.name} translate="no">{l.name}</option>{:else}<option value="">Make a list below first</option>{/each}</select>{/if}
            <p class="hint">A sender's id is what the radio says. It is not proof of who sent it, so a command should not do more than anyone may ask.</p>
          {/if}
          {#if edit.when.type === 'message'}
            <label for="rh">Message type</label><select id="rh" bind:value={edit.when.where}><option value="any">Any</option><option value="direct">Direct messages only</option><option value="channel">One channel</option></select>
            {#if edit.when.where === 'channel'}<label for="rc">Channel number</label><input id="rc" type="number" min="0" max="255" bind:value={edit.when.channel} />{/if}
            <label for="rt">Containing (optional)</label>
            <div class="match">
              <select bind:value={edit.when.match} aria-label="How the text is matched"><option value="words">Words and phrases</option><option value="text">Exact text</option><option value="regex">Pattern (regular expression)</option></select>
              <input id="rt" bind:value={edit.when.contains} maxlength="200" placeholder={edit.when.match === 'regex' ? '/^CHECK ?IN\\b/' : edit.when.match === 'words' ? 'water food, "need water", help -test' : 'any text'} translate="no" />
            </div>
            <p class="hint">{edit.when.match === 'words' ? 'Every word and "quoted phrase" must be in the message, as whole words, in any order. OR between groups: either will do. -word or -"phrase": must not be there. Capitals are ignored.' : edit.when.match === 'regex' ? 'A regular expression, capitals ignored, between slashes or not. What it captures can be used in the text below: {match} for the whole match, {1}, {2}… for its groups, or a named group by its name.' : 'This exact text, anywhere in the message, capitals ignored.'}</p>
            <div class="trymatch">
              <input bind:value={sample} placeholder="Try it on a sample message" aria-label="Sample message" />
              <button type="button" onclick={tryMatch} disabled={!sample}>Test</button>
            </div>
            {#if tried}<p class="hint" class:bad={tried.error || !tried.matched} role="status">{tried.error ? tried.error : tried.matched ? 'Fires.' + (Object.keys(tried.captures).length ? ' Captured: ' + capOrder(tried.captures).map(([k, x]) => '{' + k + '} = ' + x).join(', ') : '') : 'Does not fire.'}</p>{/if}
            <label for="rs">From a node whose name or identifier contains (optional)</label><input id="rs" bind:value={edit.when.sender} maxlength="80" placeholder="anyone" translate="no" />
            <label for="rwl">Only when it holds a word of the list (optional)</label><select id="rwl" bind:value={edit.when.words_list}><option value="">Any text</option>{#each v.lists.filter((l: any) => l.kind === 'text') as l (l.name)}<option value={l.name} translate="no">{l.name}</option>{/each}</select>
          {:else if edit.when.type === 'enter' || edit.when.type === 'leave'}
            <label for="ra">Area</label><select id="ra" bind:value={edit.when.area}>{#each v.areas as a (a.id)}<option value={a.id}>{a.name}</option>{:else}<option value="">Create an area below first</option>{/each}</select>
          {:else if edit.when.type === 'battery'}
            <label for="rb">At or below (%)</label><input id="rb" type="number" min="1" max="99" bind:value={edit.when.below} />
          {:else if edit.when.type === 'reading'}
            <label for="rk">Reading</label><select id="rk" bind:value={edit.when.key}>{#each READINGS as [k, t]}<option value={k}>{t}</option>{/each}{#if !READINGS.some(([k]) => k === edit.when.key)}<option value={edit.when.key} translate="no">{edit.when.key}</option>{/if}</select>
            <label for="rv">Goes</label><select id="rv" bind:value={edit.when.op}><option value="above">above</option><option value="below">below</option></select>
            <label for="rn2">Value</label><input id="rn2" type="number" step="any" bind:value={edit.when.value} style="max-width:10em" />
            {#if !v.granted.some((g: string) => g.startsWith('metrics:read'))}<p class="small">This rule needs the permission to read readings. An administrator can allow it in the Plugin manager.</p>{/if}
          {:else if edit.when.type === 'alert'}
            {#if !v.granted.some((g: string) => g.startsWith('alerts:raise'))}<p class="small">This rule needs the permission to raise alerts, which also lets it see the server's alerts. An administrator can allow it in the Plugin manager.</p>{/if}
          {/if}
          {#if ONE_NODE.includes(edit.when.type)}
            <label for="r1">One node only (optional)</label><select id="r1" bind:value={edit.when.node} translate="no"><option value="">Any node</option>{#each radios as r (r.id)}{#each v.nodes?.[r.id] || [] as n (r.id + n.id)}<option value={n.id}>{n.name}</option>{/each}{/each}</select>
          {/if}
          {#if edit.when.type !== 'message' && edit.when.type !== 'command' && edit.when.type !== 'alert' && edit.when.type !== 'ext' && !edit.when.node}<label for="ro">Which nodes</label><select id="ro" bind:value={edit.when.who}><option value="all">Every node</option><option value="ours">Our own nodes and team members</option></select>{/if}
          {#if NEEDS_NODE.includes(edit.when.type)}
            <label for="ril">Only for nodes (optional)</label>
            <div class="match"><select id="ril" bind:value={edit.when.in_list.name} aria-label="List of nodes"><option value="">Any node</option>{#each v.lists.filter((l: any) => l.kind === 'node') as l (l.name)}<option value={l.name} translate="no">{l.name}</option>{/each}</select>
              {#if edit.when.in_list.name}<select bind:value={edit.when.in_list.mode} aria-label="In the list or not"><option value="in">in this list</option><option value="not_in">not in this list</option></select>{/if}</div>
          {/if}
          <label for="riv">Only while a variable (optional)</label>
          <div class="match"><select id="riv" value={edit.when.only_if.var ? edit.when.only_if.scope + ':' + edit.when.only_if.var : ''} onchange={(e) => { const [sc, ...n] = e.currentTarget.value.split(':'); edit.when.only_if.var = n.join(':'); edit.when.only_if.scope = sc || 'shared' }} aria-label="Variable">
              <option value="">Always</option>{#each varChoices(edit) as c (c[0])}<option value={c[0]} translate="no">{c[1]}</option>{/each}</select>
            {#if edit.when.only_if.var}<select bind:value={edit.when.only_if.op} aria-label="How it is compared"><option value="is">is</option><option value="is_not">is not</option><option value="above">is above</option><option value="below">is below</option></select>
              <input bind:value={edit.when.only_if.value} maxlength="60" aria-label="Value to compare with" translate="no" />{/if}</div>
          <label for="rd">Then</label>
          <select id="rd" value={thenKey(edit.then)} onchange={(e) => pickThen(e.currentTarget.value)}>{#each THEN.filter(([id]) => (id !== 'reply' || edit.when.type === 'message' || edit.when.type === 'command') && (id !== 'alert' || edit.when.type !== 'alert') && (id !== 'action' || edit.when.type !== 'command')) as [id, t]}<option value={id}>{t}</option>{/each}
            {#if extras.steps.length}<optgroup label="Added by other plugins">{#each extras.steps as x (extKey(x))}<option value={extKey(x)} translate="no">{extName(x)}</option>{/each}</optgroup>{/if}
            {#if edit.then.type === 'ext' && !stepOf(edit.then)}<option value={thenKey(edit.then)} translate="no">{edit.then.plugin}.{edit.then.step}</option>{/if}</select>
          {#if edit.then.type === 'send'}
            <label for="rx">On radio</label><select id="rx" bind:value={edit.then.radio}>{#each radios as r (r.id)}<option value={r.id}>{r.label || r.id}</option>{/each}</select>
            <label for="ry">To</label><select id="ry" bind:value={edit.then.target}><option value="channel">A private channel</option><option value="node">One node</option></select>
            {#if edit.then.target === 'channel'}<label for="rz">Channel</label><select id="rz" bind:value={edit.then.channel} translate="no">{#each privateChannels(edit.then.radio) as c (c.index)}<option value={c.index}>{c.name || 'channel ' + c.index}</option>{:else}<option value={-1}>This radio has no private channel</option>{/each}</select>
            {:else}<label for="rp">Node</label><select id="rp" bind:value={edit.then.peer} translate="no"><option value="">Choose…</option>{#each v.nodes?.[edit.then.radio] || [] as n (n.id)}<option value={n.id}>{n.name}</option>{/each}</select>{/if}
          {:else if edit.then.type === 'set'}
            <label for="rsv">Variable</label><select id="rsv" value={edit.then.var ? edit.then.scope + ':' + edit.then.var : ''} onchange={(e) => { const [sc, ...n] = e.currentTarget.value.split(':'); edit.then.var = n.join(':'); edit.then.scope = sc || 'shared' }} required>
              <option value="">Choose a variable…</option>{#each varChoices(edit) as c (c[0])}<option value={c[0]} translate="no">{c[1]}</option>{/each}</select>
            <p class="hint">A value that does not fit the variable's type (a number, yes or no, a time) is not kept, and the log says so.</p>
          {:else if edit.then.type === 'list_add' || edit.then.type === 'list_remove'}
            <label for="rsl">List</label><select id="rsl" bind:value={edit.then.list} required>{#each v.lists as l (l.name)}<option value={l.name} translate="no">{l.name}</option>{:else}<option value="">Make a list below first</option>{/each}</select>
            <p class="hint">Write what to add or remove below, for example {'{id}'} for the sender. A list of node ids takes ids only, and holds {v.limits.items} items at most.</p>
          {:else if edit.then.type === 'notify'}
            <label for="rq">To</label><select id="rq" bind:value={edit.then.to}>{#each v.notify as n (n.id)}<option value={n.id}>{n.name}</option>{:else}<option value="">Add a notification address below first</option>{/each}</select>
          {/if}
          {#if edit.then.type === 'ext'}
            {#if stepOf(edit.then)}
              <p class="small">{stepOf(edit.then).about}</p>
              <p class="small warn">A step that another plugin adds can send over the air, change data or use the network, as its own description says. It never runs while rfblur is dark.</p>
              {#each stepOf(edit.then).fields as f (f.key)}
                <label for={'ef_' + f.key}>{f.label}</label>
                {#if f.kind === 'bool'}<input id={'ef_' + f.key} type="checkbox" bind:checked={edit.then.fields[f.key]} style="width:auto" />
                {:else if f.kind === 'choice'}<select id={'ef_' + f.key} bind:value={edit.then.fields[f.key]}>{#each f.choices as c}<option value={c[0]} translate="no">{c[1]}</option>{/each}</select>
                {:else if f.kind === 'number'}<input id={'ef_' + f.key} type="number" step="any" bind:value={edit.then.fields[f.key]} />
                {:else}<input id={'ef_' + f.key} bind:value={edit.then.fields[f.key]} maxlength="200" translate="no" />{/if}
              {/each}
            {:else}<p class="small warn">This step is not there now: its plugin is off, or no longer adds it. The rule does nothing until it is.</p>{/if}
            <label for="re2">Text given to the step (optional)</label><input id="re2" bind:value={edit.then.text} maxlength="180" placeholder={'{node} ...'} />
          {:else if edit.then.type === 'action'}
            <label for="ra2">Action</label>
            <select id="ra2" value={edit.then.plugin ? edit.then.plugin + '/' + edit.then.action : ''} onchange={(e) => pickAct(e.currentTarget.value)} required>
              <option value="">Choose an action…</option>{#each acts as a (actKey(a))}<option value={actKey(a)}>{a.plugin_name}: {a.label}</option>{/each}</select>
            {#if !acts.length}<p class="small">No action is allowed for Automation yet. An administrator allows actions in the Plugin manager, under Automation, "Actions this plugin may run" (and must give Automation the permission to run actions).</p>{/if}
            {#if chosenAct}
              <p class="small">{chosenAct.does}</p>
              {#if chosenAct.effects.length}<p class="small" class:warn={chosenAct.effects.includes('transmits') || chosenAct.effects.includes('changes_data')}>{chosenAct.effects.map((x: string) => EFFECT[x] || x).join('; ')}.</p>{/if}
              {#each chosenAct.params as p (p.key)}
                <label for={'ap_' + p.key}>{p.label}{p.required ? '' : ' (optional)'}</label>
                {#if p.kind === 'bool'}<input id={'ap_' + p.key} type="checkbox" bind:checked={edit.then.params[p.key]} style="width:auto" />
                {:else if p.kind === 'choice'}<select id={'ap_' + p.key} bind:value={edit.then.params[p.key]}>{#each p.choices as c}<option value={c[0]}>{c[1]}</option>{/each}</select>
                {:else if p.kind === 'number' || p.kind === 'channel'}<input id={'ap_' + p.key} type="number" min={p.min} max={p.max} step="any" bind:value={edit.then.params[p.key]} required={p.required} />
                {:else if p.kind === 'radio'}<select id={'ap_' + p.key} bind:value={edit.then.params[p.key]} required={p.required}><option value="">Choose a radio</option>{#each (chosenAct.radios || radios) as r (r.id)}<option value={r.id}>{r.label || r.id}</option>{/each}</select>
                {:else}<input id={'ap_' + p.key} bind:value={edit.then.params[p.key]} maxlength={p.max || 500} required={p.required} translate="no" placeholder={p.kind === 'node' ? '!a1b2c3d4 or {id}' : '{node} ...'} />{/if}
                <p class="small soft">{p.does}</p>
              {/each}
              <p class="small soft"><span>Variables such as</span> <code>{'{node}'}</code> <span>can be used in the text fields.</span></p>
            {/if}
          {:else}
          <label for="re">{edit.then.type === 'set' ? 'New value' : edit.then.type === 'list_add' ? 'What to add' : edit.then.type === 'list_remove' ? 'What to remove' : 'Text'}</label><input id="re" bind:value={edit.then.text} maxlength="180" required placeholder={edit.then.type === 'list_add' || edit.then.type === 'list_remove' ? '{id}' : '{node} ...'} />
          {#if edit.when.type === 'command' && ['set', 'list_add', 'list_remove'].includes(edit.then.type)}<label for="rre">Answer to the sender (optional)</label><input id="rre" bind:value={edit.then.reply} maxlength="180" placeholder="Done." />{/if}
          {/if}
          <p class="small soft"><span>Variables are filled in when the rule fires. For example:</span> <code>{'{node}'}</code> <code>{'{text}'}</code> <code>{'{area}'}</code> <code>{'{value}'}</code> <code>{'{distance}'}</code> <code>{'{time}'}</code><br /><span>The whole list is in Help:</span> <button type="button" class="link" onclick={() => rfblur.open?.({ help: 'variables' })}>All variables</button></p>
          {#if edit.when.type === 'command'}<label for="rf">Rest for each person after an answer (seconds, 10 or more)</label><input id="rf" type="number" min="10" max="86400" bind:value={edit.rest_s} style="max-width:10em" />
          {:else}<label for="rf">Rest after firing (seconds, 60 or more)</label><input id="rf" type="number" min="60" max="86400" bind:value={edit.rest_s} style="max-width:10em" />{/if}
          <div class="row"><button class="primary">Save rule</button><button type="button" onclick={() => (edit = null)}>Cancel</button></div>
        </form>
      {/if}
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">{`Variables (${v.vars.length} of ${v.limits.vars})`}</h3>{#if v.vars.length}<SortPick s={varSort} />{/if}</div>
      <p class="small soft">A variable is a named value that rules can set and read: text, a number, yes or no, or a time. Write <code>{'{automation.name}'}</code> for a shared one in any rule's text, or <code>{'{my.name}'}</code> for one that belongs to a rule (add it once the rule is saved). A shared variable can also be written in any text rfblur fills in, so anyone who writes such a text can read it. Every change is recorded.</p>
      {#each varSort.sort(v.vars) as x (vkey(x))}
        <form class="row wrap line" onsubmit={async (e) => { e.preventDefault(); await putVars(v.vars.map((y: any) => (vkey(y) === vkey(x) ? { ...y, value: vedit[vkey(x)] ?? y.value } : y))); delete vedit[vkey(x)] }}>
          <span class="full"><strong translate="no">{x.name}</strong> <span class="small soft">{`· ${typeName(x.type)} · ${x.scope ? 'rule ' + ruleName(x.scope) : 'shared'}${x.by ? ' · changed ' + stamp(x.at) + ' by ' + x.by : ''}`}</span></span>
          {#if x.type === 'bool'}<select value={vedit[vkey(x)] ?? x.value} onchange={(e) => (vedit[vkey(x)] = e.currentTarget.value)} aria-label={'Value of ' + x.name} style="width:auto"><option value="yes">yes</option><option value="no">no</option></select>
          {:else}<input value={vedit[vkey(x)] ?? x.value} oninput={(e) => (vedit[vkey(x)] = e.currentTarget.value)} maxlength={v.limits.text} aria-label={'Value of ' + x.name} translate="no" style="max-width:14em; flex:1 1 8em; min-width:0" />{/if}
          <button>Save</button><button type="button" class="danger" onclick={() => { if (confirm(`Delete the variable "${x.name}"?`)) putVars(v.vars.filter((y: any) => vkey(y) !== vkey(x)), 'Deleted.') }}>Delete</button></form>
      {:else}<p class="soft">No variables yet.</p>{/each}
      <form class="row wrap" onsubmit={addVar}>
        <input bind:value={nv.name} placeholder="Name" maxlength="24" required pattern="[a-z][a-z0-9_]*" aria-label="Variable name" style="max-width:10em" translate="no" />
        <select bind:value={nv.type} aria-label="Type" style="width:auto">{#each VAR_TYPES as [k, t]}<option value={k}>{t}</option>{/each}</select>
        <select bind:value={nv.scope} aria-label="Belongs to" style="width:auto"><option value="">Shared</option>{#each v.rules as r (r.id)}<option value={r.id} translate="no">{r.name}</option>{/each}</select>
        <input bind:value={nv.value} placeholder="Value" maxlength={v.limits.text} aria-label="Starting value" style="max-width:10em" translate="no" />
        <button class="primary">Add variable</button></form>
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">{`Lists (${v.lists.length} of ${v.limits.lists})`}</h3>{#if v.lists.length}<SortPick s={listSort} />{/if}</div>
      <p class="small soft">A list holds node ids or words (up to {v.limits.items}). A rule can act only for nodes in a list, only for nodes that are not, or only when a message holds one of a list's words; a rule can add to or remove from a list; and a command can be limited to a list. Every change is recorded.</p>
      {#each listSort.sort(v.lists) as l (l.name)}
        <div class="line"><div class="row wrap"><span class="grow"><strong translate="no">{l.name}</strong> <span class="small soft">{`· ${l.kind === 'node' ? 'node ids' : 'words'} · ${l.items.length} ${l.items.length === 1 ? 'item' : 'items'}`}</span></span>
            <button onclick={() => (ledit[l.name] = ledit[l.name] === undefined ? l.items.join('\n') : undefined as any)}>{ledit[l.name] === undefined ? 'Edit' : 'Close'}</button>
            <button class="danger" onclick={() => { if (confirm(`Delete the list "${l.name}"? A rule that asks about it then matches no one.`)) putLists(v.lists.filter((y: any) => y.name !== l.name), 'Deleted.') }}>Delete</button></div>
          {#if ledit[l.name] !== undefined}<form onsubmit={async (e) => { e.preventDefault(); if (await putLists(v.lists.map((y: any) => (y.name === l.name ? { ...y, items: ledit[l.name] } : y)))) delete ledit[l.name] }}>
            <textarea bind:value={ledit[l.name]} rows="5" aria-label={'Items of ' + l.name} translate="no" placeholder={l.kind === 'node' ? '!a1b2c3d4' : 'one word or phrase'}></textarea><p class="hint">One item on each line.</p><button class="primary">Save list</button></form>{/if}
          {#if ledit[l.name] === undefined && l.items.length}<div class="small soft items" translate="no">{l.items.slice(0, 12).join(', ')}{l.items.length > 12 ? ', …' : ''}</div>{/if}</div>
      {:else}<p class="soft">No lists yet.</p>{/each}
      <form class="row wrap" onsubmit={addList}>
        <input bind:value={nl.name} placeholder="Name" maxlength="24" required pattern="[a-z][a-z0-9_]*" aria-label="List name" style="max-width:10em" translate="no" />
        <select bind:value={nl.kind} aria-label="Holds" style="width:auto"><option value="node">Node ids</option><option value="text">Words</option></select>
        <button class="primary">Add list</button></form>
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">Added by other plugins</h3>{#if added.length}<SortPick s={addedSort} />{/if}</div>
      <p class="small soft">Other plugins can add their own triggers, which a rule can wait for, and their own steps, which a rule can end with. They are listed here and in the rule's When and Then choices. An administrator switches one plugin's additions off in the Plugin manager.</p>
      {#each addedSort.sort(added) as x (x.kindWord + extKey(x))}
        <div class="line small"><span class="soft">{x.kindWord} ·</span> <strong translate="no">{x.plugin_name}: {x.label}</strong>{#if x.about} <span class="soft" translate="no">{x.about}</span>{/if}</div>
      {:else}<p class="soft">No other plugin adds a trigger or a step yet.</p>{/each}
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">Areas</h3>{#if v.areas.length}<SortPick s={areaSort} />{/if}</div>
      {#each areaSort.sort(v.areas) as a (a.id)}
        <div class="row line"><span class="grow"><strong translate="no">{a.name}</strong> <span class="small soft">{`· within ${a.radius_m >= 1000 ? (a.radius_m / 1000).toFixed(1) + ' km' : a.radius_m + ' m'} of ${a.lat.toFixed(4)}, ${a.lon.toFixed(4)}`}</span></span>
          <button class="danger" onclick={() => { if (confirm(`Delete the area "${a.name}"? Rules that use it are disabled.`)) put({ areas: v.areas.filter((x: any) => x.id !== a.id) }, 'Deleted.') }}>Delete</button></div>
      {:else}<p class="soft">No areas yet. An area is a circle; rules can act when a node enters or leaves it.</p>{/each}
      <form class="row wrap" onsubmit={addArea}>
        <input bind:value={area.name} placeholder="Name" maxlength="40" required aria-label="Area name" style="max-width:12em" />
        <input bind:value={area.where} placeholder="Latitude, longitude" required aria-label="Center: latitude, longitude" style="max-width:16em" />
        <select bind:value={area.radius_m} aria-label="Radius" style="width:auto">{#each [100, 250, 500, 1000, 2000, 5000, 10000, 25000] as m}<option value={m}>{m >= 1000 ? m / 1000 + ' km' : m + ' m'}</option>{/each}</select>
        {#if fix}<button type="button" onclick={() => (area.where = fix.lat.toFixed(5) + ', ' + fix.lon.toFixed(5))}>Use the home base</button>{/if}
        <button class="primary">Add area</button></form>
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">Notifications outside</h3>{#if v.notify.length}<SortPick s={notifySort} />{/if}</div>
      <p class="small soft">One address per place to notify, in the form the Apprise project uses, for example:</p>
      <p class="small soft examples" translate="no"><code>ntfy://topic</code> <code>mailto://user:password@example.com</code> <code>signal://…</code> <code>matrix://…</code></p>
      <p class="small soft">An address can hold a password: it is stored sealed and never shown again.</p>
      {#if !v.apprise}<p class="small"><strong>The apprise package is not installed on this server, so nothing can be sent yet.</strong></p>{/if}
      {#each notifySort.sort(v.notify) as n (n.id)}
        <div class="row line"><span class="grow" translate="no">{n.name}</span>
          <button onclick={async () => { if (await attempt(() => api(`/api/automation/notify/${n.id}/test`, 'POST'))) say('Test notification sent.') }}>Send a test</button>
          <button class="danger" onclick={() => { if (confirm(`Delete "${n.name}"? Rules that notify it are disabled.`)) put({ notify: v.notify.filter((x: any) => x.id !== n.id) }, 'Deleted.') }}>Delete</button></div>
      {:else}<p class="soft">None yet.</p>{/each}
      <form class="row wrap" onsubmit={addDest}><input bind:value={dest.name} placeholder="Name (for example My phone)" maxlength="40" required aria-label="Name" style="max-width:14em" />
        <input bind:value={dest.url} placeholder="service://…" required aria-label="Notification address" autocomplete="off" translate="no" /><button class="primary">Add</button></form>
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">What the rules did <button class="mini" onclick={load}>Refresh</button></h3>{#if v.log.length}<SortPick s={logSort} />{/if}</div>
      {#each logSort.sort(v.log) as l (l.t + l.rule)}<div class="line small"><span class="soft">{stamp(l.t)}</span> <strong translate="no">{l.rule}</strong>: <span>{l.what}</span></div>{:else}<p class="soft">Nothing yet since the server started.</p>{/each}
    </div>
  {/if}
</div>

<style>
  .warn { border-left: 4px solid var(--bad, #b00); padding-left: 0.5em; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline; font: inherit; cursor: pointer; }
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 52em; }
  .line { padding: 0.35em 0; border-bottom: 1px solid var(--line); } .line button { padding: 0.15em 0.6em; }
  .pick { margin: 0; } .pick input { width: auto; } .wrap { flex-wrap: wrap; }
  .rule { border: 1px solid var(--line); border-radius: 8px; padding: 0.7em; margin-top: 0.6em; display: flex; flex-direction: column; gap: 0.25em; } .rule label { margin: 0.4em 0 0; }
  form { margin-top: 0.6em; } .head h3 { margin: 0 0 0.3em; } .examples { margin: 0.2em 0; } .examples code { margin-right: 0.6em; }
  .match { display: flex; gap: 0.4em; flex-wrap: wrap; } .match select { width: auto; flex: none; } .match input { flex: 1; min-width: 10em; }
  .full { flex: 1 1 100%; min-width: 0; overflow-wrap: anywhere; } .items { overflow-wrap: anywhere; } textarea { width: 100%; box-sizing: border-box; }
  .trymatch { display: flex; gap: 0.4em; } .trymatch input { flex: 1; min-width: 0; } .hint { margin: 0.2em 0 0.4em; font-size: 0.85em; color: var(--soft, #667); } .hint.bad { color: var(--bad, #b00); }
</style>
