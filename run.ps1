# CIE PACK - one-command runner for Windows PowerShell
# Usage (after publishing): irm https://raw.githubusercontent.com/Sudafox/CIE-PACK/main/run.ps1 | iex
$ErrorActionPreference = "Stop"
$repo = "https://github.com/Sudafox/CIE-PACK.git"
$dir = Join-Path $HOME "CIE-PACK"
if (Test-Path $dir) { git -C $dir pull } else { git clone $repo $dir }
Set-Location $dir
python -m pip install --upgrade pymupdf
python server.py
