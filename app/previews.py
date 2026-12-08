"""Coarse meshes while a shape job runs. They only read the model's state, never change it.

Measured on an 8 GB RTX 4070 laptop (50 steps, grid 384): a grid-64 preview takes about 0.8 s, the
preview decoder fits beside the main model (6.65 GB peak), and the final mesh was byte-identical to a
run without previews. A failing preview switches previews off; it never fails the job.
"""
import contextlib
import io
import os
import time
import traceback
from pathlib import Path

import numpy as np

BOUNDS = 1.01          # half size of the decoding box, as the pipeline uses
STEP_GRID = 64         # during diffusion
LAST_GRID = 96         # once, after diffusion
GROW_STRIDE = 4        # during the full decode: every 4th point of every axis
GROW_PARTS = 10


def diffusion_steps(total):
    """Which step numbers (1-based) get a preview: every tenth part from 30 % to 90 %."""
    if total < 10:
        return set()
    return {round(total * k / 10) for k in range(3, 10)}


class Previews:
    def __init__(self, folder, steps, say):
        self.folder, self.say = Path(folder), say
        self.wanted = diffusion_steps(steps)
        self.steps = steps
        self.number = 0
        self.enabled = True
        self.previous = None  # (latents, sigma) of the step before
        self.seconds = 0.0
        self.pipe = None

    def write(self, data, label):
        """Atomically publish preview_<n>_<label>.glb."""
        self.number += 1
        target = self.folder / f"preview_{self.number:03d}_{label}.glb"
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)
        print(f"preview {self.number} written: {label}, {len(data)} bytes, preview time so far "
              f"{self.seconds:.1f} s", flush=True)
        self.say(f"preview {self.number}")

    def guard(self, work):
        if not self.enabled:
            return
        start = time.time()
        try:
            work()
        except Exception:
            self.enabled = False
            traceback.print_exc()
            print("previews switched off for this job", flush=True)
        finally:
            spent = time.time() - start
            self.seconds += spent
            if spent > 0.5:
                print(f"preview work took {spent:.1f} s", flush=True)

    def _decode(self, latents, grid):
        """GLB bytes of a coarse mesh, or None while there is no surface yet. The decoder must be on the GPU."""
        raw_export = type(self.pipe)._export.__get__(self.pipe)
        with contextlib.redirect_stderr(io.StringIO()):  # "no surface yet" prints a traceback of its own
            mesh = raw_export(latents, "trimesh", BOUNDS, 0.0, 8000, grid, None, enable_pbar=False)[0]
        return None if mesh is None else mesh.export(file_type="glb")

    def on_step(self, step, _timestep, outputs):
        """The pipeline's step callback (callback_steps=1)."""
        latents = outputs.prev_sample
        sigma = float(self.pipe.scheduler.sigmas[self.pipe.scheduler.step_index])
        previous, self.previous = self.previous, None
        done = step + 1
        if done in self.wanted and previous is not None:
            def work():
                # Where the diffusion is heading: follow the current velocity to the end.
                velocity = (latents - previous[0]) / (sigma - previous[1])
                estimate = latents + (1.0 - sigma) * velocity
                device = latents.device
                try:
                    self.pipe.vae.to(device)
                    data = self._decode(estimate, STEP_GRID)
                finally:
                    self.pipe.vae.to("cpu")
                    import torch
                    torch.cuda.empty_cache()
                if data:
                    self.write(data, f"diffusion-step-{done}-of-{self.steps}")
            self.guard(work)
        if done + 1 in self.wanted:
            self.previous = (latents.detach().clone(), sigma)

    def after_diffusion(self, latents):
        """Called with the finished latents while the decoder is already on the GPU."""
        def work():
            data = self._decode(latents, LAST_GRID)
            if data:
                self.write(data, "shape-before-detail")
        self.guard(work)

    @contextlib.contextmanager
    def growing(self, octree):
        """While the full-resolution volume is decoded, show the part finished so far.

        Reuses the decoder's own output (a forward hook), so it costs no extra GPU work.
        """
        if not self.enabled or octree % GROW_STRIDE:
            yield
            return
        collector = VolumeCollector(octree, self)
        hook = self.pipe.vae.geo_decoder.register_forward_hook(collector)
        try:
            yield
        finally:
            hook.remove()


class VolumeCollector:
    """Keeps a coarse copy of the logits as the decoder walks the grid, slice by slice along x."""

    def __init__(self, octree, previews):
        self.side = octree + 1                    # points per axis at full resolution
        self.coarse = octree // GROW_STRIDE + 1
        self.volume = np.full((self.coarse,) * 3, -1.0, np.float32)  # not yet decoded = outside
        self.previews = previews
        self.done = 0
        self.next_part = 1
        self.pending = []  # (x, y, z, values still on the GPU)

    def indices(self, start, count):
        """(positions within the chunk, coarse x, y, z) of the points that lie on the coarse lattice."""
        flat = np.arange(start, start + count)
        x, rest = np.divmod(flat, self.side * self.side)
        y, z = np.divmod(rest, self.side)
        keep = (x % GROW_STRIDE == 0) & (y % GROW_STRIDE == 0) & (z % GROW_STRIDE == 0)
        return np.nonzero(keep)[0], x[keep] // GROW_STRIDE, y[keep] // GROW_STRIDE, z[keep] // GROW_STRIDE

    def __call__(self, _module, _inputs, output):
        start, count = self.done, output.shape[1]
        self.done += count
        if not self.previews.enabled:
            return None

        def work():
            where, x, y, z = self.indices(start, count)
            if len(where):
                # keep them on the GPU: fetching each chunk would make the decoder wait every time
                self.pending.append((x, y, z, output[0, where.tolist(), 0].float()))
            part = self.done * GROW_PARTS // self.side ** 3
            if self.next_part <= part < GROW_PARTS:
                self.next_part = part + 1
                self.fetch()
                data = self.mesh()
                if data:
                    self.previews.write(data, f"detail-{part * 100 // GROW_PARTS}-percent")

        self.previews.guard(work)
        return None  # leave the decoder's output untouched

    def fetch(self):
        for x, y, z, values in self.pending:
            self.volume[x, y, z] = values.cpu().numpy()
        self.pending.clear()

    def mesh(self):
        import trimesh
        from skimage import measure
        if not self.volume.min() < 0 < self.volume.max():
            return None
        vertices, faces, _, _ = measure.marching_cubes(self.volume, 0.0, method="lewiner")
        vertices = vertices * GROW_STRIDE / self.side * (2 * BOUNDS) - BOUNDS
        return trimesh.Trimesh(vertices, faces[:, ::-1], process=False).export(file_type="glb")
