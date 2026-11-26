param([string]$BlenderPath)
$ErrorActionPreference = 'Stop'
try {
    $package = Join-Path $PSScriptRoot 'RTimeline.zip'
    $bootstrap = Join-Path $PSScriptRoot 'install_rtimeline.py'
    if (-not (Test-Path -LiteralPath $package) -or -not (Test-Path -LiteralPath $bootstrap)) {
        throw 'Extract the complete RTimeline setup ZIP before running Install-RTimeline.bat.'
    }
    if (-not $BlenderPath) {
        $candidates = @()
        $command = Get-Command blender.exe -ErrorAction SilentlyContinue
        if ($command) { $candidates += $command.Source }
        $association = Get-ItemProperty 'Registry::HKEY_CLASSES_ROOTlendfileshellopencommand' -ErrorAction SilentlyContinue
        if ($association -and $association.'(default)' -match '^"([^"]+blender.exe)"') {
            $candidates += $Matches[1]
        }
        $roots = @("$env:ProgramFilesBlender Foundation", "$env:LOCALAPPDATAProgramsBlender Foundation")
        foreach ($drive in Get-PSDrive -PSProvider FileSystem) {
            $roots += Join-Path $drive.Root 'Blender-app-managerstable'
        }
        foreach ($root in $roots) {
            if (Test-Path -LiteralPath $root) {
                $candidates += Get-ChildItem -LiteralPath $root -Directory |
                    ForEach-Object { Join-Path $_.FullName 'blender.exe' } |
                    Where-Object { Test-Path -LiteralPath $_ }
            }
        }
        $supported = foreach ($candidate in ($candidates | Select-Object -Unique)) {
            $versionText = & $candidate --version 2>$null | Select-Object -First 1
            if ($versionText -match '^Blender (d+.d+.d+)') {
                $version = [version]$Matches[1]
                if ($version -ge [version]'4.5.0' -and $version -lt [version]'5.4.0') {
                    [pscustomobject]@{ Path = $candidate; Version = $version }
                }
            }
        }
        $chosen = $supported | Sort-Object Version -Descending | Select-Object -First 1
        if ($chosen) { $BlenderPath = $chosen.Path }
    }
    if (-not $BlenderPath) {
        Write-Host 'Choose blender.exe from your Blender installation folder.'
        Add-Type -AssemblyName System.Windows.Forms
        $picker = New-Object System.Windows.Forms.OpenFileDialog
        $picker.Filter = 'Blender executable (blender.exe)|blender.exe'
        if ($picker.ShowDialog() -ne 'OK') { throw 'Blender selection was cancelled.' }
        $BlenderPath = $picker.FileName
    }
    if (-not (Test-Path -LiteralPath $BlenderPath)) { throw 'Blender executable was not found.' }
    while (Get-Process blender -ErrorAction SilentlyContinue) {
        Write-Host 'Save your work and close Blender. Setup will continue automatically.'
        Start-Sleep -Seconds 3
    }
    $logFolder = Join-Path $env:LOCALAPPDATA 'ATIinstaller'
    $null = New-Item -ItemType Directory -Path $logFolder -Force
    $log = Join-Path $logFolder ('setup-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    Write-Host "Installing with $BlenderPath"
    Write-Host 'Installing the bundled audio runtime and speech model. Please keep this window open.'
    & $BlenderPath --background --disable-autoexec --online-mode --python-exit-code 1 --python $bootstrap -- $package 2>&1 |
        Tee-Object -FilePath $log
    if ($LASTEXITCODE -ne 0) { throw "Installation failed. Details are saved in $log" }
    Write-Host "Setup complete. Log saved in $log"
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
