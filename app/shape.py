"""Hunyuan3D-2.1 shape generation on an 8 GB GPU.

Only the worker process imports torch through this module.
"""
import contextlib
import gc
import sys
import time
from pathlib import Path

from .config import ROOT

REPO, SUB = "tencent/Hunyuan3D-2.1", "hunyuan3d-dit-v2-1"
REV = "0b94677654c57bb9a6b6845cd7b704ccf551d327"  # the revision download_model.py fetches
NUM_CHUNKS = 8000


def snapshot_path():
    return ROOT / "hf_cache" / "hub" / ("models--" + REPO.replace("/", "--")) / "snapshots" / REV / SUB


def load_pipeline():
    """fp16 weights on the CPU; each stage is moved to the GPU only while it runs."""
    import torch
    sys.path.insert(0, str(ROOT / "repo" / "hy3dshape"))
    from huggingface_hub import snapshot_download
    from hy3dshape.pipelines import Hunyuan3DDiTFlowMatchingPipeline

    gpu = torch.device("cuda")
    path = Path(snapshot_download(REPO, allow_patterns=[SUB + "/*"], revision=REV, local_files_only=True)) / SUB
    pipe = Hunyuan3DDiTFlowMatchingPipeline.from_single_file(
        str(path / "model.fp16.ckpt"), str(path / "config.yaml"), device="cpu", dtype=torch.float16)
    # The repo's enable_model_cpu_offload() needs a `components` attribute this class
    # does not have, so the stages are swapped by hand.
    pipe.device = gpu
    encode_cond, export = pipe.encode_cond, pipe._export

    def swap(to_gpu=None):
        for module in (pipe.conditioner, pipe.model, pipe.vae):
            if module is not to_gpu:
                module.to("cpu")
        gc.collect()
        torch.cuda.empty_cache()
        if to_gpu is not None:
            to_gpu.to(gpu)

    def encode_cond_offload(*args, **kwargs):
        swap(pipe.conditioner)
        cond = encode_cond(*args, **kwargs)
        swap(pipe.model)
        return cond

    def export_offload(latents, *args, **kwargs):
        swap(pipe.vae)
        try:
            previews, grow = pipe.previews, contextlib.nullcontext()
            if previews:
                previews.after_diffusion(latents)
                grow = previews.growing(pipe.octree)
            with grow:
                return export(latents, *args, **kwargs)
        finally:
            swap()

    pipe.encode_cond, pipe._export = encode_cond_offload, export_offload
    pipe.previews, pipe.octree = None, None
    return pipe


def limit_vram(fraction):
    """Fail loudly instead of letting Windows spill into shared system memory."""
    import torch
    torch.cuda.set_per_process_memory_fraction(fraction)


def generate(pipe, rgba, steps=50, octree=384, seed=1234, previews=None):
    """Return (trimesh, stats). Raises torch.cuda.OutOfMemoryError if it does not fit."""
    import torch
    torch.cuda.reset_peak_memory_stats()
    start = time.time()
    extra = {}
    pipe.previews, pipe.octree = previews, octree
    if previews:
        previews.pipe = pipe
        extra = {"callback": previews.on_step, "callback_steps": 1}
    mesh = pipe(image=rgba, num_inference_steps=steps, octree_resolution=octree, num_chunks=NUM_CHUNKS,
                generator=torch.Generator().manual_seed(seed), **extra)[0]
    if mesh is None:
        raise RuntimeError("surface extraction failed")
    stats = {
        "seconds": round(time.time() - start, 1),
        "peak_alloc_mb": round(torch.cuda.max_memory_allocated() / 2**20),
        "peak_reserved_mb": round(torch.cuda.max_memory_reserved() / 2**20),
    }
    if previews:
        stats["previews"] = previews.number
        stats["preview_seconds"] = round(previews.seconds, 1)
    return mesh, stats
