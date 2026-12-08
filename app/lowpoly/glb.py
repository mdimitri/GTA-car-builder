"""Write and read GLB files: the game's car layout (write_game_glb, see game.py), and the indexed files that only the
app's own 3D view reads (write_glb: prepared mesh and heat map)."""
import json
import struct

import numpy as np

from . import game

MATERIALS = ("paint", "glass", "trim")


def _material(name, rgb, metallic, roughness):
    linear = [round((c / 255) ** 2.2, 5) for c in rgb]
    return {"name": name, "pbrMetallicRoughness": {"baseColorFactor": [*linear, 1.0], "metallicFactor": metallic,
                                                   "roughnessFactor": roughness}}


def write_glb(path, nodes, material_colours, extras=None):
    """nodes: [{name, translation, primitives: [{material, positions, normals, colours, indices}]}]"""
    blob = bytearray()
    views, accessors, meshes, out_nodes = [], [], [], []

    def add(array, component, kind, target, bounds=False):
        while len(blob) % 4:
            blob.append(0)
        data = array.tobytes()
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), "target": target})
        blob.extend(data)
        item = {"bufferView": len(views) - 1, "componentType": component, "count": len(array), "type": kind}
        if bounds:
            item["min"], item["max"] = array.min(0).tolist(), array.max(0).tolist()
        accessors.append(item)
        return len(accessors) - 1

    for node in nodes:
        primitives = []
        for part in node["primitives"]:
            primitives.append({
                "attributes": {
                    "POSITION": add(part["positions"].astype("<f4"), 5126, "VEC3", 34962, bounds=True),
                    "NORMAL": add(part["normals"].astype("<f4"), 5126, "VEC3", 34962),
                    "COLOR_0": add(part["colours"].astype("<f4"), 5126, "VEC3", 34962),
                },
                "indices": add(part["indices"].astype("<u4").reshape(-1), 5125, "SCALAR", 34963),
                "material": MATERIALS.index(part["material"]),
            })
        meshes.append({"name": node["name"], "primitives": primitives})
        out_nodes.append({"name": node["name"], "mesh": len(meshes) - 1,
                          "translation": [float(x) for x in node.get("translation", (0, 0, 0))]})
    while len(blob) % 4:
        blob.append(0)
    document = {
        "asset": {"version": "2.0", "generator": "vehicle-builder", "extras": extras or {}},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(out_nodes)))}],
        "nodes": out_nodes,
        "meshes": meshes,
        "materials": [_material("paint", material_colours["paint"], 0.25, 0.4),
                      _material("glass", material_colours["glass"], 0.4, 0.15),
                      _material("trim", (255, 255, 255), 0.0, 0.8)],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    text = json.dumps(document, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    total = 12 + 8 + len(text) + 8 + len(blob)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<4sII", b"glTF", 2, total))
        handle.write(struct.pack("<I4s", len(text), b"JSON") + text)
        handle.write(struct.pack("<I4s", len(blob), b"BIN\0") + bytes(blob))


def write_game_glb(path, nodes, paint, extras=None):
    """nodes: [{name, translation, primitives: [{material, positions, normals, colours (T*3, 3)}]}], three corners per
    triangle in order. paint: the car colour (RGB 0..255) shown by other programs; the game brings its own."""
    blob = bytearray()
    views, accessors, meshes, out_nodes = [], [], [], []

    def add(array, bounds=False):
        data = array.astype("<f4").tobytes()
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), "target": 34962})
        blob.extend(data)
        item = {"bufferView": len(views) - 1, "componentType": 5126, "count": len(array), "type": "VEC3"}
        if bounds:
            item["min"], item["max"] = array.min(0).tolist(), array.max(0).tolist()
        accessors.append(item)
        return len(accessors) - 1

    for node in nodes:
        primitives = [{"attributes": {"POSITION": add(part["positions"].astype("<f4"), bounds=True),
                                      "NORMAL": add(part["normals"]), "COLOR_0": add(part["colours"])},
                       "material": game.MATERIALS.index(part["material"]), "mode": 4,
                       **({"extras": part["extras"]} if part.get("extras") else {})} for part in node["primitives"]]
        meshes.append({"name": node["name"], "primitives": primitives})
        out_nodes.append({"name": node["name"], "mesh": len(meshes) - 1,
                          "translation": [float(x) for x in node.get("translation", (0, 0, 0))]})
    materials = [{"name": name, "doubleSided": True, "extensions": {"KHR_materials_unlit": {}},
                  "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1], "metallicFactor": 0, "roughnessFactor": 1}}
                 for name in game.MATERIALS]
    materials[0]["pbrMetallicRoughness"]["baseColorFactor"] = [min(1.0, c / 255 * game.SHADE_MAX) for c in paint] + [1]
    document = {
        "asset": {"version": "2.0", "generator": "vehicle-builder",
                  "extras": {**(extras or {}), "format": "game", "paint": [int(c) for c in paint]}},
        "extensionsUsed": ["KHR_materials_unlit"], "scene": 0, "scenes": [{"nodes": list(range(len(out_nodes)))}],
        "nodes": out_nodes, "meshes": meshes, "materials": materials, "accessors": accessors, "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    text = json.dumps(document, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<4sII", b"glTF", 2, 28 + len(text) + len(blob)))
        handle.write(struct.pack("<I4s", len(text), b"JSON") + text)
        handle.write(struct.pack("<I4s", len(blob), b"BIN\0") + bytes(blob))


def read_glb(path):
    """Return {node name: {translation, primitives: [{material, positions, indices}]}} for checks."""
    with open(path, "rb") as handle:
        data = handle.read()
    magic, _, total = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or total != len(data):
        raise ValueError("not a complete GLB file")
    length = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20:20 + length])
    blob = data[20 + length + 8:]

    def read(index):
        item = document["accessors"][index]
        view = document["bufferViews"][item["bufferView"]]
        dtype, width = {5126: "<f4", 5125: "<u4"}[item["componentType"]], {"VEC3": 3, "SCALAR": 1}[item["type"]]
        array = np.frombuffer(blob, dtype, item["count"] * width, view["byteOffset"])
        return array.reshape(-1, width) if width > 1 else array

    nodes = {}
    for node in document["nodes"]:
        parts = []
        for part in document["meshes"][node["mesh"]]["primitives"]:
            positions = read(part["attributes"]["POSITION"])
            indices = read(part["indices"]) if "indices" in part else np.arange(len(positions))
            parts.append({"material": document["materials"][part["material"]]["name"], "extras": part.get("extras", {}),
                          "colours": read(part["attributes"]["COLOR_0"]),
                          "positions": positions, "indices": indices.reshape(-1, 3)})
        nodes[node["name"]] = {"translation": node.get("translation", [0, 0, 0]), "primitives": parts}
    return nodes
