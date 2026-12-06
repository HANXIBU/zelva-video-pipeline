#!/usr/bin/env python3
"""ZelvaStudio V2 end-to-end automated video pipeline orchestrator.

Stages:
  audio  : V2 multi-voice TTS (GCP + Modal IndexTTS-2.5) + silence trim + 0.10s gap + words.json clock back-sync (<=0.12s)
  assets : Flow image/I2V generation (guarded by --confirm-spend; empty-shot anti-character suffix; V2 vivid bible)
  render : Remotion ZelvaShorts V2 1080x1920@30fps render (streams external-disk assets & font via local HTTP)
  mix    : FFmpeg multi-track SFX (soft whip_pan-only whoosh <= -14dB) + BGM ducking + vivid color grade + -14 LUFS export
  qc     : V2 12-item automated ffprobe/ffmpeg audit + full-shots contact sheet (qc_all_shots_grid.png) + qc_report_v2.json
  all    : Run audio -> assets -> render -> mix -> qc sequentially
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import math
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

ENGINE_DIR = Path(__file__).resolve().parent
GCP_AUDIO_SCRIPT = ENGINE_DIR / "gcp_audio" / "build_storyboard_audio.py"
MODAL_FLUX3_DIR = ENGINE_DIR / "modal_flux3"
REMOTION_DIR = ENGINE_DIR / "remotion-shorts-template"
# Shared asset library (style bible, SFX, BGM, fonts). Override with ZELVA_ASSETS_ROOT;
# the default is ~/ZelvaAssets so the pipeline also runs outside the original machine.
SHARED_ASSETS_ROOT = Path(os.environ.get("ZELVA_ASSETS_ROOT", Path.home() / "ZelvaAssets"))
STYLE_DIR = SHARED_ASSETS_ROOT / "01_Zelva风格锚点"
SFX_ROOT = SHARED_ASSETS_ROOT / "02_音效库_SFX"
BGM_ROOT = SHARED_ASSETS_ROOT / "03_BGM情绪库"
FONT_ROOT = SHARED_ASSETS_ROOT / "04_字体库"
# Per-project media root (one folder per project). Override with ZELVA_PROJECTS_ROOT.
EXTERNAL_PROJECTS_ROOT = Path(os.environ.get("ZELVA_PROJECTS_ROOT", Path.home() / "ZelvaProjects"))

DEFAULT_COLOR_GRADE = "eq=saturation=1.18:contrast=1.06:brightness=0.03"
DEFAULT_NARRATOR_RATE = 1.12


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Zelva V2 全自动短视频流水线调度脚本（audio / assets / render / mix / qc / all）"
    )
    parser.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="文字项目目录路径（内含 storyboard.json 或 storyboard_synced.json）",
    )
    parser.add_argument(
        "--external-dir",
        type=Path,
        default=None,
        help="素材输出目录（默认 $ZELVA_PROJECTS_ROOT/<project_id>，可用 --external-dir 覆盖）",
    )
    parser.add_argument(
        "--stage",
        choices=["audio", "assets", "render", "mix", "qc", "all"],
        default="all",
        help="执行阶段（默认 all）",
    )
    parser.add_argument(
        "--narrator-rate",
        type=float,
        default=DEFAULT_NARRATOR_RATE,
        help="旁白默认语速倍率（V2 默认 1.12x）",
    )
    parser.add_argument(
        "--fallback-gcp",
        action="store_true",
        help="audio 阶段当 Modal IndexTTS-2.5 不可用时自动回退 GCP TTS",
    )
    parser.add_argument(
        "--image-backend",
        choices=["modal_flux3"],
        default="modal_flux3",
        help="静态分镜批量生图后端（红线新规：默认且强制使用 modal_flux3，严禁自动调用 gflow 触碰 Google Flow）",
    )
    parser.add_argument(
        "--image-width",
        type=int,
        default=768,
        help="Modal Flux3 生成宽度（默认 768，9:16 高清可设为 1024）",
    )
    parser.add_argument(
        "--image-height",
        type=int,
        default=1376,
        help="Modal Flux3 生成高度（默认 1376，9:16 高清可设为 1792）",
    )
    parser.add_argument(
        "--image-steps",
        type=int,
        default=16,
        help="Modal Flux3 蒸馏推理步数（默认 16）",
    )
    parser.add_argument(
        "--modal-app",
        default="flux3-klein-image",
        help="Modal Flux3 已部署应用名（默认 flux3-klein-image）",
    )
    parser.add_argument(
        "--confirm-spend",
        action="store_true",
        help="显式确认消耗 Modal GPU 按秒算力执行 assets 阶段批量生图；未传时仅做本地健康检查并打印清单",
    )
    parser.add_argument(
        "--embed-voiceover",
        action="store_true",
        help="在 render 阶段把配音直接合入 Remotion 渲染视频（默认静音渲染，由 mix 阶段统一混音）",
    )
    parser.add_argument(
        "--color-grade",
        default=DEFAULT_COLOR_GRADE,
        help=f"mix 阶段轻度鲜艳度提亮滤镜（默认 {DEFAULT_COLOR_GRADE}）",
    )
    parser.add_argument(
        "--no-color-grade",
        action="store_true",
        help="关闭 mix 阶段色彩滤镜（直接 -c:v copy 封装）",
    )
    parser.add_argument(
        "--skip-qc",
        action="store_true",
        help="在 mix 结束后跳过自动运行 V2 qc 抽帧拼图与指标审计",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="覆盖已存在的分镜图 / I2V 片段",
    )
    return parser.parse_args()


def load_storyboard(project_dir: Path, prefer_synced: bool = True) -> tuple[dict, Path]:
    synced = project_dir / "storyboard_synced.json"
    raw = project_dir / "storyboard.json"
    if prefer_synced and synced.is_file():
        return json.loads(synced.read_text(encoding="utf-8")), synced
    if raw.is_file():
        return json.loads(raw.read_text(encoding="utf-8")), raw
    raise FileNotFoundError(f"在 {project_dir} 中未找到 storyboard.json 或 storyboard_synced.json")


def load_style_bible_v2() -> dict:
    bible_path = STYLE_DIR / "style_prompt_bible.json"
    if bible_path.is_file():
        return json.loads(bible_path.read_text(encoding="utf-8"))
    return {}


def resolve_external_dir(sb: dict, project_dir: Path, override: Path | None) -> Path:
    if override is not None:
        return override.resolve()
    project_id = sb.get("project_id") or project_dir.name
    return EXTERNAL_PROJECTS_ROOT / project_id


def probe_duration(path: Path) -> float:
    ffprobe = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
    out = subprocess.check_output(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    )
    return float(out.strip())


def stage_audio(
    project_dir: Path,
    external_dir: Path,
    narrator_rate: float,
    fallback_gcp: bool,
) -> None:
    raw_sb = project_dir / "storyboard.json"
    out_dir = external_dir / "01_音频与字幕"
    cmd = [
        sys.executable,
        str(GCP_AUDIO_SCRIPT),
        "--storyboard",
        str(raw_sb),
        "--out-dir",
        str(out_dir),
        "--synced-out",
        str(project_dir / "storyboard_synced.json"),
        "--narrator-rate",
        str(narrator_rate),
        "--gap-sec",
        "0.10",
    ]
    if fallback_gcp:
        cmd.append("--fallback-gcp")
    print(f"[STAGE audio] Running: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def list_style_refs(sb: dict) -> list[Path]:
    ref_dir = Path(sb.get("style_bible", {}).get("ref_dir") or STYLE_DIR)
    if not ref_dir.is_dir():
        return []
    return sorted(
        p for p in ref_dir.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )[:3]


def _extract_json_from_stdout(stdout: str) -> dict:
    start = stdout.find("{")
    end = stdout.rfind("}")
    if start == -1 or end == -1 or end < start:
        return {}
    try:
        return json.loads(stdout[start : end + 1])
    except json.JSONDecodeError:
        return {}


def _upscale_i2v_to_1080p(
    gflow_bin: str,
    media_id: str,
    vid_path: Path,
    flow_project: str | None,
    env: dict[str, str],
) -> bool:
    """Run 0-credit Flow 1080p Full HD video upscale and replace local clip atomically."""
    if not media_id:
        return False
    tmp_up_dir = vid_path.parent / "_upscale_tmp"
    tmp_up_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        gflow_bin,
        "video",
        "upscale",
        media_id,
        "--scale",
        "1080p",
        "--out",
        str(tmp_up_dir),
        "--json",
    ]
    if flow_project:
        cmd.extend(["--project", flow_project])
    res = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if res.returncode == 22:
        print(f"  [Upscale 跳过] media_id={media_id} 暂未提供 1080p 档位，保留原 720p 片段。", file=sys.stderr)
        shutil.rmtree(tmp_up_dir, ignore_errors=True)
        return False
    if res.returncode != 0:
        print(
            f"  [Upscale 告警] rc={res.returncode}，保留原片段：{res.stderr.strip()[:240]}",
            file=sys.stderr,
        )
        shutil.rmtree(tmp_up_dir, ignore_errors=True)
        return False

    payload = _extract_json_from_stdout(res.stdout)
    up_file_str = payload.get("local_path") or payload.get("output_path")
    up_file = Path(up_file_str) if up_file_str else None
    if not up_file or not up_file.is_file():
        candidates = sorted(tmp_up_dir.glob("*.mp4"))
        up_file = candidates[0] if candidates else None
    if up_file and up_file.is_file():
        shutil.move(str(up_file), str(vid_path))
        shutil.rmtree(tmp_up_dir, ignore_errors=True)
        print(f"  [Upscale 1080p OK] 0积分升级完成 -> {vid_path.name}")
        return True
    shutil.rmtree(tmp_up_dir, ignore_errors=True)
    return False


def _resolve_char_refs_for_shot(char_dir: Path, shot_chars: list[str]) -> list[Path]:
    """Return approved per-character reference images matching characters_in_shot (ignoring composite grids/tests)."""
    if not char_dir.is_dir() or not shot_chars:
        return []
    refs: list[Path] = []
    for cid in shot_chars:
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            cand = char_dir / f"{cid}_ref{ext}"
            if cand.is_file():
                refs.append(cand)
                break
            cand2 = char_dir / f"{cid}_sheet{ext}"
            if cand2.is_file():
                refs.append(cand2)
                break
    return refs


def stage_assets(
    project_dir: Path,
    external_dir: Path,
    image_backend: str,
    image_width: int,
    image_height: int,
    image_steps: int,
    modal_app: str,
    confirm_spend: bool,
    overwrite: bool,
) -> None:
    """Generate static storyboard images via Modal FLUX 3 Image Klein (ZERO Google Flow CLI calls).

    I2V clips are strictly handled manually in real Chrome Flow UI using 06_Flow手动生视频提示词清单.md.
    """
    if str(MODAL_FLUX3_DIR) not in sys.path:
        sys.path.insert(0, str(MODAL_FLUX3_DIR))
    from flux3_client import check_local_modal_config, generate_image

    # Local zero-Flow health check
    hc = check_local_modal_config(app_name=modal_app)
    print(f"[STAGE assets | HealthCheck] {json.dumps(hc, ensure_ascii=False)}")
    if not hc.get("ok"):
        raise RuntimeError(f"Modal Flux3 本地健康检查失败（未触碰 Flow）：{hc.get('error')}")

    sb, sb_path = load_storyboard(project_dir, prefer_synced=True)
    global_bible = load_style_bible_v2()
    # Prefer v2.2 global French indie film still bible over legacy v2.1 per-file prefix if it contains cartoon/caricature
    raw_prefix = (sb.get("style_bible", {}).get("prompt_prefix") or "").strip()
    if any(tok in raw_prefix.lower() for tok in ("caricature", "cartoon", "character sheet")):
        style_prefix = (global_bible.get("prompt_prefix") or raw_prefix).strip()
    else:
        style_prefix = (raw_prefix or global_bible.get("prompt_prefix") or "").strip()

    negative = (
        global_bible.get("negative_prompt")
        or sb.get("style_bible", {}).get("negative_prompt")
        or ""
    ).strip()
    empty_suffix = global_bible.get("empty_shot_suffix", "empty architectural scene, no people, no figures")

    img_dir = external_dir / "02_AI生成画面与配音" / "01_静态分镜图"
    i2v_dir = external_dir / "02_AI生成画面与配音" / "02_动态I2V片段"
    char_dir = external_dir / "02_AI生成画面与配音" / "00_视觉定妆"
    img_dir.mkdir(parents=True, exist_ok=True)
    i2v_dir.mkdir(parents=True, exist_ok=True)

    shots = sb.get("shots", [])
    pending_images: list[tuple[dict, Path]] = []
    missing_i2v: list[tuple[int, Path]] = []

    for shot in shots:
        sid = int(shot["shot_id"])
        img_path = img_dir / f"shot_{sid:02d}.png"
        if overwrite or not img_path.is_file():
            pending_images.append((shot, img_path))
        if shot.get("type") == "i2v":
            vid_path = i2v_dir / f"shot_{sid:02d}_i2v.mp4"
            if not vid_path.is_file():
                missing_i2v.append((sid, vid_path))

    print(f"[STAGE assets] Storyboard: {sb_path}")
    print(f"  Image backend:  {image_backend} (app={modal_app}, {image_width}x{image_height}, steps={image_steps}, 0 Flow contact)")
    print(f"  Pending images: {len(pending_images)} / {len(shots)}")
    print(f"  Missing I2V:    {len(missing_i2v)} (红线新规：I2V 严禁自动调 gflow，请按 06_Flow手动生视频提示词清单.md 在 Chrome 手动生成)")

    if not confirm_spend:
        print(
            "[安全暂停] 未传入 --confirm-spend，已完成无 Flow 触碰的本地健康检查与清单盘点。"
            "确认 Modal 按秒算力预算后附加 --confirm-spend 即可批量生成全部静态分镜图。"
        )
        return

    for shot, img_path in pending_images:
        sid = int(shot["shot_id"])
        shot_chars = list(shot.get("characters_in_shot") or [])
        has_chars = bool(shot_chars)
        scene_prompt = str(shot["image_prompt"]).replace("@", "")
        full_prompt = f"{style_prefix} {scene_prompt}".strip()
        if not has_chars:
            full_prompt += f" {empty_suffix}."
        if negative:
            full_prompt += f" Avoid: {negative}."

        char_refs = _resolve_char_refs_for_shot(char_dir, shot_chars)
        print(f"  [Modal Flux3 Shot {sid:02d}] -> {img_path.name} (chars={shot_chars}, refs={len(char_refs)})")
        meta = generate_image(
            prompt=full_prompt,
            out_path=img_path,
            width=image_width,
            height=image_height,
            steps=image_steps,
            ref_paths=char_refs,
            app_name=modal_app,
            project_id=sb.get("project_id") or project_dir.name,
        )
        print(f"    OK | {meta['width']}x{meta['height']} | seed={meta['seed']} | {meta['elapsed_sec']}s | {meta['size_bytes']}B")

    if missing_i2v:
        checklist = project_dir / "06_Flow手动生视频提示词清单.md"
        print(
            f"[提示] 尚有 {len(missing_i2v)} 镜 I2V 动态片段待用户在真实 Chrome 的 Flow 网页手动生成并存至 {i2v_dir}：\n"
            f"  缺失镜号：{[sid for sid, _ in missing_i2v]}\n"
            f"  一键复制清单：{checklist}"
        )


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    font_dir: Path | None = None

    def translate_path(self, path: str) -> str:
        clean = path.split("?", 1)[0].split("#", 1)[0]
        if self.font_dir is not None and clean.startswith("/_fonts/"):
            rel = clean[len("/_fonts/") :].lstrip("/")
            return str((self.font_dir / rel).resolve())
        return super().translate_path(path)

    def log_message(self, format: str, *args) -> None:
        return


def _start_asset_server(
    root_dir: Path,
    font_dir: Path | None = None,
) -> tuple[socketserver.TCPServer, int, threading.Thread]:
    class BoundHandler(_QuietHandler):
        pass

    BoundHandler.font_dir = font_dir
    handler = functools.partial(BoundHandler, directory=str(root_dir))
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port, thread


def _file_url(base_url: str, root_dir: Path, target: Path) -> str:
    rel = target.resolve().relative_to(root_dir.resolve()).as_posix()
    return f"{base_url}/{quote(rel)}"


def stage_render(project_dir: Path, external_dir: Path, embed_voiceover: bool) -> Path:
    sb, _ = load_storyboard(project_dir, prefer_synced=True)
    audio_dir = external_dir / "01_音频与字幕"
    img_dir = external_dir / "02_AI生成画面与配音" / "01_静态分镜图"
    i2v_dir = external_dir / "02_AI生成画面与配音" / "02_动态I2V片段"
    render_dir = external_dir / "03_Remotion工程渲染"
    render_dir.mkdir(parents=True, exist_ok=True)

    words_path = audio_dir / "words.json"
    words_data = json.loads(words_path.read_text(encoding="utf-8")) if words_path.is_file() else {"words": []}
    words = words_data.get("words", []) if isinstance(words_data, dict) else words_data

    httpd, port, _ = _start_asset_server(external_dir, FONT_ROOT if FONT_ROOT.is_dir() else None)
    base_url = f"http://127.0.0.1:{port}"
    try:
        sb_for_render = json.loads(json.dumps(sb))
        for shot in sb_for_render.get("shots", []):
            sid = int(shot["shot_id"])
            img_candidates = [
                img_dir / f"shot_{sid:02d}.png",
                img_dir / f"shot_{sid:02d}.jpg",
                img_dir / f"shot_{sid:02d}.webp",
            ]
            vid_candidates = [
                i2v_dir / f"shot_{sid:02d}_i2v.mp4",
                i2v_dir / f"shot_{sid:02d}.mp4",
            ]
            img_file = next((p for p in img_candidates if p.is_file()), None)
            vid_file = next((p for p in vid_candidates if p.is_file()), None)
            shot["image_src"] = _file_url(base_url, external_dir, img_file) if img_file else None
            shot["video_src"] = _file_url(base_url, external_dir, vid_file) if vid_file else None

        voiceover_path = audio_dir / "full_voiceover.mp3"
        voiceover_url = (
            _file_url(base_url, external_dir, voiceover_path)
            if (embed_voiceover and voiceover_path.is_file())
            else None
        )

        font_url = None
        if FONT_ROOT.is_dir():
            preferred_font = FONT_ROOT / "Montserrat-ExtraBold.ttf"
            if not preferred_font.is_file():
                fonts = sorted(
                    p for p in FONT_ROOT.iterdir() if p.suffix.lower() in {".ttf", ".otf", ".woff2"}
                )
                preferred_font = fonts[0] if fonts else preferred_font
            if preferred_font.is_file():
                font_url = f"{base_url}/_fonts/{quote(preferred_font.name)}"

        props = {
            "storyboard": sb_for_render,
            "words": words,
            "voiceoverSrc": voiceover_url,
            "fontSrc": font_url,
            "fontFamilyName": "Montserrat ExtraBold",
            # V2 vivid look: no heavy grain or dark vignette
            "enableGrain": False,
            "enableVignette": False,
            "vignetteOpacity": 0.08,
        }

        props_file = render_dir / "remotion_props.json"
        props_file.write_text(json.dumps(props, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        out_video = render_dir / "zelva_video_only.mp4"
        npx_bin = shutil.which("npx") or "/opt/homebrew/opt/node@22/bin/npx"
        cmd = [
            npx_bin,
            "remotion",
            "render",
            "ZelvaShorts",
            str(out_video),
            f"--props={props_file}",
            "--codec=h264",
            "--pixel-format=yuv420p",
            "--crf=18",
        ]
        print(f"[STAGE render] Asset server on {base_url} | Output -> {out_video}")
        subprocess.run(cmd, check=True, cwd=str(REMOTION_DIR))
        return out_video
    finally:
        httpd.shutdown()
        httpd.server_close()


def _pick_sfx(category: str, index: int) -> Path | None:
    cat_dir = SFX_ROOT / category
    if not cat_dir.is_dir():
        return None
    files = sorted(
        p for p in cat_dir.iterdir() if p.is_file() and p.suffix.lower() in {".wav", ".mp3", ".m4a", ".flac"}
    )
    if not files:
        return None
    return files[index % len(files)]


def _pick_bgm(mood: str) -> Path | None:
    mood_dir = BGM_ROOT / mood
    if not mood_dir.is_dir():
        return None
    files = sorted(
        p for p in mood_dir.iterdir() if p.is_file() and p.suffix.lower() in {".wav", ".mp3", ".m4a", ".flac"}
    )
    return files[0] if files else None


def _resolve_bgm_segments(sb: dict, total_dur: float) -> list[dict]:
    """Resolve multi-act bgm_segments (supporting start_sec/end_sec or start_shot/end_shot) or single bgm_mood."""
    audio_cfg = sb.get("audio", {})
    default_vol = float(audio_cfg.get("bgm_volume_db", -18))
    shots = sb.get("shots", [])
    shot_map = {int(s["shot_id"]): s for s in shots}

    raw_segs = audio_cfg.get("bgm_segments")
    resolved: list[dict] = []
    if isinstance(raw_segs, list) and raw_segs:
        for seg in raw_segs:
            mood = str(seg.get("mood") or audio_cfg.get("bgm_mood", "tension")).strip().lower()
            bgm_file = _pick_bgm(mood)
            if bgm_file is None:
                print(f"[警告] BGM 情绪目录 '{mood}' 无可用文件，跳过该段。", file=sys.stderr)
                continue
            if "start_sec" in seg and seg["start_sec"] is not None:
                st = float(seg["start_sec"])
            elif "start_shot" in seg and int(seg["start_shot"]) in shot_map:
                st = float(shot_map[int(seg["start_shot"])].get("start_sec", 0.0))
            else:
                st = 0.0

            if "end_sec" in seg and seg["end_sec"] is not None:
                ed = float(seg["end_sec"])
            elif "end_shot" in seg and int(seg["end_shot"]) in shot_map:
                sh = shot_map[int(seg["end_shot"])]
                ed = float(sh.get("end_sec", float(sh.get("start_sec", 0.0)) + float(sh.get("duration_sec", 2.0))))
            else:
                ed = total_dur

            st = max(0.0, min(st, total_dur))
            ed = max(st + 0.5, min(ed, total_dur))
            resolved.append(
                {
                    "mood": mood,
                    "file": bgm_file,
                    "start_sec": round(st, 3),
                    "end_sec": round(ed, 3),
                    "volume_db": float(seg.get("volume_db", default_vol)),
                    "crossfade_sec": float(seg.get("crossfade_sec", 1.0)),
                }
            )
    if not resolved:
        mood = str(audio_cfg.get("bgm_mood", "tension")).strip().lower()
        bgm_file = _pick_bgm(mood)
        if bgm_file is not None:
            resolved.append(
                {
                    "mood": mood,
                    "file": bgm_file,
                    "start_sec": 0.0,
                    "end_sec": round(total_dur, 3),
                    "volume_db": default_vol,
                    "crossfade_sec": 0.0,
                }
            )
    return resolved


def _resolve_bgm_drops(sb: dict, total_dur: float) -> list[tuple[float, float]]:
    """Collect climax beat-drop silence windows [(start_sec, end_sec)] from audio.bgm_drops and shot.bgm_drop."""
    drops: list[tuple[float, float]] = []
    audio_cfg = sb.get("audio", {})
    for d in audio_cfg.get("bgm_drops") or []:
        st = float(d.get("start_sec", 0.0))
        dur = max(0.25, min(1.5, float(d.get("duration_sec", 0.5))))
        drops.append((max(0.0, st), min(total_dur, st + dur)))

    for sh in sb.get("shots", []):
        bd = sh.get("bgm_drop")
        if not bd:
            continue
        sh_start = float(sh.get("start_sec", 0.0))
        if isinstance(bd, bool):
            st = max(0.0, sh_start - 0.50)
            dur = 0.50
        elif isinstance(bd, dict):
            st = max(0.0, sh_start + float(bd.get("offset_sec", -0.50)))
            dur = max(0.25, min(1.5, float(bd.get("duration_sec", 0.50))))
        else:
            continue
        drops.append((st, min(total_dur, st + dur)))
    return sorted(drops)


def _build_beat_drop_volume_filter(drops: list[tuple[float, float]], ramp_sec: float = 0.025) -> str | None:
    """Build click-free FFmpeg volume expression that drops BGM to 0 during each climax beat-drop window."""
    if not drops:
        return None
    terms: list[str] = []
    for st, ed in drops:
        if ed <= st + 0.06:
            continue
        r = min(ramp_sec, (ed - st) * 0.2)
        s_in = round(st, 3)
        s_flat = round(st + r, 3)
        e_flat = round(ed - r, 3)
        e_out = round(ed, 3)
        term = (
            f"if(between(t,{s_in},{s_flat}),1-(t-{s_in})/{r:.3f},"
            f"if(between(t,{s_flat},{e_flat}),0,"
            f"if(between(t,{e_flat},{e_out}),(t-{e_flat})/{r:.3f},1)))"
        )
        terms.append(f"({term})")
    if not terms:
        return None
    expr = "*".join(terms)
    return f"volume='{expr}':eval=frame"


def stage_mix(
    project_dir: Path,
    external_dir: Path,
    color_grade: str | None,
) -> Path:
    sb, _ = load_storyboard(project_dir, prefer_synced=True)
    video_in = external_dir / "03_Remotion工程渲染" / "zelva_video_only.mp4"
    voice_in = external_dir / "01_音频与字幕" / "full_voiceover.mp3"
    out_dir = external_dir / "04_最终成片"
    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp4 = out_dir / "final_1080x1920_30fps.mp4"

    if not video_in.is_file():
        raise FileNotFoundError(f"找不到 Remotion 渲染视频：{video_in}")
    if not voice_in.is_file():
        raise FileNotFoundError(f"找不到主配音文件：{voice_in}")

    total_dur = probe_duration(video_in)
    audio_cfg = sb.get("audio", {})
    target_lufs = float(audio_cfg.get("target_lufs", -14))
    bgm_segments = _resolve_bgm_segments(sb, total_dur)
    bgm_drops = _resolve_bgm_drops(sb, total_dur)

    sfx_events: list[tuple[Path, int, float, str]] = []
    cat_counter: dict[str, int] = {}
    skipped_whooshes = 0
    for shot in sb.get("shots", []):
        shot_start = float(shot.get("start_sec", 0.0))
        trans_out = str(shot.get("transition_out") or "").lower()
        for cue in shot.get("sfx") or []:
            cat = str(cue.get("category", "")).strip().lower()
            # V2 Rule: Only allow whoosh on explicit whip_pan major transitions
            if cat == "whoosh" and not trans_out.startswith("whip_pan"):
                skipped_whooshes += 1
                continue
            idx = cat_counter.get(cat, 0)
            cat_counter[cat] = idx + 1
            sfx_path = _pick_sfx(cat, idx)
            if sfx_path is None:
                print(f"[警告] 音效分类 '{cat}' 下无可用文件，跳过。", file=sys.stderr)
                continue
            delay_ms = max(0, int(round((shot_start + float(cue.get("offset_sec", 0.0))) * 1000)))
            vol = float(cue.get("volume", 0.7))
            sfx_events.append((sfx_path, delay_ms, vol, cat))

    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    cmd: list[str] = [ffmpeg, "-y", "-v", "error", "-i", str(video_in), "-i", str(voice_in)]
    input_idx = 2

    bgm_inputs: list[tuple[int, dict]] = []
    for seg in bgm_segments:
        cmd.extend(["-stream_loop", "-1", "-i", str(seg["file"])])
        bgm_inputs.append((input_idx, seg))
        input_idx += 1

    sfx_inputs: list[tuple[int, int, float, str]] = []
    for path, delay_ms, vol, cat in sfx_events:
        cmd.extend(["-i", str(path)])
        sfx_inputs.append((input_idx, delay_ms, vol, cat))
        input_idx += 1

    filters: list[str] = []
    filters.append(
        "[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        "highpass=f=75,acompressor=threshold=-18dB:ratio=2.5:attack=10:release=120,"
        "asplit=2[vo_main][vo_sc]"
    )

    mix_labels = ["[vo_main]"]

    # Multi-act BGM bus with smooth crossfades + optional climax beat-drop silence + voiceover sidechain ducking
    if bgm_inputs:
        seg_labels: list[str] = []
        for idx_s, (b_idx, seg) in enumerate(bgm_inputs):
            st = float(seg["start_sec"])
            ed = float(seg["end_sec"])
            xf = float(seg.get("crossfade_sec", 1.0)) if len(bgm_inputs) > 1 else 0.0
            pad_start = max(0.0, st - (xf * 0.5 if idx_s > 0 else 0.0))
            pad_end = min(total_dur, ed + (xf * 0.5 if idx_s < len(bgm_inputs) - 1 else 0.0))
            seg_dur = max(0.4, pad_end - pad_start)
            fade_in_d = 0.4 if idx_s == 0 else min(xf, seg_dur * 0.4)
            fade_out_d = 1.2 if idx_s == len(bgm_inputs) - 1 else min(xf, seg_dur * 0.4)
            fade_out_st = max(0.0, seg_dur - fade_out_d)
            delay_ms = int(round(pad_start * 1000))
            lbl = f"[bgm_seg{idx_s}]"
            filters.append(
                f"[{b_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"atrim=duration={seg_dur:.3f},asetpts=PTS-STARTPTS,"
                f"volume={seg['volume_db']}dB,"
                f"afade=t=in:st=0:d={fade_in_d:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.3f},"
                f"adelay={delay_ms}|{delay_ms},apad=whole_dur={total_dur:.3f},atrim=duration={total_dur:.3f}{lbl}"
            )
            seg_labels.append(lbl)

        if len(seg_labels) == 1:
            bgm_combined_in = seg_labels[0]
        else:
            filters.append(
                f"{''.join(seg_labels)}amix=inputs={len(seg_labels)}:duration=first:dropout_transition=0:normalize=0[bgm_joined]"
            )
            bgm_combined_in = "[bgm_joined]"

        drop_filter = _build_beat_drop_volume_filter(bgm_drops)
        if drop_filter:
            filters.append(f"{bgm_combined_in}{drop_filter}[bgm_raw]")
        else:
            filters.append(f"{bgm_combined_in}anull[bgm_raw]")

        filters.append(
            "[bgm_raw][vo_sc]sidechaincompress=threshold=0.025:ratio=6:attack=25:release=320:makeup=1[bgm_ducked]"
        )
        mix_labels.append("[bgm_ducked]")

    for i, (s_idx, delay_ms, vol, cat) in enumerate(sfx_inputs):
        if cat == "whoosh":
            # V2 Rule: Soft low-passed whoosh strictly <= -14 dB (gain <= 0.19)
            gain = round(min(0.19, max(0.05, vol * 0.19)), 4)
            extra_eq = "lowpass=f=1800,"
        else:
            gain = round(min(0.55, max(0.08, vol * 0.45)), 4)
            extra_eq = ""
        filters.append(
            f"[{s_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"{extra_eq}volume={gain},adelay={delay_ms}|{delay_ms}[sfx{i}]"
        )
        mix_labels.append(f"[sfx{i}]")

    filters.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
        f"atrim=duration={total_dur:.3f},"
        f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11[aout]"
    )

    cmd.extend(["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[aout]"])

    if color_grade:
        cmd.extend(
            [
                "-vf",
                color_grade,
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
            ]
        )
    else:
        cmd.extend(["-c:v", "copy"])

    cmd.extend(
        [
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            str(final_mp4),
        ]
    )

    bgm_desc = "+".join(seg["mood"] for seg in bgm_segments) if bgm_segments else "none"
    print(
        f"[STAGE mix] Mixing voiceover + {len(sfx_inputs)} SFX (skipped {skipped_whooshes} non-whip whooshes) + "
        f"BGM({bgm_desc}, drops={len(bgm_drops)}) | color_grade={color_grade or 'OFF'} -> {final_mp4}"
    )
    subprocess.run(cmd, check=True)
    return final_mp4


def _ffmpeg_has_drawtext(ffmpeg: str) -> bool:
    res = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True)
    return " drawtext " in res.stdout


def _validate_srt_v2(srt_path: Path, min_cue_ms: int = 350) -> dict:
    if not srt_path.is_file():
        return {"exists": False, "blocks": 0, "issues": ["SRT file missing"]}
    text = srt_path.read_text(encoding="utf-8")
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    pat = re.compile(r"(\d+):(\d+):(\d+),(\d+)\s*-->\s*(\d+):(\d+):(\d+),(\d+)")
    prev_end = -1
    issues: list[str] = []
    short_cues = 0
    for idx, b in enumerate(blocks, 1):
        lines = b.splitlines()
        if len(lines) < 3:
            issues.append(f"Block {idx} malformed")
            continue
        m = pat.match(lines[1].strip())
        if not m:
            issues.append(f"Block {idx} bad timestamp")
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, m.groups())
        st = ((h1 * 60 + m1) * 60 + s1) * 1000 + ms1
        ed = ((h2 * 60 + m2) * 60 + s2) * 1000 + ms2
        body = " ".join(lines[2:]).strip()
        if not body:
            issues.append(f"Block {idx} empty")
        if ed <= st:
            issues.append(f"Block {idx} end<=start")
        if st < prev_end:
            issues.append(f"Block {idx} overlap ({st} < {prev_end})")
        if ed - st < min_cue_ms:
            short_cues += 1
        prev_end = ed
    return {
        "exists": True,
        "blocks": len(blocks),
        "short_cues_under_350ms": short_cues,
        "issues": issues,
        "pass": len(issues) == 0 and short_cues == 0,
    }


def stage_qc(project_dir: Path, external_dir: Path) -> Path:
    """V2 built-in automated 12-item QC audit + full-shots contact sheet (qc_all_shots_grid.png)."""
    sb, _ = load_storyboard(project_dir, prefer_synced=True)
    out_dir = external_dir / "04_最终成片"
    final_mp4 = out_dir / "final_1080x1920_30fps.mp4"
    if not final_mp4.is_file():
        raise FileNotFoundError(f"找不到最终成片：{final_mp4}")

    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    ffprobe = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"

    # 1. ffprobe stream & container audit
    probe_json = json.loads(
        subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration,size,bit_rate:stream=index,codec_type,codec_name,profile,pix_fmt,width,height,r_frame_rate,sample_rate,channels,duration",
                "-of",
                "json",
                str(final_mp4),
            ],
            text=True,
        )
    )
    streams = probe_json.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
    v_dur = float(v_stream.get("duration") or probe_json["format"]["duration"])
    a_dur = float(a_stream.get("duration") or probe_json["format"]["duration"])
    av_diff = round(abs(v_dur - a_dur), 4)

    # 2. Loudness, silence & black frame checks
    ebur_out = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(final_mp4), "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    lufs_match = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", ebur_out)
    peak_match = re.findall(r"\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", ebur_out)
    integrated_lufs = float(lufs_match[-1]) if lufs_match else None
    true_peak_dbfs = float(peak_match[-1]) if peak_match else None

    silence_out = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(final_mp4), "-af", "silencedetect=noise=-45dB:d=1.0", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    long_silences = re.findall(r"silence_start:\s*[\d.]+", silence_out)

    black_out = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(final_mp4), "-vf", "blackdetect=d=0.2:pix_th=0.10", "-an", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    black_events = re.findall(r"black_start:\s*[\d.]+", black_out)

    # 3. Build V2 All-Shots QC frame list (mid of every shot + cut arrival / lip-sync + every graphic_overlay)
    total_dur = float(probe_json["format"]["duration"])
    samples: list[tuple[float, str]] = []
    for shot in sb.get("shots", []):
        sid = int(shot["shot_id"])
        st = float(shot.get("start_sec", 0.0))
        dur = float(shot.get("duration_sec", 2.0))
        ed = min(total_dur - 0.05, st + dur)

        # Cut arrival / I2V lip-sync check frame
        if shot.get("type") == "i2v" or sid > 1:
            t_cut = min(ed, st + 0.14)
            tag = f"S{sid:02d} {'LIP' if shot.get('type') == 'i2v' else 'CUT'} {t_cut:.2f}s"
            samples.append((t_cut, tag))

        # Midpoint frame of every shot
        t_mid = min(ed, st + dur * 0.52)
        samples.append((t_mid, f"S{sid:02d} MID {t_mid:.2f}s"))

        # Graphic overlay peak frame (verify upper 1/3 anti-face-blocking & anti-caption-collision)
        if shot.get("graphic_overlay"):
            go = shot["graphic_overlay"]
            t_ov = min(ed, st + float(go.get("start_offset_sec", 0.25)) + float(go.get("duration_sec", 1.2)) * 0.45)
            samples.append((t_ov, f"S{sid:02d} OVL {t_ov:.2f}s"))

    # Deduplicate frames closer than 0.25s while keeping rich coverage
    deduped: list[tuple[float, str]] = []
    for ts, label in sorted(samples, key=lambda x: x[0]):
        if not deduped or abs(ts - deduped[-1][0]) >= 0.25 or "OVL" in label:
            deduped.append((max(0.05, min(total_dur - 0.05, ts)), label))

    qc_grid_path = out_dir / "qc_all_shots_grid.png"
    has_drawtext = _ffmpeg_has_drawtext(ffmpeg)
    cols = 4
    rows = max(1, math.ceil(len(deduped) / cols))

    with tempfile.TemporaryDirectory(prefix="zelva_qc_grid_") as tmp_str:
        tmp = Path(tmp_str)
        tile_paths: list[Path] = []
        for idx, (ts, label) in enumerate(deduped):
            tile_png = tmp / f"tile_{idx:03d}.png"
            safe_label = label.replace(":", "\\:").replace("'", "")
            vf = "scale=360:640"
            if has_drawtext:
                vf += (
                    f",drawbox=x=0:y=0:w=360:h=34:color=black@0.72:t=fill"
                    f",drawtext=text='{safe_label}':x=10:y=8:fontsize=20:fontcolor=yellow"
                )
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{ts:.3f}",
                    "-i",
                    str(final_mp4),
                    "-frames:v",
                    "1",
                    "-vf",
                    vf,
                    str(tile_png),
                ],
                check=True,
            )
            tile_paths.append(tile_png)

        # Pad remaining cells in last row with dark slate tiles so ffmpeg xstack/tile stays crisp
        cmd = [ffmpeg, "-y", "-v", "error"]
        for p in tile_paths:
            cmd.extend(["-i", str(p)])
        concat_in = "".join(f"[{i}:v]" for i in range(len(tile_paths)))
        fc = f"{concat_in}concat=n={len(tile_paths)}:v=1:a=0,tile={cols}x{rows}:padding=6:margin=6:color=0x101828[grid]"
        cmd.extend(["-filter_complex", fc, "-map", "[grid]", "-frames:v", "1", str(qc_grid_path)])
        subprocess.run(cmd, check=True)

    srt_audit = _validate_srt_v2(external_dir / "01_音频与字幕" / "captions.srt")
    sync_audit = sb.get("timeline", {}).get("sync_audit") or {}

    report = {
        "qc_version": "v2",
        "video_path": str(final_mp4),
        "qc_grid_path": str(qc_grid_path),
        "qc_grid_tiles": len(deduped),
        "size_bytes": int(probe_json["format"]["size"]),
        "resolution": f"{v_stream.get('width')}x{v_stream.get('height')}",
        "video_codec": f"{v_stream.get('codec_name')} ({v_stream.get('pix_fmt')})",
        "fps": v_stream.get("r_frame_rate"),
        "audio_codec": f"{a_stream.get('codec_name')} ({a_stream.get('sample_rate')}Hz, {a_stream.get('channels')}ch)",
        "video_duration_sec": round(v_dur, 3),
        "audio_duration_sec": round(a_dur, 3),
        "av_duration_diff_sec": av_diff,
        "integrated_lufs": integrated_lufs,
        "true_peak_dbfs": true_peak_dbfs,
        "long_silence_count": len(long_silences),
        "black_frame_count": len(black_events),
        "srt_audit": srt_audit,
        "clock_sync_audit": sync_audit,
        "checks": {
            "resolution_1080x1920": v_stream.get("width") == 1080 and v_stream.get("height") == 1920,
            "av_sync_within_0_2s": av_diff <= 0.2,
            "lufs_within_minus14_pm_0_5": (
                integrated_lufs is not None and -14.5 <= integrated_lufs <= -13.5
            ),
            "true_peak_under_minus1": true_peak_dbfs is not None and true_peak_dbfs <= -1.0,
            "zero_long_silence": len(long_silences) == 0,
            "zero_black_frames": len(black_events) == 0,
            "srt_clean": bool(srt_audit.get("pass")),
            "cut_alignment_within_120ms": bool(sync_audit.get("within_120ms_spec", True)),
        },
    }
    report["all_automated_checks_pass"] = all(report["checks"].values())
    report_path = out_dir / "qc_report_v2.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[STAGE qc V2] Grid ({len(deduped)} tiles, {cols}x{rows}) -> {qc_grid_path}\n"
        f"[STAGE qc V2] Report -> {report_path} | all_pass={report['all_automated_checks_pass']}"
    )
    return qc_grid_path


def main() -> int:
    args = parse_args()
    project_dir = args.project_dir.resolve()
    sb, _ = load_storyboard(project_dir, prefer_synced=False)
    external_dir = resolve_external_dir(sb, project_dir, args.external_dir)

    if args.stage in {"audio", "all"}:
        stage_audio(project_dir, external_dir, args.narrator_rate, args.fallback_gcp)
    if args.stage in {"assets", "all"}:
        stage_assets(
            project_dir=project_dir,
            external_dir=external_dir,
            image_backend=args.image_backend,
            image_width=args.image_width,
            image_height=args.image_height,
            image_steps=args.image_steps,
            modal_app=args.modal_app,
            confirm_spend=args.confirm_spend,
            overwrite=args.overwrite,
        )
    if args.stage in {"render", "all"}:
        stage_render(project_dir, external_dir, args.embed_voiceover)
    if args.stage in {"mix", "all"}:
        grade = None if args.no_color_grade else (args.color_grade or DEFAULT_COLOR_GRADE)
        stage_mix(project_dir, external_dir, color_grade=grade)
        if not args.skip_qc:
            stage_qc(project_dir, external_dir)
    if args.stage == "qc":
        stage_qc(project_dir, external_dir)

    print(f"[DONE] Stage '{args.stage}' completed for {project_dir.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
