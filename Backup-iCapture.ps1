# Create a new private recovery set without moving the running installation.
[CmdletBinding()]
param([string]$DumpTool)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'The project environment is missing.' }
if (-not $DumpTool) {
    $command = Get-Command mariadb-dump.exe, mysqldump.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    $DumpTool = if ($command) { $command.Source } else { 'C:\xampp\mysql\bin\mysqldump.exe' }
}
$DumpTool = (Resolve-Path -LiteralPath $DumpTool).Path
Add-Type -AssemblyName System.Security
$destination = Join-Path $env:LOCALAPPDATA ('iCapture\Recovery\' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$backup = New-Item -ItemType Directory -Path $destination
$access = Get-Acl -LiteralPath $backup.FullName
$access.SetAccessRuleProtection($true, $false)
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$access.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
    $owner, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
Set-Acl -LiteralPath $backup.FullName -AclObject $access
$envFile = Join-Path $PSScriptRoot '.env'
$secrets = [IO.File]::ReadAllBytes($envFile)
$encrypted = [System.Security.Cryptography.ProtectedData]::Protect(
    $secrets, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
[IO.File]::WriteAllBytes((Join-Path $destination 'env.dpapi'), $encrypted)
$localDb = Join-Path $PSScriptRoot '.artifacts\mariadb\data\my.ini'
if (Test-Path -LiteralPath $localDb -PathType Leaf) {
    $dbConfig = [System.Security.Cryptography.ProtectedData]::Protect(
        [IO.File]::ReadAllBytes($localDb), $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
    [IO.File]::WriteAllBytes((Join-Path $destination 'my.ini.dpapi'), $dbConfig)
}
& $python -I -B -X utf8 (Join-Path $PSScriptRoot 'backend\backup_state.py') $destination $DumpTool
if ($LASTEXITCODE -ne 0) { throw "Incomplete backup at $destination" }
if (-not [Linq.Enumerable]::SequenceEqual($secrets, [IO.File]::ReadAllBytes($envFile))) {
    throw 'Configuration changed during backup. Take another snapshot when idle.'
}
[IO.File]::Move((Join-Path $destination 'manifest.partial'), (Join-Path $destination 'verified.json'))
Write-Output "Recovery set saved to $destination"
