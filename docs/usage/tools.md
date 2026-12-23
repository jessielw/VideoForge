# Tools

The **Tools** page holds utilities that work on files directly, without a job or the queue. A tool's run goes on beside the queue and never adds anything to it.

## Batch extract

**Batch extract** does what gMKVExtract does, for many MKVs at once: tick the tracks, attachments, chapters and tags you want, and write them out.

1. Click **Add files…**, or paste paths into the list (in Explorer select the files, press Ctrl+Shift+C, then Ctrl+V). A folder adds the MKV, MKA, MKS and WebM files in it, not its subfolders.
2. Tick what to extract. You can tick items one at a time, use a file's own box to tick everything in it, or use the filter row: set a type, language, format and words of the name, then **Tick** every match in every file. For example, Subtitles + Japanese + SubStationAlpha ticks every Japanese ASS track in the season. **Untick** removes the matches again.
3. Choose where the files go: **Next to each source**, or **One folder**. Choose chapters as **XML** or **OGM text**. Each profile remembers these choices.
4. Click **Extract**. Each file shows its progress and then what it wrote. **Cancel** stops the batch.

The list stays while VideoForge is open, so you can switch to another page and back.

### Speed

- **Fast** subtitle tracks are read through the file's index, the way the subtitle preview reads them. A track takes well under a second, even from a remux on a network share. The output is byte for byte what mkvextract writes. A 25-episode season's two PGS tracks and chapters took 40 seconds over SMB. mkvextract took 73 seconds for one track of one episode.
- **Full read** tracks (audio, video, and subtitle tracks the index doesn't cover) are written by mkvextract, which reads the whole file. Every full-read track chosen from one file shares that single read. The footer counts how many of your ticked items need one.
- Attachments, chapters and tags come from the file's header and are instant.

If a fast read fails, or finds fewer blocks than mkvmerge's statistics say the track has, mkvextract writes that track instead. The file's result marks it with a warning icon, and its tooltip says why.

### Names

| Item | File |
|---|---|
| Track | `<source>_track<N>_[<language>].<ext>`, gMKVExtract's name (VobSub writes `.idx` and `.sub`). Pairing reads a subtitle with this name back as that source track. |
| Attachment | `<source>_attachments/<file name>`, a folder per source so one episode's fonts don't replace another's |
| Chapters | `<source>_chapters.xml`, or `.txt` for OGM text |
| Tags | `<source>_tags.xml` |

A file that is already there is kept as it is, and the result counts it as **kept**. Tick **Replace files already there** to write over it. Each file's outputs are written to a hidden staging folder and moved into place only when all of them are done, so a cancel or a failure leaves no partial files.

mkvextract reads Matroska only. An MP4 or a TS needs a remux to MKV first.

## Header edit

**Header edit** does what MKVToolNix's header editor does, for a whole season: track names, languages and flags, and each file's title. mkvpropedit rewrites only the file's header, with no remux: the video and audio are never copied, so a large remux is as quick as a small one.

1. Click **Add files…**, or paste paths into the list. A folder adds the MKVs in it.
2. Tick tracks by hand, per file, or with the filter row (the same one as Batch extract).
3. In **Ticked tracks**, set what to change and click **Apply to N tracks**:
    - **Name**: **Set to** a text, **From language and flags** (`English`, `English (Forced)`, `English (SDH)`, `Japanese (Commentary)`, as **Name subtitles** on the Subtitles tab names them), or **Remove**.
    - **Language**: any language tag, such as `es-419`. mkvpropedit writes the old three-letter code (`spa`) from it too.
    - Each flag: **On**, **Off**, or **Keep**. **Default** and **Forced** also offer **Only these**, which turns the flag on for the ticked tracks and off for each file's other tracks of the same type. For example, tick every Japanese subtitle track, set **Default** to **Only these**, and Japanese becomes each episode's only default subtitle.
4. **Every file's title**: **From the file name**, **Set to** a text, or **Remove**, then **Apply to N files**. A file's own **Title** box edits just that one.
5. Click **Write N files**.

Nothing touches a file until **Write**. Until then, changes are staged and shown on each track: a new value is highlighted (hover it to see the old one), and a flag being turned off is struck through. **Undo** on a file, or **Undo all**, drops staged changes. After writing, each file is read again, so the list shows what the file now holds. A file that couldn't be written keeps its changes and shows **Not written**, with the reason in its tooltip.

A file that a job is reading right now (indexing, scanning, a test encode or a run) isn't written. Write it once that's done. A file remuxed since it was added, so that a track is no longer the type it was, isn't written either. Remove it and add it again.

## Batch index

**Batch index** indexes many sources ahead of their jobs, so you can let a season or a whole movie folder index overnight. A job made later finds the index in the source's work folder, so its preview opens at once and its run skips the index.

1. Click **Add files…**, or paste paths into the list. A folder adds the videos (MKV, MP4, M4V, M2TS, MTS, TS) in it and in its subfolders, so a folder of movies each in its own folder works. Work folders (`<source>_tmp`) are skipped. Each file shows the indexes it already has.
2. Under **Index with**, tick FFMS2, BestSource, L-SMASH, or more than one. Tick the one your jobs will use (the Video tab's **Source filter**). BestSource's index decodes the whole video, so it takes the longest.
3. Click **Index**. Each file shows its progress, then **Indexed**. A file's **×** takes it out of the batch while it's still **Waiting**. **Cancel** stops the whole batch. A canceled index leaves no partial file.

An index already there is kept, and the file shows **Kept**. Tick **Replace indexes already there** to build it again.

The index is all the tool makes. What depends on a job's settings is still made when the job is indexed: a Dolby Vision RPU, a field scan, auto crop and a subtitle to burn in. These steps are quick next to a full index.

Batch index and the queue never work on the same source at once:

- A source with a job that is queued, running, or in the index lane is **Skipped**, and its tooltip names the job. Index it once that job is done.
- While Batch index works on a source, that source's jobs can't be queued, their preview doesn't open, and the index lane holds them back (_Waiting for Batch index_). They continue once the file is done.
