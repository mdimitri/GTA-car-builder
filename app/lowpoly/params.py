"""The adjustable settings of the low-poly build: ranges, units and what each one does.

The front end draws its sliders from this table, so a new setting only has to be added here and used in build.py.
"""
import math


def _p(name, label, unit, low, high, step, default, help_text, kind="float", vary=True, group="Mesh"):
    return {"name": name, "label": label, "unit": unit, "min": low, "max": high, "step": step, "default": default,
            "help": help_text, "kind": kind, "vary": vary, "group": group}


PARAMS = (
    _p("target", "Triangle target", "triangles", 800, 20000, 100, 3200,
       "Triangles of the whole model, wheels included, that the simplifier aims for.", "int", False, "Budget"),
    _p("limit", "Triangle limit", "triangles", 800, 20000, 100, 5000,
       "A build with more triangles than this fails its checks.", "int", False, "Budget"),
    _p("wheel_segments", "Wheel sides", "sides", 8, 32, 1, 12,
       "Corners of each round wheel. More sides take triangles away from the body.", "int", False, "Budget"),
    _p("add_mirrors", "Add door mirrors", "", 0, 1, 1, 0,
       "Build a clean door mirror on each side where the outlines have one. Off: no mirrors are added.",
       "flag", False, "Budget"),
    _p("flat_underside", "Flat underside", "", 0, 1, 1, 1,
       "Presses everything under the car onto one flat floor and spends as few triangles there as possible.",
       "flag", False, "Budget"),
    _p("coarse_faces", "Coarse face count", "faces", 4000, 60000, 1000, 14000,
       "First fast reduction of the half body before the careful pass. More keeps detail but is slower.", "int"),
    _p("boundary_weight", "Boundary weight", "x", 0, 200, 1, 40,
       "How strongly open edges (wheel arches) keep their outline."),
    _p("seam_weight", "Paint edge weight", "x", 0, 100, 1, 12,
       "How strongly edges between paint, glass and trim stay straight."),
    _p("min_quality", "Flip threshold", "cos²", 0.0, 0.9, 0.01, 0.04,
       "A collapse is refused if it turns a face too far: squared cosine of the old and new normal. "
       "0.04 allows 78°, 0.5 allows 45°."),
    _p("sliver_weight", "Sliver length term", "x1e-7", 0, 50, 0.5, 2,
       "Extra cost for long edges, so flat areas collapse evenly instead of into long thin triangles."),
    _p("detail_factor", "Detail brush effect", "x", 1, 50, 1, 8,
       "Cost multiplier of a fully painted 'more detail' area; 'less detail' divides by it.", vary=False),
    _p("max_edge_mm", "Longest edge", "mm (0 = off)", 0, 2000, 25, 0,
       "Simplification may not make a body triangle edge longer than this. If the limit stops it early, the build "
       "keeps more triangles and says so.", group="Shape limits"),
    _p("min_angle_deg", "Smallest corner", "degrees (0 = off)", 0, 30, 1, 0,
       "Simplification may not make a body triangle with a sharper corner than this (against thin slivers). "
       "Can also stop it early.", group="Shape limits"),
    _p("crease_deg", "Crease angle", "degrees", 10, 90, 1, 40,
       "Faces meeting at a sharper angle than this are shaded with a hard edge.", group="Shading and outlines"),
    _p("cut_tolerance_mm", "Outline cut reach", "mm", 0, 30, 0.5, 4,
       "How far past the ends of an outline segment the mesh is still cut along it.", group="Shading and outlines"),
    _p("smooth_strength", "Denoise strength", "0 = off", 0, 1, 0.05, 0.1,
       "Edge-keeping smoothing (bilateral normal filter) before simplification. Outlines and openings stay put.",
       group="Smoothing"),
    _p("smooth_iterations", "Denoise iterations", "passes", 1, 20, 1, 5,
       "Passes of the normal filter. More removes wider bumps.", "int", group="Smoothing"),
    _p("smooth_angle", "Denoise edge angle", "degrees", 5, 60, 1, 25,
       "Normal differences well above this are treated as real edges and not smoothed away.", group="Smoothing"),
    _p("panel_strength", "Panel flattening", "0 = off", 0, 1, 0.05, 0,
       "Pulls large panels of similar direction toward a fitted plane or curved surface.", group="Smoothing"),
    _p("panel_angle", "Panel threshold", "degrees", 2, 30, 1, 8,
       "A face joins a panel while its normal differs less than this from the panel's.", group="Smoothing"),
)
BY_NAME = {p["name"]: p for p in PARAMS}


def defaults(profile=None):
    """Default values; the game model profile in the settings sets the budget ones."""
    out = {p["name"]: p["default"] for p in PARAMS}
    if profile:
        out.update(target=profile["target_triangles"], limit=profile["triangle_limit"],
                   wheel_segments=profile["wheel_segments"])
    return out


def check(values):
    """Return the known values, converted and range checked. Raises ValueError naming the setting."""
    out = {}
    for name, value in (values or {}).items():
        spec = BY_NAME.get(name)
        if not spec:
            raise ValueError(f"unknown build setting {name}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: must be a number")
        if not math.isfinite(number) or not spec["min"] <= number <= spec["max"]:
            raise ValueError(f"{name}: must be from {spec['min']} to {spec['max']}")
        out[name] = int(round(number)) if spec["kind"] in ("int", "flag") else number
    return out
