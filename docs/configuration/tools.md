# Tools and VapourSynth plugins

## External tools

The Windows portable release includes the free tools below. From a Windows source checkout, `uv run python scripts/setup_windows.py` provisions them, their plugins and the frontend, then runs media smoke checks. Only DEE and Apple CoreAudioToolbox remain user supplied for their optional encoders.

Tools live in `tools/` (git-ignored) as below. Point to custom installations elsewhere: in `videoforge.toml` / `videoforge.local.toml`, or on the **Settings** page, which shows each path, checks it and reports what's missing. A bare name (`ffmpeg`, `MP4Box`) is looked up on `PATH`.

The bundled FFmpeg and MP4Box defaults take priority when present. Existing source setups can still use those two programs on `PATH` until they provision the bundle. Custom explicit paths remain explicit.

On macOS or Linux ARM64, supply native tools and plugins and override the Windows defaults. See the [self-managed source guide](../getting-started/source.md#macos-and-arm64) for a configuration example, plugin build constraints and validation steps. The fetchers below provision Windows x64 binaries; `fetch_plugins.py --no-plugins` can fetch just the platform-independent Python scripts.

| Tool | Default path | Needed for |
| --- | --- | --- |
| [MKVToolNix](https://mkvtoolnix.download/) | `tools/MKVToolNix/mkvmerge.exe` | reading sources, MKV output |
| x264, x265 | `tools/x264/x264.exe`, `tools/x265/x265.exe` | the video encode |
| SvtAv1EncApp (SVT-AV1) | `tools/SvtAv1EncApp/SvtAv1EncApp.exe` | AV1 encodes ([Patman86's builds](https://github.com/Patman86/SVT-AV1-Mods-by-Patman/releases), as StaxRip ships, or [SVT-AV1](https://gitlab.com/AOMediaCodec/SVT-AV1)'s own) |
| SvtAv1EncApp (SVT-AV1-HDR) | `tools/SvtAv1EncApp-HDR/SvtAv1EncApp.exe` | AV1 encodes with HDR10+ and Dolby Vision ([juliobbv-p's builds](https://github.com/juliobbv-p/svt-av1-hdr/releases); bundled; the Windows build needs an AVX2 CPU. A build without libdovi and hdr10plus encodes, but can't carry the metadata) |
| VapourSynth plugins | `tools/vs-plugins/` | source filters (FFMS2, the default; L-SMASH; BestSource) and any filters your scripts use: see [VapourSynth plugins](#bundled-vapoursynth-plugins) |
| [MP4Box](https://gpac.io/) (GPAC) | `tools/GPAC/mp4box.exe` | MP4 output |
| ffmpeg | `tools/ffmpeg/bin/ffmpeg.exe` | FLAC / Opus / AAC / AC-3 / E-AC-3 / MP3 / Vorbis encodes, and decoding for the other audio encoders |
| ffprobe | next to ffmpeg | an MP4 / TS source's timing (track starts, frame rate); without it, MediaInfo's |
| [DeeZy](https://github.com/jessielw/DeeZy) 2 + Dolby Encoding Engine 6.7 | `tools/DeeZy/deezy.exe`, the DEE tools folder `tools/DEE` | DDP / DDP Atmos |
| truehdd | `tools/truehdd/truehdd.exe` | DDP Atmos from TrueHD Atmos |
| [dee_shim](https://github.com/truehdd/dee-shim) (optional) | `tools/dee_shim/dee_shim.exe` | DDP 7.1 and the 7.1 Atmos modes; Atmos encodes run through it |
| qaac | `tools/qaac/qaac64.exe` | AAC (Apple) |
| opus-tools | `tools/opus-tools/opusenc.exe` | Opus (opusenc) |
| [dovi_tool](https://github.com/quietvoid/dovi_tool), [hdr10plus_tool](https://github.com/quietvoid/hdr10plus_tool) | `tools/dovi_tool/dovi_tool.exe`, `tools/hdr10plus_tool/hdr10plus_tool.exe` | Dolby Vision and HDR10+ metadata (bundled; `scripts/fetch_tools.py` provisions all free Windows tools) |

The qaac frontend and its resampler are bundled; its Apple runtime is supplied separately in `tools/qaac/QTfiles64/`. DeeZy is bundled; DEE and its license go in `tools/DEE/`. FFmpeg AAC needs neither.

### DEE and DeeZy

DeeZy 2 runs only Dolby Encoding Engine 6.7, which is a folder of tools, one per job (`dee_ddp_encoder`, `dee_ddpjoc_encoder` and more). Set `dee` to that folder, keep it whole and put its `license.lic` in it. A path to one of its tools, or to the `dee.exe` an older DEE had, is read as the folder. The **Settings** page shows the DEE version the folder reports. Another DEE version, a DeeZy older than 2.0 or a dee_shim older than 0.3.0 shows as an unsupported version, and the DDP and Atmos encodes it would run are blocked until it is replaced.

dee_shim is optional. When VideoForge finds it, it gives DeeZy its path; otherwise it tells DeeZy to run without one, so a dee_shim lying beside DEE or on `PATH` never changes an encode the plan didn't expect.

Inspect the pinned inventory with `uv run python scripts/fetch_tools.py --list`. Fetch selected packages with `--only x264 x265`, or recheck the complete toolchain with `uv run python scripts/verify_toolchain.py --smoke`. Downloads and installed-file hashes are verified; repeat provisioning repairs missing files and preserves unrelated files. `tools/THIRD_PARTY.md` records versions, source/build links and licenses. See [toolchain maintenance](../development/toolchain.md).

## Bundled VapourSynth plugins

VideoForge bundles a set of plugins and filter scripts, listed in [vsplugins/manifest.toml](https://github.com/jessielw/VideoForge/blob/main/vsplugins/manifest.toml) with the source and version of each: the portable build and the Docker image have them. From source, `uv run python scripts/fetch_plugins.py` downloads the Windows builds into `tools/vs-plugins/` and the single-file scripts into the `.venv`, and `uv sync --extra filters` installs the packaged scripts.

| For | Plugins (`core.<namespace>`) and scripts |
| --- | --- |
| Source filters | BestSource (`bs`), L-SMASH-Works (`lsmas`), FFMS2 (`ffms2`), d2vsource (`d2v`) |
| Borders | EdgeFixer (`edgefixer`), FillBorders (`fb`), bore (`bore`), `awsmfunc.bbmod` (BalanceBorders) |
| IVTC, deinterlacing | VIVTC (`vivtc`), Bwdif (`bwdif`), znedi3 (`znedi3`), EEDI3m (`eedi3m`), `havsfunc.QTGMC` |
| Denoising | MVTools (`mv`), dfttest2 (`dfttest2_cpu`, through the `dfttest2` module), BM3D (`bm3d`), TTempSmooth (`ttmpsm`), FFT3DFilter (`fft3dfilter`), zsmooth (`zsmooth`), RemoveGrain (`rgvs`), `havsfunc.SMDegrain` |
| Debanding, resizing, formats | vszip (`vszip`: Deband, RFS, EEDI3, Bilateral, masks, ...), fmtconv (`fmtc`), descale (`descale`) |
| Sharpening, anti-aliasing | CAS (`cas`), SangNom (`sangnom`) |
| Quality score | Vship (`vship`: CVVDP on the GPU) |
| Misc | MiscFilters (`misc`), Deblock (`deblock`), AddGrain (`grain`), SubText (`sub`) |
| Python | havsfunc (r33), mvsfunc, awsmfunc, vsutil, vs-rekt, adjust, dfttest2 |

All but Vship run on the CPU. Vship uses Vulkan, for the test encode's [quality score](../usage/encoders.md#quality-score) only: the Windows build keeps it in `vship/libvship.gpu`, which VapourSynth doesn't load by itself, because it can't load without a GPU driver. Its license, [MIT NON-AI](https://codeberg.org/Line-fr/Vship/src/tag/v5.1.2/LICENSE), doesn't allow using Vship to train machine learning models. That covers Vship only: VideoForge stays MIT. The license text is bundled next to the plugin, so keep it there if you pass the build on. VapourSynth only loads API 4 plugins, so older ones (TDeintMod, EEDI2, CTMF, DFTTest, neo_f3kdb, RemapFrames, nnedi3) are left out: dfttest2, vszip's Deband and RFS, and znedi3 stand in. Plugins of your own go in `tools/vs-plugins/` (`/tools/vs-plugins` in Docker).
