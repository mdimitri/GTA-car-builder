# Dot-source this: keeps every cache and temp file inside the sandbox.
$R = $PSScriptRoot
$env:HF_HOME = "$R\hf_cache"
$env:PIP_CACHE_DIR = "$R\cache\pip"
$env:UV_CACHE_DIR = "$R\cache\uv"
$env:UV_PYTHON_INSTALL_DIR = "$R\python"
$env:TORCH_HOME = "$R\cache\torch"
$env:XDG_CACHE_HOME = "$R\cache\xdg"
$env:U2NET_HOME = "$R\cache\u2net"
$env:HY3DGEN_MODELS = "$R\models"
$env:MPLCONFIGDIR = "$R\cache\matplotlib"
$env:NUMBA_CACHE_DIR = "$R\cache\numba"
$env:TEMP = "$R\tmp"
$env:TMP = "$R\tmp"
$env:PYTHONNOUSERSITE = "1"
New-Item -ItemType Directory -Force "$R\tmp", "$R\cache", "$R\logs" | Out-Null
