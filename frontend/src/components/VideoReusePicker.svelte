<script lang="ts">
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { api } from '../lib/api'
  import { basename } from '../lib/format'
  import { VIDEO_REUSE_CONTAINERS, type ReusableVideoTrack } from '../lib/types'

  let {
    path,
    value,
    disabled = false,
    onpick,
  }: {
    path: string
    value: number | null
    disabled?: boolean
    onpick: (track: number | null) => void
  } = $props()

  const id = $props.id()
  const available = $derived(VIDEO_REUSE_CONTAINERS.some((ext) => path.toLowerCase().endsWith(ext)))
  let tracks = $state<ReusableVideoTrack[] | null>(null)
  let loading = $state(false)
  let error = $state('')

  function describe(track: ReusableVideoTrack): string {
    return [`Track ${track.id}`, track.title, track.codec, track.dimensions].filter(Boolean).join(' · ')
  }

  async function readTracks() {
    if (loading || tracks) return
    loading = true
    error = ''
    try {
      tracks = await api.videoTracks(path)
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    } finally {
      loading = false
    }
  }
</script>

{#if available}
  <details class="mt-1 text-sm" ontoggle={(event) => event.currentTarget.open && readTracks()}>
    <summary class="w-fit cursor-pointer rounded-sm text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring">
      {value === null ? 'Choose video track' : `Video track ${value}`}
    </summary>
    {#if loading}
      <p role="status" class="mt-1 text-muted-foreground">Reading video tracks…</p>
    {:else if error}
      <p role="status" class="mt-1 text-destructive">{error}</p>
      <button type="button" class="underline" onclick={readTracks}>Retry reading tracks</button>
    {:else if tracks?.length}
      <label for={id} class="mt-1 block text-xs text-muted-foreground">Video track in {basename(path)}</label>
      <NativeSelect
        {id}
        name="encode_track_id"
        class="mt-1 max-w-full"
        {disabled}
        value={value ?? ''}
        onchange={(event) => {
          const selected = event.currentTarget.value
          onpick(selected === '' ? null : Number(selected))
        }}
      >
        <option value="">First video track ({describe(tracks[0])})</option>
        {#if value !== null && !tracks.some((track) => track.id === value)}
          <option {value} disabled>Track {value} is missing</option>
        {/if}
        {#each tracks as track (track.id)}
          <option value={track.id}>{describe(track)}</option>
        {/each}
      </NativeSelect>
    {:else if tracks}
      <p role="status" class="mt-1 text-destructive">No video tracks found.</p>
    {/if}
  </details>
{/if}
