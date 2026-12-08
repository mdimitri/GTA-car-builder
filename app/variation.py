"""Slightly different settings for "Vary" and "Build variation". Pure functions; the record goes in the manifest."""
import random

from .lowpoly import params as build_params


def vary_shape(base, steps_range, guidance_range, rng=None):
    """New parameters near `base`: a new seed, steps and guidance moved within the given half ranges."""
    rng = rng or random.Random()
    steps = int(base["steps"])
    guidance = float(base.get("guidance", 5.0))
    out = {"seed": rng.randrange(2**31),
           "steps": min(200, max(1, steps + rng.randint(-int(steps_range), int(steps_range)))),
           "guidance": round(min(20.0, max(1.0, guidance + rng.uniform(-guidance_range, guidance_range))), 2),
           "octree": base["octree"], "decoder": base.get("decoder", "standard")}
    record = {"base": {"seed": base["seed"], "steps": steps, "guidance": guidance},
              "steps_range": int(steps_range), "guidance_range": float(guidance_range)}
    return out, record


def vary_build(values, amount, seed=None):
    """Move the build settings that shape the surface by up to +-amount (a share). Zero stays zero (off)."""
    seed = random.randrange(2**31) if seed is None else int(seed)
    rng = random.Random(seed)
    out, changed = dict(values), {}
    for spec in build_params.PARAMS:
        name = spec["name"]
        if not spec.get("vary") or not out[name]:
            continue
        value = out[name] * (1.0 + rng.uniform(-amount, amount))
        value = min(spec["max"], max(spec["min"], value))
        value = int(round(value)) if spec["kind"] == "int" else round(value, 4)
        if value != out[name]:
            changed[name] = [out[name], value]
            out[name] = value
    return out, {"seed": seed, "amount": float(amount), "changed": changed}
