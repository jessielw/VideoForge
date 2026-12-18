# Custom commands

VideoForge builds every tool's command for you. When you need something its settings don't offer, you can write your own audio encoders with macros, or edit a job's encode and mux commands before it runs.

## Custom audio encoders

Open **Settings → Presets → Custom audio encoders** and choose **Add encoder**. A custom encoder is offered beside the built-in ones wherever you pick an audio encoder: a job's tracks, templates, and audio presets.

| Field | What it does |
| --- | --- |
| **Name** | Shown in the encoder lists. |
| **Id** | Made from the name. Jobs, templates, and presets refer to the encoder by it, so it can't change once saved. |
| **Makes** | The codec of the file it writes. The mux and the output name use it. |
| **File extension** | Of the file it writes, such as `.flac`. |
| **Channel layouts it makes** | The layouts a track can be set to. The default is the source's layout, or the largest one below it. |
| **Takes a bitrate** | Gives the track a **Bitrate** field with this default and range, filled in as `%bitrate%`. Leave it off for a lossless encoder or one with its own quality setting. |
| **Offers Normalize** | Adds the built-in **Normalize** choices (peak, EBU R128 loudness, dynamic). Their filter goes into `%filters%`, and peak and loudness measure the track first, as with the built-in encoders. |
| **Filter** | Optional. An ffmpeg filter added last to `%filters%`, after the output layout and Normalize, such as a dither to 16-bit. It can use macros. |
| **Command** | The command, with macros. **Pipe into a second command** sends the first command's output into a second one, the way ffmpeg feeds qaac. |
| **Options** | Settings shown in each track's **Settings**, filled in as `%opt:<key>%`. With choices they're a pick list; without, any text. |

The preview under the form shows the commands for a sample 7.1 TrueHD track as you type, along with anything that keeps the encoder from being saved.

### Example: 24-bit FLAC

```text
%ffmpeg% -i %source% -map 0:a:%track% %filters% -c:a flac -sample_fmt s32 -compression_level %opt:level% %output%
```

Add an option with the key `level`, the default `8`, and the choices `5, 8, 12`.

### Example: 16-bit FLAC with your own dither

This does what a typical "convert to 16-bit FLAC" script does: ffmpeg dithers to 16-bit, and the reference `flac` encoder from your tools folder encodes and verifies it. Name it **FLAC 16 (DTS)**, make **flac** `.flac`, and set:

- **Filter**: `aresample=48000:osf=s16:filter_size=32:dither_method=triangular_hp`
- **Command**: `%ffmpeg% -hide_banner -v error -i %source% -map 0:a:%track% %filters% -c:a pcm_s16le -f wav -`
- **Pipe into a second command**: `%tools_dir%\flac\flac.exe -8 -e -f --verify -j 0 --ignore-chunk-sizes -o %output% -`

`--ignore-chunk-sizes` is needed because a WAV piped from ffmpeg can't state its length.

For sources that should keep their sample rate (TrueHD, FLAC, LPCM), make a second encoder with the filter `aresample=osf=s16:dither_method=improved_e_weighted`, and a third with `-p` added to flac's command for stereo. A [template](templates.md) with audio rules then picks one per track: **DTS (any)** to the first, **Lossless (any)** with at most 2.0 channels to the third, and **Lossless (any)** to the second. Each track takes the first rule it matches, so DTS-HD MA, which is lossless too, takes the DTS rule. Template rules can't test a track's bit depth, so a FLAC track that is already 16-bit is converted again rather than skipped; set that track to **Copy** in the job.

### Writing commands

- Words are split like the **Extra arguments** fields: double quotes group a word with spaces, and a macro's value is always one word, even a path with spaces in it.
- `%%` is a literal `%`.
- `%filters%` must be a word of its own. It becomes `-af` and the filter chain, or nothing when there is no filter.
- A command must write `%output%`, the file the job muxes.
- The mux applies the source track's delay, as it does for the built-in ffmpeg encoders.

### Macros

**All macros ↗**, beside **Add encoder**, opens this list in a tab of its own, with each tool's and folder's path on this server.

| Macro | Value |
| --- | --- |
| `%ffmpeg%`, `%qaac%`, `%opusenc%`, `%deezy%` | The tool set in **Settings → Tools** |
| `%source%` | The file the track is read from: the source, or an added audio file |
| `%track%` | The track's audio index in that file, as in ffmpeg's `0:a:N` |
| `%source_dir%`, `%source_name%` | That file's folder, and its name without the extension |
| `%output%` | The file the encode must write |
| `%output_name%` | That file's name without the extension |
| `%temp_dir%` | The job's folder, for any other file the encode needs |
| `%tools_dir%` | The folder for your own tools: `tools` in VideoForge's folder, `/tools` in Docker |
| `%app_dir%` | VideoForge's own folder |
| `%channels%` | The output's channel count, such as `6` |
| `%layout%` | The output's layout as ffmpeg names it, such as `5.1` or `stereo` |
| `%bitrate%` | The track's bitrate in kb/s, empty when none is set |
| `%sample_rate%` | The source track's sample rate in Hz, empty when unknown |
| `%bit_depth%` | The source track's bit depth, empty when unknown or lossy |
| `%language%` | The output track's language, such as `en` |
| `%delay_ms%` | The source track's delay relative to video. Use it only to bake the delay into the audio, and the mux still applies it. |
| `%filters%` | `-af` and the encode's filters (the output layout, normalizing, then the encoder's **Filter**), or nothing |
| `%af%` | The same filters as one word, without `-af` |
| `%opt:<key>%` | The value of the encoder's option `<key>` |

### Your own programs

Put a program of your own in the tools folder (`tools` beside VideoForge, or `/tools` in Docker, mounted from `./tools`) and start the command with it:

```text
%tools_dir%\flac\flac.exe -8 -o %output% -
```

A program in the tools folder runs without any switch, since nobody can put a file there from the web page. Its path can't hold another macro, and one that leads out of the folder (`..`) is refused.

### Programs other than the tools

Each command must start with one of the tool macros or a program in `%tools_dir%`. VideoForge's web page may be open to others on your network, so by default nobody can make the server run a program of their choosing. To allow any program, set the same switch that allows [command actions](../actions.md) in `videoforge.toml`:

```toml
[actions]
commands = true
```

A saved encoder that breaks this rule, for example after the switch is turned off, stays in the list marked **Not offered**, and a job that uses it is blocked until you choose another encoder.

### Deleting or changing an encoder

Saving or deleting an encoder plans the queue's jobs again. A job that uses a deleted encoder is blocked until you choose another one. Custom encoders are part of a [configuration backup](../configuration/storage.md#full-configuration-backup).

## Edit a job's commands

A job's **Commands** tab lists every command the job runs, in order, in full. You can edit the audio and video encodes' commands and the mux's before the job runs, for example to add an ffmpeg or x265 option for one job only.

1. Open the job and go to the **Commands** tab.
2. Choose **Edit** on the step. A step that pipes one program into another has one box per command.
3. Change the command and choose **Save**. The step is marked **Edited**, and **VideoForge's command** shows what it replaced.

The job runs your command until a setting changes the command VideoForge makes for that step. For example, a different bitrate, CRF, encoder option, layout, tool path or job label all change it. VideoForge then uses its own command again, and the job shows **Your edit to … was reset** on its Commands tab, with a dot on the tab. The job log notes it too, if it happens at the start of a run. Make your edits last, once the job's settings are final. Changes that don't touch the step's command, such as the output name, keep your edit.

- **Reset to VideoForge's** drops your edit.
- The program each command runs can't change, unless `videoforge.toml` has `[actions] commands = true` (see [above](#programs-other-than-the-tools)).
- The command must still write the step's file. If it no longer names that file, saving warns you, and the step fails at run time if the file isn't written.
- An encode that normalizes by peak or loudness can't be edited: its command is completed only after its measure step has run.
- The mux of a job that encodes video can't be edited: its command is completed after the encode, with the script's frame rate. A remux's mux can.
- A video encode that bakes a Dolby Vision FEL can't be edited: its colour comes from the RPU, read when its turn comes.
- Test encodes and CRF search samples make their own commands: an edit doesn't reach them.
- The other steps (indexing, the script's frame count, chapters) can't be edited: they run inside VideoForge or only feed it.
- A rule set can refuse edits. Its jobs' steps then show why, and an edit made earlier is reset.
