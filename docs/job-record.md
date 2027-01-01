# Job record and events (schema v1)

VideoForge writes what each job run did in a form other tools can read: NFO generators, uploaders, anything that wants to know how a release was made without parsing a text log. This is the contract: fields are only added within a schema version (`v`); a change that would break a reader bumps `v`.

## Where the files are

Each source has a work folder next to it, `<source file name>_tmp/` (for `Show.S01E01.mkv`: `Show.S01E01.mkv_tmp/`), and each job a folder in that, named by its label: `main/` for a job without one, `dubbed/` for a job labeled `dubbed`. In the job's folder, named after the **output file**:

| File | What |
| --- | --- |
| `<output name>.videoforge.json` | The **record**: how that output was made. Written when a run makes the output. |
| `<output name>.videoforge.jsonl` | The **events**: one JSON object per line, appended while runs happen. |
| `videoforge.log` | The text log a person reads: every run and index of this job, every tool's output. |

`<output name>` is the whole file name, extension included (`Show.S01E01.dubbed.mkv.videoforge.json`), so outputs made from one source each keep their own files. Glob `*/*.videoforge.json` in a work folder to find every output made from that source.

With Settings → Work folders on (`delete_work_dir`), a done job's work folder is deleted. Its records and its log are copied first to `<data folder>/records/`, where the newest 100 of each are kept: the records by their own names, a job's log as `<source file name>.<label>.videoforge.log` (`<source file name>.videoforge.log` for `main/`). The events file isn't kept there; the same events are in the queue-wide stream below.

VideoForge also appends every job's events, plus the index lane's, to one stream in its data folder: `%APPDATA%\VideoForge\logs\events.jsonl` on Windows (`$XDG_DATA_HOME/VideoForge` or `~/.local/share/VideoForge` elsewhere; `serve --data-dir` moves it). It rolls over at 10 MB to `events.jsonl.1` (three kept). The app's own log is in the same folder, one file per session (`videoforge_<YYYY-mm-dd_HH-MM-SS>.log`, the newest 50 kept).

## Reading a record

- **Completed** means: the record exists and `run.status` is `"done"`. `"invalid"` means the output was written but failed VideoForge's output check (`issues` says why). Nothing else is written as a record: a failed or canceled run leaves the previous record (if any) in place, because the output file it describes is still the one there.
- A later run to the same output **replaces** the record. The events file keeps every run.
- Paths are absolute, as they were on the machine that ran the job. An output moved or renamed after the run is not followed: treat `output.path` as where it was written, and match by name, size or your own means if it moved.
- Times are local ISO 8601 with the UTC offset (`2026-10-15T21:04:05.123+02:00`).
- The file is written atomically (a `.partial` beside it, then renamed), so a reader never sees half of one.

## Record fields

```jsonc
{
  "v": 1,                                  // schema version
  "videoforge": "0.1.0",                   // the VideoForge that wrote it
  "run": {
    "id": "3f9c2a7b1d04",                  // this run (the events carry it too)
    "status": "done",                      // "done" | "invalid"
    "started": "...", "finished": "...", "seconds": 812.4,
    "error": null,
    "node": null                           // the node (docs/configuration/nodes.md) it ran on, by name; null: the hub
  },
  "job": {
    "id": "a1b2c3d4e5f6",                  // VideoForge's job id (stable while the job is in the queue)
    "name": "Show.S01E01.mkv",             // the source file name
    "label": "dubbed",                     // the user's label for this run ("" for none)
    "rule_set": "manual",                  // the rule set whose rules planned it
    "profile": "manual",                   // the same, under its old name (kept for older readers)
    "episode": "S01E01"                    // from the source name (SxxEyy), or null
  },
  "source": { "path": "...", "name": "...", "size": 123, "modified": "..." },
  "output": { "path": "...", "name": "...", "size": 123, "modified": "...", "container": "mkv" },
  "work_dir": "...",                      // the source's work folder (<source>_tmp)
  "job_dir": "...",                       // the job's folder in it (since this field was added)
  "log": ".../videoforge.log",
  "events": ".../<output name>.videoforge.jsonl",
  "original_language": "en",               // the content's original language as the job had it

  "video": { ... },                        // see below
  "audio": [ ... ],                        // output order
  "subtitles": [ ... ],                    // output order
  "chapters": { "from": "autoqpf", "path": "...", "qpfile": "..." },
  "steps": [ ... ],
  "issues": [ ... ],
  "tools": { "x264": "x264 0.165.3222 b35605a", "mkvmerge": "mkvmerge v97.0 ...", ... }
}
```

### `video`

When VideoForge encoded the video:

```jsonc
{
  "encoded": true,
  "encode": ".../video.264", // the raw encode in the work folder
  "encode_size": 123, // its size and time, which tell it again when it is copied (null: not readable from here)
  "encode_modified": "...",
  "width": 1920,
  "height": 800, // after crop / resize
  "language": "en",
  "script": {
    "path": ".../video.vpy",
    "text": "import vapoursynth as vs\n...",
  },
  "source_filter": "ffms2", // "ffms2" | "lsmash" | "bestsource"
  "pulldown": false, // the source's pulldown flags applied (BestSource or L-SMASH)
  "crop": { "left": 0, "top": 140, "right": 0, "bottom": 140 },
  "resize": null, // or { "width", "height", "kernel", "keep_ar", "mod", "args" }
  "filters": [
    // enabled steps, in processing order
    { "category": "crop", "name": "Crop", "script": "", "enabled": true },
    { "category": "resize", "name": "Resize", "script": "", "enabled": true },
  ],
  "custom_script": false, // true: the user wrote the script body
  "field_scan": {
    // the source's field scan, or null when it had none (MediaInfo: progressive, no pulldown flags)
    "verdict": "telecine", // "progressive" | "telecine" | "shifted" | "hybrid" | "interlaced" | "unknown"
    "order": "tff", // the content's field order: "tff" | "bff" | "" (nothing to match)
    "stream_order": "tff", // what the stream says: "tff" | "bff" | "progressive" | "" (none)
    "frames": 34415,
    "fps_num": 30000,
    "fps_den": 1001,
    "moving": 19954, // frames with motion; the counts below are of these
    "combed": 7100, // combed as decoded
    "left_tff": 0, // left combed after field matching, at each order
    "left_bff": 7115,
    "fallback": 0, // frames (moving or not) left combed at `order`: the hybrid chain deinterlaces them
    "cadence": 0.99, // 3:2: the share of combed frames on 2 of every 5 positions (null: too few)
    "jitter": null, // a bob deinterlacer's frame-to-frame difference at BFF over TFF (null: not run)
    "strip": "..TTTTP...", // 1 character per `chunk` frames: . little motion, P progressive, T telecine,
    "chunk": 30, //            h partly combed after matching, I combed after matching (video)
    "stretches": [[1200, 1260, 35]], // [first, last, frames] left combed after matching (frames as decoded)
    "seconds": 156.2, // how long the scan took
    "version": 1,
    "summary": "Telecined film, top field first",
    "mismatch": false, // the stream's order isn't the content's
    "chain": "clip = core.std.SetFieldBased(clip, 2) ...", // the script lines the scan suggests ("" for none)
    "applied": true, // the job ran with the scan's fix (its Apply, or a template's Field: Auto); null: no verdict
  },
  "encoder": {
    "name": "x264", // "x264" | "x265" | "vp8" | "vp9" | "svtav1" | "svtav1hdr"
    "rate_control": "crf", // "crf" | "abr" | "2pass"
    "crf": 18.0,
    "bitrate_kbps": 10000, // the one rate_control uses counts
    "target_mb": null, // 2pass: the target size (MB) that set the bitrate (the commands carry it)
    "preset": "slower",
    "tune": "",
    "depth": 8,
    "options": { "aq-mode": "3" }, // --name value (an empty value is a bare flag)
    "extra": "", // raw arguments, as typed
  },
  "commands": ["vspipe ... | x264 ..."], // one per pass, as a shell would take them
  "encoder_summary": [
    // x264 / x265's closing statistics for the final pass ("frame I: ..."
    "x265 [info]: frame I: 19, Avg QP:23.50  kb/s: 33220.41", //  to "encoded N frames ..."), as an NFO quotes them;
    "encoded 48 frames in 15.49s (3.10 fps), 16544.34 kb/s, Avg QP:25.51", // a reused encode's are kept from
  ], // the record it replaces; null when the output held no whole block
  "hdr": {
    // the source's dynamic HDR and what the encode carried of it
    "source": {
      "dolby_vision": "7.6 FEL", // profile[.compatibility][ FEL|MEL], or null
      "dv_profile": 7,
      "dv_layers": "BL+FEL+RPU", // MediaInfo's; "BL+EL+RPU" from MediaInfo before 26.12
      "dv_el": "FEL", // null when not Dolby Vision / not read
      "hdr10plus": true,
    },
    "dolby_vision": "8.1", // the profile the encode's Dolby Vision is written as ("8.1", "5"), or null
    "fel_baked": true, // a profile 7 FEL's enhancement layer was baked into the picture
    "hdr10plus": true, // the source's HDR10+ metadata is in the encode
  },
}
```

When the job reused an existing encode:

```jsonc
{
  "encoded": false,
  "encode": "<that file>",
  "encode_size": 123,
  "encode_modified": "...",
  "language": "en",
  "original": {
    // how VideoForge made that video: the `video` of the job that encoded it, as above, and
    "encoded": true,
    "encoder_summary": ["..."],
    "...": "...",
    "source": { "path": "...", "name": "...", "size": 123, "modified": "..." }, // what it was encoded from
    "record": "...", // the record this was copied from (it may be gone since)
    "finished": "...", // when that run finished
  },
}
```

`original` is `null` when no record of that video was found, and missing in records from before the field was added. VideoForge looks in the file's own folder, the work folders beside it and on the job's source, the global work folder, the kept records, and the records of finished runs in the queue-wide events. The file must be the encode a record names, unchanged since, a copy of it by its size and time, or a record's output by its size and its name or time. Records that disagree count as none. A video reused again keeps the same `original`. Paths in it are from the machine and time of that run, so prefer `script.text` to the file at `script.path`.

### `audio[]` and `subtitles[]`

One entry per output track, in output order. `index` is the position among that kind (0-based); `track` is the position in the output file (0-based, the video is 0, then audio, then subtitles).

```jsonc
{
  "index": 0,
  "track": 1,
  "source": {
    "kind": "source", // "source": a track of the job's source; "file": an added file
    "path": "...", // the file the track was read from
    "id": 1, // its mkvmerge track id in that file (all tracks, 0-based)
    "index": 0, // its position among that file's audio (or subtitle) tracks, 0-based
    "copy": 0, // audio: 1, 2, ... = another output made from the same track
    "codec": "truehd",
    "layout": "7.1",
    "atmos": true,
    "language": "en",
    "title": "...",
    // subtitles: "format", "language", "title"
  },
  "action": "ddp", // audio: "copy", or the encode ("ddp", "dd", "atmos", "aac", "flac", "opus", ...)
  "encoder": { "label": "DDP (DEE)", "tools": ["deezy", "dee"] }, // null for a copy
  "command": "deezy encode ...", // null for a copy
  "file": ".../audio_2.ec3", // the encoded file in the work folder; null for a copy
  "codec": "eac3",
  "layout": "5.1",
  "channels": 6,
  "atmos": false,
  "bitrate_kbps": 640,
  "delay_ms": 0,
  "language": "en",
  "title": "English DDP 5.1",
  "default": true,
  "forced": false,
  "hearing_impaired": false,
  "commentary": false,
  "original": true,
  "visual_impaired": false,
}
```

Subtitle entries have `format` (`"srt"`, `"pgs"`, `"ass"`, `"tx3g"`, ...: as the output holds it, so an SRT muxed into MP4 is `"tx3g"`, and an MP4's `"tx3g"` muxed into MKV is `"srt"`; `source.format` is what it was) instead of the audio fields after `source`, and the same language, title and flags. For a track of the source, `source.id` and `source.index` are what `mkvmerge -J` and ffmpeg (`a:N` / `s:N`) call it; add 1 for a 1-based count.

### `chapters`

`from` is `"autoqpf"` (generated from the source, with the `qpfile` the encoder placed keyframes by), `"file"` (a chapter file the user gave: `path`, with the `qpfile` made from it when AutoQPF is on), `"source"` (the source's own chapters) or `null` (none).

### `steps[]` and `issues[]`

```jsonc
{
  "id": "video",
  "label": "Video (x264)",
  "status": "done",
  "seconds": 700.2,
  "exit_code": 0,
  "command": "...",
  "error": null,
}
```

`status` is `"done"`, `"reused"` (finished in an earlier run and still valid, so skipped), `"failed"`, `"cancelled"` or `"pending"`. Issues: `{ "stage": "plan" | "output", "severity": "info" | "warn" | "block", "code": "...", "message": "..." }`; `plan` issues are what the job's plan warned about, `output` issues come from checking the finished file.

### `tools`

The version line of each tool the run used, keyed by VideoForge's tool name (`vspipe`, `x264`, `x265`, `ffmpeg`, `qaac`, `opusenc`, `deezy`, `dee`, `dee_shim`, `truehdd`, `mkvmerge`, `mp4box`, `dovi_tool`, `hdr10plus_tool`); `""` when the tool printed none or wasn't there. A DeeZy encode also lists `dee_shim`, which is `""` when the encode ran without it.

## Events

Each line of a `.videoforge.jsonl` (and of the queue-wide `events.jsonl`) is one object:

```jsonc
{ "v": 1, "time": "...", "event": "step.finished", "job": "a1b2c3d4e5f6", "run": "3f9c2a7b1d04", ... }
```

| `event` | Fields |
| --- | --- |
| `run.started` | `name`, `label`, `rule_set` (also as `profile`, its old name), `source`, `output` (planned path, or null), `container`, `work_dir`, `job_dir`, `issues` (the plan's) |
| `step.started` | `step` (id), `label`, `n` (1-based), `total`, `command`. Not sent for a reused step |
| `step.finished` | `step`, `label`, `n`, `total`, `status` (`done`, `reused`, `failed`, `cancelled`), `seconds`, `exit_code`, `command`, `error` |
| `run.finished` | `status` (`done`, `invalid`, `failed`, `skipped`, `cancelled`), `output`, `error`, `seconds`, `record` (its path, or null), `issues` (the output check's); with a record, `output_size` and `encode_size` (bytes) |
| `index.started` | `name` (queue-wide stream only: the index lane, which has no output yet) |
| `index.finished` | `name`, `error` (null when it worked; `"Cancelled"` when stopped) |
| `sample.started` | `name`, `percent` (queue-wide stream only: a test encode in the index lane) |
| `sample.finished` | `name`, `error` (null when it worked; `"Cancelled"` when stopped). The result is `sample/sample.json` in the job's folder |
| `search.started` | `name`, `percent` (0: the Quick sample), `metric` (`ssimulacra2`, `ssimulacra2_p5`, `xpsnr`, `cvvdp`, `cvvdp_worst`), `target` (queue-wide stream only: a CRF search in the index lane) |
| `search.finished` | `name`, `error` (null when it worked; `"Cancelled"` when stopped). The result is `sample/search/search.json` in the job's folder |
| `optimize.started` | As `search.started`, for the settings optimizer |
| `optimize.finished` | `name`, `error` (null when it worked; `"Cancelled"` when stopped). The result is `sample/optimize/optimize.json` in the job's folder |
| `action.finished` | `action` (its name), `type` (`command`, `move`, `copy`, `webhook`), `error` (null when it worked), `output` (after a move: the new path), `seconds`; `job` is null for the queue's actions (queue-wide stream only; docs/actions.md) |

Lines are flushed one at a time, so `tail -f` (or reading new lines as they appear) follows a run live. A reader should skip events it doesn't know: new ones may be added within a version.
