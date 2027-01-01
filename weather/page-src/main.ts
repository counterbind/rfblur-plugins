// The Weather plugin's page part (interface version 2): a box in the map's side panel, an item in the map's
// right-click menu, and its pane. Its map layers come from the server (Layers, under "Weather").
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import Panel from './Panel.svelte'
import { startRain } from './rain'

let inst: any = null
const hook: any = { hourly: null }
export function register(rfblur: any) {
  rfblur.map.panel('here', (el: HTMLElement, view: any) => {
    const p = svelteMount(Panel, { target: el, props: { rfblur, view, hook } })
    return () => { hook.hourly = null; svelteUnmount(p) }
  })
  rfblur.map.menu('hourly', 'Hourly forecast here (24 h)', (at: any) => { if (hook.hourly) hook.hourly(at) })
  startRain(rfblur)                                // only if this person switched rain warnings on, on this device
}
export function mount(el: HTMLElement, rfblur: any) { inst = svelteMount(Pane, { target: el, props: { rfblur } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
