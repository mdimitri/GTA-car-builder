"""Download only the shape model (tencent/Hunyuan3D-2.1, subfolder hunyuan3d-dit-v2-1) into HF_HOME."""
from huggingface_hub import HfApi, snapshot_download

REPO, SUB = "tencent/Hunyuan3D-2.1", "hunyuan3d-dit-v2-1"
REV = "0b94677654c57bb9a6b6845cd7b704ccf551d327"  # same as app/shape.py

info = HfApi().model_info(REPO, files_metadata=True)
for f in info.siblings:
    if f.rfilename.startswith(SUB + "/"):
        print(f"{f.size / 1e9:7.3f} GB  {f.rfilename}", flush=True)
path = snapshot_download(REPO, allow_patterns=[SUB + "/*"], revision=REV)
print("revision", REV)
print("snapshot", path)
