# Windows x64, fresh clone. Keep Python and all packages private to this folder.
[CmdletBinding()]
param(
    [switch]$SetupOnly,
    [switch]$CoreOnly,
    [switch]$NoBrowser,
    [ValidateRange(1024,65535)][int]$Port = 5000
)
$ErrorActionPreference = 'Stop'
Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1"
Set-Location -LiteralPath $PSScriptRoot
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'Use 64-bit Windows on an Intel or AMD processor.' }
if ((Test-Path -LiteralPath '.artifacts\mariadb') -or
    ((Test-Path -LiteralPath '.env') -ne (Test-Path -LiteralPath 'local\instance\root.key'))) {
    throw 'Existing or incomplete installation. Preserve its .env, database and data. See HOW_TO_RUN.md.'
}

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$stamp = Join-Path $PSScriptRoot '.venv\icapture-dependencies.txt'
$expected = (Get-FileHash -LiteralPath 'backend\requirements.txt').Hash +
            (Get-FileHash -LiteralPath 'backend\constraints-win64.txt').Hash
$env:PYTHONUTF8 = '1'
$env:PYTHONNOUSERSITE = '1'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PSScriptRoot 'local\python'
$env:UV_HTTP_TIMEOUT = '300'
$env:UV_CONCURRENT_DOWNLOADS = '4'

function Get-ProjectUv {
    # Extract only uv.exe from the pinned Windows wheel. No system install.
    $folder = Join-Path $PSScriptRoot '.cache\bootstrap'
    $exe = Join-Path $folder 'uv-0.13.15.exe'
    if (-not (Test-Path -LiteralPath $exe)) {
        Write-Host 'Downloading the Windows Python installer (uv)...'
        [IO.Directory]::CreateDirectory($folder) | Out-Null
        $wheel = Join-Path $folder 'uv-0.13.15.whl'
        $url = 'https://files.pythonhosted.org/packages/c6/3b/0c1e2fe29bb0d87f6ba80b278c70f1d6b773646b548c56e8c99c5e48ac4c/uv-0.13.15-py3-none-win_amd64.whl'
        $digest = '6183584b554ee33119f58fde4fb7b30bbabc31515a8b4f6bcc7933dc9810c97b'
        if (-not (Test-Path -LiteralPath $wheel) -or (Get-FileHash -LiteralPath $wheel).Hash -ne $digest) {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $ProgressPreference = 'SilentlyContinue'
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $wheel
        }
        if ((Get-FileHash -LiteralPath $wheel).Hash -ne $digest) { throw 'uv download failed verification. Retry setup.' }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($wheel)
        try {
            $entry = $zip.Entries | Where-Object { $_.Name -eq 'uv.exe' }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $exe)
        } finally { $zip.Dispose() }
    }
    if ((Get-FileHash -LiteralPath $exe).Hash -ne '45c687af6312f73abf226c5ac9f5cb982511106ffd129e1116126db670feb607') {
        throw 'Unexpected uv executable in .cache\bootstrap. Verify the installer before retrying.'
    }
    return $exe
}

if (-not (Test-Path -LiteralPath $python)) {
    if (Test-Path -LiteralPath '.venv') { throw 'The existing .venv is incomplete. Check its base interpreter.' }
    $uv = Get-ProjectUv
    Write-Host 'Installing project-local 64-bit Python 3.11...'
    & $uv venv --no-config --managed-python --python 3.11.18 .venv
    if ($LASTEXITCODE) { throw 'Could not install Python 3.11. Check the connection and folder permissions.' }
}
& $python -I -B -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) and sys.maxsize > 2**32 else 1)'
if ($LASTEXITCODE) { throw 'The existing .venv needs a working 64-bit Python 3.11 interpreter.' }
if (-not (Test-Path -LiteralPath $stamp) -or (Get-Content -LiteralPath $stamp -Raw).Trim() -ne $expected) {
    $uv = Get-ProjectUv
    Write-Host 'Installing the Python packages and CPU PyTorch. The first download can take several minutes.'
    & $uv pip install --no-config --python $python --only-binary :all: --torch-backend cpu -r backend\requirements.txt -c backend\constraints-win64.txt pip setuptools
    if ($LASTEXITCODE) { throw 'Package setup stopped. Rerun Start-iCapture.bat after checking the error above.' }
    & $uv pip check --python $python
    if ($LASTEXITCODE) { throw 'The Python dependency check failed.' }
    Set-Content -LiteralPath $stamp -Value $expected -Encoding ascii
}

$launch = @('backend\windows_dashboard.py', '--port', $Port)
if ($SetupOnly) { $launch += '--setup-only' }
if ($CoreOnly) { $launch += '--core-only' }
if ($NoBrowser) { $launch += '--no-browser' }
& $python -B -X utf8 @launch
exit $LASTEXITCODE
