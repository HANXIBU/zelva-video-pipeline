#!/usr/bin/env python3
"""Google Cloud Speech-to-Text 复用脚本（输出逐词毫秒级时间戳 JSON 与短句 SRT，供 Remotion 字幕使用）。"""

from __future__ import annotations

import argparse
import array
from datetime import timedelta
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import wave

from google.cloud import speech

MAX_SYNC_CHUNK_SEC = 55.0
SEARCH_MIN_SEC = 35.0
SEARCH_MAX_SEC = 52.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="使用 Google Cloud Speech-to-Text 提取单词级毫秒时间戳 JSON / SRT。"
    )
    parser.add_argument(
        "--audio",
        required=True,
        type=Path,
        help="输入音频文件路径（.mp3 / .wav / .m4a 等，自动转码为 16kHz 单声道 WAV 送检）",
    )
    parser.add_argument(
        "--json-out",
        required=True,
        type=Path,
        help="输出逐词时间戳 JSON 路径（含 startMs / endMs，可直接喂给 Remotion）",
    )
    parser.add_argument(
        "--srt-out",
        type=Path,
        default=None,
        help="可选：同时输出短视频短句 .srt 字幕文件路径",
    )
    parser.add_argument(
        "--language",
        default="en-US",
        help="识别语言代码（默认 en-US）",
    )
    parser.add_argument(
        "--model",
        default="latest_short",
        help="STT 模型（默认 latest_short，适合短视频；长视频可用 latest_long）",
    )
    parser.add_argument(
        "--max-words-per-cue",
        type=int,
        default=4,
        help="生成 SRT 时每条字幕最多词数（默认 4 词，适合美区短视频快节奏）",
    )
    return parser.parse_args()


def _duration_to_ms(duration_obj) -> int:
    if duration_obj is None:
        return 0
    if isinstance(duration_obj, timedelta):
        return int(round(duration_obj.total_seconds() * 1000))
    seconds = getattr(duration_obj, "seconds", 0) or 0
    nanos = getattr(duration_obj, "nanos", 0) or 0
    return int(round(seconds * 1000 + nanos / 1_000_000))


def _format_srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _convert_to_linear16_wav(src: Path, dst: Path) -> None:
    ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-i",
        str(src),
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(dst),
    ]
    subprocess.run(cmd, check=True)


def _write_srt(words: list[dict], srt_path: Path, max_words: int) -> None:
    cues: list[str] = []
    idx = 1
    for i in range(0, len(words), max(1, max_words)):
        chunk = words[i : i + max(1, max_words)]
        start_ms = chunk[0]["startMs"]
        end_ms = max(chunk[-1]["endMs"], start_ms + 120)
        text = " ".join(w["word"] for w in chunk)
        cues.append(
            f"{idx}\n{_format_srt_time(start_ms)} --> {_format_srt_time(end_ms)}\n{text}\n"
        )
        idx += 1
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    srt_path.write_text("\n".join(cues), encoding="utf-8")


def _pack_pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _split_wav_chunks_on_silence(wav_path: Path) -> list[tuple[int, bytes]]:
    """Split 16kHz mono LINEAR16 WAV into <=55s chunks at lowest-energy silence boundaries.

    Returns list of (offset_ms, wav_bytes).
    """
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nframes = wf.getnframes()
        raw_pcm = wf.readframes(nframes)

    max_chunk_samples = int(MAX_SYNC_CHUNK_SEC * sr)
    if nframes <= max_chunk_samples:
        return [(0, wav_path.read_bytes())]

    samples = array.array("h")
    samples.frombytes(raw_pcm)
    if sys.byteorder != "little":
        samples.byteswap()

    win = int(0.06 * sr)  # 60ms window
    step = int(0.01 * sr)  # 10ms hop
    min_off = int(SEARCH_MIN_SEC * sr)
    max_off = int(SEARCH_MAX_SEC * sr)

    chunks: list[tuple[int, bytes]] = []
    cursor = 0
    while cursor < nframes:
        remaining = nframes - cursor
        if remaining <= max_chunk_samples:
            end = nframes
        else:
            lo = min(cursor + min_off, nframes - win)
            hi = min(cursor + max_off, nframes - win)
            best_pos = hi
            best_energy = None
            for pos in range(lo, hi + 1, step):
                seg = samples[pos : pos + win]
                energy = sum(x * x for x in seg)
                if best_energy is None or energy < best_energy:
                    best_energy = energy
                    best_pos = pos + win // 2
                    if energy == 0:
                        break
            end = max(cursor + sr, min(nframes, best_pos))

        offset_ms = int(round(cursor * 1000.0 / sr))
        chunk_pcm = raw_pcm[cursor * 2 : end * 2]
        chunks.append((offset_ms, _pack_pcm_to_wav(chunk_pcm, sample_rate=sr)))
        cursor = end

    return chunks


def main() -> int:
    args = parse_args()
    if not args.audio.is_file():
        print(f"错误：找不到输入音频文件：{args.audio}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="gcp_stt_") as tmp_dir:
        wav_path = Path(tmp_dir) / "audio_16k_mono.wav"
        _convert_to_linear16_wav(args.audio, wav_path)
        wav_chunks = _split_wav_chunks_on_silence(wav_path)

    config = speech.RecognitionConfig(
        encoding=speech.RecognitionConfig.AudioEncoding.LINEAR16,
        sample_rate_hertz=16000,
        language_code=args.language,
        model=args.model,
        enable_word_time_offsets=True,
        enable_word_confidence=True,
        enable_automatic_punctuation=True,
    )

    client = speech.SpeechClient()
    transcripts: list[str] = []
    words: list[dict] = []
    if len(wav_chunks) > 1:
        print(
            f"[GCP STT] 音频超过 {int(MAX_SYNC_CHUNK_SEC)}s，已自动按静音谷点切分为 {len(wav_chunks)} 段同步识别",
            file=sys.stderr,
        )
    for offset_ms, chunk_bytes in wav_chunks:
        audio = speech.RecognitionAudio(content=chunk_bytes)
        response = client.recognize(config=config, audio=audio)
        for result in response.results:
            if not result.alternatives:
                continue
            alt = result.alternatives[0]
            if alt.transcript:
                transcripts.append(alt.transcript.strip())
            for w in alt.words:
                words.append(
                    {
                        "word": w.word,
                        "startMs": offset_ms + _duration_to_ms(w.start_time),
                        "endMs": offset_ms + _duration_to_ms(w.end_time),
                        "confidence": round(float(getattr(w, "confidence", 0.0)), 4),
                    }
                )

    payload = {
        "language": args.language,
        "model": args.model,
        "transcript": " ".join(transcripts).strip(),
        "wordCount": len(words),
        "words": words,
    }

    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if args.srt_out is not None:
        _write_srt(words, args.srt_out, args.max_words_per_cue)

    print(
        f"[GCP STT] 识别完成 | 词数={len(words)} | 文本=\"{payload['transcript']}\" | "
        f"JSON={args.json_out}"
        + (f" | SRT={args.srt_out}" if args.srt_out else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
