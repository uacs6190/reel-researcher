# Installs everything into this folder. Safe to run again.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = "1"

Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*-m reelr run*" -and $_.Name -like "python*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

function Find-Python {
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) { return $null }
    foreach ($version in "3.13", "3.12") {
        $found = try { & py "-$version" -c "import sys; print(sys.executable)" 2>$null } catch { $null }
        if ($LASTEXITCODE -eq 0 -and $found) { return $found }
    }
    return $null
}

$venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venv)) {
    $python = Find-Python
    if (-not $python) {
        Write-Host "Installing Python 3.13 from python.org's official Windows package..."
        winget install --id Python.Python.3.13 --exact --scope user --accept-package-agreements --accept-source-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
        $python = Find-Python
        if (-not $python) { throw "Python was installed but not found yet. Close this window and run setup.cmd again." }
    }
    & $python -m venv .venv
    if ($LASTEXITCODE) { throw "The Python environment could not be created." }
}
Write-Host "Installing the parts it needs. This takes a few minutes the first time..."
& $venv -m pip install --quiet --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE) { throw "The parts could not be installed. Check the internet connection and run setup.cmd again." }

if (-not (Test-Path "about-me.md")) { Copy-Item "about-me.example.md" "about-me.md" }

& $venv -m reelr setup

Start-Process -FilePath (Join-Path $PSScriptRoot ".venv\Scripts\pythonw.exe") -ArgumentList "-m", "reelr", "run" -WorkingDirectory $PSScriptRoot
Start-Sleep -Seconds 4
Start-Process "http://127.0.0.1:8765/"
