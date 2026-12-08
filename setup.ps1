# Creates venv\, fetches Hunyuan3D-2.1 code (repo\) and the shape model (hf_cache\). Safe to run again.
# -Parts also installs the optional part segmentation (repo-part\, models-part\, 0.9 GB). Read the licence note in
# README.md first: its licences are more restrictive than the app's.
param([switch]$Parts)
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

if ($Parts) {
    $pins = Get-Content parts-pins.json -Raw | ConvertFrom-Json
    if (-not (Test-Path repo-part)) { Invoke-Step git clone $pins.code.url repo-part }
    Invoke-Step git -C repo-part checkout $pins.code.commit
    Invoke-Step $py -m pip install --only-binary=:all: -r requirements-parts.txt -f https://data.pyg.org/whl/torch-2.5.1+cu124.html
    Invoke-Step $py download_parts.py
}
