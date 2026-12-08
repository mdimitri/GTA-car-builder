"""Cut a mesh into unnamed pieces with Tencent's P3-SAM (part of Hunyuan3D-Part). Runs in the mesh child process.

Optional: the code (repo-part\\), the weights (models-part\\) and a few packages are fetched by "setup.ps1 -Parts".
Their licences are not the app's: Tencent's community licence does not apply in the EU, the UK or South Korea, and the
Sonata weights are for non-commercial use only. Nothing of theirs is copied into this repository.

The network is run with its own settings (100,000 points, 400 prompts). Unlike its demo, all three answers to every
prompt are kept, as overlapping pieces: which piece is which part is decided afterwards (match.py), and a small part
is often one of the answers the network itself rates second.
"""
import importlib.util
import sys
import time
import types
from pathlib import Path

import numpy as np

from ..config import ROOT

CODE = ROOT / "repo-part"
WEIGHTS = ROOT / "models-part"
FILES = {"p3sam": WEIGHTS / "p3sam" / "p3sam.safetensors", "sonata": WEIGHTS / "sonata" / "sonata.pth"}
SIZES = {"p3sam.safetensors": 450_968_044, "sonata.pth": 434_008_287}  # bytes; a part of a download is not enough
PACKAGES = ("torch", "spconv", "torch_scatter", "fpsample", "addict", "timm")
POINTS, PROMPTS, SEED = 100_000, 400, 42
BYTES_PER_PROMPT = 1.5e9   # GPU memory one prompt of a batch takes with 100,000 points


def missing():
    """What is not installed, as text for the user; empty when segmentation can run."""
    out = []
    if not (CODE / "P3-SAM" / "demo" / "auto_mask.py").is_file():
        out.append("the code (repo-part)")
    out += [f"the weights {path.name}" for path in FILES.values()
            if not path.is_file() or path.stat().st_size != SIZES[path.name]]
    out += [f"the package {name}" for name in PACKAGES if importlib.util.find_spec(name) is None]
    return ", ".join(out)


def _modules():
    """The upstream modules, set up to use the local files only."""
    for folder in (CODE / "XPart" / "partgen", CODE / "P3-SAM", CODE / "P3-SAM" / "demo"):
        sys.path.insert(0, str(folder))
    import model as upstream

    # auto_mask imports scikit-learn for a picture of its features that is never made here. Where it is not
    # installed an empty stand-in is there for that one import only: others must not think they can use it.
    stand_in = importlib.util.find_spec("sklearn") is None
    if stand_in:
        stub = types.ModuleType("sklearn.decomposition")
        stub.PCA = None
        sys.modules["sklearn"] = types.ModuleType("sklearn")
        sys.modules["sklearn.decomposition"] = stub
    try:
        import auto_mask
    finally:
        if stand_in:
            sys.modules.pop("sklearn", None)
            sys.modules.pop("sklearn.decomposition", None)

    original = upstream.sonata.load

    def local(*args, **kwargs):  # no download; plain attention, as FlashAttention is not installed
        return original(str(FILES["sonata"]), custom_config={"enable_flash": False})

    upstream.sonata.load = local
    return auto_mask


def _load(auto_mask, log):
    import torch
    from safetensors.torch import load_file

    t = time.time()
    network = auto_mask.P3SAM()
    state = load_file(str(FILES["p3sam"]))
    state = {key[4:] if key.startswith("dit.") else key: value for key, value in state.items()}
    wanted = network.state_dict()
    absent = sorted(set(wanted) - set(state))
    wrong = sorted(k for k in set(wanted) & set(state) if wanted[k].shape != state[k].shape)
    # the encoder starts from sonata.pth; everything else must come from the P3-SAM file
    if wrong or any(not key.startswith("sonata.") for key in absent):
        raise ValueError(f"the P3-SAM weights do not fit its code (missing {absent[:4]}, other size {wrong[:4]}); "
                         "run setup.ps1 -Parts again")
    torch.nn.Module.load_state_dict(network, state, strict=False)
    log(f"segment: weights loaded, {len(absent)} encoder tensors kept from sonata.pth, "
        f"{len(set(state) - set(wanted))} unused, {time.time() - t:.1f} s")
    return network.eval().cuda()


def pieces_from(masks, scores, check=6000):
    """Indices of the masks worth keeping: neither tiny nor most of the car, and no near copy of a better one."""
    count = masks.shape[1]
    sizes = masks.sum(1)
    order = [i for i in np.argsort(-scores) if 40 <= sizes[i] <= 0.45 * count]
    sample = np.linspace(0, count - 1, min(check, count)).astype(int)
    small = masks[:, sample].astype(np.float32)
    totals = small.sum(1)
    kept = []
    for i in order:
        if kept:
            shared = small[kept] @ small[i]
            if np.max(shared / np.maximum(totals[kept] + totals[i] - shared, 1)) > 0.9:
                continue
        kept.append(int(i))
    return kept


def segment(vertices, faces, log=print, progress=None):
    """{"points", "normals" (POINTS, 3), "pieces" (K, POINTS) bool, "scores" (K,)} of a triangle mesh."""
    reason = missing()
    if reason:
        raise ValueError(f"part segmentation is not installed: {reason}. Run setup.ps1 -Parts.")
    import torch
    import trimesh

    if not torch.cuda.is_available():
        raise ValueError("part segmentation needs an NVIDIA graphics card; PyTorch finds none")
    say = progress or (lambda text, fraction: None)
    say("Segmentation: loading the network", 0.05)
    auto_mask = _modules()
    import fpsample

    torch.manual_seed(SEED)
    np.random.seed(SEED)
    network = _load(auto_mask, log)
    mesh = trimesh.Trimesh(vertices, faces, process=True)
    points, face = trimesh.sample.sample_surface(mesh, POINTS, seed=SEED)
    points = np.asarray(points)
    normals = np.asarray(mesh.face_normals[face])
    unit = auto_mask.normalize_pc(points)

    say("Segmentation: describing the surface", 0.15)
    t = time.time()
    features = auto_mask.get_feat(network, unit, normals)
    torch.cuda.empty_cache()
    free = torch.cuda.mem_get_info()[0]
    batch = int(max(1, min(8, (free - 1.0e9) // BYTES_PER_PROMPT)))
    log(f"segment: surface described in {time.time() - t:.1f} s; {free / 1e9:.1f} GB free on the card, "
        f"{batch} prompt(s) at a time (this only changes the speed)")

    prompts = unit[fpsample.fps_sampling(unit, PROMPTS)]
    masks, scores, at, t = [], [], 0, time.time()
    while at < len(prompts):
        try:
            first, second, third, rating = auto_mask.get_mask(network, features, unit, prompts[at:at + batch])
        except torch.cuda.OutOfMemoryError:
            if batch == 1:
                raise ValueError("the graphics card has too little free memory for the segmentation; "
                                 "close other programs that use it and try again")
            batch //= 2
            torch.cuda.empty_cache()
            log(f"segment: out of GPU memory, now {batch} prompt(s) at a time")
            continue
        for k in range(rating.shape[0]):
            for answer, mask in enumerate((first, second, third)):
                masks.append(np.packbits(mask[:, k]))
                scores.append(float(rating[k, answer]))
        at += rating.shape[0]
        say(f"Segmentation: prompt {at} of {len(prompts)}", 0.2 + 0.65 * at / len(prompts))
    log(f"segment: {len(masks)} answers to {len(prompts)} prompts in {time.time() - t:.1f} s; "
        f"peak GPU memory {torch.cuda.max_memory_allocated() / 1e9:.1f} GB")

    say("Segmentation: sorting out the pieces", 0.88)
    unpacked = np.unpackbits(np.stack(masks), axis=1, count=POINTS).astype(bool)
    scores = np.array(scores, np.float32)
    kept = pieces_from(unpacked, scores)
    log(f"segment: {len(kept)} different pieces")
    return {"points": points.astype(np.float32), "normals": normals.astype(np.float32), "pieces": unpacked[kept],
            "scores": scores[kept]}


def save(path, found):
    np.savez_compressed(Path(path), points=found["points"], normals=found["normals"], scores=found["scores"],
                        count=found["pieces"].shape[1], pieces=np.packbits(found["pieces"], axis=1))


def load(path):
    with np.load(Path(path)) as data:
        return {"points": data["points"], "normals": data["normals"], "scores": data["scores"],
                "pieces": np.unpackbits(data["pieces"], axis=1, count=int(data["count"])).astype(bool)}
