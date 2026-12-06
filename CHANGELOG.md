# Changelog

## 1.0.0 — 2026-12-06

- Initial public release.
- `run_zelva_pipeline.py`: end-to-end orchestrator — audio → assets → render → mix → qc.
- `gcp_audio/`: multi-voice TTS, silence trim, word-timestamp back-sync, SRT (`build_storyboard_audio.py`, `stt_timestamps.py`, `tts_generate.py`).
- `modal_flux3/`: FLUX 3 Image Klein service on Modal L40S (scale-to-zero) + local client/CLI.
- `remotion-shorts-template/src/`: the ZelvaShorts 9:16 composition plus 9:16/16:9 test templates.
- `style_prompt_bible.json` v2.2: prompts, palette, voices, and color grade for the Zelva look.
- All local paths are environment variables (`ZELVA_ASSETS_ROOT`, `ZELVA_PROJECTS_ROOT`, `ZELVA_IMAGE_ARCHIVE_ROOT`); no machine-specific paths or credentials in the repo.
