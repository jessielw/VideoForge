# Templates

A template saves a job setup without its source file. It can include video processing, encoder settings, container, AutoQPF, crop and field policy, and optional audio and subtitle selections.

![The Templates page](../assets/screenshots/templates.png#only-light) ![The Templates page](../assets/screenshots/templates-dark.png#only-dark)

Template drafts survive navigation and refresh in the same browser tab. Leaving an edited template, switching rule sets, or starting another template offers **Save**, **Discard**, or **Stay**.

On a window narrower than 640 CSS pixels, the list and the editor take turns. Opening a template shows its editor, and **All templates** goes back to the list. Leaving an edited template this way also offers **Save**, **Discard**, or **Stay**.

## Create and apply

1. Configure a test job and check its output.
2. Save its setup as a template, or create one on **Templates**.
3. Choose whether the template should set audio and subtitle selections.
4. Star a template to make it the default for new jobs.
5. Apply it when adding jobs, or to selected jobs in the queue.

Applying a template copies settings into each job. Verify one episode from a batch before running the rest, especially when the sources differ in resolution, languages, or channel layouts.

Set **Work subfolder** in the template's **Output** card to put new jobs under an extra folder inside the active profile's work folder. Leave it blank to use the profile folder directly. This setting takes effect when the [global work folder](../configuration/storage.md#global-work-folder) is set. Jobs already in the queue keep their work locations when you apply a template to them.

## Folders

Put a template in a folder with the box before its name: `Group / 1080p` puts `Film` in `1080p` inside `Group` (use `/` for nested folders; leave it empty for none). The template list shows the folders as a tree you can fold, the New jobs picker groups them, and moving a template is editing its folder and saving. The folder is part of the template's name (`Group / 1080p / Film`), so a starred default, an export, or an import keeps it.

Use **Encoder preset** to choose a saved compression configuration while editing a template, or override just the encoder in New jobs. Presets are organized under each encoder with optional nested folders; see [saved encoder presets](encoders.md#saved-encoder-presets). Templates store a copy of the selected settings, so later preset edits do not alter saved templates or queued jobs.

## Delete several templates

Choose **Select** at the top of the template list, tick the templates to delete (a folder's box ticks everything inside it), then **Delete N** and confirm. Built-in defaults can't be deleted. **Done** leaves select mode without deleting anything.

## Share templates

1. On **Templates**, open a setup and choose **Export current template**. This includes any unsaved edits, and also works for a rule set's built-in defaults. To share several saved templates, choose **Export…**, check the ones to include, and click **Export N selected**. All are selected initially; use **Clear selection** to start with none or **Select all** to bundle everything.
2. Share the downloaded `.videoforge.json` file with your group.
3. The recipient chooses **Import**, selects the file, and reviews the templates and included scripts.
4. Select the templates to keep and click **Import**. They appear in the template list, ready to edit, star, or apply to jobs.

A template with the same name (folder included) replaces yours, so importing an updated pack again adds nothing new; one that's already the same is left alone. The preview marks each one (**replaces yours**, **already the same**) and counts them. Tick **Keep both** to add a numbered copy instead, such as `Group setup (2)`. A replaced template keeps its name, so a starred default still points to it; current editor drafts and default selections stay as they are. Files are checked in full before any templates are saved. Unsupported versions or settings are rejected rather than silently dropped. A file can contain up to 500 templates and be up to 5 MiB.

The file includes video processing and scripts, crop and field policy, encoder settings, audio and subtitle rules, container settings, and AutoQPF. Encoder and audio settings are embedded, so recipients do not need the sender's saved presets. Source media, external files, installed tools/plugins, rule set packages, and application settings are not bundled. Paths typed into scripts or extra arguments remain as typed and may need adjusting on the recipient's computer.

Review scripts from shared templates before using them: they contain Python that runs during video processing. The import preview displays custom bodies and filter scripts, including disabled filters. Import itself does not execute them. Recipients still need compatible tools, plugins, and rule sets.

Exports use a versioned JSON envelope with `format: "videoforge.templates"`, `version: 1`, and a `templates` array of `{ "name": "…", "data": { … } }` entries. One template and a group bundle use the same format.

## Crop policy

| Policy | Behavior                                                    |
| ------ | ----------------------------------------------------------- |
| Keep   | Retain each job's current crop                              |
| Fixed  | Apply the template's crop to every job                      |
| Auto   | Detect crop separately for each source after it can be read |

Choose Auto for sources whose borders vary. Fixed crop assumes the same border dimensions on every source. A job using an existing encode has no video to crop.

## Field policy

| Policy | Behavior |
| --- | --- |
| As in the filters | Every job gets the template's Field filters (IVTC, a deinterlacer), if any |
| Scan per job | Each source's [field scan](fields.md#field-scan) sets the job's Field filter |

Choose **Scan per job** for a batch whose sources differ: a season with telecined and interlaced episodes, or a DVD set with soft and hard telecine. Each job gets the chain its own scan suggests, the same as the scan's **Apply**: IVTC, VFM alone, IVTC with QTGMC on the frames left combed, Bwdif, or no Field filter. A source with pulldown flags also gets **Apply pulldown**, and moves from FFMS2 to BestSource. The template's own Field filters are left out.

A source that MediaInfo reports as interlaced or with pulldown flags goes into the index lane when it's added, even with auto index off, because the scan needs the index. The job is blocked until the scan is done ("Field: Auto waits for the source's field scan"), then the scan's chain goes in and the job's log says what was set. A source scanned before gets its chain at once. A progressive source isn't scanned and gets no Field filter. When the scan can't decide (too little motion), the job gets no Field filter, and the usual interlaced warning stays.

Choosing a Field filter by hand while the job waits wins over the scan. If the scan fails, the job stays blocked: **Scan fields** in the Video tab's Scan section runs it again, or choose a Field filter by hand. A job using an existing encode isn't scanned. The [job record](../job-record.md) keeps the scan's report and whether the job ran with its chain.

## Audio by position

Each primary or extra audio output has an **Audio preset** picker for reusable encoder, channels, bitrate, encoder options, and an optional custom track title. Presets without a custom title keep the output's title. Flags and the slot's or rule's matching settings stay as they are; see [audio presets](tracks.md#audio-presets).

Slot 1 applies to the first source audio track, slot 2 to the second, and so on. You can create several outputs from a slot. Slots beyond the source's tracks are ignored; choose what to do with tracks beyond the template's slots.

Use position matching only when the source track order is consistent across the batch.

## Audio by rules

Rules can match language, original language, codec, channels, commentary, and audio description. **The first matching rule wins for each track.** Put specific rules before broad ones, and choose whether unmatched tracks should be kept or excluded.

A rule's languages are picked from a list: type part of a name or a tag to filter it, then Enter or a click to add one. A tag the list doesn't have (`pt-PT`) can be typed in full. A base language matches its regions too (`en` matches `en-US`); a region matches only itself (`es-419`). No language = any.

Template audio settings are fitted to the actual source. For example, an Atmos choice on a source without suitable TrueHD Atmos becomes plain DDP; unsupported layouts and bitrates fall back to compatible values. Manual choices in the job editor remain strict and can block an impossible encode.

## Subtitle rules

Subtitle rules match language, format, forced, SDH, and commentary traits. They cover source tracks and added subtitle files. As with audio, the first matching rule wins.

**Name untitled tracks** titles every kept track that ends up without a title (none from its rule, none in the source) from its language and flags: `English`, `English (Forced)`, `English (SDH)`. A track with a title keeps it.

**Order** sets how the kept tracks are ordered. **By rule** (the default) lists them in rule order, then source order. **By language** and **By title** sort them like the track editor's [Sort](tracks.md#sort-subtitles): the languages in **Settings → Jobs → Subtitle sort** first, then the rest A–Z, whichever rule kept them. The sort uses each track's language, and its title after the rule's title and **Name untitled tracks**. It applies when the job's tracks are read, using the Settings in place at that moment.

### Default subtitles for every job

**Settings → Default subtitles** holds subtitle rules that every new job gets unless its template sets its own. Use it for a standing policy, such as "keep English and forced English, name them, leave out the rest", without putting it in each template. Jobs already in the queue keep their subtitles. A rule set that picks tracks by its own rules ignores it. Its jobs still take the rules of a template you pick for them, if the rule set has the full track editor.

A typical policy is forced English first and default, then full English, with other subtitles excluded. Check the flags and order on several episodes before using it for a season.

## Templates and rule sets

A **rule set** defines planning rules and output checks in Python. A **template** saves settings applied to a job. The built-in manual rule set plus templates covers ordinary interactive use; custom release policies can use a [rule set package](../development/rule-sets.md).
