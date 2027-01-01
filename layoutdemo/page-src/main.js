// The Layout demo's page part: one pane (and a second, "notes") whose buttons make each window call. Plain DOM, no build needed.
let box = null
function line(text) { const p = document.createElement('p'); p.textContent = text; return p }
export function mount(el, rfblur) {
  const sub = rfblur.pane || ''
  box = document.createElement('div'); box.className = 'page'
  const out = line('')
  const say = (v) => { out.textContent = typeof v === 'string' ? v : JSON.stringify(v) }
  const button = (label, fn) => { const b = document.createElement('button'); b.textContent = label; b.onclick = async () => { try { say(await fn()) } catch (e) { say('Refused: ' + e.message) } }; return b }
  box.append(line(sub ? 'The second pane of the Layout demo.' : 'The Layout demo pane. Each button makes one window call.'))
  box.append(button('Size of this pane', () => rfblur.layout.info()))
  box.append(button('Set my title and a badge', () => { rfblur.layout.setPane(sub || undefined, { title: 'Demo ' + (sub || 'main'), badge: '3' }); return 'done' }))
  box.append(button('Ask to sit beside the map', () => rfblur.layout.place(sub || undefined, 'map', 'right')))
  box.append(button('Offer a layout', () => rfblur.layout.offer({ name: 'Demo arrangement', wide: { v: 1, root: { type: 'split', dir: 'col', sizes: [0.6, 0.4], children: [{ type: 'stack', tabs: ['map'] }, { type: 'stack', tabs: ['inbox', 'plugin:layoutdemo'] }] } } })))
  box.append(button('Show my other pane', () => rfblur.layout.open(sub ? undefined : 'notes')))
  box.append(button('Open another copy of the notes pane', () => rfblur.layout.open('notes', { instance: 'c' + Math.floor(Math.random() * 900 + 100) })))
  box.append(button('Show this pane alone', () => rfblur.layout.open(sub || undefined, { solo: true })))
  box.append(button('Open this pane in its own window', () => rfblur.layout.popOut(sub || undefined)))
  box.append(button('Keep a note with the layout', () => (rfblur.layout.setState(sub || undefined, { saved: new Date().toISOString() }), rfblur.layout.state(sub || undefined).get())))
  box.append(out)
  el.append(box)
}
export function unmount() { box?.remove(); box = null }
