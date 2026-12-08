"""Paths, settings.json and the environment that keeps every cache inside this folder."""
import copy
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "settings.json"

REMBG_MODELS = ("isnet-general-use", "u2net")
OCTREE_CHOICES = (128, 256, 320, 384, 448, 512)
DECODER_CHOICES = ("standard", "flashvdm")
SHAPE_PARAMS = ("steps", "octree", "seed", "guidance", "decoder")

DEFAULTS = {
    "port": 8765,
    "data_folder": "data",
    "steps": 50,
    "octree": 256,
    "seed": 1234,
    "guidance": 5.0,
    "decoder": "flashvdm",
    # "Vary": how far steps and guidance may move; "Build variation": share by which build settings move
    "vary_steps": 8,
    "vary_guidance": 1.0,
    "vary_build": 0.15,
    "rembg_model": "isnet-general-use",
    "vram_cap": 0.95,
    "job_timeout_minutes": 30,
    "previews": True,
    "export_folder": "",
    # What the game expects. Sizes are only defaults: each model has its own.
    "profile": {"length": 4.2, "width": 1.75, "height": 1.45, "wheel_radius": 0.31, "wheel_width": 0.2,
                "target_triangles": 3200, "triangle_limit": 5000, "wheel_segments": 12, "paint": "#9a2b2e"},
    "sources": {"commons": True, "openverse": True},
    "api_keys": {"openverse_token": ""},
    "contact": "",
}


PROFILE_RANGES = {"length": (1.5, 15.0), "width": (0.8, 3.5), "height": (0.6, 4.5), "wheel_radius": (0.15, 1.0),
                  "wheel_width": (0.08, 0.7), "target_triangles": (800, 20000), "triangle_limit": (800, 20000),
                  "wheel_segments": (8, 32)}
HEX_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


def _int(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"must be a whole number from {low} to {high}")
    number = int(value)
    if not low <= number <= high:
        raise ValueError(f"must be from {low} to {high}")
    return number


def _float(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"must be a number from {low} to {high}")
    number = float(value)
    if not low <= number <= high:
        raise ValueError(f"must be from {low} to {high}")
    return number


def check_param(name, value):
    """Validate one generation parameter (used by settings and by job requests)."""
    if name == "steps":
        return _int(value, 1, 200)
    if name == "seed":
        return _int(value, 0, 2**32 - 1)
    if name == "octree":
        number = _int(value, 64, 512)
        if number not in OCTREE_CHOICES:
            raise ValueError("must be one of " + ", ".join(map(str, OCTREE_CHOICES)))
        return number
    if name == "guidance":
        return round(_float(value, 1.0, 20.0), 2)
    if name == "decoder":
        if value not in DECODER_CHOICES:
            raise ValueError("must be one of " + ", ".join(DECODER_CHOICES))
        return value
    raise ValueError(f"unknown parameter {name}")


def validate(raw):
    """Return (clean settings, {field: error}). Invalid fields keep their default."""
    clean, errors = copy.deepcopy(DEFAULTS), {}
    if not isinstance(raw, dict):
        return clean, {"settings": "must be a JSON object"}

    def take(name, convert):
        if name in raw:
            try:
                clean[name] = convert(raw[name])
            except (ValueError, TypeError) as exc:
                errors[name] = str(exc)

    def text(value):
        if not isinstance(value, str) or len(value) > 500 or any(ord(c) < 32 for c in value):
            raise ValueError("must be one line of text")
        return value.strip()

    def folder(value):
        value = text(value)
        if not value:
            raise ValueError("must not be empty")
        from .exporter import check_folder
        check_folder(value if Path(value).is_absolute() else ROOT / value)
        return value

    def model(value):
        if value not in REMBG_MODELS:
            raise ValueError("must be one of " + ", ".join(REMBG_MODELS))
        return value

    def cap(value):
        number = float(value)
        if not 0.5 <= number <= 1.0:
            raise ValueError("must be from 0.5 to 1.0")
        return number

    def contact(value):
        value = text(value)
        if not value.isascii():
            raise ValueError("must be plain ASCII (it is sent in an HTTP header)")
        return value

    take("port", lambda v: _int(v, 1024, 65535))
    take("data_folder", folder)
    for name in SHAPE_PARAMS:
        take(name, lambda v, n=name: check_param(n, v))
    take("vary_steps", lambda v: _int(v, 0, 50))
    take("vary_guidance", lambda v: _float(v, 0.0, 5.0))
    take("vary_build", lambda v: _float(v, 0.0, 0.5))
    take("rembg_model", model)
    take("vram_cap", cap)
    take("job_timeout_minutes", lambda v: _int(v, 1, 600))
    take("contact", contact)

    def flag(value):
        if not isinstance(value, bool):
            raise ValueError("must be true or false")
        return value

    take("previews", flag)

    def export_folder(value):
        value = text(value)
        if value:
            from .exporter import check_folder
            check_folder(value if Path(value).is_absolute() else ROOT / value)
        return value

    take("export_folder", export_folder)
    profile = raw.get("profile", {})
    if not isinstance(profile, dict):
        errors["profile"] = "must be an object"
        profile = {}
    for key in DEFAULTS["profile"]:
        if key not in profile:
            continue
        value = profile[key]
        try:
            if key == "paint":
                if not isinstance(value, str) or not HEX_COLOUR.fullmatch(value):
                    raise ValueError("must be a colour like #9a2b2e")
            else:
                low, high = PROFILE_RANGES[key]
                value = float(value) if isinstance(low, float) else _int(value, low, high)
                if not low <= value <= high:
                    raise ValueError(f"must be from {low} to {high}")
            clean["profile"][key] = value
        except (ValueError, TypeError) as exc:
            errors[f"profile.{key}"] = str(exc)
    if clean["profile"]["target_triangles"] > clean["profile"]["triangle_limit"]:
        errors["profile.target_triangles"] = "must not be above the triangle limit"
        clean["profile"]["target_triangles"] = clean["profile"]["triangle_limit"]
    for group in ("sources", "api_keys"):
        given = raw.get(group, {})
        if not isinstance(given, dict):
            errors[group] = "must be an object"
            continue
        for key, default in DEFAULTS[group].items():
            if key not in given:
                continue
            try:
                if isinstance(default, bool):
                    if not isinstance(given[key], bool):
                        raise ValueError("must be true or false")
                    clean[group][key] = given[key]
                else:
                    clean[group][key] = contact(given[key])
            except ValueError as exc:
                errors[f"{group}.{key}"] = str(exc)
    return clean, errors


def save_settings(settings, path=SETTINGS_PATH):
    path = Path(path)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_settings(path=SETTINGS_PATH):
    """Read settings.json, creating it with defaults on first run."""
    path = Path(path)
    if not path.exists():
        save_settings(DEFAULTS, path)
        return copy.deepcopy(DEFAULTS)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON ({exc}). Fix it, or delete it to start from defaults.")
    clean, errors = validate(raw)
    for field, error in errors.items():
        print(f"settings.json: {field} {error}; using the default")
    return clean


def data_dir(settings):
    path = Path(settings["data_folder"])
    return path if path.is_absolute() else ROOT / path


def cache_env():
    """Environment variables that keep model and library caches inside the project."""
    env = {"HF_HOME": "hf_cache", "U2NET_HOME": "cache/u2net", "TORCH_HOME": "cache/torch",
           "XDG_CACHE_HOME": "cache/xdg", "NUMBA_CACHE_DIR": "cache/numba",
           "MPLCONFIGDIR": "cache/matplotlib", "TEMP": "tmp", "TMP": "tmp"}
    out = {}
    for var, sub in env.items():
        (ROOT / sub).mkdir(parents=True, exist_ok=True)
        out[var] = str(ROOT / sub)
    out["PYTHONNOUSERSITE"] = "1"
    return out
