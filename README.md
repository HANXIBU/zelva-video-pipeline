# zelva-video-pipeline

An end-to-end automated pipeline that turns a storyboard JSON into a finished, QC-checked 9:16 vertical short video. Five stages: **audio → assets → render → mix → qc**.

It was built for a small multi-AI video team producing 90-second animated shorts: Gemini plans and writes the scripts, Antigravity built much of the automation, and Muse does QA review. HANXIBU leads the project and runs it for his own short-video series. It is published as the work of that team, not as one person's solo code.

The default look ("Zelva") is a French graphic-novel / ligne-claire style inspired by the ZelvaStudio shorts. The style guide that keeps every shot on-style lives in `style_prompt_bible.json` (prompts, palette, voices, color grade).

## The five stages

1. **audio** — Multi-voice TTS (GCP Text-to-Speech, plus a Modal IndexTTS-2.5 route for emotional voices; the IndexTTS deployment itself is not part of this repo), FFmpeg silence trimming, 0.10s gaps between shots, and word-timestamp back-sync so captions land within 0.12s.
2. **assets** — Still images from a Modal FLUX 3 Image Klein service (L40S, scale-to-zero). The Flow image/I2V path is guarded by `--confirm-spend`, and image-to-video is normally done by hand in the Flow web UI — the pipeline never spends Flow credits on its own.
3. **render** — Remotion renders the ZelvaShorts composition at 1080x1920, 30fps, streaming images, audio and fonts from a local HTTP server (localhost only).
4. **mix** — FFmpeg mixes multi-track SFX and BGM (ducking), applies the vivid color grade, and exports at -14 LUFS.
5. **qc** — A 12-item automated ffprobe/ffmpeg audit, a full-shots contact sheet (`qc_all_shots_grid.png`), and a `qc_report_v2.json`.

## Requirements

- Python 3.10+
- A Modal account. Deploy the image service with `modal deploy modal_flux3/flux3_service.py`. You also need a Modal Volume named `flux3-klein-weights` holding the FLUX 3 Image Klein weights, and a Modal Secret named `hf-token` with your Hugging Face token (used once to download the weights).
- A Google Cloud project with Speech-to-Text and Text-to-Speech enabled. Authentication is via Application Default Credentials (`gcloud auth application-default login`). No keys live in this repo.
- FFmpeg and ffprobe on your PATH.
- Node 20+ and Remotion 4 for the render stage. The compositions in `remotion-shorts-template/src` are React + TypeScript; copy them into a Remotion 4 project (the stock `index.ts` entry and `node_modules` are intentionally not included).

## Configuration

All local paths are environment variables, so the pipeline runs on any machine:

| Variable | What it is | Default |
| --- | --- | --- |
| `ZELVA_ASSETS_ROOT` | Shared asset library (style bible, SFX, BGM, fonts) | `~/ZelvaAssets` |
| `ZELVA_PROJECTS_ROOT` | Per-project media folders (one folder per project) | `~/ZelvaProjects` |
| `ZELVA_IMAGE_ARCHIVE_ROOT` | Where replaced images are archived (never deleted) | `~/ZelvaAssets/05_生图素材归档仓` |

Place `style_prompt_bible.json` in `$ZELVA_ASSETS_ROOT/01_Zelva风格锚点/`. Style reference images are optional: put up to 3 images (PNG/JPG/WebP) in the folder named by the bible's `ref_dir` (default `assets/style-refs`, relative to where you run the pipeline). Reference images are **not** included in this repo.

## Usage

```bash
pip install -r requirements.txt
export ZELVA_ASSETS_ROOT="$HOME/ZelvaAssets"
export ZELVA_PROJECTS_ROOT="$HOME/ZelvaProjects"

# Run the whole pipeline for one project (storyboard.json in the project dir)
python3 run_zelva_pipeline.py --project-dir <storyboard-dir> --stage all

# Run one stage only, or see every flag
python3 run_zelva_pipeline.py --project-dir <storyboard-dir> --stage audio
python3 run_zelva_pipeline.py --help
```

The audio stage can also run on its own:

```bash
python3 gcp_audio/build_storyboard_audio.py \
  --storyboard <workspace>/<project>/storyboard.json \
  --out-dir <projects>/<project>/01_音频与字幕
```

A storyboard is a `storyboard.json` file with a `project_id` and a list of shots. The fields the renderer understands are typed in `remotion-shorts-template/src/ZelvaShorts.tsx` (`ShotSpec` / `StoryboardSpec`).

## Project layout

```
zelva-video-pipeline/
├── run_zelva_pipeline.py            # orchestrator: audio → assets → render → mix → qc
├── gcp_audio/
│   ├── build_storyboard_audio.py    # multi-voice TTS, silence trim, word-timestamp back-sync, SRT
│   ├── stt_timestamps.py            # GCP Speech-to-Text word timestamps + SRT
│   └── tts_generate.py              # GCP Text-to-Speech
├── modal_flux3/
│   ├── flux3_service.py             # Modal FLUX 3 Image Klein service (L40S, scale-to-zero)
│   └── flux3_client.py              # local client/CLI for the Modal service
├── remotion-shorts-template/
│   └── src/
│       ├── ZelvaShorts.tsx          # the main 9:16 composition (shots, captions, camera moves)
│       ├── Composition.tsx          # 9:16 test template
│       ├── LandscapeComposition.tsx # 16:9 test template
│       └── Root.tsx                 # registers the three compositions
├── style_prompt_bible.json          # the style guide (prompts, palette, voices, grade)
├── requirements.txt
├── README.md
├── CHANGELOG.md
└── LICENSE
```

## Security

- No credentials in this repo. GCP is reached through Application Default Credentials, Modal through your own Modal account, and the Hugging Face token lives in a Modal Secret you create (`hf-token`). Nothing secret is printed or committed.
- The render stage serves project files over HTTP on `127.0.0.1` only (loopback), so nothing is exposed on the network.
- Replaced images are never deleted: `flux3_client.py` archives them with a timestamp instead of overwriting.

## What is not in this repo

- Style reference images (the bible points at `assets/style-refs`; add your own).
- The Remotion project boilerplate (the stock `index.ts` entry and config) and `node_modules` — `src/` holds only the custom compositions.
- Storyboards, scripts, generated images, audio, and finished videos — those are per-project creative work, not part of the pipeline.
- The `.git` history of the original workspace and any compiled files.

## License

MIT. See [LICENSE](LICENSE).
