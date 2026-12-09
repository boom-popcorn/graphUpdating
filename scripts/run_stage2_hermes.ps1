param(
    [string]$RunDirectory = ""
)

$ErrorActionPreference = "Stop"
$HermesHomeOriginal = Join-Path $env:LOCALAPPDATA "hermes"
$HermesSource = Join-Path $HermesHomeOriginal "hermes-agent"
$HermesExe = Join-Path $HermesHomeOriginal "bin\hermes.exe"
$InstallRoot = Join-Path $HermesHomeOriginal "installs"
$HermesPython = Get-ChildItem -LiteralPath $InstallRoot -Filter python.exe -Recurse |
    Where-Object { $_.FullName -match '\\venv\\Scripts\\python\.exe$' } |
    Where-Object {
        (Test-Path (Join-Path (Split-Path (Split-Path $_.FullName -Parent) -Parent) "Lib\site-packages\openai")) -and
        (Test-Path (Join-Path (Split-Path (Split-Path $_.FullName -Parent) -Parent) "Lib\site-packages\ruamel\yaml\__init__.py"))
    } |
    Select-Object -First 1 -ExpandProperty FullName
if (-not $HermesPython) { throw "No Hermes-managed Python environment with the Hermes API and YAML dependencies was found." }
if (-not (Test-Path -LiteralPath $HermesExe)) { throw "Hermes executable was not found: $HermesExe" }

$KeyLine = Get-Content -LiteralPath (Join-Path $HermesHomeOriginal ".env") |
    Where-Object { $_ -match '^\s*DEEPSEEK_API_KEY\s*=' } |
    Select-Object -First 1
if (-not $KeyLine) { throw "DEEPSEEK_API_KEY was not found in the Hermes environment file." }
$env:DEEPSEEK_API_KEY = ($KeyLine -replace '^\s*DEEPSEEK_API_KEY\s*=\s*', '').Trim().Trim('"').Trim("'")
if (-not $env:DEEPSEEK_API_KEY) { throw "DEEPSEEK_API_KEY is empty." }

if (-not $RunDirectory) {
    $RunDirectory = Join-Path $PSScriptRoot "..\reports\hermes-stage2\$(Get-Date -Format 'yyyyMMdd-HHmmss')"
}
$RunDirectory = [System.IO.Path]::GetFullPath($RunDirectory)
New-Item -ItemType Directory -Force -Path $RunDirectory | Out-Null

$env:HERMES_STAGE2_PYTHON = $HermesPython
$env:HERMES_STAGE2_SOURCE = $HermesSource
$env:HERMES_STAGE2_SITE_PACKAGES = Join-Path (Split-Path (Split-Path $HermesPython -Parent) -Parent) "Lib\site-packages"
$env:HERMES_STAGE2_PROJECT_PYTHON = (Get-Command python).Source
$env:HERMES_STAGE2_RUN = $RunDirectory
$env:PYTHONPATH = if ($env:PYTHONPATH) { "$HermesSource;$PSScriptRoot\..;$env:PYTHONPATH" } else { "$HermesSource;$PSScriptRoot\.." }
$env:PYTHONUTF8 = "1"
Push-Location $env:TEMP
try {
    & $HermesPython (Join-Path $PSScriptRoot "run_stage2_hermes.py")
    if ($LASTEXITCODE -ne 0) { throw "Hermes stage-2 execution failed with exit code $LASTEXITCODE. Run artifacts: $RunDirectory" }
}
finally {
    Pop-Location
    Remove-Item Env:\DEEPSEEK_API_KEY -ErrorAction SilentlyContinue
}
Write-Host "Stage-2 run artifacts: $RunDirectory"
