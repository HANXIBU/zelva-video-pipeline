#!/usr/bin/env python3
"""Google Cloud Text-to-Speech 复用脚本（美式英语高清配音，严格走 GCP ADC/SA，不碰 Gemini API）。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from google.cloud import texttospeech


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="使用 Google Cloud Text-to-Speech 生成美式英语高清配音。"
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--text", help="要合成的英文文本（或配合 --ssml 传 SSML）")
    src.add_argument("--text-file", type=Path, help="包含待合成文本的 UTF-8 文件路径")
    parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="输出音频路径（支持 .mp3 或 .wav）",
    )
    parser.add_argument(
        "--voice",
        default="en-US-Chirp3-HD-Charon",
        help="音色名称（V2 默认 en-US-Chirp3-HD-Charon 高表现力叙事男声；可选 Fenrir/Orus/Puck/Studio-Q/Neural2-D）",
    )
    parser.add_argument(
        "--language",
        default="en-US",
        help="语言代码（默认 en-US）",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=1.0,
        help="语速倍率 0.25~4.0（默认 1.0）",
    )
    parser.add_argument(
        "--pitch",
        type=float,
        default=0.0,
        help="音调偏移 -20.0~20.0 半音（默认 0.0）",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=24000,
        help="采样率 Hz（默认 24000）",
    )
    parser.add_argument(
        "--ssml",
        action="store_true",
        help="将输入按 SSML 格式解析",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.text_file is not None:
        content = args.text_file.read_text(encoding="utf-8").strip()
    else:
        content = args.text.strip()

    if not content:
        print("错误：输入文本为空。", file=sys.stderr)
        return 1

    ext = args.out.suffix.lower()
    if ext == ".wav":
        audio_encoding = texttospeech.AudioEncoding.LINEAR16
    elif ext == ".mp3":
        audio_encoding = texttospeech.AudioEncoding.MP3
    else:
        print(f"错误：暂仅支持 .mp3 或 .wav 输出，收到：{args.out}", file=sys.stderr)
        return 1

    synthesis_input = (
        texttospeech.SynthesisInput(ssml=content)
        if args.ssml
        else texttospeech.SynthesisInput(text=content)
    )
    voice = texttospeech.VoiceSelectionParams(
        language_code=args.language,
        name=args.voice,
    )
    is_chirp3 = "chirp3" in args.voice.lower() or "journey" in args.voice.lower()
    audio_cfg_kwargs = {
        "audio_encoding": audio_encoding,
        "speaking_rate": args.rate,
        "sample_rate_hertz": args.sample_rate,
    }
    if not is_chirp3:
        audio_cfg_kwargs["pitch"] = args.pitch
    elif args.pitch != 0.0:
        print(
            f"[提示] {args.voice} 属于 Chirp 3 / Journey 系列，不支持 pitch 偏移，已自动忽略 pitch={args.pitch}。",
            file=sys.stderr,
        )
    audio_config = texttospeech.AudioConfig(**audio_cfg_kwargs)

    client = texttospeech.TextToSpeechClient()
    response = client.synthesize_speech(
        input=synthesis_input,
        voice=voice,
        audio_config=audio_config,
    )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(response.audio_content)
    print(
        f"[GCP TTS] 生成完成 | 音色={args.voice} | 字符数={len(content)} | "
        f"大小={len(response.audio_content)}B | 路径={args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
