# Video and filters

The **Video** tab edits the VapourSynth processing used by both preview and encoding. Index the source first, then inspect several frames before running the job.

![The Video tab with frame preview, crop and filters](../assets/screenshots/video.png#only-light) ![The Video tab with frame preview, crop and filters](../assets/screenshots/video-dark.png#only-dark)

## Source filters

| Filter | VapourSynth namespace | Notes |
| --- | --- | --- |
| FFMS2 | `ffms2` | Default; quick indexing |
| L-SMASH-Works | `lsmas` | Alternative source reader |
| BestSource | `bs` | Exact seeking; the first index decodes the whole video |

Select an installed filter under **Advanced**, at the bottom of the side panel. Its title counts the settings there that aren't the default: a filter other than FFMS2, and **Apply pulldown**. Changing the source reader can require a new index. See [Tools and VapourSynth plugins](../configuration/tools.md) if a reader is missing.

### Apply pulldown

Many NTSC DVDs store film as its own 23.976 progressive frames, with pulldown flags telling the player to repeat fields (soft telecine). MediaInfo shows such a source as **Progressive** with a scan order such as **2:3 Pulldown**. By default the source filter gives the stored frames. Some discs mix soft telecine with parts that are telecined for real (credits, effects shots): those parts comb, and the frame rate varies.

**Apply pulldown**, under **Advanced**, repeats the fields as a player does, so the whole source comes out telecined at 29.97 fps. Then **IVTC** matches every part back into 23.976 film frames, the same way. It needs **BestSource** or **L-SMASH Works**: FFMS2 can't apply pulldown flags, and a job with it set on FFMS2 is blocked. BestSource and L-SMASH read the same index with it on or off.

- A source that is soft telecine throughout doesn't need it: its frames are film already. The [field scan](fields.md#field-scan)'s **Apply** turns it on with IVTC for any source with pulldown flags, which gives the same film frames either way.
- With it on and no Field filter, the job warns: the telecined frames comb until IVTC matches them.
- With it off on a source with pulldown flags, a chain whose IVTC decimates warns: VDecimate would get the soft-telecined parts as film frames already, and can drop real ones.

## Crop and resize

To go to a frame, type its number in the box under the preview, or a time such as `1:23.5`, `1:02:03` or `83.5s`, and press Enter. The position shows beside it as h:mm:ss.mmm.

Use the frame preview's zoom and crop overlay to inspect borders. **Auto crop** samples 20 frames of the source and proposes crop values. It takes the smallest border of all of them, so one frame whose picture fills the screen means no crop on that side; a message says when it finds nothing to crop. Check bright and dark scenes, credits, and any changing aspect ratios before accepting a fixed crop for the whole file.

**Edges** (or **E** in the preview) shows all four crop edges at once and expands the video editor to fill the window (turning it off restores the page, unless you'd expanded it already). The panels are laid out like the frame: a strip along the top and the bottom, and the left and right edges between them, all the same thickness. The middle shows the whole frame with a box where each panel looks. Press or drag there to point the top and bottom panels at that column and the left and right panels at that row. All four use the preview's zoom, which stays at 100% or more in this view; below that, it opens at 200%. Each panel holds the frame's edge just inside its outer side, so it's mostly picture and its crop line moves over it as you change that side; a deep crop holds the line 40% in and moves the picture instead. Ctrl+wheel anywhere in the view zooms all four panels. The wheel moves the panel's side 2 px a notch. Dragging the line moves it, and the picture stays put until you let go; the crop is saved, and the frame rendered again, only then (in the main crop view too). Drag anywhere else in the panel (or Shift+wheel) to move along the edge. Each panel's label sits in its edge's outer corner, with **−** and **+** to move that side 2 px and **×** to put it back to 0. Crop lines are red, as in the main view, and turn the theme colour when a press would grab one. The map dims the cropped-off margins, and its white boxes show where each panel looks; the box of the panel under the pointer is filled in. Under each label, a readout shows how bright the first five kept rows (or columns) are, from the crop line in (the right panel's read right to left, so the edge's value sits by the edge): the average over the kept picture, 0–255 as in the preview (limited-range black is about 16). A value in red is off the steady level of the next ten, a dirty border line to crop or fill. Boost and Matte apply to every panel. Press **E** again, or turn off **Edges**, to see the whole frame.

For a Dolby Vision source the job carries, auto crop takes the bars from the RPU's L5 active area instead: indexing extracts the RPU too (the encode reuses it). Each side is the smallest bar of the presets in use, so a film whose aspect changes (IMAX scenes) keeps every frame's picture, and the RPU's per-scene presets carry the rest. Presets only in the first or last 1000 frames (a full-frame logo) don't count. An odd bar rounds down: 277 crops 276, and the encode's L5 names the line left. The L5 is checked against the detected borders: where the picture shows more than 4 px inside a bar, that side takes the detected value. An L5 with no bars (or no RPU) leaves the detected borders. The editor (under the button) and the job log say where the crop came from. The crop stays yours to change; the RPU follows any crop.

Resize supports kernels such as Spline36, Bicubic, Lanczos, and Point. Aspect-ratio fitting accounts for the cropped picture and the source's pixel aspect ratio; the output dimensions follow the selected modulus. A custom script can change the picture independently of these controls.

**Extra arguments** go into the resize call after its width and height, as `name=value` pairs with commas between. With Spline36 at 1920×804, `src_top=1, src_height=1606` makes this line:

```python
clip = core.resize.Spline36(clip, width=1920, height=804, src_top=1, src_height=1606)
```

`src_left`, `src_top`, `src_width` and `src_height` pick the part of the cropped picture to resize, in its pixels, and can have decimals. Set the height with the top: `src_top=1` alone moves the picture up a row and repeats its last one. **Keep aspect ratio** and Dolby Vision's active area follow them. Other [arguments of VapourSynth's resize](https://www.vapoursynth.com/doc/functions/video/resize.html) work too, such as `filter_param_a` and `filter_param_b`. Values are plain numbers or quoted text. The crop view leaves the resize out, so check the result in the output view.

## Filter chain

The chain contains crop and resize steps plus the filters you add. Order affects the picture. VideoForge places new filters by category, with field matching and deinterlacing before crop. Review the chain when combining restoration, denoising, resizing, debanding, and grain.

Click a filter's name (the arrow beside it shows it opens) to see its script. An edge filter (FillBorders, EdgeFixer, EdgeFixer Reference, bbmod) also gets **Left**, **Top**, **Right** and **Bottom** boxes that write those widths into the script, and its row reads out the sides it fixes, such as `L2 R2`. If you edit the script so a side isn't a single whole number, the boxes go away and the script is the only place to change it.

**rektlvls** (Restoration) brightens or darkens single rows and columns, for an edge line that is too dark or too bright rather than broken. It runs after the crop. Open it to get one row per line: a **Side**, a **Line** counted in from that edge (1 is the edge itself) and an **Adjust** from −100 (darker) to 100 (brighter). **+ Line** adds the next line in from the last one's side, and **×** removes a line. It starts with the outermost line of each side at 0, which changes nothing. Its row reads out the lines it changes, such as `T1+8 R1-4`. The **Edges** view reads out each kept line's brightness, so you can see which lines need it. As with the edge filters, the boxes go away if you edit the lists in the script so they aren't plain whole numbers.

**Gamma fix (0.88)** (Restoration) undoes the gamma bug, which probably comes from Apple software: a release that's noticeably brighter than another release of the same film. It darkens the luma with awsmfunc's `fixlvls` (gamma 0.88, TV range, worked in 32-bit float so it doesn't band) and leaves the chroma alone. It's lossy, so add it only when the bug is there. Compare against the other source in the preview, or add the filter and see whether the two now match. Change `gamma=` in its script to try another value.

To reorder, drag a row by its grip (⋮⋮ at its left) and drop it where the line shows, or use its **↑** and **↓**. **×** removes a filter. The grip and buttons show when you point at the row, tab into it or open it. On a touch screen they always show. Press Esc during a drag to cancel it. An open filter stays open when it moves.

The **Crop** and **Resize** rows only set where those steps run. Click one to go to its section, where you set its values.

All bundled filters run on the CPU. Each filter still needs its compatible plugin or Python script. For the shipped set and API compatibility, see the [plugin list](../configuration/tools.md#bundled-vapoursynth-plugins).

## Compare frames

**Compare** on the preview's toolbar (with the Settings panel) shows two versions of the same frames. A choice that isn't available yet says what it needs:

- **Filters:** the script without its filters against the output, to see what a denoise, deband or grain filter does. The "before" side keeps the crop, resize, field filters (IVTC, deinterlacing) and burned-in subtitles, so both sides have the same frames and size. It needs an enabled filter in the chain; a custom script body has no chain to compare.
- **Test encode:** the [test encode](encoders.md#test-encode)'s frames against the script's frames it encoded. The sample's blocks are back to back, so its frame numbers are its own; the label by the buttons says which frame of the script each one is.
- **Encode:** a done job's output file against the script's output.

The two buttons beside it (**Before** / **After**, or **Input** / **Encoded**), or **C**, flip between the sides at the same frame, zoom and scroll; the other side's frame is loaded beside each one, so a flip shows at once. **Split** shows both at once, either side of a line: the picked side on the left. The label by the buttons says which side is which, so nothing covers the frame. Drag the line, or focus it and use ←/→ (Shift for 10%). Boost, zoom and Save work on either side. The encode opens through FFMS2, which indexes it the first time (its index goes in the job's folder). A rerun of the job or of the test encode frees the files the compare holds open.

## Bookmarks

Press **M** in the preview (or the bookmark button under it) to mark the frame, and again to remove the mark. Marks show as ticks on the scrub bar; **[** and **]** (or the buttons either side of the bookmark) go to the previous and next one. They're the same frames in the crop view, the output and every compare; a test encode's compare shows the marks that fall inside its blocks. Bookmarks are kept in this browser, per job, until the job leaves the queue.

## Interlaced sources

When MediaInfo reports the source as interlaced (Interlaced, MBAFF, or PAFF) or with pulldown flags, the Video tab's **Scan** section shows its scan type and field order, and indexing also runs a **field scan**. The scan says whether the source is progressive, telecined film (IVTC), interlaced video (a deinterlacer), or a mix, and **Apply** puts its chain in the Field filters. See [Interlaced and telecined sources](fields.md) for the verdicts, the chains, the field order, and when to choose otherwise.

## Custom VapourSynth code

The editor exposes the generated script; open it with **Edit the whole script…** under **Advanced**, at the bottom of the side panel. Custom processing reads `src` and assigns the result to `clip`. For example, a processing body can start with:

```python
clip = src
clip = core.resize.Spline36(clip, width=1280, height=720)
```

Use the script editor's existing imports and source setup as the starting point. Check preview after changing code. The work folder's `video.vpy` and the [job record](../job-record.md) preserve what ran.

## Burn subtitles into the picture

Choose the subtitle track to burn in the job's subtitle controls. The Video tab's settings panel shows it under **Burned-in subtitle**, with where it's drawn. On a job whose source is already indexed, ticking Burn in extracts the subtitle by itself (with Settings › Auto index on); otherwise press **Index**. VideoForge uses SubText to render text or image subtitles into the video. A burned subtitle is removed from the muxed subtitle list. This changes the picture permanently and requires video encoding. A track with no subtitles in it, such as a forced track in a short sample, can't be burned: the job warns when the source counts none, and the run stops after extracting it if it's empty.

A PGS (Blu-ray) subtitle on a cropped video is placed on the cropped picture first, so a caption in the black bars isn't cut off with them. Every caption moves with the crop. One that the crop would cut off moves into the picture by the least that shows it all, plus a margin of 2% of the picture's height. Captions already inside the picture stay where they are, a caption of two lines moves as one, and a sign at the top with dialogue at the bottom each stay on their own side. A caption drawn as one full-frame image, with text at the top and the bottom (and perhaps an intertitle in the middle), is cut apart only at rows that draw nothing, so nothing drawn is cut; each part moves in on its own and keeps its order. When even that doesn't fit, the caption's parts are stacked with small gaps and scaled down to fit inside the picture, so no caption is cut off. Only the drawn part of a caption counts, so transparent padding reaching into the bars doesn't move it. A caption that gains a second line partway through is placed for both lines from the start, so the first line doesn't jump when the second appears. A track made for another size, such as a UHD disc's 1080p subtitles on a 2160p video, is placed the same way. The job log says how many captions moved, were cut apart or were scaled, and the preview shows the result. A VobSub (DVD) subtitle is drawn before the crop, so a caption in the bars is cut off with them; a custom script body gets the subtitle as it is.

For HDR sources, review [Encoders and HDR](encoders.md) before changing resolution, frame count, or color processing.
