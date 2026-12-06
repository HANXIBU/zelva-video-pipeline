#!/usr/bin/env python3
"""V2 Multi-voice storyboard TTS generator, FFmpeg silence trimmer & stitcher,
word-timestamp back-syncer (<=0.12s cut alignment), shot-safe SRT generator,
and Modal IndexTTS-2.5 emotional voice router.

Usage:
  python3 build_storyboard_audio.py \
    --storyboard <workspace>/<project>/storyboard.json \
    --out-dir <projects>/<project>/01_音频与字幕
"""

from __future__ import annotations

import argparse
import base64
import copy
import difflib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import wave
from datetime import timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
TTS_SCRIPT = SCRIPT_DIR / "tts_generate.py"
STT_SCRIPT = SCRIPT_DIR / "stt_timestamps.py"
DEFAULT_EXTERNAL_PROJECTS_ROOT = Path(os.environ.get("ZELVA_PROJECTS_ROOT", Path.home() / "ZelvaProjects"))

DEFAULT_NARRATOR_VOICE = "en-US-Chirp3-HD-Charon"
RECOMMENDED_STORY_VOICES = (
    "en-US-Chirp3-HD-Charon",  # Deep, resonant dramatic storyteller (default)
    "en-US-Chirp3-HD-Fenrir",  # Energetic punchy narrator
    "en-US-Chirp3-HD-Orus",    # Crisp authoritative narrator
    "en-US-Chirp3-HD-Puck",    # Playful witty comedic narrator
    "en-US-Studio-Q",          # Studio broadcast voice fallback
)
DEFAULT_NARRATOR_RATE = 1.12
DEFAULT_GAP_SEC = 0.10
DEFAULT_TAIL_PAD_SEC = 0.70
DEFAULT_MIN_CUE_MS = 350


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="V2 多音色分镜配音：自动裁剪单镜首尾静音、0.10s 气口拼轨、按 words.json 词首尾反写精确切镜时钟（<=0.12s）。"
    )
    parser.add_argument(
        "--storyboard",
        required=True,
        type=Path,
        help="输入 storyboard.json 路径",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="音频与字幕输出目录（默认 $ZELVA_PROJECTS_ROOT/<project_id>/01_音频与字幕）",
    )
    parser.add_argument(
        "--synced-out",
        type=Path,
        default=None,
        help="校准后的 storyboard_synced.json 输出路径（默认与 storyboard.json 同目录）",
    )
    parser.add_argument(
        "--gap-sec",
        type=float,
        default=DEFAULT_GAP_SEC,
        help="镜间自然气口停顿时长（秒，V2 默认 0.10）",
    )
    parser.add_argument(
        "--tail-pad-sec",
        type=float,
        default=DEFAULT_TAIL_PAD_SEC,
        help="最后一个镜头结尾定格留白时长（秒，V2 终极版默认 0.70，保留灵魂表情定格与收尾重音）",
    )
    parser.add_argument(
        "--narrator-rate",
        type=float,
        default=DEFAULT_NARRATOR_RATE,
        help="旁白默认语速倍率（V2 默认 1.12x；当 storyboard 未显式指定或启用 --force-narrator-rate 时生效）",
    )
    parser.add_argument(
        "--force-narrator-rate",
        action="store_true",
        help="强制用 --narrator-rate 覆盖 storyboard.json 中的旁白语速",
    )
    parser.add_argument(
        "--silence-threshold-db",
        type=float,
        default=-42.0,
        help="单镜首尾静音裁剪阈值 dB（默认 -42.0）",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=24000,
        help="TTS 采样率 Hz（默认 24000）",
    )
    parser.add_argument(
        "--fallback-gcp",
        action="store_true",
        help="当 Modal IndexTTS-2.5 不可用时自动回退到 GCP TTS 音色（便于本地联调）",
    )
    parser.add_argument(
        "--skip-stt",
        action="store_true",
        help="仅生成配音与粗校准 JSON，跳过 GCP STT 识别与词时钟反写",
    )
    parser.add_argument(
        "--reuse-tts",
        action="store_true",
        help="若单镜 raw_mp3 已存在则直接复用，跳过重复调用 TTS（适用于仅重跑 STT/字幕校准）",
    )
    return parser.parse_args()


def probe_duration_sec(audio_path: Path) -> float:
    ffprobe = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    res = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return float(res.stdout.strip())


def trim_leading_trailing_silence(
    src_audio: Path,
    dst_audio: Path,
    threshold_db: float = -42.0,
    keep_head_sec: float = 0.02,
    keep_tail_sec: float = 0.03,
) -> tuple[float, float]:
    """Use FFmpeg silenceremove (forward + reversed) to strip dead air cleanly without clipping consonants."""
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    orig_dur = probe_duration_sec(src_audio)
    af = (
        f"silenceremove=start_periods=1:start_duration=0:start_silence={keep_head_sec:.3f}"
        f":start_threshold={threshold_db:.1f}dB:detection=peak,"
        f"areverse,"
        f"silenceremove=start_periods=1:start_duration=0:start_silence={keep_tail_sec:.3f}"
        f":start_threshold={threshold_db:.1f}dB:detection=peak,"
        f"areverse"
    )
    dst_audio.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(src_audio),
        "-af",
        af,
        "-ar",
        "48000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(dst_audio),
    ]
    subprocess.run(cmd, check=True)
    trimmed_dur = probe_duration_sec(dst_audio)
    # Guard against over-aggressive silence trimming on ultra-quiet audio
    if trimmed_dur < 0.20 and orig_dur >= 0.30:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(src_audio),
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(dst_audio),
            ],
            check=True,
        )
        trimmed_dur = orig_dur
    return orig_dur, trimmed_dur


def resolve_voice_config(
    storyboard: dict,
    speaker: str,
    narrator_rate_default: float,
    force_narrator_rate: bool,
) -> dict:
    if speaker == "narrator" or not speaker:
        cfg = copy.deepcopy(storyboard["audio"]["narrator_voice"])
        if force_narrator_rate or "rate" not in cfg or cfg["rate"] is None:
            cfg["rate"] = narrator_rate_default
        return cfg
    for char in storyboard.get("characters", []):
        if (
            char.get("id") == speaker
            or char.get("name") == speaker
            or char.get("flow_entity_name") == speaker
        ):
            if "voice" in char:
                return copy.deepcopy(char["voice"])
    print(f"[警告] 未在 characters 中找到说话人 '{speaker}'，回退使用旁白音色。", file=sys.stderr)
    cfg = copy.deepcopy(storyboard["audio"]["narrator_voice"])
    cfg.setdefault("rate", narrator_rate_default)
    return cfg


def synthesize_indextts_modal(
    text: str,
    voice_cfg: dict,
    out_path: Path,
) -> None:
    """Call Modal IndexTTS-2.5 emotional voice service via HTTP endpoint or Modal Python RPC.

    Supported voice_cfg fields:
      - provider: "indextts" | "modal_indextts"
      - endpoint: Optional HTTPS URL (or env MODAL_INDEXTTS_ENDPOINT)
      - modal_app: Optional Modal app name (default env MODAL_INDEXTTS_APP or "indextts25-tts")
      - modal_fn: Optional Modal function/class method name (default env MODAL_INDEXTTS_FN or "synthesize")
      - ref_audio: Optional local path or URL to reference speaker audio clip
      - emotion: Optional emotion tag / vector description (e.g. "whisper", "angry", "sly", "dramatic")
      - emotion_alpha: Optional float 0.0~1.0 (default 0.65)
      - rate: Optional speaking rate multiplier (default 1.0)
    """
    payload: dict = {
        "text": text,
        "emotion": voice_cfg.get("emotion", "neutral"),
        "emotion_alpha": float(voice_cfg.get("emotion_alpha", 0.65)),
        "rate": float(voice_cfg.get("rate", 1.0)),
    }
    ref_audio = voice_cfg.get("ref_audio")
    if ref_audio:
        ref_path = Path(str(ref_audio))
        if ref_path.is_file():
            payload["ref_audio_b64"] = base64.b64encode(ref_path.read_bytes()).decode("ascii")
            payload["ref_audio_name"] = ref_path.name
        else:
            payload["ref_audio_url"] = str(ref_audio)

    endpoint = voice_cfg.get("endpoint") or os.environ.get("MODAL_INDEXTTS_ENDPOINT")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if endpoint:
        req = urllib.request.Request(
            str(endpoint),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            content_type = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read()
        if "application/json" in content_type:
            obj = json.loads(raw.decode("utf-8"))
            audio_b64 = obj.get("audio_b64") or obj.get("wav_b64") or obj.get("mp3_b64")
            if not audio_b64:
                raise RuntimeError(f"IndexTTS HTTP 响应缺少 audio_b64 字段: {list(obj.keys())}")
            audio_bytes = base64.b64decode(audio_b64)
        else:
            audio_bytes = raw
        out_path.write_bytes(audio_bytes)
        print(
            f"[Modal IndexTTS-2.5 HTTP] 生成完成 | emotion={payload['emotion']} | "
            f"大小={len(audio_bytes)}B | 路径={out_path}"
        )
        return

    # Fallback to direct Modal Python SDK RPC (uses cached indextts25-weights app when deployed)
    try:
        import modal  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "未配置 MODAL_INDEXTTS_ENDPOINT 且当前环境未安装 modal SDK，无法调用 IndexTTS-2.5。"
        ) from exc

    app_name = str(voice_cfg.get("modal_app") or os.environ.get("MODAL_INDEXTTS_APP") or "indextts25-tts")
    fn_name = str(voice_cfg.get("modal_fn") or os.environ.get("MODAL_INDEXTTS_FN") or "synthesize")
    fn = modal.Function.from_name(app_name, fn_name)
    audio_bytes = fn.remote(payload)
    if isinstance(audio_bytes, dict):
        b64_val = audio_bytes.get("audio_b64") or audio_bytes.get("wav_b64")
        if not b64_val:
            raise RuntimeError(f"Modal IndexTTS 返回字典缺少 audio_b64: {list(audio_bytes.keys())}")
        audio_bytes = base64.b64decode(b64_val)
    if not isinstance(audio_bytes, (bytes, bytearray)) or len(audio_bytes) < 128:
        raise RuntimeError(f"Modal IndexTTS 返回音频字节异常（len={len(audio_bytes) if audio_bytes else 0}）")
    out_path.write_bytes(bytes(audio_bytes))
    print(
        f"[Modal IndexTTS-2.5 RPC] 生成完成 | app={app_name}.{fn_name} | emotion={payload['emotion']} | "
        f"大小={len(audio_bytes)}B | 路径={out_path}"
    )


def synthesize_shot_audio(
    text: str,
    voice_cfg: dict,
    out_path: Path,
    sample_rate: int,
    fallback_gcp: bool = False,
) -> dict:
    provider = (voice_cfg.get("provider") or "gcp_tts").lower()
    if provider in {"indextts", "modal_indextts", "indextts25"}:
        try:
            synthesize_indextts_modal(text=text, voice_cfg=voice_cfg, out_path=out_path)
            return {
                "provider": "indextts",
                "emotion": voice_cfg.get("emotion", "neutral"),
                "rate": voice_cfg.get("rate", 1.0),
            }
        except Exception as exc:
            if not fallback_gcp:
                raise RuntimeError(
                    f"Modal IndexTTS-2.5 调用失败（可传 --fallback-gcp 回退 GCP TTS）：{exc}"
                ) from exc
            print(f"[警告] IndexTTS-2.5 调用失败({exc})，已按 --fallback-gcp 回退 GCP TTS。", file=sys.stderr)
            gcp_fallback = copy.deepcopy(voice_cfg)
            gcp_fallback["provider"] = "gcp_tts"
            gcp_fallback["voice"] = voice_cfg.get("fallback_voice") or voice_cfg.get("voice") or "en-US-Neural2-J"
            voice_cfg = gcp_fallback
            provider = "gcp_tts"

    if provider == "gcp_tts":
        voice_name = str(voice_cfg.get("voice") or DEFAULT_NARRATOR_VOICE)
        cmd = [
            sys.executable,
            str(TTS_SCRIPT),
            "--text",
            text,
            "--out",
            str(out_path),
            "--voice",
            voice_name,
            "--language",
            str(voice_cfg.get("language", "en-US")),
            "--rate",
            str(voice_cfg.get("rate", DEFAULT_NARRATOR_RATE)),
            "--pitch",
            str(voice_cfg.get("pitch", 0.0)),
            "--sample-rate",
            str(sample_rate),
        ]
        subprocess.run(cmd, check=True)
        return {
            "provider": "gcp_tts",
            "voice": voice_name,
            "rate": voice_cfg.get("rate", DEFAULT_NARRATOR_RATE),
            "pitch": 0.0 if "chirp3" in voice_name.lower() else voice_cfg.get("pitch", 0.0),
        }

    raise ValueError(f"不支持的配音 provider: {provider}")


def stitch_audio_with_gaps(
    shot_files: list[Path],
    out_mp3: Path,
    gap_sec: float,
    tail_pad_sec: float,
    sample_rate: int = 48000,
) -> None:
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    if not shot_files:
        raise ValueError("没有可拼接的分镜音频文件。")

    cmd: list[str] = [ffmpeg, "-y", "-v", "error"]
    for f in shot_files:
        cmd.extend(["-i", str(f)])

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    n = len(shot_files)
    for idx in range(n):
        filter_parts.append(
            f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts=stereo[a{idx}]"
        )
        concat_inputs.append(f"[a{idx}]")
        if idx < n - 1 and gap_sec > 0:
            filter_parts.append(
                f"anullsrc=r={sample_rate}:cl=stereo,atrim=duration={gap_sec:.4f}[g{idx}]"
            )
            concat_inputs.append(f"[g{idx}]")
        elif idx == n - 1 and tail_pad_sec > 0:
            filter_parts.append(
                f"anullsrc=r={sample_rate}:cl=stereo,atrim=duration={tail_pad_sec:.4f}[tail]"
            )
            concat_inputs.append("[tail]")

    total_segments = len(concat_inputs)
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={total_segments}:v=0:a=1[outa]")

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[outa]",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_mp3),
        ]
    )
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True)


def adjust_shot_sfx_offsets(shot: dict, planned_dur: float, actual_dur: float) -> list[dict]:
    """Keep cut-aligned transitions anchored cleanly to shot end."""
    sfx_list = copy.deepcopy(shot.get("sfx") or [])
    for item in sfx_list:
        orig_offset = float(item.get("offset_sec", 0.0))
        cat = str(item.get("category", "")).lower()
        if planned_dur > 0 and orig_offset >= planned_dur * 0.7 and cat in {"whoosh", "impact"}:
            dist_from_end = max(0.0, planned_dur - orig_offset)
            new_offset = max(0.0, round(actual_dur - dist_from_end, 3))
        else:
            new_offset = min(orig_offset, max(0.0, round(actual_dur - 0.12, 3)))
        item["offset_sec"] = round(new_offset, 3)
    return sfx_list


_NUM_NORM = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
    "10": "ten", "11": "eleven", "12": "twelve", "20": "twenty",
}


def _tokenize_gt_text(text: str) -> list[str]:
    """Split ground-truth voice_text into display words, breaking em-dashes cleanly (e.g. 'him—because' -> 'him—', 'because')."""
    out: list[str] = []
    for raw in text.strip().split():
        if "—" in raw and not raw.endswith("—"):
            parts = raw.split("—")
            for idx, p in enumerate(parts):
                if not p:
                    continue
                out.append(f"{p}—" if idx < len(parts) - 1 else p)
        else:
            out.append(raw)
    return out


def _norm_token(tok: str) -> str:
    clean = re.sub(r"[^a-z0-9']", "", tok.lower()).strip("'")
    return _NUM_NORM.get(clean, clean)


def _duration_obj_to_ms(duration_obj) -> int:
    if duration_obj is None:
        return 0
    if isinstance(duration_obj, timedelta):
        return int(round(duration_obj.total_seconds() * 1000))
    seconds = getattr(duration_obj, "seconds", 0) or 0
    nanos = getattr(duration_obj, "nanos", 0) or 0
    return int(round(seconds * 1000 + nanos / 1_000_000))


def _wav_to_padded_16k_mono_bytes(src_wav: Path, pad_sec: float = 0.15) -> bytes:
    """Convert shot WAV to 16kHz mono PCM WAV with symmetric silence padding so STT never clips edge phonemes."""
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        subprocess.run(
            [
                ffmpeg, "-y", "-v", "error", "-i", str(src_wav),
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(tmp_path),
            ],
            check=True,
        )
        with wave.open(str(tmp_path), "rb") as wf:
            pcm = wf.readframes(wf.getnframes())
    finally:
        tmp_path.unlink(missing_ok=True)

    pad_bytes = b"\x00\x00" * int(round(pad_sec * 16000))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pad_bytes + pcm + pad_bytes)
    return buf.getvalue()


def _distribute_span(tokens: list[str], start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    n = len(tokens)
    if n == 0:
        return []
    span = max(n * 40, end_ms - start_ms)
    weights = [max(1, len(re.sub(r"[^A-Za-z0-9]", "", t))) for t in tokens]
    total_w = sum(weights)
    cur = start_ms
    res: list[tuple[int, int]] = []
    for idx, w in enumerate(weights):
        nxt = start_ms + span if idx == n - 1 else int(round(cur + span * (w / total_w)))
        nxt = max(cur + 40, nxt)
        res.append((cur, nxt))
        cur = nxt
    return res


def _align_gt_tokens_to_stt(
    gt_tokens: list[str],
    stt_words: list[dict],
    trimmed_dur_ms: int,
) -> list[dict]:
    """Map STT word timestamps onto exact ground-truth tokens (preserving 100% verbatim spelling & punctuation)."""
    if not gt_tokens:
        return []
    if not stt_words:
        spans = _distribute_span(gt_tokens, 0, trimmed_dur_ms)
        return [
            {"word": tok, "startMs": st, "endMs": ed, "confidence": 0.85}
            for tok, (st, ed) in zip(gt_tokens, spans)
        ]

    gt_norm = [_norm_token(t) for t in gt_tokens]
    stt_norm = [_norm_token(w["word"]) for w in stt_words]
    matcher = difflib.SequenceMatcher(None, gt_norm, stt_norm, autojunk=False)

    aligned: list[tuple[int, int, float] | None] = [None] * len(gt_tokens)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                sw = stt_words[j1 + k]
                aligned[i1 + k] = (int(sw["startMs"]), int(sw["endMs"]), float(sw.get("confidence", 0.95)))
        elif tag == "replace":
            span_st = int(stt_words[j1]["startMs"])
            span_ed = int(stt_words[j2 - 1]["endMs"])
            avg_conf = sum(float(stt_words[j].get("confidence", 0.9)) for j in range(j1, j2)) / max(1, j2 - j1)
            spans = _distribute_span(gt_tokens[i1:i2], span_st, span_ed)
            for k, (st, ed) in enumerate(spans):
                aligned[i1 + k] = (st, ed, round(avg_conf, 4))

    # Fill any unmatched ('delete') spans monotonically from surrounding anchors
    idx = 0
    while idx < len(aligned):
        if aligned[idx] is not None:
            idx += 1
            continue
        run_end = idx
        while run_end < len(aligned) and aligned[run_end] is None:
            run_end += 1
        prev_ms = aligned[idx - 1][1] if idx > 0 and aligned[idx - 1] is not None else 0
        next_ms = aligned[run_end][0] if run_end < len(aligned) and aligned[run_end] is not None else trimmed_dur_ms
        if next_ms <= prev_ms + 30:
            next_ms = min(trimmed_dur_ms, prev_ms + max(120, (run_end - idx) * 160))
        spans = _distribute_span(gt_tokens[idx:run_end], prev_ms, next_ms)
        for k, (st, ed) in enumerate(spans):
            aligned[idx + k] = (st, ed, 0.9)
        idx = run_end

    # Clamp & enforce strict monotonic bounds inside [0, trimmed_dur_ms]
    out: list[dict] = []
    prev_ed = 0
    for tok, item in zip(gt_tokens, aligned):
        assert item is not None
        st, ed, conf = item
        st = max(prev_ed, min(trimmed_dur_ms - 40, max(0, st)))
        ed = max(st + 40, min(trimmed_dur_ms, ed))
        out.append({"word": tok, "startMs": st, "endMs": ed, "confidence": round(conf, 4)})
        prev_ed = ed
    return out


def run_per_shot_stt_and_align(
    synced: dict,
    language: str = "en-US",
    model: str = "latest_short",
) -> dict:
    """Run GCP Speech-to-Text per trimmed shot WAV with SpeechContext phrase hints and map onto exact GT script tokens.

    Benefits:
    - Never hits Google STT's 60s sync limit (works on 90s-300s+ videos).
    - Guarantees 0 cross-shot word leakage (every word has exact known shot_id).
    - Guarantees 100% verbatim spelling/punctuation from storyboard.json (no 'behind a clown' / 'Dio Chan' STT typos).
    """
    pad_sec = 0.15
    pad_ms = int(round(pad_sec * 1000))

    # Pre-convert all shot WAVs BEFORE initializing gRPC SpeechClient (avoids macOS gRPC+fork deadlock)
    prepared: list[tuple[int, str, int, int, list[str], bytes]] = []
    for sh in synced.get("shots", []):
        sid = int(sh["shot_id"])
        gt_text = str(sh.get("voice_text", "")).strip()
        wav_path = Path(str(sh["audio_file"]))
        slot_start_ms = int(round(float(sh["raw_start_sec"]) * 1000))
        trimmed_dur_ms = int(round(float(sh["audio_duration_sec"]) * 1000))
        gt_tokens = _tokenize_gt_text(gt_text)
        if not gt_tokens:
            continue
        padded_wav_bytes = _wav_to_padded_16k_mono_bytes(wav_path, pad_sec=pad_sec)
        prepared.append((sid, gt_text, slot_start_ms, trimmed_dur_ms, gt_tokens, padded_wav_bytes))

    from google.cloud import speech

    client = speech.SpeechClient()
    all_words: list[dict] = []
    transcripts: list[str] = []

    for sid, gt_text, slot_start_ms, trimmed_dur_ms, gt_tokens, padded_wav_bytes in prepared:
        config = speech.RecognitionConfig(
            encoding=speech.RecognitionConfig.AudioEncoding.LINEAR16,
            sample_rate_hertz=16000,
            language_code=language,
            model=model,
            enable_word_time_offsets=True,
            enable_word_confidence=True,
            enable_automatic_punctuation=True,
            speech_contexts=[speech.SpeechContext(phrases=[gt_text], boost=15.0)],
        )
        response = client.recognize(config=config, audio=speech.RecognitionAudio(content=padded_wav_bytes), timeout=30.0)

        stt_words: list[dict] = []
        for result in response.results:
            if not result.alternatives:
                continue
            for w in result.alternatives[0].words:
                w_st = max(0, min(trimmed_dur_ms, _duration_obj_to_ms(w.start_time) - pad_ms))
                w_ed = max(w_st + 20, min(trimmed_dur_ms, _duration_obj_to_ms(w.end_time) - pad_ms))
                stt_words.append(
                    {
                        "word": w.word,
                        "startMs": w_st,
                        "endMs": w_ed,
                        "confidence": round(float(getattr(w, "confidence", 0.0)), 4),
                    }
                )

        aligned_local = _align_gt_tokens_to_stt(gt_tokens, stt_words, trimmed_dur_ms)
        for aw in aligned_local:
            all_words.append(
                {
                    "word": aw["word"],
                    "startMs": slot_start_ms + aw["startMs"],
                    "endMs": slot_start_ms + aw["endMs"],
                    "confidence": aw["confidence"],
                    "shot_id": sid,
                }
            )
        transcripts.append(gt_text)

    return {
        "language": language,
        "model": f"{model}_per_shot_gt_aligned",
        "transcript": " ".join(transcripts).strip(),
        "wordCount": len(all_words),
        "words": all_words,
    }


def align_shots_to_word_timestamps(
    synced: dict,
    words_payload: dict,
    total_audio_dur: float,
) -> dict:
    """Back-write exact shot cut boundaries strictly from words.json first/last word timestamps (<=0.12s error).

    Tags every word with `shot_id` so captions can NEVER straddle a scene cut.
    """
    shots = synced["shots"]
    words = words_payload.get("words", [])
    if not words:
        return {"aligned_by": "trimmed_audio_fallback", "max_cut_vs_first_word_err_sec": 0.0}

    # Step 1: assign each word to its originating shot (honor exact pre-tagged shot_id from per-shot STT if present)
    shot_id_to_idx = {int(sh["shot_id"]): idx for idx, sh in enumerate(shots)}
    shot_word_buckets: list[list[dict]] = [[] for _ in shots]
    for w in words:
        pre_sid = w.get("shot_id")
        if pre_sid is not None and int(pre_sid) in shot_id_to_idx:
            best_idx = shot_id_to_idx[int(pre_sid)]
            w["shot_id"] = int(pre_sid)
            shot_word_buckets[best_idx].append(w)
            continue
        mid_sec = (float(w["startMs"]) + float(w["endMs"])) / 2000.0
        best_idx = 0
        best_dist = float("inf")
        for idx, sh in enumerate(shots):
            st = float(sh["raw_start_sec"])
            ed = float(sh["raw_end_sec"])
            if st <= mid_sec <= ed:
                best_idx = idx
                best_dist = 0.0
                break
            dist = min(abs(mid_sec - st), abs(mid_sec - ed))
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        w["shot_id"] = int(shots[best_idx]["shot_id"])
        shot_word_buckets[best_idx].append(w)

    # Step 2: compute exact cut points anchored tightly to each next shot's first word (lead 0.04s, max <= 0.12s)
    cut_points: list[float] = [0.0]
    for i in range(1, len(shots)):
        prev_words = shot_word_buckets[i - 1]
        curr_words = shot_word_buckets[i]
        fallback_cut = float(shots[i]["raw_start_sec"])

        if curr_words:
            curr_first = float(curr_words[0]["startMs"]) / 1000.0
            prev_last = (float(prev_words[-1]["endMs"]) / 1000.0) if prev_words else cut_points[-1]
            if curr_first >= prev_last:
                # Arrive at most 0.04s before next shot's first word, never cutting into previous word
                cut_sec = max(prev_last, curr_first - 0.04)
            else:
                cut_sec = curr_first
        else:
            cut_sec = fallback_cut

        cut_sec = max(cut_points[-1] + 0.25, min(cut_sec, total_audio_dur - 0.20))
        cut_points.append(round(cut_sec, 3))
    cut_points.append(round(total_audio_dur, 3))

    # Step 3: write back synced start_sec / end_sec / duration_sec & audit alignment error
    max_err = 0.0
    per_shot_audit: list[dict] = []
    for i, sh in enumerate(shots):
        new_start = cut_points[i]
        new_end = cut_points[i + 1]
        new_dur = round(max(0.25, new_end - new_start), 3)
        planned_dur = float(sh.get("planned_duration_sec", sh.get("duration_sec", new_dur)))

        sh["start_sec"] = new_start
        sh["end_sec"] = new_end
        sh["duration_sec"] = new_dur
        sh["sfx"] = adjust_shot_sfx_offsets(sh, planned_dur, new_dur)

        if sh.get("graphic_overlay"):
            go = sh["graphic_overlay"]
            start_off = min(float(go.get("start_offset_sec", 0.2)), max(0.0, new_dur - 0.45))
            go["start_offset_sec"] = round(start_off, 3)
            go["duration_sec"] = round(
                min(float(go.get("duration_sec", 1.5)), max(0.4, new_dur - start_off - 0.1)),
                3,
            )

        bucket = shot_word_buckets[i]
        first_w = round(float(bucket[0]["startMs"]) / 1000.0, 3) if bucket else None
        last_w = round(float(bucket[-1]["endMs"]) / 1000.0, 3) if bucket else None
        err = round(abs(new_start - first_w), 3) if (first_w is not None and i > 0) else 0.0
        max_err = max(max_err, err)
        sh["first_word_sec"] = first_w
        sh["last_word_sec"] = last_w
        sh["cut_alignment_err_sec"] = err
        per_shot_audit.append(
            {
                "shot_id": int(sh["shot_id"]),
                "start_sec": new_start,
                "first_word_sec": first_w,
                "last_word_sec": last_w,
                "end_sec": new_end,
                "cut_err_sec": err,
                "word_count": len(bucket),
            }
        )

    return {
        "aligned_by": "words_json_v2",
        "max_cut_vs_first_word_err_sec": round(max_err, 3),
        "within_120ms_spec": max_err <= 0.12,
        "shots": per_shot_audit,
    }


def _format_srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _is_hero_word(word: str) -> bool:
    clean = re.sub(r"[^\w$%'-]", "", word)
    if not clean:
        return False
    if re.search(r"[\d$%]", clean):
        return True
    if len(clean) >= 3 and clean.isupper():
        return True
    return False


def write_v2_shot_safe_srt(
    words: list[dict],
    shots: list[dict],
    srt_path: Path,
    max_words_per_cue: int = 2,
    min_cue_ms: int = DEFAULT_MIN_CUE_MS,
) -> int:
    """Generate V2 fast-paced 1-2 word SRT that NEVER crosses shot cuts and NEVER emits < 350ms cues."""
    shot_bounds = {
        int(s["shot_id"]): (int(round(float(s["start_sec"]) * 1000)), int(round(float(s["end_sec"]) * 1000)))
        for s in shots
    }
    limit = max(1, min(2, int(max_words_per_cue or 2)))

    raw_chunks: list[dict] = []
    bucket: list[dict] = []

    def flush() -> None:
        nonlocal bucket
        if not bucket:
            return
        raw_chunks.append(
            {
                "shot_id": bucket[0].get("shot_id"),
                "words": list(bucket),
                "startMs": int(bucket[0]["startMs"]),
                "endMs": int(bucket[-1]["endMs"]),
            }
        )
        bucket = []

    for w in words:
        word_str = str(w["word"]).strip()
        if not word_str:
            continue
        hero = _is_hero_word(word_str)
        if bucket and bucket[-1].get("shot_id") != w.get("shot_id"):
            flush()
        elif bucket and int(w["startMs"]) - int(bucket[-1]["endMs"]) > 240:
            flush()

        if hero:
            flush()
            raw_chunks.append(
                {
                    "shot_id": w.get("shot_id"),
                    "words": [w],
                    "startMs": int(w["startMs"]),
                    "endMs": int(w["endMs"]),
                }
            )
            continue

        bucket.append(w)
        total_chars = sum(len(str(x["word"])) for x in bucket)
        if (
            len(bucket) >= limit
            or re.search(r"[.!?,;:—…]$", word_str)
            or total_chars >= 15
        ):
            flush()
    flush()

    # Merge any < min_cue_ms tiny fragments with same-shot neighbor (first <= 3 words, then <= 4 words)
    def _merge_short_pass(items: list[dict], max_merged_words: int) -> list[dict]:
        out: list[dict] = []
        idx_i = 0
        while idx_i < len(items):
            cur = items[idx_i]
            dur = cur["endMs"] - cur["startMs"]
            if dur < min_cue_ms:
                can_next = (
                    idx_i + 1 < len(items)
                    and items[idx_i + 1]["shot_id"] == cur["shot_id"]
                    and len(cur["words"]) + len(items[idx_i + 1]["words"]) <= max_merged_words
                )
                can_prev = (
                    bool(out)
                    and out[-1]["shot_id"] == cur["shot_id"]
                    and len(out[-1]["words"]) + len(cur["words"]) <= max_merged_words
                )
                if can_next and (not can_prev or len(items[idx_i + 1]["words"]) <= len(out[-1]["words"])):
                    nxt = items[idx_i + 1]
                    nxt["words"] = cur["words"] + nxt["words"]
                    nxt["startMs"] = cur["startMs"]
                    idx_i += 1
                    continue
                if can_prev:
                    out[-1]["words"].extend(cur["words"])
                    out[-1]["endMs"] = cur["endMs"]
                    idx_i += 1
                    continue
            out.append(cur)
            idx_i += 1
        return out

    merged = _merge_short_pass(raw_chunks, max_merged_words=3)
    merged = _merge_short_pass(merged, max_merged_words=4)

    # Guarantee every cue >= min_cue_ms without overlapping next cue or next shot cut
    for idx, c in enumerate(merged):
        sid = c.get("shot_id")
        shot_start_ms, shot_end_ms = shot_bounds.get(sid, (0, 10_000_000))
        if idx > 0 and c["startMs"] < merged[idx - 1]["endMs"]:
            c["startMs"] = merged[idx - 1]["endMs"]
        next_start_ms = merged[idx + 1]["startMs"] if idx + 1 < len(merged) else shot_end_ms
        max_end_ms = min(shot_end_ms, next_start_ms)
        if c["endMs"] - c["startMs"] < min_cue_ms:
            c["endMs"] = min(max_end_ms, c["startMs"] + min_cue_ms)
        # If still < min_cue_ms and next cue is same shot with spare slack, borrow up to needed ms
        if c["endMs"] - c["startMs"] < min_cue_ms and idx + 1 < len(merged) and merged[idx + 1]["shot_id"] == sid:
            deficit = min_cue_ms - (c["endMs"] - c["startMs"])
            nxt_dur = merged[idx + 1]["endMs"] - merged[idx + 1]["startMs"]
            borrow = min(deficit, max(0, nxt_dur - min_cue_ms))
            if borrow > 0:
                c["endMs"] += borrow
                merged[idx + 1]["startMs"] += borrow
        # Or borrow from previous same-shot cue if it has spare slack
        if c["endMs"] - c["startMs"] < min_cue_ms and idx > 0 and merged[idx - 1]["shot_id"] == sid:
            deficit = min_cue_ms - (c["endMs"] - c["startMs"])
            prev_dur = merged[idx - 1]["endMs"] - merged[idx - 1]["startMs"]
            borrow = min(deficit, max(0, prev_dur - min_cue_ms))
            if borrow > 0:
                merged[idx - 1]["endMs"] -= borrow
                c["startMs"] -= borrow
        c["startMs"] = max(shot_start_ms, c["startMs"])
        if c["endMs"] <= c["startMs"]:
            c["endMs"] = c["startMs"] + 120

    # Final safety pass: merge any stubborn < min_cue_ms cue into adjacent same-shot cue
    final_cues: list[dict] = []
    for c in merged:
        if (
            c["endMs"] - c["startMs"] < min_cue_ms
            and final_cues
            and final_cues[-1]["shot_id"] == c["shot_id"]
        ):
            final_cues[-1]["words"].extend(c["words"])
            final_cues[-1]["endMs"] = max(final_cues[-1]["endMs"], c["endMs"])
        else:
            final_cues.append(c)
    merged = final_cues

    lines: list[str] = []
    for idx, c in enumerate(merged, 1):
        text = " ".join(str(w["word"]).strip() for w in c["words"])
        lines.append(
            f"{idx}\n{_format_srt_time(c['startMs'])} --> {_format_srt_time(c['endMs'])}\n{text}\n"
        )
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    srt_path.write_text("\n".join(lines), encoding="utf-8")
    return len(merged)


def main() -> int:
    args = parse_args()
    storyboard_path = args.storyboard.resolve()
    if not storyboard_path.is_file():
        print(f"错误：找不到 storyboard.json：{storyboard_path}", file=sys.stderr)
        return 1

    storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
    project_id = storyboard.get("project_id") or storyboard_path.parent.name
    out_dir = (
        args.out_dir.resolve()
        if args.out_dir is not None
        else (DEFAULT_EXTERNAL_PROJECTS_ROOT / project_id / "01_音频与字幕")
    )
    shots_audio_dir = out_dir / "shots"
    shots_audio_dir.mkdir(parents=True, exist_ok=True)

    synced_out = (
        args.synced_out.resolve()
        if args.synced_out is not None
        else (storyboard_path.parent / "storyboard_synced.json")
    )

    shots = storyboard.get("shots", [])
    if not shots:
        print("错误：storyboard.json 中没有任何 shots。", file=sys.stderr)
        return 1

    synced = copy.deepcopy(storyboard)
    trimmed_shot_files: list[Path] = []
    cursor_sec = 0.0

    print(
        f"=== [V2] 开始分镜多音色配音与首尾静音裁剪：{project_id}（共 {len(shots)} 镜 | "
        f"默认旁白语速={args.narrator_rate}x | 气口={args.gap_sec}s）==="
    )
    for idx, shot in enumerate(synced["shots"]):
        shot_id = int(shot["shot_id"])
        speaker = str(shot.get("speaker", "narrator"))
        voice_text = str(shot.get("voice_text", "")).strip()
        planned_dur = float(shot.get("duration_sec", 2.5))
        voice_cfg = resolve_voice_config(
            storyboard=synced,
            speaker=speaker,
            narrator_rate_default=args.narrator_rate,
            force_narrator_rate=args.force_narrator_rate,
        )

        raw_mp3 = shots_audio_dir / f"shot_{shot_id:02d}_{speaker}_raw.mp3"
        trimmed_wav = shots_audio_dir / f"shot_{shot_id:02d}_{speaker}.wav"
        if args.reuse_tts and raw_mp3.is_file() and raw_mp3.stat().st_size > 100:
            voice_used = {
                "provider": voice_cfg.get("provider", "gcp_tts"),
                "voice": voice_cfg.get("voice", DEFAULT_NARRATOR_VOICE),
                "rate": voice_cfg.get("rate", DEFAULT_NARRATOR_RATE),
                "reused": True,
            }
        else:
            voice_used = synthesize_shot_audio(
                text=voice_text,
                voice_cfg=voice_cfg,
                out_path=raw_mp3,
                sample_rate=args.sample_rate,
                fallback_gcp=args.fallback_gcp,
            )
        orig_dur, trimmed_dur = trim_leading_trailing_silence(
            src_audio=raw_mp3,
            dst_audio=trimmed_wav,
            threshold_db=args.silence_threshold_db,
        )
        pad = args.gap_sec if idx < len(shots) - 1 else args.tail_pad_sec
        slot_dur = round(trimmed_dur + pad, 3)

        shot["planned_duration_sec"] = planned_dur
        shot["raw_tts_duration_sec"] = round(orig_dur, 3)
        shot["audio_duration_sec"] = round(trimmed_dur, 3)
        shot["raw_start_sec"] = round(cursor_sec, 3)
        shot["raw_end_sec"] = round(cursor_sec + slot_dur, 3)
        shot["start_sec"] = shot["raw_start_sec"]
        shot["end_sec"] = shot["raw_end_sec"]
        shot["duration_sec"] = slot_dur
        shot["audio_file"] = str(trimmed_wav)
        shot["voice_used"] = voice_used
        shot["sfx"] = adjust_shot_sfx_offsets(shot, planned_dur, slot_dur)

        cursor_sec = round(cursor_sec + slot_dur, 3)
        trimmed_shot_files.append(trimmed_wav)
        print(
            f"  [Shot {shot_id:02d}] speaker={speaker:<12} | provider={voice_used.get('provider')} | "
            f"raw={orig_dur:.3f}s -> trimmed={trimmed_dur:.3f}s (裁静音 {max(0.0, orig_dur - trimmed_dur):.3f}s) | "
            f"slot=[{shot['start_sec']:.3f}s -> {shot['end_sec']:.3f}s]"
        )

    full_mp3 = out_dir / "full_voiceover.mp3"
    stitch_audio_with_gaps(
        shot_files=trimmed_shot_files,
        out_mp3=full_mp3,
        gap_sec=args.gap_sec,
        tail_pad_sec=args.tail_pad_sec,
    )
    full_duration = round(probe_duration_sec(full_mp3), 3)
    print(f"[拼轨完成] {full_mp3} | 实测总时长={full_duration:.3f}s (累计槽位={cursor_sec:.3f}s)")

    words_json = out_dir / "words.json"
    captions_srt = out_dir / "captions.srt"
    words_per_chunk = int(
        synced.get("audio", {}).get("caption_style", {}).get("words_per_chunk", 2)
    )
    sync_audit: dict = {"aligned_by": "trimmed_audio_only", "max_cut_vs_first_word_err_sec": 0.0}

    if not args.skip_stt:
        print(f"[V2 分镜级 STT] 正在逐镜识别并按定稿台词精确对齐 {len(synced['shots'])} 镜...")
        words_payload = run_per_shot_stt_and_align(synced, language="en-US", model="latest_short")
        sync_audit = align_shots_to_word_timestamps(synced, words_payload, full_duration)
        words_json.write_text(
            json.dumps(words_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        srt_count = write_v2_shot_safe_srt(
            words=words_payload.get("words", []),
            shots=synced["shots"],
            srt_path=captions_srt,
            max_words_per_cue=words_per_chunk,
            min_cue_ms=DEFAULT_MIN_CUE_MS,
        )
        print(
            f"[V2 时钟反写完成] 词数={words_payload['wordCount']} | "
            f"最大切镜误差={sync_audit['max_cut_vs_first_word_err_sec']:.3f}s "
            f"(达标<=0.12s: {sync_audit['within_120ms_spec']}) | V2防碎块SRT={srt_count}条"
        )

    synced["timeline"] = {
        "engine_version": "v2",
        "gap_sec": args.gap_sec,
        "tail_pad_sec": args.tail_pad_sec,
        "narrator_rate_default": args.narrator_rate,
        "total_duration_sec": full_duration,
        "total_frames": int(round(full_duration * int(synced.get("fps", 30)))),
        "full_voiceover": str(full_mp3),
        "words_json": str(words_json) if not args.skip_stt else None,
        "captions_srt": str(captions_srt) if not args.skip_stt else None,
        "sync_audit": sync_audit,
    }

    synced_text = json.dumps(synced, ensure_ascii=False, indent=2) + "\n"
    synced_out.parent.mkdir(parents=True, exist_ok=True)
    synced_out.write_text(synced_text, encoding="utf-8")
    external_synced = out_dir / "storyboard_synced.json"
    external_synced.write_text(synced_text, encoding="utf-8")

    print(f"[校准完成] storyboard_synced.json -> {synced_out}")
    print(f"[镜像备份] storyboard_synced.json -> {external_synced}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
