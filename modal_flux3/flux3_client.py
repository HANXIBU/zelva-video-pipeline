#!/usr/bin/env python3
"""Local Python client & CLI for Modal `flux3-klein-image` service (0 Google Flow contact)."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
import json
import os
import shutil
import sys
from pathlib import Path

APP_NAME = "flux3-klein-image"
CLS_NAME = "Flux3KleinService"
# Archive for replaced images. Override with ZELVA_IMAGE_ARCHIVE_ROOT.
IMAGE_ARCHIVE_ROOT = Path(
    os.environ.get("ZELVA_IMAGE_ARCHIVE_ROOT", Path.home() / "ZelvaAssets" / "05_生图素材归档仓")
)

ASPECT_PRESETS = {
    "9:16": (768, 1376),
    "9:16_hd": (1024, 1792),
    "16:9": (1376, 768),
    "1:1": (1024, 1024),
    "3:4": (896, 1152),
    "4:3": (1152, 896),
}


def archive_existing_image(out_path: Path, project_id: str | None = None) -> Path | None:
    """Never delete/overwrite an existing generated image: archive it with timestamp into 05_生图素材归档仓/<project_id>/."""
    out_path = Path(out_path)
    if not out_path.is_file():
        return None
    if not project_id:
        # Infer project name from <projects>/<project_id>/...
        parts = out_path.resolve().parts
        if "视频项目" in parts:
            idx = parts.index("视频项目")
            if idx + 1 < len(parts):
                project_id = parts[idx + 1]
    proj_folder = project_id or "_misc"
    archive_dir = IMAGE_ARCHIVE_ROOT / proj_folder / "replaced"
    archive_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = archive_dir / f"{out_path.stem}_{ts}{out_path.suffix}"
    n = 1
    while dst.exists():
        dst = archive_dir / f"{out_path.stem}_{ts}_{n}{out_path.suffix}"
        n += 1
    shutil.move(str(out_path), str(dst))
    print(f"[ARCHIVE] 旧图已物理隔离归档 -> {dst}", flush=True)
    return dst


def generate_image(
    prompt: str,
    out_path: Path,
    width: int = 768,
    height: int = 1376,
    steps: int = 16,
    seed: int | None = None,
    ref_paths: list[Path] | None = None,
    app_name: str = APP_NAME,
    project_id: str | None = None,
) -> dict:
    import modal

    ref_b64s: list[str] = []
    for rp in (ref_paths or [])[:10]:
        p = Path(rp)
        if p.is_file():
            ref_b64s.append(base64.b64encode(p.read_bytes()).decode("ascii"))

    cls_ref = modal.Cls.from_name(app_name, CLS_NAME)
    service = cls_ref()
    res = service.generate.remote(
        prompt=prompt,
        width=width,
        height=height,
        num_inference_steps=steps,
        seed=seed,
        ref_images_b64=ref_b64s or None,
    )
    png_bytes = base64.b64decode(res["png_b64"])
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    archived_prev = archive_existing_image(out_path, project_id=project_id)
    out_path.write_bytes(png_bytes)

    meta = {k: v for k, v in res.items() if k != "png_b64"}
    meta["local_path"] = str(out_path)
    meta["size_bytes"] = len(png_bytes)
    if archived_prev is not None:
        meta["archived_previous"] = str(archived_prev)
    return meta


def check_local_modal_config(app_name: str = APP_NAME) -> dict:
    """Zero-GPU local health check confirming modal SDK & deployed app handle exist (zero Flow contact)."""
    try:
        import modal

        cls_ref = modal.Cls.from_name(app_name, CLS_NAME)
        return {
            "ok": True,
            "backend": "modal_flux3",
            "app_name": app_name,
            "cls_name": CLS_NAME,
            "handle": str(cls_ref),
        }
    except Exception as exc:
        return {
            "ok": False,
            "backend": "modal_flux3",
            "app_name": app_name,
            "error": str(exc),
        }


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Modal FLUX 3 Image Klein 本地生图 CLI（0 Flow 触碰）")
    p.add_argument("--prompt", required=False, default="", help="完整英文场景提示词")
    p.add_argument("--out", type=Path, required=False, help="输出 PNG 路径")
    p.add_argument("--aspect", default="9:16", choices=list(ASPECT_PRESETS.keys()), help="预设画面比例（默认 9:16 = 768x1376）")
    p.add_argument("--width", type=int, default=None, help="自定义宽度（覆盖 --aspect）")
    p.add_argument("--height", type=int, default=None, help="自定义高度（覆盖 --aspect）")
    p.add_argument("--steps", type=int, default=16, help="蒸馏推理步数（默认 16）")
    p.add_argument("--seed", type=int, default=None, help="随机种子")
    p.add_argument("--ref", action="append", default=[], help="参考图本地路径（可重复最多 10 张）")
    p.add_argument("--health", action="store_true", help="检查云端 GPU 健康状态")
    p.add_argument("--local-check", action="store_true", help="仅做零算力本地句柄健康检查")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.local_check:
        info = check_local_modal_config()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["ok"] else 1

    if args.health:
        import modal

        res = modal.Cls.from_name(APP_NAME, CLS_NAME)().health.remote()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if not args.prompt or not args.out:
        print("错误：生成模式必须提供 --prompt 与 --out。", file=sys.stderr)
        return 2

    w, h = ASPECT_PRESETS[args.aspect]
    if args.width:
        w = args.width
    if args.height:
        h = args.height

    meta = generate_image(
        prompt=args.prompt,
        out_path=args.out,
        width=w,
        height=h,
        steps=args.steps,
        seed=args.seed,
        ref_paths=[Path(r) for r in args.ref],
    )
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
