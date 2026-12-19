param([string]$RunDirectory = "", [switch]$ResumeOnly)
$ErrorActionPreference = "Stop"
$HermesHome = Join-Path $env:LOCALAPPDATA "hermes"
$HermesSource = Join-Path $HermesHome "hermes-agent"
$HermesPython = Get-ChildItem (Join-Path $HermesHome "installs") -Filter python.exe -Recurse |
  Where-Object { $_.FullName -match '\\venv\\Scripts\\python\.exe$' } |
  Where-Object {
    (Test-Path (Join-Path (Split-Path (Split-Path $_.FullName -Parent) -Parent) "Lib\site-packages\openai")) -and
    (Test-Path (Join-Path (Split-Path (Split-Path $_.FullName -Parent) -Parent) "Lib\site-packages\ruamel\yaml\__init__.py"))
  } |
  Select-Object -First 1 -ExpandProperty FullName
if (-not $HermesPython) { throw "No Hermes-managed Python environment with the Hermes API and YAML dependencies was found." }
$keyLine = Get-Content (Join-Path $HermesHome ".env") | Where-Object { $_ -match '^\s*DEEPSEEK_API_KEY\s*=' } | Select-Object -First 1
if (-not $keyLine) { throw "DEEPSEEK_API_KEY was not found." }
$env:DEEPSEEK_API_KEY = ($keyLine -replace '^\s*DEEPSEEK_API_KEY\s*=\s*','').Trim().Trim('"').Trim("'")
if (-not $RunDirectory) { $RunDirectory = Join-Path $PSScriptRoot "..\reports\hermes-stage3\$(Get-Date -Format yyyyMMdd-HHmmss)" }
$RunDirectory = [IO.Path]::GetFullPath($RunDirectory); New-Item -ItemType Directory -Force $RunDirectory | Out-Null
$env:HERMES_STAGE3_RUN = $RunDirectory; $env:HERMES_STAGE3_SOURCE = $HermesSource
$env:HERMES_STAGE3_SITE_PACKAGES = Join-Path (Split-Path (Split-Path $HermesPython -Parent) -Parent) "Lib\site-packages"
$env:HERMES_STAGE3_PROJECT_PYTHON = (Get-Command python).Source
$env:PYTHONPATH = "$HermesSource;$($PSScriptRoot)\..;$env:PYTHONPATH"; $env:PYTHONUTF8 = "1"
Push-Location $env:TEMP
try {
  $runnerArgs = @('--run-directory', $RunDirectory)
  if ($ResumeOnly) { $runnerArgs += '--resume-only' }
  & $HermesPython (Join-Path $PSScriptRoot "run_dual_lane.py") @runnerArgs
  if ($LASTEXITCODE -ne 0) { throw "Ontology-evolution run failed. Artifacts: $RunDirectory" }
}
finally { Pop-Location; Remove-Item Env:\DEEPSEEK_API_KEY -ErrorAction SilentlyContinue }
Write-Host "Stage-3 run artifacts: $RunDirectory"
