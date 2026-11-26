@echo off
setlocal
title RTimeline Setup
set "RTIMELINE_INSTALLER=%~f0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$source = Get-Content -LiteralPath $env:RTIMELINE_INSTALLER -Raw; & ([scriptblock]::Create($source.Substring($source.LastIndexOf('# POWERSHELL START') + 18)))"
if errorlevel 1 (
    echo.
    echo Download failed. Check the message above and try again.
    pause
    exit /b 1
)
pause
exit /b 0
# POWERSHELL START
$ErrorActionPreference = 'Stop'
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $headers = @{ 'User-Agent' = 'RTimeline-Windows-Setup'; Accept = 'application/vnd.github+json' }
    Write-Host 'Finding the newest RTimeline installer on GitHub...'
    $useGitHubCli = $false
    try {
        $releases = Invoke-RestMethod -Uri 'https://api.github.com/repos/Rachitdixit/RTimeline/releases?per_page=100' -Headers $headers
    } catch {
        if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
            Start-Process 'https://github.com/Rachitdixit/RTimeline/releases'
            throw 'This repository is private. Sign in on the release page and download the installer ZIP. Repository access is required.'
        }
        $response = gh api 'repos/Rachitdixit/RTimeline/releases?per_page=100'
        if ($LASTEXITCODE -ne 0) { throw 'Sign in with gh auth login using a GitHub account with RTimeline access.' }
        $releases = ($response -join [Environment]::NewLine) | ConvertFrom-Json
        $useGitHubCli = $true
    }
    $asset = $releases |
        Where-Object { -not $_.draft } |
        Sort-Object { [DateTimeOffset]$_.published_at } -Descending |
        ForEach-Object { $_.assets | Where-Object { $_.name -match '^(RTimeline|audio_timeline_intelligence)[-_].+\.zip$' } } |
        Select-Object -First 1
    if (-not $asset) { throw 'No RTimeline installer was found on GitHub Releases.' }
    $url = [uri]$asset.browser_download_url
    if ($url.Scheme -ne 'https' -or $url.Host -ne 'github.com' -or
        -not $url.AbsolutePath.StartsWith('/Rachitdixit/RTimeline/releases/download/')) {
        throw 'The release download URL is invalid.'
    }
    $folder = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'RTimeline Setup'
    $null = New-Item -ItemType Directory -Path $folder -Force
    $file = Join-Path $folder ([IO.Path]::GetFileName($asset.name))
    $temporary = Join-Path $folder ([guid]::NewGuid().ToString('N') + '.download')
    Write-Host ('Downloading ' + $asset.name + '...')
    try {
        if ($useGitHubCli) {
            $release = $releases | Where-Object { $_.assets.id -contains $asset.id } | Select-Object -First 1
            gh release download $release.tag_name --repo Rachitdixit/RTimeline --pattern $asset.name --output $temporary
            if ($LASTEXITCODE -ne 0) { throw 'GitHub could not download the installer.' }
        } else {
            Invoke-WebRequest -UseBasicParsing -Uri $url.AbsoluteUri -Headers $headers -OutFile $temporary
        }
        if ((Get-Item -LiteralPath $temporary).Length -ne $asset.size) {
            throw 'The download is incomplete. Run this file again.'
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [IO.Compression.ZipFile]::OpenRead($temporary)
        try {
            if (-not ($archive.Entries | Where-Object { $_.FullName -eq 'blender_manifest.toml' })) {
                throw 'The downloaded file is not a Blender extension installer.'
            }
        } finally { $archive.Dispose() }
        Move-Item -LiteralPath $temporary -Destination $file -Force
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
    $guide = @"
RTimeline is ready to install.

1. Open Blender.
2. Open Edit > Preferences > Get Extensions.
3. Open the top-right menu and choose Install from Disk.
4. Choose this file: $file
5. Restart Blender after updating.
6. In the 3D Viewport, press N and open RTimeline.
7. On the first run, click Set Up Audio Analysis and confirm the download.
8. Choose your audio, import your script, and click Analyze Narration.
9. Preview Markers, then Generate Markers.

Keep the downloaded ZIP as it is when installing.
The download can be a prerelease. Check its release notes before production use.
Release notes: https://github.com/Rachitdixit/RTimeline/releases
"@
    $guidePath = Join-Path $folder 'START HERE.txt'
    Set-Content -LiteralPath $guidePath -Value $guide -Encoding UTF8
    Write-Host $guide
    Start-Process explorer.exe -ArgumentList ('/select,"' + $file + '"')
    Start-Process notepad.exe -ArgumentList ('"' + $guidePath + '"')
} catch {
    Write-Host ('Setup failed: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
