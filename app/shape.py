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
LOAD_STEPS = 7  # checkpoint file, the five parts of the pipeline, conversion to fp16


def snapshot_path():
    return ROOT / "hf_cache" / "hub" / ("models--" + REPO.replace("/", "--")) / "snapshots" / REV / SUB


def add_repo_path():
    path = str(ROOT / "repo" / "hy3dshape")
    if path not in sys.path:
        sys.path.insert(0, path)


@contextlib.contextmanager
def reporting_load(pipelines, torch, report):
    """Say which part is being loaded, by watching the calls from_single_file makes. They are not changed."""
    names = iter(("the diffusion transformer", "the shape decoder (VAE)", "the image encoder",
                  "the image processor", "the scheduler"))
    done = [0]
    started = [time.time()]

    def step(text):
        done[0] = min(done[0] + 1, LOAD_STEPS)
        now = time.time()
        print(f"loading step {done[0]}/{LOAD_STEPS}: {text} (previous step took {now - started[0]:.1f} s)", flush=True)
        started[0] = now
        report(done[0], LOAD_STEPS, text)

    load, build = torch.load, pipelines.instantiate_from_config

    def watched_load(*args, **kwargs):
        step("reading the 7 GB checkpoint")
        return load(*args, **kwargs)

    def watched_build(*args, **kwargs):
        step("building " + next(names, "a part"))
        return build(*args, **kwargs)

    torch.load, pipelines.instantiate_from_config = watched_load, watched_build
    try:
        yield step
    finally:
        torch.load, pipelines.instantiate_from_config = load, build


def set_decoder(vae, name):
    """Switch the loaded VAE between the standard and the FlashVDM volume decoder.

    This is pipeline.enable_flashvdm(..., mc_algo="mc", replace_vae=False) done on the VAE itself: the
    pipeline method reads kwargs only from_pretrained() sets, and this pipeline comes from from_single_file(),
    so it would raise KeyError. Switching off also puts the plain cross attention back, which
    enable_flashvdm_decoder(False) leaves in place (and set_default_cross_attention_processor in the
    repository assigns the class instead of an instance).
    """
    add_repo_path()
    from hy3dshape.models.autoencoders.attention_processors import CrossAttentionProcessor
    if name == "flashvdm":
        vae.enable_flashvdm_decoder(enabled=True, adaptive_kv_selection=True, topk_mode="mean", mc_algo="mc")
    else:
        vae.enable_flashvdm_decoder(enabled=False)
        vae.geo_decoder.set_cross_attention_processor(CrossAttentionProcessor())


class TimedExtractor:
    """Times the surface extraction (marching cubes) apart from the volume decoding."""

    def __init__(self, inner, report):
        self.inner, self.report, self.seconds = inner, report, 0.0

    def __call__(self, grid_logits, **kwargs):
        self.report("Extracting the surface (marching cubes)", None)
        start = time.time()
        try:
            return self.inner(grid_logits, **kwargs)
        finally:
            self.seconds += time.time() - start


def flash_progress(report):
    """Forward hook that counts what the FlashVDM decoder has worked through (its levels have no progress bar)."""
    state = {"calls": 0, "points": 0, "shown": 0.0}

    def hook(_module, _inputs, output):
        state["calls"] += 1
        state["points"] += output.shape[0] * output.shape[1]
        if time.time() - state["shown"] >= 0.5:
            state["shown"] = time.time()
            report(f"Decoding volume (FlashVDM): batch {state['calls']}, {state['points']:,} points so far", None)
        return None

    return hook, state


def load_pipeline(report=lambda step, of, text: None):
    """fp16 weights on the CPU; each stage is moved to the GPU only while it runs."""
    import torch
    add_repo_path()
    from huggingface_hub import snapshot_download
    from hy3dshape import pipelines

    gpu = torch.device("cuda")
    path = Path(snapshot_download(REPO, allow_patterns=[SUB + "/*"], revision=REV, local_files_only=True)) / SUB
    with reporting_load(pipelines, torch, report) as step:
        pipe = pipelines.Hunyuan3DDiTFlowMatchingPipeline.from_single_file(
            str(path / "model.fp16.ckpt"), str(path / "config.yaml"), device="cpu", dtype=torch.float16)
        step("ready")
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
        pipe.report("Encoding the photo", None)
        swap(pipe.conditioner)
        start = time.time()
        cond = encode_cond(*args, **kwargs)
        pipe.timings["encode_seconds"] = round(time.time() - start, 2)
        swap(pipe.model)
        pipe.diffusion_started = time.time()
        return cond

    def export_offload(latents, *args, **kwargs):
        previews = pipe.previews
        spent = previews.seconds if previews else 0.0
        diffusion = time.time() - pipe.diffusion_started - spent
        pipe.timings["diffusion_seconds"] = round(diffusion, 2)
        print(f"diffusion finished in {diffusion:.1f} s (previews {spent:.1f} s not counted)", flush=True)
        swap(pipe.vae)
        try:
            if previews:
                previews.after_diffusion(latents)  # always with the standard decoder
            set_decoder(pipe.vae, pipe.decoder)
            extractor = pipe.vae.surface_extractor = TimedExtractor(pipe.vae.surface_extractor, pipe.report)
            grow, hook, counts = contextlib.nullcontext(), None, None
            if pipe.decoder == "flashvdm":
                handler, counts = flash_progress(pipe.report)
                hook = pipe.vae.geo_decoder.register_forward_hook(handler)
            elif previews:
                grow = previews.growing(pipe.octree)
            print(f"volume decoding with the {pipe.decoder} decoder "
                  f"({type(pipe.vae.volume_decoder).__name__}), grid {pipe.octree}", flush=True)
            start = time.time()
            try:
                with grow:
                    return export(latents, *args, **kwargs)
            finally:
                if hook:
                    hook.remove()
                total = time.time() - start
                pipe.timings["decode_seconds"] = round(total - extractor.seconds, 2)
                pipe.timings["surface_seconds"] = round(extractor.seconds, 2)
                if counts:
                    pipe.timings["decoder_batches"] = counts["calls"]
                    pipe.timings["decoder_points"] = counts["points"]
                print(f"volume decoded in {total - extractor.seconds:.1f} s, surface extracted in "
                      f"{extractor.seconds:.1f} s", flush=True)
        finally:
            set_decoder(pipe.vae, "standard")  # the pipeline is reused: leave it as it was loaded
            swap()

    pipe.encode_cond, pipe._export = encode_cond_offload, export_offload
    pipe.previews, pipe.octree, pipe.decoder, pipe.timings, pipe.diffusion_started = None, None, "standard", {}, 0.0
    pipe.report = lambda text, fraction: None
    pipe.release = swap
    return pipe


def limit_vram(fraction):
    """Fail loudly instead of letting Windows spill into shared system memory."""
    import torch
    torch.cuda.set_per_process_memory_fraction(fraction)


def generate(pipe, rgba, steps=50, octree=384, seed=1234, previews=None, guidance=5.0, decoder="standard",
             report=None):
    """Return (trimesh, stats). Raises torch.cuda.OutOfMemoryError if it does not fit."""
    import torch
    torch.cuda.reset_peak_memory_stats()
    start = time.time()
    extra = {}
    pipe.previews, pipe.octree = previews, octree
    pipe.decoder, pipe.timings, pipe.diffusion_started = decoder, {}, time.time()
    pipe.report = report or (lambda text, fraction: None)
    set_decoder(pipe.vae, "standard")
    if previews:
        previews.pipe = pipe
        extra = {"callback": previews.on_step, "callback_steps": 1}
    try:
        mesh = pipe(image=rgba, num_inference_steps=steps, octree_resolution=octree, num_chunks=NUM_CHUNKS,
                    guidance_scale=guidance, generator=torch.Generator().manual_seed(seed), **extra)[0]
    finally:
        pipe.previews = None
        if previews:
            previews.pipe = None
    if mesh is None:
        raise RuntimeError("surface extraction failed")
    stats = {
        "seconds": round(time.time() - start, 1),
        "peak_alloc_mb": round(torch.cuda.max_memory_allocated() / 2**20),
        "peak_reserved_mb": round(torch.cuda.max_memory_reserved() / 2**20),
        "decoder": decoder,
        "guidance": guidance,
        **pipe.timings,
    }
    if previews:
        stats["previews"] = previews.number
        stats["preview_seconds"] = round(previews.seconds, 1)
    return mesh, stats
