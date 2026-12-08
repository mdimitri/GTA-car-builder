# Creates venv\, fetches Hunyuan3D-2.1 code (repo\) and the shape model (hf_cache\). Safe to run again.
$ErrorActionPreference = "Stop"
. "$PSScriptRoot\env.ps1"
Set-Location $PSScriptRoot
function Invoke-Step { & $args[0] $args[1..($args.Count - 1)]; if ($LASTEXITCODE) { throw "failed: $args" } }

if (-not (Test-Path repo)) {
    Invoke-Step git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1.git repo
    Invoke-Step git -C repo checkout 82920d6
}
if (-not (Test-Path venv)) { Invoke-Step uv venv venv --python 3.10 --seed }
$py = "venv\Scripts\python.exe"
Invoke-Step $py -m pip install -r requirements-lock.txt --extra-index-url https://download.pytorch.org/whl/cu124
Invoke-Step $py download_model.py
