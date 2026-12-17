<script lang="ts">
  // The keyboard shortcuts, on one sheet: the menu's button opens it, and so does ? anywhere but a text field.
  // Keep it in step with the handlers it lists (Queue's keys, FramePreview's onkey, VideoTab's and
  // ScriptEditor's onkeydown, FileBrowser's keys).
  import KeyboardIcon from '@lucide/svelte/icons/keyboard'
  import { Button } from '$lib/components/ui/button'
  import * as Dialog from '$lib/components/ui/dialog'
  import Kbd from './Kbd.svelte'
  import Tip from './Tip.svelte'

  let { compact = false }: { compact?: boolean } = $props()
  let open = $state(false)

  // Each row's keys are pressed together (shown with +); a slash in one is either of two keys.
  const SECTIONS: { title: string; note?: string; keys: [string[], string][] }[] = [
    {
      title: 'Queue list',
      note: 'Actions on the selection include jobs on other pages and jobs hidden by filters. Index uses the selected jobs, or every job when none is selected.',
      keys: [
        [['Click'], 'Select a job'],
        [['Ctrl / ⌘', 'Click'], 'Add a job to the selection, or take it out'],
        [['Shift', 'Click'], 'Select the jobs between'],
        [['Drag'], 'Select the rows dragged across'],
        [['Right-click'], "The selection's actions (a job outside it is selected first)"],
        [['↑ / ↓'], 'The previous or next job'],
        [['Home / End'], 'The first or last job'],
        [['Shift', '↑ / ↓'], 'Grow the selection'],
        [['Ctrl / ⌘', 'A'], 'Select every matching job'],
        [['Esc'], 'Hide the list when it is over the editor'],
      ],
    },
    {
      title: 'File browser (Browse…)',
      keys: [
        [['Click'], 'Tick a file, or untick it'],
        [['Shift', 'Click'], 'Tick or untick the files between'],
        [['Drag'], 'Tick or untick the rows dragged across'],
        [['Ctrl / ⌘', 'A'], 'Tick every file shown, or untick them'],
        [['↑ / ↓'], 'Move between rows. Press ↓ to start at the first row, or ↑ to start at the last.'],
        [['Home / End'], 'The first or last row'],
        [['Shift', '↑ / ↓'], 'Tick the rows on the way'],
        [['Space'], 'Tick the row, or untick it'],
        [['Enter'], 'Open the folder, or add (with nothing ticked: the file)'],
        [['Backspace'], 'Up a folder (Alt+↑ too)'],
        [['Alt', 'R'], 'Recent folders and pinned output folders'],
        [['F5'], 'List the folder again'],
        [['Esc'], 'Clear the filter, then close'],
      ],
    },
    {
      title: 'Frame preview (click it first)',
      keys: [
        [['← / →'], 'A frame back or on'],
        [['Shift', '← / →'], '10 frames back or on'],
        [['Page Up / Page Down'], 'A second back or on'],
        [['Home / End'], 'The first or last frame'],
        [['+ / -'], 'Zoom in or out'],
        [['S'], 'Save the frame as a PNG'],
        [['E'], 'Crop view: show the four edges at once, or the whole frame'],
        [['M'], 'Bookmark the frame, or remove its bookmark'],
        [['[ / ]'], 'The previous or next bookmark'],
      ],
    },
    {
      title: 'Video tab',
      keys: [
        [['F5'], 'Refresh the preview (in the script editor: run the script)'],
        [['C'], 'Compare: flip between the two sides (with Split on: swap them)'],
        [['Esc'], 'Leave the expanded view'],
      ],
    },
    {
      title: 'Script editor',
      keys: [
        [['Ctrl / ⌘', 'Enter'], 'Run the script'],
        [['Tab'], 'Indent'],
        [['Enter'], 'New line, keeping the indent (one more after a colon)'],
      ],
    },
  ]

  function typing(t: EventTarget | null) {
    return t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName))
  }

  function onkeydown(e: KeyboardEvent) {
    if (e.key !== '?' || e.ctrlKey || e.altKey || e.metaKey || e.defaultPrevented || typing(e.target)) return
    e.preventDefault()
    open = !open
  }
</script>

<svelte:window {onkeydown} />

<Tip side="right" class="grid" text={compact ? 'Keyboard shortcuts (?)' : undefined}>
  <Button
    variant="ghost"
    size={compact ? 'icon' : 'default'}
    class="text-muted-foreground {compact ? '' : 'justify-start gap-3 px-3'}"
    onclick={() => (open = true)}
    aria-label="Keyboard shortcuts"
    aria-keyshortcuts="?"
  >
    <KeyboardIcon />{#if !compact}Shortcuts{/if}
  </Button>
</Tip>

<Dialog.Root bind:open>
  <Dialog.Content class="max-h-[90vh] overflow-y-auto sm:max-w-3xl">
    <Dialog.Header>
      <Dialog.Title>Keyboard shortcuts</Dialog.Title>
      <Dialog.Description>Press ? anywhere but a text field to open this again.</Dialog.Description>
    </Dialog.Header>
    <div class="grid gap-x-8 gap-y-5 md:grid-cols-2">
      {#each SECTIONS as section (section.title)}
        <section aria-label={section.title}>
          <h3 class="section-label mb-2">{section.title}</h3>
          {#if section.note}<p class="mb-2 text-xs text-muted-foreground">{section.note}</p>{/if}
          <dl class="space-y-1.5 text-sm">
            {#each section.keys as [keys, what] (what)}
              <div class="flex items-baseline justify-between gap-4">
                <dt class="flex shrink-0 flex-wrap items-center gap-1">
                  {#each keys as key, i (i)}
                    {#if i}<span class="text-xs text-muted-foreground">+</span>{/if}
                    <Kbd>{key}</Kbd>
                  {/each}
                </dt>
                <dd class="text-right text-muted-foreground">{what}</dd>
              </div>
            {/each}
          </dl>
        </section>
      {/each}
    </div>
  </Dialog.Content>
</Dialog.Root>
