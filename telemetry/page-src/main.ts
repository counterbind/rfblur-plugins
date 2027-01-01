// The Telemetry plugin's page part (interface version 2): its pane.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import uplotCss from 'uplot/dist/uPlot.min.css?inline'
import Pane from './Pane.svelte'

let inst: any = null
export function mount(el: HTMLElement, rfblur: any) {
  if (!document.getElementById('cbp-telemetry-css')) {
    const st = document.createElement('style'); st.id = 'cbp-telemetry-css'; st.textContent = uplotCss; document.head.append(st)
  }
  inst = svelteMount(Pane, { target: el, props: { rfblur } })
}
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
