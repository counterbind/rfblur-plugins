// The TAK record and replay plugin's page part (interface version 2): its pane, and, while a replay is shown on
// rfblur's main map, the replay's own map layer with its controls in the map's side panel.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import Controls from './Controls.svelte'
import { use, ready, granted } from './replay.svelte'

let inst: any = null
function start(rfblur: any) {
  if (ready()) return
  use(rfblur, {
    panel: (on: boolean) => {
      if (!on) { rfblur.map.unpanel('replay'); return }
      rfblur.map.panel('replay', (el: HTMLElement) => {
        const box = svelteMount(Controls, { target: el, props: { rfblur, compact: true } })
        return () => { svelteUnmount(box) }
      })
    },
  })
  rfblur.on?.('granted', () => granted())                          // allowed (or withdrawn) in the Plugin manager
}
export function register(rfblur: any) { start(rfblur) }
export function mount(el: HTMLElement, rfblur: any) { start(rfblur); inst = svelteMount(Pane, { target: el, props: { rfblur } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
