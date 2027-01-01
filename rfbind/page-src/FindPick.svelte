<script lang="ts">
  // A long list of choices (rig control offers about 260 radio models) that is found by typing: the words typed must all be in an entry, in any order and
  // in any case. The matches are in a list that fits a phone's width; picking one keeps it, and the one chosen is always shown above the list.
  let { choices, value, disabled = false, onpick, label = '' }: { choices: any[][]; value: any; disabled?: boolean; onpick: (v: any) => void; label?: string } = $props()
  const MOST = 60
  let q = $state('')
  const words = $derived(q.toLowerCase().split(/\s+/).filter(Boolean))
  const hits = $derived(choices.filter((c) => words.every((w) => String(c[1]).toLowerCase().includes(w))))
  const chosen = $derived(choices.find((c) => c[0] === value))
</script>

<div class="find">
  <div class="small">Chosen: <b translate="no">{chosen ? chosen[1] : String(value)}</b></div>
  <input type="search" bind:value={q} {disabled} placeholder="Type to find in the list" aria-label={`${label}: type to find in the list`} autocomplete="off" />
  {#if hits.length}
    <select size="6" {disabled} aria-label={label} onchange={(e) => { const c = hits[(e.currentTarget as HTMLSelectElement).selectedIndex]; if (c) onpick(c[0]) }}>
      {#each hits.slice(0, MOST) as c, i (i)}<option value={String(c[0])} selected={c[0] === value} translate="no">{c[1]}</option>{/each}
    </select>
    {#if hits.length > MOST}<div class="small soft">{`${MOST} of ${hits.length} shown: type more to narrow the list.`}</div>{/if}
  {:else}<div class="small soft">Nothing in the list matches.</div>{/if}
</div>

<style>
  .find { display: grid; gap: 0.25em; min-width: 0; }
  .find input, .find select { width: 100%; max-width: 100%; box-sizing: border-box; font-size: 1rem; }
  .soft { opacity: 0.75; } .small { font-size: 0.85em; } b { overflow-wrap: anywhere; }
</style>
