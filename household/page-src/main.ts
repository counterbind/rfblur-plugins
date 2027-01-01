// The Household plugin's page part (interface version 2): its pane, and catching a card opened from a phone's camera.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import { catchCode } from './join'

let inst: any = null
export function mount(el: HTMLElement, rfblur: any) { inst = svelteMount(Pane, { target: el, props: { rfblur } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }

export function register(rfblur: any) {
  if (catchCode()) rfblur.open({ pane: true })
  return () => {}
}
