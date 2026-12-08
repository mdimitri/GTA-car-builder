# Part tags in a car file (for the game's loader)

Version 1 (`asset.extras.parts_version`). Everything here is **additional** to the game's car format: a loader that
ignores it draws the same car. Written against `src/carmesh.py` and `src/cardoors.py` of Skopje-242 as of
December 2026.

## What stays as it was

- Nodes `body`, `wheel_fl`, `wheel_fr`, `wheel_rl`, `wheel_rr`. Every node that is not `body` is a wheel and has a
  translation, so no other node is ever added. All visible small parts are inside `body`.
- The six materials `paint`, `glass`, `trim`, `headlight`, `taillight`, `indicator`.
- Plain triangle lists, no indices, `POSITION`, `NORMAL`, `COLOR_0` as float VEC3, one buffer view per accessor.

## What is new

### One primitive per material and part

A mesh now holds several primitives of the same material. `carmesh.load` reads them as separate body entries, and
every function that looks for a material already joins all entries of it. Each primitive says what it is:

```json
"extras": {"part": "headlight", "end": "front", "side": "left"}
```

`end` (`front`, `rear`) is present for parts that come once per end, `side` (`left`, `right`; left is z < 0) for
parts that come once per side.

| part | material | end | side | notes |
|---|---|---|---|---|
| body | paint | | | |
| roof | trim | | | only when the roof has a colour of its own; otherwise it is part of `body` |
| door_line | paint | | yes | a darker shade of the car's colour |
| handle | paint | | yes | darker shade; added shape |
| mirror | paint | | yes | housing and stem; added shape |
| mirror_glass | trim | | yes | |
| windscreen, rear_window | glass | | | |
| side_window | glass | | yes | |
| bumper | trim | yes | | |
| skirt | trim | | yes | |
| plate | trim | yes | | grey, as the game's plate search expects |
| grille | trim | yes | | |
| arch_trim | trim | | yes | mouldings around the wheel openings |
| window_trim | trim | | yes | strip under the side windows |
| trim | trim | | | other body trim: rubbing strips and dark panels |
| underside | trim | | | wheel housings |
| wiper | trim | yes | | added shape; see anchors |
| exhaust | trim | | | added shape |
| headlight | headlight | yes | yes | |
| taillight | taillight | yes | yes | |
| indicator | indicator | yes | yes | the corner blinkers |
| side_indicator | trim | | yes | amber; kept out of `indicator` so that blinker places do not stretch |
| tyre, rim | trim | | | wheel nodes only |

**Lamps made of several elements** (a lens, an indicator, a dark insert, drawn as one group in the builder) are not
marked as a group in the file. Each element comes out with the material and tag of its own kind: `headlight` or
`taillight` for a lamp seen from the front or rear, `indicator` for an indicator (`side_indicator` for a repeater away
from both ends), `trim` for a dark insert. Where elements overlap, the one on top takes the triangles. What belongs
together can be told from `end` and `side`.

A car has only the parts that were outlined. Unknown part names should be treated like `body` or `trim` (draw them
as their material says); new names may be added without a new version. A new version number means that the meaning
of something above changed.

### Anchors: `asset.extras.anchors`

Places of the added shapes, in model metres (x forward, y up, z right), before any per-vehicle scale:

```json
{"part": "mirror",  "side": "left", "at": [x, y, z]}
{"part": "handle",  "side": "right", "at": [x, y, z]}
{"part": "wiper",   "end": "front", "index": 0, "pivot": [x, y, z], "tip": [x, y, z], "axis": [x, y, z]}
{"part": "exhaust", "at": [x, y, z], "axis": [-1, 0, 0]}
```

`axis` of a wiper is the direction to turn the arm around, at `pivot`. `exhaust.at` is the pipe's mouth (for smoke).

### Door: `asset.extras.door`

The driver's door in `cardoors.DOORS` order, or `null` when side windows or door lines are missing:

```
[front x (hinge), rear x, sill y, window sill y, top y, front x at the top]
```

### Also there

`asset.extras.parts` lists the part names present. `asset.extras.mounts` (plates, blinkers, lamps) is what the
builder computed with the game's own rules.

## Loader sketch

A change for the game, not made by the builder. It keeps `load()` as it is and adds one function beside it:

```python
@lru_cache(maxsize=None)
def part_tags(name):
    """(tags, extras): one {"part", "end", "side"} per body primitive, in load()'s order; the header's extras."""
    if index()[name].get("built"):
        return [], {}
    with open(os.path.join(DIR, index()[name]["key"] + ".glb"), "rb") as f:
        data = f.read()
    gltf = json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])
    body = next((n for n in gltf["nodes"] if n["name"] == "body"), None)
    tags = [p.get("extras", {}) for p in gltf["meshes"][body["mesh"]]["primitives"]] if body else []
    return tags, gltf["asset"].get("extras", {})
```

With it, for example:

- leave wipers out of the drawn body and draw them turning:
  `[entry for entry, tag in zip(load(name)[0], part_tags(name)[0]) if tag.get("part") != "wiper"]`;
- use the file's door where `cardoors.DOORS` has no entry:
  `cardoors.outline(name) or outline_from(part_tags(name)[1].get("door"))`;
- start exhaust smoke at the `exhaust` anchor, multiplied by the vehicle's scale.

Old car files have no tags: `part_tags` then returns empty dictionaries and no anchors, so every use must fall back
to what the game does today.

## Optional parts the game should not draw by default

Not used yet. If the builder ever stores one (an alternative rim, say), it will be a mesh that **no node refers to**,
with `"extras": {"optional": "<name>"}` on the mesh. Today's loader never sees such a mesh.
