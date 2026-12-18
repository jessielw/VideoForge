# Custom commands

VideoForge builds every tool's command for you. When you need something its settings don't offer, you can write your own audio encoders with macros, or edit a job's audio commands before it runs.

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
| **Command** | The command, with macros. **Pipe into a second command** sends the first command's output into a second one, the way ffmpeg feeds qaac. |
| **Options** | Settings shown in each track's **Settings**, filled in as `%opt:<key>%`. With choices they're a pick list; without, any text. |

The preview under the form shows the commands for a sample 7.1 TrueHD track as you type, along with anything that keeps the encoder from being saved.

### Example: 24-bit FLAC

```text
%ffmpeg% -i %source% -map 0:a:%track% %filters% -c:a flac -sample_fmt s32 -compression_level %opt:level% %output%
```

Add an option with the key `level`, the default `8`, and the choices `5, 8, 12`.

### Writing commands

- Words are split like the **Extra arguments** fields: double quotes group a word with spaces, and a macro's value is always one word, even a path with spaces in it.
- `%%` is a literal `%`.
- `%filters%` must be a word of its own. It becomes `-af` and the filter chain, or nothing when there is no filter.
- A command must write `%output%`, the file the job muxes.
- The mux applies the source track's delay, as it does for the built-in ffmpeg encoders.

### Macros

| Macro | Value |
| --- | --- |
| `%ffmpeg%`, `%qaac%`, `%opusenc%`, `%deezy%` | The tool set in **Settings → Tools** |
| `%source%` | The file the track is read from: the source, or an added audio file |
| `%track%` | The track's audio index in that file, as in ffmpeg's `0:a:N` |
| `%output%` | The file the encode must write |
| `%temp_dir%` | The job's folder, for any other file the encode needs |
| `%channels%` | The output's channel count, such as `6` |
| `%layout%` | The output's layout as ffmpeg names it, such as `5.1` or `stereo` |
| `%bitrate%` | The track's bitrate in kb/s, empty when none is set |
| `%sample_rate%` | The source track's sample rate in Hz, empty when unknown |
| `%bit_depth%` | The source track's bit depth, empty when unknown or lossy |
| `%language%` | The output track's language, such as `en` |
| `%delay_ms%` | The source track's delay relative to video. Use it only to bake the delay into the audio, and the mux still applies it. |
| `%filters%` | `-af` and the encode's filters (the output layout, then normalizing), or nothing |
| `%af%` | The same filters as one word, without `-af` |
| `%opt:<key>%` | The value of the encoder's option `<key>` |

### Programs other than the tools

Each command must start with one of the tool macros. VideoForge's web page may be open to others on your network, so by default nobody can make the server run a program of their choosing. To allow any program, set the same switch that allows [command actions](../actions.md) in `videoforge.toml`:

```toml
[actions]
commands = true
```

A saved encoder that breaks this rule, for example after the switch is turned off, stays in the list marked **Not offered**, and a job that uses it is blocked until you choose another encoder.

### Deleting or changing an encoder

Saving or deleting an encoder plans the queue's jobs again. A job that uses a deleted encoder is blocked until you choose another one. Custom encoders are part of a [configuration backup](../configuration/storage.md#full-configuration-backup).

## Edit a job's commands

A job's **Encoder** and **Output** tabs list every command the job runs. You can edit the audio steps' commands before the job runs, for example to add an ffmpeg option for one job only.

1. Open the job and go to the **Encoder** tab.
2. Choose **Edit** on an audio step. A step that pipes one program into another has one box per command.
3. Change the command and choose **Save**. The step is marked **Edited**, and **VideoForge's command** shows what it replaced.

The job runs your command until a setting changes the command VideoForge makes for that step. For example, a different bitrate, encoder option, layout, tool path or job label all change it. VideoForge then uses its own command again, and the job shows **Your edit to … was reset**. The job log notes it too, if it happens at the start of a run. Make your edits last, once the job's settings are final. Changes that don't touch the step's command, such as the output name, keep your edit.

- **Reset to VideoForge's** drops your edit.
- The program each command runs can't change, unless `videoforge.toml` has `[actions] commands = true` (see [above](#programs-other-than-the-tools)).
- The command must still write the step's file. If it no longer names that file, saving warns you, and the step fails at run time if the file isn't written.
- An encode that normalizes by peak or loudness can't be edited: its command is completed only after its measure step has run.
- Only audio steps can be edited for now.
