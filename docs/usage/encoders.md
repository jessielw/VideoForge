# Encoders and HDR

The **Encoder** tab controls the video encoder, rate control, preset, bit depth, structured options, and additional arguments. It also shows source color and HDR information for the job.

![The Encoder tab](../assets/screenshots/encoder.png#only-light) ![The Encoder tab](../assets/screenshots/encoder-dark.png#only-dark)

## Encoder choices

| Encoder | Executable | Notes |
| --- | --- | --- |
| x264 | `x264` | H.264 / AVC |
| x265 | `x265` | H.265 / HEVC; supported Dolby Vision and HDR10+ workflows |
| VP8 | `ffmpeg` with libvpx | Intermediate IVF stream |
| VP9 | `ffmpeg` with libvpx-vp9 | Intermediate IVF stream |
| SVT-AV1 | `SvtAv1EncApp` | AV1; intermediate IVF stream |
| SVT-AV1-HDR | `SvtAv1EncApp` ([juliobbv-p's build](https://github.com/juliobbv-p/svt-av1-hdr)) | AV1 with HDR10+ and Dolby Vision; presets down to -3, tunes for film grain and still images; intermediate IVF stream |

VideoForge muxes the encoded stream into the chosen MKV or MP4 container. Encoder availability depends on the tool paths and installed builds; inspect **Settings** if an encoder is unavailable.

## Saved encoder presets

Use **Encoder preset** in a job's Encoder tab, the template editor, or New jobs to select a saved encoder configuration. The same picker is available when editing selected jobs as a batch.

The compact picker opens with **My presets** and your folders above the built-in configurations, across all encoders. Select a preset to apply its encoder and settings together. Search by name, folder, encoder, or settings across the library, or use the **Encoder** filter to narrow the results. The manager uses the same browser. Choose **Manage presets…** to open the larger editor:

1. Select a preset on the left, or choose **New from current settings**.
2. Edit its name, folder, encoder, quality, speed, and bit depth on the right. The **HDR** section below them holds the HDR10+ and Dolby Vision boxes, for x265 and SVT-AV1-HDR only, the encoders that carry them. Expand **Advanced settings** for the color settings, structured options, and extra arguments.
3. Choose **Save preset** to update the library, or **Save new preset** to create a copy of a built-in configuration. Use `/` in the folder field for nesting, such as `1080p / SDR`.

Saving does not change the current job or template. **Apply encoder settings** applies the edited configuration and closes the dialog; it does not save library changes. **Cancel** discards the open draft. Switching presets with unsaved edits offers Save, Discard, or Keep editing.

Names can repeat in different folders or under different encoders. Edit the name or folder in the manager to rename or move a preset. A new draft matching an existing name, encoder, and folder offers **Replace preset**; renaming another preset onto it is rejected. Older presets without folders appear directly under **My presets**. Use **Duplicate** to create a variation of any selected preset, including its current draft edits. **New from current settings** also copies the settings and folder open in the editor, with a blank name.

Use **Import** and **Export…** in the manager to share encoder presets as a VideoForge JSON file. Export one or several saved presets, or choose **Export current settings** to include the open configuration's unsaved edits, including built-in configurations. Files preserve encoder settings, names, and nested folders. Import previews the file and lets you choose which presets to add. A matching name in the same encoder and folder replaces your preset (one that's already the same is left alone), unless you tick **Keep both** for a numbered copy. To delete several presets, choose **Select** in the manager, tick them (a folder's box ticks everything inside it), then **Delete N** and confirm. Importing does not apply settings to jobs or templates. Files support up to 500 presets and 5 MiB.

Built-in choices are marked **rule set** (the rule set's own defaults) or **starter**. The starters, all 10-bit:

| Starter | Settings |
| --- | --- |
| x265 SDR | CRF 20, `slow`; HDR10+ and Dolby Vision off |
| x265 HDR10 / HDR10+ | CRF 18, `slow`; Dolby Vision off |
| x265 Dolby Vision | CRF 18, `slow`, `--level-idc 5.1`: the level fills the VBV that Dolby Vision requires |
| SVT-AV1 | CRF 30, preset 4 |
| SVT-AV1-HDR 10-bit, VQ | CRF 30, preset 4, `--tune 0` (visual quality) |
| SVT-AV1-HDR film grain | CRF 30, preset 4, `--tune 6` (film grain) |

A starter's name says what it is tuned for. Source color and HDR10 metadata are carried whenever **Color from the source** is on, whichever preset is picked. Save a starter as your own preset to change it.

Start New jobs with a template, then optionally select an encoder preset. This changes only the encoder settings; resize, filters, audio, subtitles, and container remain as configured by the template or job. A folder named `1080p` does not resize video, and a folder named `Dolby Vision` does not enable metadata preservation: configure those settings explicitly. **Use template settings** clears the encoder override. Selecting a different template starts with that template's encoder settings.

Templates and jobs keep copies of the applied settings. Updating or deleting a saved preset does not change them. The picker shows **Custom / modified** when the settings match no available preset. The encoder's **Speed preset** (`slow`, `slower`, etc.) is separate from these saved configurations.

## Rate control

- **CRF:** select quality and let output size vary with the source.
- **Bitrate:** select an average video bitrate.
- **Two pass:** analyze first, then encode to the selected bitrate or target size, where supported.

Two-pass target size uses **decimal MB**. VideoForge budgets for audio, subtitles, attachments, HDR metadata, and container overhead before calculating the video bitrate. The Encoder tab shows the budget for a probed job. Treat the target as a size goal; verify the completed file.

## Test encode

**Test encode** on the Encoder tab (StaxRip's compressibility check) encodes part of the video with the job's script and encoder settings: 2-second blocks spread over the whole video, one in every 40 s at 5% (1%, 2% and 10% are offered too). It shows:

- the bitrate the sample came out at,
- the whole video's size at that bitrate (the video stream, without container overhead),
- the whole encode's time at the sample's pace, and the encoder's fps,
- with **Settings → Test encode → Score its quality** on (off by default), its quality against the encoder's input.

A two-pass job is tested as one pass at its bitrate (a target size's, as its first pass works it out). HDR10+ and Dolby Vision metadata and the chapters' keyframes are left out of the sample; the source color and HDR10 go in as they do for the job.

The test encode runs in the index lane, beside the queue: it indexes the source first if it has to, and jobs waiting to be indexed wait for it. The job is locked meanwhile, but its preview opens. **Stop** (or **Stop test encode** on the Queue toolbar) cancels it. The result stays with the job until a settings change marks it out of date ("settings changed since"); running the same sample again reuses it. Its files are in the job's folder, under `sample/` (`sample.mkv` plays in any player).

**Compare** opens the sample's frames on the Video tab, against the encoder's input (see [Compare frames](video.md#compare-frames)).

### Quality score

With **Score its quality** on, a test encode ends by comparing every sample frame with the frame the encoder got, through the bundled vszip and Vship plugins, so CRF and preset tuning can go by numbers as well as by eye:

- **SSIMULACRA2**, the frames' mean, and the score 5% of the frames fall below (the worst parts). 100 is identical, 90 visually lossless, 80 very high quality, 70 high quality, 50 medium. Both clips are compared in RGB (a matrix the script doesn't state is taken as BT.709 for HD, BT.601 below), as sRGB, so an HDR encode's score is only a rough guide.
- **XPSNR** of the luma, in dB (higher is closer), averaged as ffmpeg's `xpsnr` filter does. It needs YUV with an even width and height (a 12- or 16-bit script is compared at 10 bits); an RGB script gets none.
- **CVVDP** (ColorVideoVDP), with a Vulkan GPU: the mean of the sample's 2 s blocks and the **worst block**, where 10 is identical. Each block is scored alone, so one bad scene shows even when the mean is high (a last block under 1 s is left out). It models a viewer in front of a screen and follows the frames over time, so it also sees flicker. HDR10 and HLG video is judged as on an HDR screen, which makes it the score to go by for HDR. BT.2020 video whose script doesn't say if it's PQ, HLG or SDR gets none.

**Settings → Test encode → Judge CVVDP on** says which screen it looks at. The CRF search and the settings optimizer use it too:

- **A monitor, close up** (the default): 24 inches at Full HD, or 30 inches at 4K for larger video, from twice the screen's height.
- **A 65-inch TV**, from 2 m in a dim room.

The same encode scores higher on the TV, because you sit further away: in our tests 0.05 to 0.2, and more the lower the score. So 9.9 on the TV is about 9.8 on the monitor, and the same target gives a smaller video. Results say **(on a TV)** when they used it, and switching scores the encodes again without encoding.

The TV is the one EncodeOptimizer uses, so a target means about the same in both programs. Full-frame video scored within 0.03 of it. With black bars, EncodeOptimizer scores up to 0.05 higher, because it counts the bars as perfect picture. VideoForge leaves them out.

CVVDP needs a GPU with a Vulkan driver, and memory on it: about 3 GB for a 3840x1608 video at 24 fps, more for a larger picture or a higher frame rate. Intel, AMD and NVIDIA GPUs should all work, integrated ones too, but only NVIDIA has been tested. VideoForge scores the blocks in one to three processes, as many as make your GPU faster, which it finds out the first time it scores a sample; each needs that memory. On a GPU that is the slow part, SSIMULACRA2 is measured meanwhile. With more than one GPU, VideoForge times each and uses the fastest; **Settings → Test encode → Measure CVVDP on** picks another. Without a GPU it isn't measured or offered. When it fails, the test encode shows why and keeps the other scores, and the next run tries again. VideoForge looks for the GPU once, so restart it after installing a driver.

CVVDP can also run on the CPU, through a software Vulkan driver such as Mesa's llvmpipe. The scores are the same, but it's very slow: in our test, 2 fps at 1920x1080 against 72 on an RTX 4080 SUPER, so a 2% sample of a two-hour film would take about 30 minutes to score and a Quick one about 7, and a CRF search does that for every try. VideoForge doesn't include such a driver and never uses one by itself. When one is installed, it's in the same list.

It decodes both clips once more, so the test encode takes longer (SSIMULACRA2 is the slow part). The score is kept with the sample (`sample/sample.quality.json`) and reused while the encode is; with the setting off, nothing is measured or shown.

## CRF search

**CRF search**, under the test encode, finds the highest CRF whose quality still reaches a target: pick **SSIMULACRA2** (the frames' mean), **SSIMULACRA2, worst 5%**, **XPSNR** or, with a GPU for it, **CVVDP** or **CVVDP, worst block**, the score to reach and how much of the video to sample, then **Search**. **Quick**, the default, takes 18 scenes of 2 s spread over the video, however long it is; the percents take more of a long one. It needs the encoder's rate control at CRF. Every target can be changed, and the browser remembers the last one you set for each score. CVVDP's 9.6, and 9.55 for its worst block, are only starting points, from one HDR clip: compare a few test encodes by eye to see which score is good enough for you.

Each try is a test encode at one CRF with its [quality score](#quality-score) (whatever Settings says). The first is the job's CRF. With a CVVDP target, SSIMULACRA2 is measured on every third frame, which takes a third of the time for nearly the same score, and XPSNR is left out; with another target, CVVDP is left out. A try that reaches the target is followed by one 4 CRF higher (6 for VP8, VP9 and SVT-AV1), one that falls short by one lower, until a pass and a failure above it bracket the answer; then the next try is where a straight line between their scores meets the target. It stops when they are half a CRF apart (one for VP8 and VP9, which take whole ones), at either end of the encoder's range, or after 8 tries. The answer is the highest CRF that passed.

A search for CVVDP can ask for other scores too: **SSIMULACRA2 at least** (on, at 70) and **worst block at least** (off). A try then has to reach all of them. The worst block is usually well below the mean (0.3 in our test film), so a minimum close to the target makes the hardest scene decide the CRF of the whole video.

Few scenes may miss the hardest ones, so the search then encodes the CRF it found once more, on other scenes: half as many again as a Quick sample has (27), or as many as the sample has for a percent. If it falls short there, a lower CRF is checked, up to three checks in all. The card says whether the CRF held. A video too short to have other scenes isn't checked.

**Fine-tune** sets how many scenes Quick takes (6 to 60, 18 by default) and turns that check off. Fewer scenes are faster, but the CRF found is less sure. The settings optimizer uses both too, and the browser remembers them.

Each try shows as it ends: its CRF, bitrate, the whole video's size at that bitrate, and its scores. **Use CRF N** sets the job's CRF to the answer; the result stays current after that, and shows "settings changed since" once the script or another encoder setting changes. The search runs in the index lane like the test encode (**Stop** cancels it, keeping the tries so far). The tries are kept in `sample/search/crf-<n>/`, so searching again, for another target too, reuses each CRF already encoded at the same settings.

When that size is larger than the source's own video, the card warns you. It can happen with a high target, since the encoder then spends bits on copying the source's grain and artifacts. A lower target makes the video smaller. The settings optimizer and the test encode warn about it too, when the source says how large its video is.

The size is the sample's bitrate over the whole video. In our test film a Quick sample's was up to 20% off a 2% sample's, so take it as a rough guide.

A short sample scores differently from the whole video, and the scores compare with the encoder's input, not the source, so treat the CRF found as a starting point and check the encode by eye ([Compare](video.md#compare-frames)).

## Settings optimizer

**Settings optimizer**, under the CRF search, looks for x264 or x265 settings that give a smaller video at the same score. It uses the CRF search card's target and sample. Pick how far to look, then select **Optimize**:

|                          | Quick (default) | Deep            |
| ------------------------ | --------------- | --------------- |
| Encodes at most          | 24              | 48              |
| Scenes in a Quick sample | 18              | 30              |
| Keep grain               | Off             | lose at most 5% |

Deep takes about three times as long. Every value can be changed under **Fine-tune**; the card then says **Custom**. A run does this:

1. It runs the [CRF search](#crf-search) with the job's settings.
2. It changes one setting and encodes the sample once. From the search's tries it knows how much bitrate a score is worth, so it compares what this and the best settings so far need to reach the target. A change that saves bits only by looking worse gains nothing. One that saves 1% or more is kept, and the next one builds on it.
3. With **Combinations to try** above 0, it goes back to the changes that came close: two of them together, or one again when a later change was kept after it. It starts with the most promising and stops after four in a row that don't help.
4. It runs a CRF search with the settings it ended with, then compares the two sizes at the target. When the video is long enough, that's on scenes no try used.

If the saving is under 1% there, or the target isn't reached, it says to keep your settings. Otherwise **Use these settings** puts them and their CRF on the job.

Expect a few percent. In four test videos, at 1080p and CVVDP 9.6, Quick saved 2.1% and 4.2% (animation, x264) and 2.5% and 6.2% (film, x265) on scenes it hadn't used. With [Keep grain](#keep-grain), which lets it try `psy-rd` too, the 6.2% became 9.8% and the picture stayed as grainy. The settings it picks can encode slower; the card shows each try's time.

It tries `bframes`, `aq-mode`, `aq-strength`, `qcomp`, `mbtree` (x264) or `cutree` (x265), and `rc-lookahead`, in that order, so a run with few encodes may not get to the last ones. For B-frames it first allows many, then counts how many the encoder used in a row: the limit is the first length, after the most common one, that under 5% of the frames use. It sets `b-adapt 2` with them. `rc-lookahead` goes to 40 at most, because the sample's scenes are only 48 frames long and can't show what a longer one does. The preset never changes, and a setting in the extra arguments is left alone.

**Fine-tune** changes what a run does, and the browser remembers it:

- **Encodes at most**: 8 to 120, 24 by default, the CRF searches' included.
- **Keep a change that saves**: 0.25 to 10%, 1% by default. The whole result has to save that much too. Below 1%, a difference between two encodes may be chance.
- **Be sure the result saves**: Off, 80%, 90% or 95%, Off by default. See [below](#what-it-saves-at-least).
- **Combinations to try**: 0 to 20, 0 by default. In our tests they added nothing that held on other scenes, so both modes leave them off.
- **Keep grain**: Off, or lose at most 2 to 20%. See [below](#keep-grain).
- **Settings to try**: one tick each.

`psy-rd`, `deblock` and x265's `psy-rdoq` start unticked in Quick. They keep grain and sharpness, which scores often count as error, so without [Keep grain](#keep-grain) the optimizer tends to turn them down. Then compare the picture by eye before you use the result.

The job's **Optimizer** tab lists every encode of the run as it ends, the CRF searches' and checks' too: its scores, bitrate, size next to the source's, encode time, and why a change was kept or not. It can show the smallest ones that reach the target first. **Use** puts an encode's settings and CRF on the job. Only the ones marked **holds on other scenes** were checked there, so test the others before you trust them. **Show every try** on the card opens the tab. The tab is based on umbrarum's.

It runs in the index lane like the search, but lets other jobs there go first: after the try under way it waits for them, then goes on where it was. **Stop** keeps the tries, which are in `sample/optimize/`, and the next run reuses them.

### What it saves at least

A sample is a few scenes of the video, and a change can look good because of one or two of them. So the optimizer compares the two encodes 1000 times, each time on a random mix of the same scenes, with some counted twice and others left out. "4.2% smaller, at least 2.9%" means that 90% of the mixes saved 2.9% or more. When fewer than 90% saved anything, the card says it could be chance. That covers which scenes were picked, not everything that can differ in the whole video.

A change that could be chance is still kept while the optimizer looks, and the result still offered: it's more likely to save than not. On one of our test films, leaving such changes out lost a real saving of about 2%. With **Be sure the result saves** on, a result that fails this is dropped and the card says to keep your settings. The percent you pick is then also the one "at least" uses. More scenes make it surer.

### Keep grain

With **Keep grain** on, the optimizer also measures how grainy the picture still looks, and doesn't keep a change that leaves too little of the grain your own settings leave. It looks at parts of the picture that are flat and still, where what changes from one frame to the next is grain. `psy-rd`, `deblock` and `psy-rdoq` are tried too, since it can now tell when they cost grain.

The card shows the grain of each change and of the result next to your settings': 96% means 4% less. New noise counts as grain too, so this says how grainy the picture looks, not whether it's the source's own grain. Too few flat and still scenes, or a source without grain, can't be measured. The card says so, and those settings aren't tried.

The measure is ported from EncodeOptimizer by umbrarum.

## Options and extra arguments

The color settings, the options, and the extra arguments are in **Advanced settings**, which starts closed. The browser remembers whether it's open; the job's Encoder tab, the preset manager, the template editor, and the Queue's batch panel share that choice. Closed, its title counts what in it differs from VideoForge's defaults: each option, the extra arguments, **Color from the source** turned off, and **Override the source's color** turned on, as in **Advanced settings (3)**. It counts warnings apart, such as an option the encoder's help doesn't list.

Structured options and extra arguments are applied after generated defaults. Their color flags are the exception: the source's color wins over them unless **Override the source's color** is on (see [HDR10 and color](#hdr10-and-color)). Inspect the generated command when using advanced flags.

The option name field suggests the names the configured encoder lists in its own help (x264 and x265 `--fullhelp`, SvtAv1EncApp `--help`, ffmpeg's libvpx and codec options) and shows what each one does. A name the encoder doesn't list, in the options or the extra arguments, shows a warning with the nearest listed name, and the job gets an `video.option_unknown` warning before it runs. It is a warning only: some builds take options their help leaves out. Short flags (`-p`) aren't checked.

To add several options at once, paste a command line such as `--ref 4 --bframes 8 --no-sao` into the new option's name field and press Enter: each option becomes a row (`--name=value` works too), and an option already in the list takes the new value in place. Short flags and values with no option before them aren't added; the field names them, for **Extra arguments**.

Values with spaces use double quotes:

```text
--stats "D:\Encode Work\video.stats"
```

Backslashes remain literal except before a double quote. Use `\"` for a literal quote and double trailing backslashes before a closing quote. Apostrophes and shell operators are literal. This argument syntax is shared by encoder, audio, and mux extras on Windows and Linux; these fields do not run a shell.

## HDR10 and color

VideoForge reads source color information and supplies encoder flags because the VapourSynth Y4M pipe does not carry that information. It also supplies container color tags for IVF-based encoders. Source tags do not replace the need for correct color processing in a custom script.

The source's values win over the same flags in the options and extra arguments, as StaxRip's **Import VUI metadata** does: a `--colorprim bt709` in a preset is left out of the command for a BT.2020 source, so the encode isn't mislabeled (a BT.2020 picture tagged BT.709 plays oversaturated). A flag for a value the source doesn't have still applies, and the chroma location is always the options'. The job notes a flag it left out (`video.color_source`).

For x265, an HDR10 source's `--hdr10` wins the same way: a preset written for SDR sources with `--no-hdr10` doesn't turn the HDR10 signalling off on an HDR10 source, because the job's `--hdr10` / `--no-hdr10` are left out of the command. On an SDR source the preset's `--no-hdr10` stays. `--hdr10-opt` is tuning, not metadata, so it stays the preset's choice.

Turn on **Override the source's color** (under **Color from the source**) when the source's tags are wrong, or the script converts the color: the options' and extra arguments' flags then win (`--no-hdr10` included), and the job notes them (`video.color_override`). Unticking **Color from the source** leaves the source's tags out altogether. A UHD source with no color description, and no flags in the options to fill it in, gets a note too (`video.color_untagged`).

## HDR10+ and Dolby Vision

Supported metadata preservation uses **x265** or **SVT-AV1-HDR** with the relevant option enabled:

| Source | Supported treatment |
| --- | --- |
| HDR10+ | Extract metadata with `hdr10plus_tool` and pass it to the encoder |
| Dolby Vision profile 8.1 | Carry as profile 8.1 (10.1 in AV1) |
| Dolby Vision profile 7 MEL | Convert to profile 8.1 (10.1 in AV1) |
| Dolby Vision profile 7 FEL | Bake the enhancement layer into the picture and carry profile 8.1 metadata (10.1 in AV1); HDR10+ is left out |
| Dolby Vision profile 5 | Carry as profile 5 (10.0 in AV1) |
| Dolby Vision profile 8.4 (HLG) | Not supported for Dolby Vision preservation |

Dolby Vision requires a **10-bit encode**, and profile 8.1 an HDR10 mastering display. x265 also needs VBV values: set `--vbv-maxrate` and `--vbv-bufsize`, or use a supported `--level-idc` to fill the missing values. SVT-AV1-HDR needs none.

The two boxes are in the Encoder tab's **HDR** section, after **Bit depth**. On a job, the section shows once the source is read and has HDR10+ or Dolby Vision; with another encoder, it says what the encode loses. The preset manager, the template editor, and the batch panel show it for x265 and SVT-AV1-HDR. With **Color from the source** on, a note under **Bit depth** asks for 10-bit when an HDR source is set to 8-bit. The job also gets a warning (`hdr.depth`) and shows **Ready with warnings**. An HDR10+ or Dolby Vision source at 8-bit is blocked instead.

SVT-AV1-HDR writes HDR10+ and the Dolby Vision RPU into the AV1 stream with `--hdr10plus-json` and `--dolby-vision-rpu`. A build without its HDR libraries leaves those flags out of its `--help`, and the job is blocked (`hdr.svt_build`). An MP4 gets the Dolby Vision profile from MP4Box's `:dvp=10.1` (or `10.0`), and mkvmerge finds it in the stream. An x265 encode's profile 8.1 gets `:dvp=8.1` in an MP4 too: MP4Box finds it in the stream but would otherwise signal it as 8.6 (UHD Blu-ray compatible). MediaInfo can't see HDR10+ in AV1, so the validate step counts the HDR10+ and RPU metadata on each frame of the encode instead. A profile 5 encode is tagged as unspecified color with full range, the same as x265 writes for it, because its base layer isn't BT.2020 PQ. FEL processing uses FFMS2 or L-SMASH. MediaInfo 26.12 and newer (bundled with pymediainfo 8) reads whether a profile 7 source's enhancement layer is FEL or MEL from its RPU. With an older MediaInfo library, VideoForge reads it from a second of the RPU with dovi_tool. A UHD Blu-ray's `.m2ts` keeps its enhancement layer in a second video track that MediaInfo reports as plain HDR10; VideoForge reads that track's RPU (dovi_tool is needed for this) and takes the RPU and the enhancement layer from it. A FEL source's HDR10+ is left out of the encode: it was measured on the base layer, so its values don't fit the picture with the enhancement layer baked in, which can be brighter. The Dolby Vision RPU and the HDR10 values describe the baked picture. Crop and resize adjust the RPU's active-area information, and auto crop reads it (see [Crop and resize](video.md#crop-and-resize)).

Changes to frame count or frame rate can make dynamic metadata incompatible with the output. Resolve the job's HDR planning issues before starting. Selecting another encoder does not preserve Dolby Vision metadata; review the warning and intended base-layer output in the editor.
