<script lang="ts">
  // Flipper Zero: the command line of a Flipper that rfbind serves, and buttons for the common jobs. Every button sends one line that is shown as it is
  // sent, so nothing happens that the terminal does not show. A line that transmits is asked about first, here and again by the server.
  import { onMount, onDestroy, tick } from 'svelte'
  let { rfblur }: { rfblur: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => rfblur.api(p, m, b)
  const say = (t: string) => rfblur.say(t)
  const admin = rfblur.me().role === 'admin'
  const ON_AIR = /^\s*(subghz\s+(tx|tx_from_file|chat)\b|ir\s+(tx|universal)\b(?!\s+list)|rfid\s+(emulate|write|raw_emulate)\b|nfc\s+(emulate|field)\b|ikey\s+(emulate|write)\b)/i
  const STATE: Record<string, string> = { running: 'Connected', starting: 'Starting…', error: 'Problem', off: 'Disabled', held: 'Held', waiting: 'Waiting' }

  let feeds = $state<any[]>([]), feed = $state(''), err = $state(''), text = $state(''), end = -1, busy = $state(false)
  let line = $state(''), past = $state<string[]>([]), at = $state(-1), screen = $state<HTMLPreElement>(), follow = $state(true)
  const current = $derived(feeds.find((f) => f.id === feed) || feeds[0])
  const ready = $derived(admin && current?.state === 'running')
  let timer: any, slow = 0

  async function loadState() {
    try { const s = await api('/api/p/flipper/state'); feeds = s.feeds || []; if (!feeds.some((f) => f.id === feed)) feed = feeds[0]?.id || ''; err = '' } catch (e: any) { err = e?.message || String(e) }
  }
  async function poll() {
    if (!(slow++ % 6)) await loadState()
    if (!admin || !feed) return
    try {
      const o = await api(`/api/p/flipper/output?feed=${encodeURIComponent(feed)}&since=${end}`)
      if (o.lost || end < 0) text = o.text; else if (o.text) text = (text + o.text).slice(-120000)
      if (o.text && o.end !== end) { read(o.text); if (follow) { await tick(); if (screen) screen.scrollTop = screen.scrollHeight } }
      end = o.end
    } catch {}
  }
  onMount(() => { poll(); timer = setInterval(poll, 700) })
  onDestroy(() => clearInterval(timer))
  function pick(id: string) { feed = id; end = -1; text = ''; files = []; listing = '' }

  async function send(cmd: string) {
    cmd = cmd.trim()
    if (!cmd || !ready) return false
    const air = ON_AIR.test(cmd)
    if (air && !confirm(`Send "${cmd}"?\n\nThis makes the Flipper transmit. Only do this where you may transmit. It is written to the record.`)) return false
    busy = true
    try { await api('/api/p/flipper/send', 'POST', { feed, line: cmd, ...(air ? { confirm: true } : {}) }); return true } catch (e: any) { say(e?.message || String(e)); return false } finally { busy = false }
  }
  async function stop() { try { await api('/api/p/flipper/key', 'POST', { feed, key: 'ctrl-c' }) } catch (e: any) { say(e?.message || String(e)) } }
  async function typed() {
    const cmd = line.trim()
    if (!cmd) return
    if (await send(cmd)) { past = [...past.filter((p) => p !== cmd), cmd].slice(-50); at = -1; line = '' }
  }
  function keys(e: KeyboardEvent) {
    if (e.key === 'Enter') { e.preventDefault(); typed() }
    else if (e.key === 'ArrowUp' && past.length) { e.preventDefault(); at = at < 0 ? past.length - 1 : Math.max(0, at - 1); line = past[at] }
    else if (e.key === 'ArrowDown' && at >= 0) { e.preventDefault(); at = at + 1 >= past.length ? -1 : at + 1; line = at < 0 ? '' : past[at] }
    else if (e.key === 'c' && e.ctrlKey && !line) { e.preventDefault(); stop() }
  }

  // ---- files: "storage list <folder>" is sent like any other line, and its answer is read out of what the Flipper prints
  const FOLDERS: [string, string][] = [['/ext/subghz', 'Sub-GHz'], ['/ext/infrared', 'Infrared'], ['/ext/nfc', 'NFC'], ['/ext/lfrfid', '125 kHz cards'], ['/ext', 'SD card']]
  let listing = $state(''), files = $state<{ dir: boolean; name: string; size: string }[]>([]), reading = $state(false), got = ''
  async function list(folder: string) { if (await send(`storage list ${folder}`)) { listing = folder; files = []; reading = true; got = '' } }
  function read(fresh: string) {
    if (!reading) return
    got += fresh
    const found: typeof files = []
    for (const l of got.split('\n')) {
      const m = /^\s*\[(D|F)\]\s+(.+?)(?:\s+(\d+)b)?\s*$/.exec(l)
      if (m) found.push({ dir: m[1] === 'D', name: m[2], size: m[3] ? `${m[3]} bytes` : '' })
    }
    files = found.sort((a, b) => Number(b.dir) - Number(a.dir) || a.name.localeCompare(b.name))
    if (/>:\s*$/.test(got) && got.includes('storage list')) reading = false              // the prompt came back: the answer is whole
  }
  const up = (p: string) => p.split('/').slice(0, -1).join('/') || '/ext'
  const path = (f: { name: string }) => `${listing}/${f.name}`

  let freq = $state('433920000'), remote = $state('tv'), signal = $state('Power')
  const REMOTES = ['tv', 'audio', 'ac', 'projector', 'fans', 'leds']
</script>

<div class="pane">
  <h2>Flipper Zero</h2>
  {#if err}<p class="warn">{err}</p>{/if}
  {#if !feeds.length}
    <p>No Flipper has been handed to this plugin yet.</p>
    <p class="small soft">Plug the Flipper into the box that runs rfbind. Under Radios, rfbind: choose "Command line" for it, allow it to transmit, and press "Add to rfblur".</p>
  {:else}
    <div class="row">
      {#if feeds.length > 1}<select value={feed} onchange={(e) => pick((e.target as HTMLSelectElement).value)}>{#each feeds as f (f.id)}<option value={f.id}>{f.label || f.id}</option>{/each}</select>{:else}<strong>{current?.label}</strong>{/if}
      <span class="chip" class:bad={current?.state !== 'running'}>{STATE[current?.state] || current?.state}</span>
      {#if current?.error}<span class="small warn">{current.error}</span>{/if}{#if current?.note}<span class="small soft">{current.note}</span>{/if}
    </div>
    {#if !admin}
      <p class="small soft">Only an administrator can use the Flipper's command line.</p>
    {:else}
      <pre class="screen" bind:this={screen} translate="no" onscroll={() => { if (screen) follow = screen.scrollHeight - screen.scrollTop - screen.clientHeight < 40 }}>{text || 'Nothing heard from the Flipper yet. Press "What it is" below, or type a command.'}</pre>
      <div class="row">
        <input class="grow" placeholder="A command, then Enter (? lists them)" bind:value={line} onkeydown={keys} disabled={!ready} autocomplete="off" autocapitalize="off" spellcheck="false" aria-label="Command" />
        <button class="primary" onclick={typed} disabled={!ready || busy || !line.trim()}>Send</button>
        <button onclick={stop} disabled={!ready} title="Ctrl+C: stops what the Flipper is doing">Stop</button>
      </div>

      <h3>Device</h3>
      <div class="row">
        <button onclick={() => send('device_info')} disabled={!ready}>What it is</button>
        <button onclick={() => send('info power')} disabled={!ready}>Battery</button>
        <button onclick={() => send('storage info /ext')} disabled={!ready}>SD card</button>
        <button onclick={() => send('uptime')} disabled={!ready}>Uptime</button>
        <button onclick={() => send('?')} disabled={!ready}>Commands</button>
        <button onclick={() => send('vibro 1').then((ok) => ok && setTimeout(() => send('vibro 0'), 900))} disabled={!ready}>Buzz (find it)</button>
      </div>

      <h3>Files</h3>
      <div class="row">{#each FOLDERS as [p, name]}<button class:on={listing === p} onclick={() => list(p)} disabled={!ready}>{name}</button>{/each}</div>
      {#if listing}
        <p class="small soft" translate="no">{listing}{#if listing !== '/ext'} <button class="link" onclick={() => list(up(listing))}>Up</button>{/if}</p>
        <table>
          <tbody>
            {#each files as f (f.name)}
              <tr>
                <td translate="no">{#if f.dir}<button class="link" onclick={() => list(path(f))}>📁 {f.name}</button>{:else}{f.name}{/if}</td>
                <td class="small soft">{f.size}</td>
                <td>{#if !f.dir}
                  {#if f.name.toLowerCase().endsWith('.sub')}<button class="small" onclick={() => send(`subghz tx_from_file ${path(f)}`)} disabled={!ready}>Transmit</button>{/if}
                  <button class="small" onclick={() => send(`storage read ${path(f)}`)} disabled={!ready}>Show</button>{/if}</td>
              </tr>
            {:else}<tr><td class="soft">{reading ? 'Reading…' : 'Nothing here.'}</td></tr>{/each}
          </tbody>
        </table>
      {/if}

      <h3>Sub-GHz</h3>
      <div class="row">
        <label class="small">Frequency (Hz) <input type="number" bind:value={freq} min="281000000" max="928000000" step="1000" style="width:10em" /></label>
        <button onclick={() => send(`subghz rx ${freq}`)} disabled={!ready || !freq}>Receive</button>
        <button onclick={stop} disabled={!ready}>Stop</button>
      </div>
      <p class="small soft">Receive prints what it hears until Stop. To send, open Files, Sub-GHz and press Transmit on a saved file.</p>

      <h3>Infrared</h3>
      <div class="row">
        <button onclick={() => send('ir rx')} disabled={!ready}>Receive</button>
        <button onclick={stop} disabled={!ready}>Stop</button>
        <label class="small">Remote <select bind:value={remote}>{#each REMOTES as r}<option>{r}</option>{/each}</select></label>
        <button onclick={() => send(`ir universal list ${remote}`)} disabled={!ready}>Its buttons</button>
        <label class="small">Button <input bind:value={signal} style="width:8em" /></label>
        <button onclick={() => send(`ir universal ${remote} ${signal}`)} disabled={!ready || !signal.trim()}>Send to every brand</button>
      </div>

      <h3>125 kHz cards</h3>
      <div class="row">
        <button onclick={() => send('rfid read')} disabled={!ready}>Read a card</button>
        <button onclick={stop} disabled={!ready}>Stop</button>
      </div>
      <p class="small soft">Each button sends the one line you then see above. Commands differ between firmware versions: "Commands" lists what this Flipper has.</p>
    {/if}
  {/if}
</div>

<style>
  .pane { padding: 0.8em; max-width: 60em; }
  .row { display: flex; gap: 0.5em; flex-wrap: wrap; align-items: center; margin: 0.4em 0; } .grow { flex: 1; min-width: 10em; }
  .screen { height: 22em; overflow: auto; background: #111; color: #d6f5d6; padding: 0.6em; border-radius: 0.4em; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 0.85em; margin: 0.5em 0; }
  .chip { border-radius: 1em; padding: 0.05em 0.7em; background: var(--good, #2a7); color: #fff; font-size: 0.85em; } .chip.bad { background: var(--bad, #b44); }
  h3 { margin: 1em 0 0.2em; font-size: 1em; } table { border-collapse: collapse; width: 100%; } td { padding: 0.25em 0.4em; border-bottom: 1px solid var(--line, #ccc); }
  button.on { background: var(--accent); color: var(--bg); } button.link { background: none; border: 0; padding: 0; color: var(--accent); cursor: pointer; }
  .warn { color: var(--bad, #b44); }
  @media (max-width: 520px) { .screen { height: 16em; } .row input[type=number] { max-width: 100%; } }
</style>
