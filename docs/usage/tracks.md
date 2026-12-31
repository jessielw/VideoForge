# Audio and subtitles

The built-in **manual** rule set starts with source tracks in source order, copied with their titles, languages, and flags. Use the job's **Audio** and **Subtitles** tabs to change the output.

![The Audio tab](../assets/screenshots/audio.png#only-light) ![The Audio tab](../assets/screenshots/audio-dark.png#only-dark)

## Select and arrange tracks

1. Exclude tracks you do not want in the output.
2. Reorder retained tracks.
3. Check language, title, and flags such as default, forced, commentary, and hearing impaired.
4. For audio, choose copy or an encode and review its layout and bitrate.
5. Review planning issues after choosing MKV or MP4.

The available controls also depend on the selected rule set. A rule set can impose its own track rules instead of offering the full manual editor.

A rule set with its own rules can also offer the full editor. Its rules then pick, order, title and encode the tracks first, and the editor starts from that. A change you make wins over the rules. Setting a value back to what the rules chose removes your change. Ticking a track the rules left out keeps it, and its row shows what the rules make of it then (its encode and title), so **Copy** there is a change you make, saved like any other. The order follows the rules until you move a track. The rule set's checks still block an output its rules don't allow.

### Name subtitles

**Name subtitles** on the Subtitles tab titles the kept tracks from their language and flags: `English`, `English (Forced)`, `English (SDH)`, `Spanish (Latin America) (Commentary)`. **Name untitled tracks** fills only the empty titles; **Rename all kept tracks** replaces every title. Each is an ordinary title edit, so it can be changed or reset afterwards. Template subtitle rules can do the same on their own ([Name untitled tracks](templates.md#subtitle-rules)).

### Sort tracks

**Sort** on the Subtitles tab orders every subtitle track in one click. The languages in **Settings → Jobs → Track sort → Languages first** (English unless you change it) go to the top, in the order listed. The rest follow A–Z:

- **By language** sorts by language name. A region sorts with its language, so `en-US` counts as English.
- **By title** sorts by each track's title, for when your titles name languages your own way (`Chinese (Cantonese)` rather than `Cantonese`). A track with no title sorts by its language name. A listed language's tracks stay together at the top.

Tracks without a language go last. A base language in the list takes its regions too (`English` puts `en-US` and `en-GB` first), while a region such as `Spanish (Latin America)` takes only itself. Clear the list to sort A–Z with nothing pinned first.

Within one language, tracks keep their current order, so `English`, `English (SDH)` and `English (Forced)` stay where they were. Turn on **Subtitles in each language: forced, full, SDH, commentary** in the same Settings section to put them in that order instead, going by each track's flags or its title (`English (Forced)`, `English SDH`).

The sort uses the language, title and flags each track will be written with, your edits included. It's saved like a drag, so you can still move tracks after sorting, and **Reset** puts the rule set's order back.

Sort never changes flags. Once tracks have been reordered (a drag, Sort, or a template that sorts), the job warns when its **Default** track is in another language than the first track, such as Default still on Japanese audio after English moved to the top. Players pick the Default track, so move Default if the first track should play. Tracks of one language in any order (forced English first, Default on full English) don't warn.

The **Audio** tab has the same **Sort**, with the same languages first. One language's audio tracks keep their order, and a copy of a track (Add a track from…) stays beside it.

To sort many jobs at once, select them in the queue and use **Subtitles → Sort by language** or **Sort by title** in the batch panel. Jobs that are running, whose tracks aren't read yet, or whose rule set picks the subtitles itself are skipped. To have new jobs start sorted, set **Order** in a template's subtitle rules or in **Settings → Default subtitles** ([Subtitle rules](templates.md#subtitle-rules)).

### Preview subtitles

**Preview** on a subtitle track shows what it holds before you decide what to do with it. It works for PGS, VobSub, SRT and ASS/SSA tracks of an MKV source, and for added `.sup`, `.idx`, `.srt`, `.ass` and `.ssa` files, even while the job is locked.

- **Image tracks** (PGS, VobSub) show each caption as drawn, with its times, whether it's flagged forced, and a small frame showing where it sits on the picture (signs at the top, dialogue at the bottom). Use it to decide whether a track is worth extracting and running through OCR: a "forced" track can turn out to be only the opening credits.
- **Text tracks** (SRT, ASS/SSA) show their lines as plain text; an ASS line also shows its style, such as `Signs`. **Search lines** filters them. An ASS track lists its styles with how many lines each has (`Signs 45`, `OP 20`); click one to show its lines alone.
- The **timeline** under the header shows where the track's cues fall in the source, with forced ones highlighted. Click it to go to the cue nearest that time.
- **Forced only** shows just the forced captions when a track mixes both.

VideoForge reads a source track through the MKV's index (Cues) instead of reading the whole file, so a forced track in an 80 GB UHD remux opens in under a second and a full-length track takes a few seconds. An MKV whose subtitle track has no cue points can't be previewed; remuxing it with mkvmerge adds them. MP4 and M2TS sources aren't supported.

Many discs put the forced flag on the track only, not on each caption, so a forced track can show **0 forced**.

**Save** writes a source track next to the source under gMKVExtract's names (`<source>_track<N>_[<language>]` with `.sup` for PGS, `.idx` and `.sub` for VobSub, `.srt`, `.ass` or `.ssa` for text), byte for byte what mkvextract writes. It reads only the track through the index, so it takes the same second or few as the preview, where mkvextract reads the whole file. Save an image track for an OCR tool; pairing reads the name back, so an SRT made from it with the same name takes the source track's title and flags. Files already there with the same contents are left as they are; ones with other contents aren't replaced.

A PGS or VobSub track with both forced and other captions also has **Save forced**: it writes the forced captions alone as `<source>_track<N>_[<language>]_forced.sup` (or `.idx` and `.sub`), which pairing reads as forced, for an OCR tool's forced subtitle. Each PGS caption is written as a display set of its own, so it doesn't depend on captions left out.

**Save tracks…** above the subtitle list saves several source tracks at once, the same way, with each track's progress. Image tracks are ticked to start with; **Forced captions alone too** adds the forced-only file for a track that mixes them. It works on a running or queued job too, and closing the dialog doesn't stop a run. **Choose folder…** saves to another folder instead, such as a local disk to OCR from, and is remembered for next time; pairing only finds subtitle files next to the source, so add ones saved elsewhere to a job yourself.

## Audio encoders

| Output | Tools |
| --- | --- |
| Copy | No separate audio encoder |
| DD / DDP / DDP Atmos | DeeZy and Dolby Encoding Engine; truehdd for the TrueHD Atmos workflow |
| AAC through qaac | qaac and its required Apple components; ffmpeg for decoding |
| Opus through opusenc | opus-tools; ffmpeg for decoding |
| FLAC, Opus, AAC, AC-3, E-AC-3, MP3, Vorbis through ffmpeg | ffmpeg |

To add an encoder of your own, such as ffmpeg with settings VideoForge doesn't offer, see [custom audio encoders](commands.md#custom-audio-encoders).

The editor exposes each encoder's supported layouts and bitrates. An Atmos encode requires a suitable TrueHD Atmos source. Manually chosen settings that cannot be satisfied block the plan.

For **DDP (DEE)**, open the track's **Settings** and select **DDP mode → Standard / Blu-ray**. Standard is the default. Blu-ray uses DeeZy's `ddp-bluray` encoder (7.1 with an AC-3 core), requires a source with at least eight channels and 7.1 output, and defaults to 1280 kb/s when bitrate is automatic. Standard 7.1 needs [dee_shim](../configuration/tools.md#dee-and-deezy); without it the plan is blocked until you set dee_shim or choose Blu-ray. Bitrate never switches the mode automatically. The mode is saved with audio presets and template outputs under **Advanced settings**. When a template is fitted to a source with fewer than eight channels, it uses Standard DDP and the source's default layout and bitrate.

DDP codes the speakers the source has: a 5.0 source is 5.0 by default, and a 7.0 source is 5.0. Choose 5.1 for a 5.0 source to have DeeZy add the LFE. The bitrate must be one of DEE's rates for the layout (for 5.1, 192 to 1024 kb/s in DEE's steps, such as 640 or 704); another is blocked with the nearest rates it takes. Once the layout is known, **Bitrate** lists only those rates. Changing the mode or the layout clears a bitrate the new one doesn't take, and a saved bitrate that isn't taken shows as _(not taken)_. The built-in presets include each mode, such as **7.1 1280 kb/s · Blu-ray** and **7.1 1152 kb/s · Standard** for Atmos. **Surround 3 dB attenuation** is off by default, as in DEE; DeeZy 1 had it on. **DRC** offers **None** besides the Dolby profiles.

**DD (DEE)** is DeeZy's Dolby Digital (AC-3) encoder, the AC-3 a Blu-ray carries, made by DEE rather than ffmpeg's **AC-3**. It takes 1.0, 2.0, 5.0 and 5.1 at DEE's rates: 96 to 640 kb/s for 1.0 and 2.0, 224 to 640 for 5.0 and 5.1 (640 by default). Like DDP it codes the speakers the source has and can make 5.1 from a 5.0, 6.0 or 7.0 source with a silent LFE. **Stereo downmix** sets how 2.0 is made from more channels, Dolby Pro Logic II among the choices.

For **DDP Atmos (DEE)**, **Atmos mode** picks the bed Atmos is coded over: **Streaming** is 5.1 (384 to 1024 kb/s, 768 by default), **Standard** is 7.1 (448 to 2048 kb/s, 1152 by default) and **Blu-ray** is 7.1 with an AC-3 core (1152 to 1664 kb/s, 1280 by default). Standard and Blu-ray need dee_shim. **Warp mode** only applies to a TrueHD Atmos track that doesn't carry one, from older disc authoring: DEE's default is Warping, where DeeZy 1 used Normal. Saved presets with the old **Bed conformance** option load without it, since DeeZy 2 has no such option.

For **FLAC**, **Bit depth** keeps the source's by default (a float source, such as decoded DTS or AC-3, comes out 24-bit). **16-bit** and **24-bit** set it outright; 16-bit from a 24-bit source rounds the extra bits away.

You can make more than one output from a source audio track, for example a copied original plus an encoded compatibility track. Each encoded output is a separate reusable step.

### Adjust audio delay

Each audio track's **Settings** has a **Delay** field showing its total delay relative to video in milliseconds: a positive value plays the track later, a negative one earlier. It starts with the detected source delay, so a track detected at +24 ms shows **24**. Entering **0** cancels that delay; clearing the field restores the detected delay. Changes are applied when muxing, so changing Delay does not encode the track again. A negative value drops the audio before the video's first frame. A track that ends up more than 2 seconds off the video warns, which often means the wrong file or a wrong value. **Settings** counts a changed delay; the track's summary line shows the detected one and what it's changed to, such as `delay +24 → +50 ms`.

Audio encodes run alongside the video once indexing is complete. **Settings** controls how many run at once; see [pipeline settings](../configuration/settings.md#pipeline-settings).

## Audio presets

Use **Audio preset** on any audio output to load a saved encoder, channels, bitrate, and encoder options. Common configurations such as **AC-3 → 5.1 640 kb/s** are available immediately, along with encoder defaults and Copy. The picker opens with **My presets** and your folders above the built-in choices, across all encoders. Selecting a preset applies its encoder and settings together. Search by name, folder, encoder, or settings across the library, or narrow the results with the optional **Encoder** filter. The preset manager uses the same browser.

1. Open **Audio preset → Manage presets…**. Choose a preset on the left, or **New from current settings**.
2. Set its name, optional folder, encoder, channels, and bitrate on the right. Expand **Advanced settings** for normalization, quality controls, and extra arguments supported by that encoder.
3. Choose **Save preset** to update the library, or **Save new preset** to save your own copy of a built-in configuration. A folder such as `Surround / Compatibility` creates nested groups.

Saving does not change the output. **Apply to this output** applies the edited configuration and closes the dialog without saving it to the library. **Cancel** discards the open draft. Rename or move a preset by editing its name and folder; a new draft with an existing name and folder offers **Replace preset**. Unsaved changes are checked before switching presets or closing with Escape or the close button. Use **Duplicate** to create a variation of a selected preset without updating the original.

Audio presets are also available for every primary and extra output in template audio slots and rules. The same preset name can exist under different encoders or folders. Templates and jobs keep copies, so editing or deleting a saved preset does not change existing setups.

Audio titles start with each selected source track's title and can be edited. A preset's optional **Track title** saves a custom output name: a DDP 5.1 preset with the title `Bob` restores `Bob` whenever selected. Leaving that field blank keeps the output's current title, or its source title when no custom title has been set. Templates retain custom titles for primary and extra outputs.

Open **Settings → Encoder presets → Manage audio presets** to manage the same library without a job. **Import**, **Export…**, and **Export current settings** share audio preset JSON files, including custom titles, encoder options, and folders. A preset with the same name in the same encoder and folder replaces yours unless you tick **Keep both** for a numbered copy; the preview shows which. You can select which entries to import or export, and **Select** deletes several at once.

Applying a preset preserves the track's language, flags, inclusion, timing, and position. It replaces encoder options rather than keeping options from a previous encoder. Copy clears encoding settings and copies the source audio.

In the compact picker for an individual track, incompatible choices are disabled with a reason: for example, a 5.1 preset cannot upmix stereo, Atmos needs TrueHD Atmos, and required tools must be installed. The manager allows editing these presets for other sources, while disabling **Apply to this output** until they fit the current track. DDP can still make 5.1 from a 5.0, 6.0 or 7.0 source: DeeZy adds a silent LFE to 5.0, and VideoForge first downmixes a 6.0 or 7.0 track to 5.0 with ffmpeg (the extra speakers fold into the surrounds at −3 dB; the other channels keep their level). Template outputs have no source yet, so their presets are fitted to each track when applied, following the existing [template audio rules](templates.md#audio-by-rules).

## External files

Add subtitle files with the job: SRT, ASS/SSA, SUP (PGS) or VobSub (add the `.idx`; its `.sub` must sit beside it). Pairing can also scan beside the source and one folder below it for subtitle files sharing its name or episode token. Review the matched files before running a batch. Rule sets determine whether external subtitles and audio are accepted.

## MKV versus MP4

MKV supports a wider range of tracks. MP4 output uses MP4Box and has container-specific restrictions. Compatible SRT subtitles become `tx3g` tracks in MP4. `tx3g` subtitles from an MP4 become SRT in an MKV. In an MP4 they are copied as they are, except when its video starts late (0.1 s or more): they are then retimed to match and lose styling such as italics. Bitmap subtitles and other formats may require exclusion or burning into the video; resolve the planning issues instead of only changing the extension.

Burned subtitles become part of the picture and are removed from the muxed subtitle list. See [Video and filters](video.md#burn-subtitles-into-the-picture).

## Reuse choices across a season

Use [template audio and subtitle rules](templates.md) when language or track order changes between episodes. Set the job's original language when a rule matches **original language**.

To set the original language for a whole season, select its jobs (or click the group's name in the Queue) and choose it under **Original language** in the batch panel. Use this when the source's own tracks give the wrong answer, such as anime with the English dub as the first and default audio track. Each job keeps its other track choices. Clear the box to have each job read the language from its source again.
