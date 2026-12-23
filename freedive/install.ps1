<#
.SYNOPSIS
  Instala o FreeDive a partir deste repositório: o cérebro (Python), o cliente
  nativo (Rust) e a janela, com atalhos no Menu Iniciar e na Área de Trabalho.

.DESCRIPTION
  Precisa de: Rust (rustup, toolchain msvc), Visual Studio Build Tools com C++
  e uv (ou Python 3.11+). Não precisa de administrador. Nada é publicado ou
  enviado: tudo é construído nesta máquina, em -Dest.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File freedive\install.ps1
#>
param(
  [string] $Dest = (Join-Path $HOME "FreeDive"),
  [switch] $KeepBuild,
  [switch] $NoShortcuts,
  # Skip the on-device speech model download (about 670 MB); the app offers it later.
  [switch] $NoVoiceModel
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$AppSrc = Join-Path $PSScriptRoot "app"

function Step($n, $text) { Write-Host ""; Write-Host "[$n/5] $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host ""; Write-Host "ERRO: $text" -ForegroundColor Red; exit 1 }

if ($Dest.Length -gt 60) { Fail "a pasta de destino tem um caminho longo demais para o Windows ($($Dest.Length) caracteres). Use algo como C:\Users\voce\FreeDive." }

# ---------------------------------------------------------------- 1. checks
Step 1 "Conferindo as ferramentas"
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) { Fail "Rust não encontrado. Instale com: winget install Rustlang.Rustup" }
$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
$vc = $null
if (Test-Path -LiteralPath $vswhere) { $vc = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath }
if (-not $vc) { Fail "Visual Studio Build Tools com C++ não encontrado. Instale com: winget install Microsoft.VisualStudio.BuildTools --override `"--passive --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended`"" }
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv -and -not (Get-Command py -ErrorAction SilentlyContinue)) { Fail "Nem uv nem Python encontrados. Instale com: winget install astral-sh.uv" }
Write-Host "  Rust, Build Tools ($vc) e Python ok"

# Stop a running FreeDive before replacing its files.
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe' OR Name = 'freedive-windows.exe'" |
  Where-Object { $_.CommandLine -and $_.CommandLine -like "*$Dest*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

New-Item -ItemType Directory -Force -Path $Dest, (Join-Path $Dest "app"), (Join-Path $Dest "bin"), (Join-Path $Dest "data") | Out-Null

# ---------------------------------------------------------------- 2. brain
Step 2 "Instalando o cérebro (Python) em $Dest\runtime"
$Runtime = Join-Path $Dest "runtime"
$Py = Join-Path $Runtime "Scripts\python.exe"
# setuptools builds the wheel in a build\ folder next to the sources: from a
# deep checkout that passes Windows' 260-character limit. Build from a short copy.
$BrainSrc = Join-Path $Dest "brain-src"
if (Test-Path -LiteralPath $BrainSrc) { Remove-Item -LiteralPath $BrainSrc -Recurse -Force }
New-Item -ItemType Directory -Force -Path $BrainSrc | Out-Null
foreach ($f in "pyproject.toml", "README.md", "LICENSE") { Copy-Item -LiteralPath (Join-Path $Root $f) -Destination $BrainSrc }
robocopy (Join-Path $Root "src") (Join-Path $BrainSrc "src") /E /XD __pycache__ *.egg-info /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "não consegui copiar o código do cérebro" }
# The brain with on-device speech (the local-stt extra: ONNX Runtime and the model code).
$BrainSpec = "freedive[local-stt,shield] @ " + ([Uri]$BrainSrc).AbsoluteUri
try {
  if ($uv) {
    $env:UV_LINK_MODE = "copy"
    if (-not (Test-Path -LiteralPath $Py)) { uv venv --quiet --python ">=3.11" $Runtime; if ($LASTEXITCODE -ne 0) { Fail "uv venv falhou" } }
    uv pip install --quiet --python $Py --reinstall-package freedive $BrainSpec
    if ($LASTEXITCODE -ne 0) { Fail "a instalação do cérebro falhou" }
  } else {
    if (-not (Test-Path -LiteralPath $Py)) { py -3 -m venv $Runtime; if ($LASTEXITCODE -ne 0) { Fail "python -m venv falhou" } }
    & $Py -m pip install --quiet --disable-pip-version-check --force-reinstall --no-deps $BrainSrc
    & $Py -m pip install --quiet --disable-pip-version-check $BrainSpec
    if ($LASTEXITCODE -ne 0) { Fail "a instalação do cérebro falhou" }
  }
} finally {
  Remove-Item -LiteralPath $BrainSrc -Recurse -Force -ErrorAction SilentlyContinue
}
& $Py -B -c "import freedive.cli, pydantic_core; print('  cérebro ok')"
if ($LASTEXITCODE -ne 0) { Fail "o cérebro não carrega" }
& $Py -B -c "from freedive.audio import local_speech as l; import sys; sys.exit(0 if l.runtime_available() else 1)"
if ($LASTEXITCODE -ne 0) { Fail "a voz local não carrega" }
if (-not $NoVoiceModel) {
  # Downloaded once (checked against its SHA-256) into %USERPROFILE%\.freedive\models; nothing is sent.
  & $Py -B -c "from freedive.audio import local_speech as l; import sys; sys.exit(0 if l.installed('parakeet:v3') else 1)"
  if ($LASTEXITCODE -ne 0) {
    Write-Host "  baixando o modelo de voz local (cerca de 670 MB, uma vez só)..."
    & $Py -B -m freedive.cli speech-model install parakeet:v3 | Select-Object -Last 1
    if ($LASTEXITCODE -ne 0) { Write-Host "  o modelo de voz não baixou agora; o FreeDive oferece de novo em Configurações > Voz" -ForegroundColor Yellow }
  }
  Write-Host "  voz local ok"
}

# ---------------------------------------------------------------- 3. client
Step 3 "Compilando o cliente nativo (pode levar alguns minutos na primeira vez)"
$Build = Join-Path $Dest "build"
$PrevTarget = $env:CARGO_TARGET_DIR
try {
  $env:CARGO_TARGET_DIR = $Build
  cargo build --locked --release --quiet --manifest-path (Join-Path $Root "clients\Cargo.toml") -p freedive-windows --bin freedive-windows
  if ($LASTEXITCODE -ne 0) { Fail "a compilação do cliente falhou" }
} finally { $env:CARGO_TARGET_DIR = $PrevTarget }
Copy-Item -LiteralPath (Join-Path $Build "release\freedive-windows.exe") -Destination (Join-Path $Dest "bin") -Force
if (-not $KeepBuild) { Remove-Item -LiteralPath $Build -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host "  cliente ok"

# ---------------------------------------------------------------- 4. app
Step 4 "Copiando a janela do FreeDive"
# freedive_app.pyw, not freedive.pyw: on Windows a .pyw imports too, and
# `import freedive` (the brain) must never find the app itself.
foreach ($f in "freedive_app.pyw", "app_paths.py", "i18n.py", "lang_en.json", "app_brain.py", "app_voice.py", "app_run.py", "app_features.py", "app_window.py", "freedive_core.py", "overlay.py", "companion.py", "instant.py", "routines.py", "numbered.py", "lessons.py", "app_lessons.py", "sheet.py", "app_agents.py", "mcp_server.py", "controls.ps1", "bar.py", "winapi.py", "make_icon.py", "ui.html", "logo.svg", "icon.png") {
  Copy-Item -LiteralPath (Join-Path $AppSrc $f) -Destination (Join-Path $Dest "app") -Force
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "uninstall.ps1") -Destination $Dest -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "README.md") -Destination $Dest -Force
Copy-Item -LiteralPath (Join-Path $Root "LICENSE") -Destination (Join-Path $Dest "LICENSE.txt") -Force
# The icon file is named after its picture: Windows caches icons by path, so
# a new picture under the old name would keep showing the old one.
$IconTag = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $AppSrc "icon.png")).Hash.Substring(0, 8).ToLowerInvariant()
Get-ChildItem -LiteralPath (Join-Path $Dest "app") -Filter "freedive*.ico" | Remove-Item -Force
$Icon = Join-Path $Dest "app\freedive-$IconTag.ico"
& $Py -B (Join-Path $Dest "app\make_icon.py") $Icon
if ($LASTEXITCODE -ne 0) { Fail "não consegui gerar o ícone" }
Write-Host "  janela ok"

# ---------------------------------------------------------------- 5. shortcuts
Step 5 "Criando atalhos"
$Pyw = Join-Path $Runtime "Scripts\pythonw.exe"
$Main = Join-Path $Dest "app\freedive_app.pyw"
# An install before the rename had app\freedive.pyw: it would shadow the brain's package.
Remove-Item -LiteralPath (Join-Path $Dest "app\freedive.pyw") -ErrorAction SilentlyContinue
if (-not $NoShortcuts) {
  $shell = New-Object -ComObject WScript.Shell
  $places = @(
    (Join-Path ([Environment]::GetFolderPath("Programs")) "FreeDive.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "FreeDive.lnk")
  )
  # Before the name was one word the shortcuts were "Free Dive.lnk": they go, so only one is left.
  foreach ($place in "Programs", "Desktop") {
    $was = Join-Path ([Environment]::GetFolderPath($place)) "Free Dive.lnk"
    if (Test-Path -LiteralPath $was) { Remove-Item -LiteralPath $was -Force }
  }
  foreach ($lnk in $places) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $Pyw
    $s.Arguments = "`"$Main`""
    $s.WorkingDirectory = $Dest
    $s.IconLocation = "$Icon,0"
    $s.Description = "FreeDive: diga o que fazer na tela"
    $s.Save()
    Write-Host "  $lnk"
  }
  # Ask Explorer to drop its cached icons, so the shortcuts show the new one now.
  $ie4 = Join-Path $env:SystemRoot "System32\ie4uinit.exe"
  if (Test-Path -LiteralPath $ie4) { & $ie4 -show 2>$null }
}

Write-Host ""
Write-Host "FreeDive instalado em $Dest" -ForegroundColor Green
Write-Host "Abra pelo Menu Iniciar ou pela Área de Trabalho (FreeDive). Ctrl+Espaço abre a barra."
Write-Host "Para abrir agora: & `"$Pyw`" `"$Main`""
