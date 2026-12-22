<#
.SYNOPSIS
  The last step of FreeDive-Setup.exe: prepares the brain (Python) in the
  install folder. Run by the installer, not by hand.

.DESCRIPTION
  The installer has already copied the app, the native client, uv and the
  brain's wheel into -Dest. This step uses that uv to fetch a Python made for
  FreeDive into -Dest\python (nothing goes elsewhere on the PC), makes the
  runtime in -Dest\runtime, installs the wheel with on-device speech, and,
  with -VoiceModel, downloads the speech model (about 670 MB, checked against
  its SHA-256). Everything it prints goes to -Dest\data\logs\setup.log.
  Exit code 0: ready. Anything else: the log says why.
#>
param(
  [Parameter(Mandatory = $true)] [string] $Dest,
  [switch] $VoiceModel
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Logs = Join-Path $Dest "data\logs"
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$Log = Join-Path $Logs "setup.log"
Start-Transcript -LiteralPath $Log -Force | Out-Null

function Fail($text) {
  Write-Host "ERRO: $text"
  Stop-Transcript | Out-Null
  exit 1
}

# Setup (Inno Setup 6.7 and later) runs with Windows' RedirectionGuard on, and
# so does this script: a folder link made without administrator rights cannot
# be followed (os error 448, "untrusted mount point"). uv makes such a link,
# python\cpython-3.12-..., to the real folder python\cpython-3.12.N-...; only
# the real folder is used here (issue #1).
function Test-Runs($exe) {
  if (-not (Test-Path -LiteralPath $exe)) { return $false }
  try { & $exe -B -c "import sys" 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}

function Find-Python {
  if (-not (Test-Path -LiteralPath $env:UV_PYTHON_INSTALL_DIR)) { return $null }
  Get-ChildItem -LiteralPath $env:UV_PYTHON_INSTALL_DIR -Directory -Force |
    Where-Object { $_.Name -match '^cpython-3\.12\.(\d+)-' -and -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
    Sort-Object { [int]($_.Name -replace '^cpython-3\.12\.(\d+)-.*$', '$1') } -Descending |
    ForEach-Object { Join-Path $_.FullName "python.exe" } |
    Where-Object { Test-Runs $_ } | Select-Object -First 1
}

try {
  $Setup = Join-Path $Dest "setup"
  $Uv = Join-Path $Setup "uv.exe"
  $Wheel = Get-ChildItem -LiteralPath $Setup -Filter "freedive-*.whl" | Select-Object -First 1
  if (-not (Test-Path -LiteralPath $Uv)) { Fail "uv.exe não está em $Setup" }
  if (-not $Wheel) { Fail "o pacote do cérebro não está em $Setup" }

  # Python and uv's cache stay inside the install folder: the uninstaller removes them.
  $env:UV_PYTHON_INSTALL_DIR = Join-Path $Dest "python"
  $env:UV_CACHE_DIR = Join-Path $Dest "cache"
  $env:UV_PYTHON_PREFERENCE = "only-managed"  # never a Python already on the PC
  $env:UV_LINK_MODE = "copy"
  $env:UV_NO_PROGRESS = "1"

  $Runtime = Join-Path $Dest "runtime"
  $Py = Join-Path $Runtime "Scripts\python.exe"
  Write-Host "[1/3] Python 3.12 em $Runtime"
  if (-not (Test-Runs $Py)) {
    # New, half made, or made by an older installer through uv's link.
    if (Test-Path -LiteralPath $Runtime) { Remove-Item -LiteralPath $Runtime -Recurse -Force }
    $Base = Find-Python
    if (-not $Base) {
      # Its exit code says nothing here: with RedirectionGuard on, Python is
      # unpacked and only the link fails. What counts is a Python that runs.
      & $Uv python install --quiet --no-bin --no-registry 3.12
      $Base = Find-Python
    }
    if (-not $Base) { Fail "não consegui baixar o Python (sem internet?)" }
    # Python's own venv, not uv's: uv writes the link as the runtime's home.
    & $Base -m venv --without-pip $Runtime
    if ($LASTEXITCODE -ne 0 -or -not (Test-Runs $Py)) { Fail "não consegui preparar o Python em $Runtime" }
  }

  Write-Host "[2/3] Cérebro do FreeDive ($($Wheel.Name)) com a voz local"
  $Spec = "freedive[local-stt,shield] @ " + ([Uri]$Wheel.FullName).AbsoluteUri
  & $Uv pip install --quiet --python $Py --reinstall-package freedive $Spec
  if ($LASTEXITCODE -ne 0) { Fail "a instalação do cérebro falhou (sem internet?)" }
  & $Py -B -c "import freedive.cli, pydantic_core; print('  cérebro ok')"
  if ($LASTEXITCODE -ne 0) { Fail "o cérebro não carrega" }
  & $Py -B -c "from freedive.audio import local_speech as l; import sys; sys.exit(0 if l.runtime_available() else 1)"
  if ($LASTEXITCODE -ne 0) { Fail "a voz local não carrega" }

  if ($VoiceModel) {
    Write-Host "[3/3] Modelo de voz local (cerca de 670 MB, uma vez só)"
    & $Py -B -c "from freedive.audio import local_speech as l; import sys; sys.exit(0 if l.installed('parakeet:v3') else 1)"
    if ($LASTEXITCODE -ne 0) {
      & $Py -B -m freedive.cli speech-model install parakeet:v3 | Select-Object -Last 1
      if ($LASTEXITCODE -ne 0) { Write-Host "  o modelo de voz não baixou agora; o FreeDive oferece de novo em Configurações > Voz" }
    }
  } else {
    Write-Host "[3/3] Modelo de voz: fica para depois (Configurações > Voz)"
  }

  Remove-Item -LiteralPath (Join-Path $Dest "cache") -Recurse -Force -ErrorAction SilentlyContinue
  Write-Host "FreeDive pronto em $Dest"
  Stop-Transcript | Out-Null
  exit 0
} catch {
  Fail $_.Exception.Message
}
