# Desinstallation de NOOR V4 : deux modes, tes donnees sont gardees par defaut.
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $env:LOCALAPPDATA 'NOOR\venv'
$VPy  = Join-Path $Venv 'Scripts\python.exe'
$Data = Join-Path $env:APPDATA 'NOOR'

Write-Host "Desinstallation de NOOR V4" -ForegroundColor Magenta
Write-Host "  1) Desinstaller en GARDANT mes donnees (conversations, reglages, cle API)  [par defaut]"
Write-Host "  2) TOUT supprimer (application + donnees + cle API)"
$choice = Read-Host "Ton choix (1 ou 2)"
$wipe = $false
if ($choice -eq '2') {
    $confirm = Read-Host "Tape SUPPRIMER pour confirmer la suppression definitive de tes donnees"
    if ($confirm -ceq 'SUPPRIMER') { $wipe = $true } else { Write-Host "Confirmation incorrecte : tes donnees seront gardees." -ForegroundColor Yellow }
}

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like '*noor_launcher*' -or $_.CommandLine -like '*-m noor*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

if ($wipe -and (Test-Path $VPy)) {
    & $VPy -c "import keyring; keyring.delete_password('NOOR_V4','openai_api_key')" 2>$null
}
Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'NOOR' -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'NOOR.lnk') -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'NOOR.lnk') -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force (Join-Path $env:LOCALAPPDATA 'NOOR') -ErrorAction SilentlyContinue

if ($wipe) {
    Remove-Item -Recurse -Force $Data -ErrorAction SilentlyContinue
    Write-Host "NOOR et toutes ses donnees ont ete supprimes." -ForegroundColor Green
} else {
    Write-Host "NOOR est desinstalle. Tes donnees restent dans $Data (reprises a la reinstallation)." -ForegroundColor Green
}
Write-Host "Le dossier du code ($Root) peut etre supprime a la main si tu le souhaites."
Read-Host "Appuie sur Entree pour fermer"
