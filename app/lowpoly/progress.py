"""How a mesh task (child process) says what it is doing: one "@!" JSON line for the log and the status bar."""
import json


def say(text, fraction=None):
    """fraction is the share of the whole task that is done (0..1), or None if unknown."""
    print("@!" + json.dumps({"type": "progress", "text": text,
                             "fraction": None if fraction is None else round(float(fraction), 4)}), flush=True)
