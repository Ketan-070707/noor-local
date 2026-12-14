# Installation de NOOR V4
# - cree un environnement Python ISOLE dans %LOCALAPPDATA%\NOOR\venv (ton Python d'etudes n'est pas modifie)
# - ne touche jamais a tes donnees (%APPDATA%\NOOR) ni a ta cle API
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $env:LOCALAPPDATA 'NOOR\venv'
$VPy  = Join-Path $Venv 'Scripts\python.exe'
$VPyw = Join-Path $Venv 'Scripts\pythonw.exe'
$Log  = Join-Path $Root 'install_log.txt'
Start-Transcript -Path $Log -Force | Out-Null

function Step($t) { Write-Host "`n==> $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "    OK  $t" -ForegroundColor Green }
function Warn($t) { Write-Host "    !!  $t" -ForegroundColor Yellow }

Write-Host "==============================================" -ForegroundColor Magenta
Write-Host "            Installation de NOOR V4" -ForegroundColor Magenta
Write-Host "==============================================" -ForegroundColor Magenta

try {
    Step "1/7 Verification du systeme"
    $build = [Environment]::OSVersion.Version.Build
    if ($build -ge 22000) { Ok "Windows 11 (build $build)" } else { Warn "Windows 10 detecte (build $build) : NOOR devrait marcher mais n'est teste que sur Windows 11." }
    $ramGo = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
    $cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
    Ok "$cpu, $ramGo Go de RAM"
    $free = [math]::Round((Get-PSDrive -Name ($env:LOCALAPPDATA.Substring(0,1))).Free / 1GB, 1)
    if ($free -lt 1.5) { throw "Il faut au moins 1,5 Go d'espace libre (disponible : $free Go)." }
    Ok "$free Go libres"

    Step "2/7 Recherche de Python (sans le modifier)"
    $BasePy = $null
    foreach ($pyArgs in @('-3.13', '-3.12', '-3')) {
        try {
            $exe = & py $pyArgs -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { $BasePy = $exe.Trim(); break }
        } catch { }
    }
    if (-not $BasePy) {
        try { $exe = & python -c "import sys; print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0) { $BasePy = $exe.Trim() } } catch { }
    }
    if (-not $BasePy) { throw "Python introuvable. Installe Python 3.12 ou 3.13 depuis python.org (case 'py launcher' cochee)." }
    $ver = & $BasePy -c "import sys; print('%d.%d' % sys.version_info[:2])"
    if ([version]$ver -lt [version]'3.10') { throw "Python $ver est trop ancien (3.10 minimum)." }
    Ok "Python $ver : $BasePy"

    Step "3/7 Anciennes versions et donnees"
    $Data = Join-Path $env:APPDATA 'NOOR'
    if (Test-Path (Join-Path $Data 'noor.db')) { Ok "Donnees existantes trouvees dans $Data : elles sont conservees." } else { Ok "Premiere installation." }

    $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -like '*noor_launcher*' }
    if ($running) {
        $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1
        Ok "Noor etait ouvert : ferme pour la mise a jour (tes conversations sont sauvegardees)"
    }

    Step "4/7 Environnement isole"
    if (-not (Test-Path $VPy)) {
        & $BasePy -m venv $Venv
        if ($LASTEXITCODE -ne 0) { throw "Creation de l'environnement impossible." }
        Ok "Cree dans $Venv"
    } else { Ok "Deja present, reutilise" }

    Step "5/7 Installation des dependances (quelques minutes la premiere fois)"
    & $VPy -m pip install --upgrade pip --disable-pip-version-check --quiet
    & $VPy -m pip install -r (Join-Path $Root 'requirements.txt') --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw "L'installation des dependances a echoue (connexion Internet ?)." }
    Ok "Dependances installees"
    # option « Hey Noor » : facultative, son echec ne bloque pas l'installation
    $ErrorActionPreference = 'Continue'
    & $VPy -m pip install "vosk>=0.3.45,<0.4" --disable-pip-version-check
    if ($LASTEXITCODE -eq 0) { Ok "Option Hey Noor prete" } else { Write-Host "    ATTENTION : option Hey Noor indisponible (le reste de Noor fonctionne)" }
    # option « pochette Spotify dans la pilule » : facultative aussi
    & $VPy -m pip install "winrt-runtime>=2.2,<4" "winrt-Windows.Foundation>=2.2,<4" "winrt-Windows.Foundation.Collections>=2.2,<4" "winrt-Windows.Media.Control>=2.2,<4" "winrt-Windows.Storage.Streams>=2.2,<4" --disable-pip-version-check
    if ($LASTEXITCODE -eq 0) { Ok "Option pochette Spotify prete" } else { Write-Host "    ATTENTION : pochettes Spotify indisponibles (la musique s'affiche quand meme)" }
    $ErrorActionPreference = 'Stop'

    Step "6/7 Verification"
    Push-Location $Root
    $ErrorActionPreference = 'Continue'
    & $VPy (Join-Path $Root 'tests\run_all.py')
    $testCode = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($testCode -ne 0) { Pop-Location; throw "Les tests automatiques ont echoue (voir ci-dessus)." }
    Ok "Tests automatiques reussis"
    & $VPy -m noor.doctor
    $doctor = $LASTEXITCODE
    Pop-Location
    if ($doctor -ne 0) { throw "Le diagnostic a trouve un probleme bloquant (voir ci-dessus)." }

    Step "7/7 Raccourcis"
    $shell = New-Object -ComObject WScript.Shell
    $targets = @(
        (Join-Path ([Environment]::GetFolderPath('Desktop')) 'NOOR.lnk'),
        (Join-Path ([Environment]::GetFolderPath('Programs')) 'NOOR.lnk')
    )
    foreach ($t in $targets) {
        $s = $shell.CreateShortcut($t)
        $s.TargetPath = $VPyw
        $s.Arguments = '"' + (Join-Path $Root 'noor_launcher.pyw') + '"'
        $s.WorkingDirectory = $Root
        $s.IconLocation = (Join-Path $Root 'assets\noor.ico')
        $s.Description = 'NOOR - assistant IA'
        $s.Save()
    }
    Ok "Bureau et menu Demarrer"

    Write-Host "`nInstallation terminee. Lancement de NOOR..." -ForegroundColor Green
    Write-Host "Raccourci : Ctrl+Alt+N   |   Stop : Ctrl+Alt+Q" -ForegroundColor Green
    Start-Process -FilePath $VPyw -ArgumentList ('"' + (Join-Path $Root 'noor_launcher.pyw') + '"') -WorkingDirectory $Root
    Stop-Transcript | Out-Null
    Start-Sleep -Seconds 3
}
catch {
    Write-Host "`nECHEC : $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Le rapport complet est dans : $Log" -ForegroundColor Yellow
    Write-Host "Tes donnees et ta cle API n'ont pas ete touchees." -ForegroundColor Yellow
    Stop-Transcript | Out-Null
    Read-Host "Appuie sur Entree pour fermer"
    exit 1
}
