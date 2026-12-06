"""Modal on-demand FLUX 3 Image Klein service (scale-to-zero, pay-per-second on L40S).

Deploy:
    modal deploy modal_flux3/flux3_service.py

Uses pre-cached weights in Modal Volume `flux3-klein-weights` (/weights/hf/flux-3-image-klein).
"""

from __future__ import annotations

import base64
import io
import json
import os
import time
from pathlib import Path

import modal

APP_NAME = "flux3-klein-image"
WEIGHTS_VOL_NAME = "flux3-klein-weights"
WEIGHTS_MOUNT = "/weights"
LOCAL_MODEL_DIR = "/weights/hf/flux-3-image-klein"

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git")
    .pip_install(
        "torch==2.6.0",
        "torchvision==0.21.0",
        "accelerate>=1.4.0",
        "safetensors>=0.5.0",
        "pillow>=11.0.0",
        "sentencepiece>=0.2.0",
        "protobuf>=5.29.0",
        "huggingface_hub>=0.30.0",
        "hf_transfer>=0.1.9",
        "transformers>=5.0.0",
        "qwen-vl-utils>=0.0.10",
    )
    .pip_install("git+https://github.com/huggingface/diffusers.git")
    .env(
        {
            "HF_HOME": f"{WEIGHTS_MOUNT}/hf",
            "HF_HUB_ENABLE_HF_TRANSFER": "1",
            "TOKENIZERS_PARALLELISM": "false",
        }
    )
)

weights_vol = modal.Volume.from_name(WEIGHTS_VOL_NAME)
app = modal.App(APP_NAME)


def _prepare_offline_index_dir(src_model_dir: str, work_dir: str = "/tmp/flux3_local") -> str:
    """Create a lightweight symlinked directory whose modular_model_index.json points to local volume paths."""
    src = Path(src_model_dir)
    dst = Path(work_dir)
    dst.mkdir(parents=True, exist_ok=True)

    for entry in src.iterdir():
        if entry.name == "modular_model_index.json":
            continue
        link_path = dst / entry.name
        if not link_path.exists() and not link_path.is_symlink():
            link_path.symlink_to(entry)

    idx_src = src / "modular_model_index.json"
    idx_data = json.loads(idx_src.read_text(encoding="utf-8"))
    for key, val in list(idx_data.items()):
        if isinstance(val, list) and len(val) >= 3 and isinstance(val[2], dict):
            repo = val[2].get("pretrained_model_name_or_path")
            if repo == "black-forest-labs/flux-3-image-klein":
                val[2]["pretrained_model_name_or_path"] = str(src)
            elif repo == "black-forest-labs/flux-3-image-klein-pup":
                pup_dir = Path("/weights/hf/flux-3-image-klein-pup")
                if pup_dir.is_dir():
                    val[2]["pretrained_model_name_or_path"] = str(pup_dir)
    (dst / "modular_model_index.json").write_text(
        json.dumps(idx_data, indent=2) + "\n", encoding="utf-8"
    )
    return str(dst)


@app.cls(
    image=image,
    gpu="L40S",
    volumes={WEIGHTS_MOUNT: weights_vol},
    secrets=[modal.Secret.from_name("hf-token")],
    min_containers=0,
    scaledown_window=60,
    timeout=600,
)
class Flux3KleinService:
    @modal.enter()
    def load_model(self) -> None:
        import torch
        from diffusers import ModularPipeline

        t0 = time.time()
        local_dir = _prepare_offline_index_dir(LOCAL_MODEL_DIR)
        print(f"[Flux3Klein] Loading ModularPipeline from {local_dir} (upsampler disabled for full scene captions on L40S)...", flush=True)
        blocks = ModularPipeline.from_pretrained(local_dir, local_files_only=True).blocks
        if "prompt_upsampler" in blocks.sub_blocks:
            blocks.sub_blocks.pop("prompt_upsampler")
        self.pipe = blocks.init_pipeline(local_dir)
        self.pipe.load_components(
            dtype={"vae": torch.float32, "default": torch.bfloat16},
            local_files_only=True,
        )
        self.pipe.to("cuda")
        self.input_names = set(getattr(self.pipe, "input_names", []) or [])
        print(f"[Flux3Klein] Ready in {time.time() - t0:.1f}s | inputs={sorted(self.input_names)}", flush=True)

    @modal.method()
    def health(self) -> dict:
        import torch

        return {
            "status": "ok",
            "app": APP_NAME,
            "model": "black-forest-labs/flux-3-image-klein",
            "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
            "vram_gb": round(torch.cuda.get_device_properties(0).total_memory / (1024**3), 1)
            if torch.cuda.is_available()
            else 0.0,
            "inputs": sorted(self.input_names),
        }

    @modal.method()
    def generate(
        self,
        prompt: str,
        width: int = 768,
        height: int = 1376,
        num_inference_steps: int = 16,
        seed: int | None = None,
        ref_images_b64: list[str] | None = None,
    ) -> dict:
        import random
        import torch
        from PIL import Image

        t0 = time.time()
        if seed is None:
            seed = random.randint(1, 2_147_483_647)

        # Round dimensions to multiples of 16 for FLUX latent grid safety
        w = max(256, (int(width) // 16) * 16)
        h = max(256, (int(height) // 16) * 16)

        ref_pils: list[Image.Image] = []
        for b64 in (ref_images_b64 or [])[:10]:
            raw = base64.b64decode(b64)
            ref_pils.append(Image.open(io.BytesIO(raw)).convert("RGB"))

        generator = torch.Generator(device="cuda").manual_seed(int(seed))
        kwargs: dict = {
            "prompt": prompt,
            "width": w,
            "height": h,
            "num_inference_steps": int(num_inference_steps),
            "generator": generator,
            "output": "images",
        }
        if ref_pils:
            kwargs["image"] = ref_pils[0] if len(ref_pils) == 1 else ref_pils

        with torch.inference_mode():
            out_images = self.pipe(**kwargs)
        pil_img = out_images[0]

        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        elapsed = round(time.time() - t0, 2)
        print(
            f"[Flux3Klein] Generated {pil_img.width}x{pil_img.height} "
            f"(refs={len(ref_pils)}, steps={num_inference_steps}, seed={seed}) in {elapsed}s",
            flush=True,
        )
        return {
            "status": "ok",
            "width": pil_img.width,
            "height": pil_img.height,
            "seed": int(seed),
            "steps": int(num_inference_steps),
            "ref_count": len(ref_pils),
            "elapsed_sec": elapsed,
            "png_b64": base64.b64encode(png_bytes).decode("ascii"),
        }
