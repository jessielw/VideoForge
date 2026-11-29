# Tools

The **Tools** page holds utilities that work on files directly, without a job or the queue. A tool's run goes on beside the queue and never adds anything to it.

## Batch extract

**Batch extract** does what gMKVExtract does, for many MKVs at once: tick the tracks, attachments, chapters and tags you want, and write them out.

1. Click **Add files…**, or paste paths into the list (in Explorer select the files, press Ctrl+Shift+C, then Ctrl+V). A folder adds the MKV, MKA, MKS and WebM files in it, not its subfolders.
2. Tick what to extract. You can tick items one at a time, use a file's own box to tick everything in it, or use the filter row: set a type, language, format and words of the name, then **Tick** every match in every file. For example, Subtitles + Japanese + SubStationAlpha ticks every Japanese ASS track in the season. **Untick** removes the matches again.
3. Choose where the files go: **Next to each source**, or **One folder**. Choose chapters as **XML** or **OGM text**.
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
