<#
.SYNOPSIS
  One-command Windows x64 release builder for Moltskin (.exe launcher, portable .zip, and Inno Setup .exe).

.EXAMPLE
  .\release\windows\build_release.ps1 `
      -RuntimeDir C:\chromium-baseline\src\out\Moltskin `
      -PythonDir C:\portable-python-3.12
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$RuntimeDir,

    [Parameter(Mandatory = $true)]
    [string]$PythonDir,

    [string]$Version = "",
    [string]$OutputRoot = "",
    [string]$IconPath = "",
    [string]$ExtensionBundleDir = "",
    [switch]$SkipInstaller,

    # Optional Authenticode signing (none | azure | pfx | thumbprint)
    [ValidateSet("none", "azure", "pfx", "thumbprint")]
    [string]$SigningMode = "none",
    [string]$AzureDlibPath = "",
    [string]$AzureMetadataJson = "",
    [string]$PfxPath = "",
    [string]$PfxPassword = "",
    [string]$CertThumbprint = "",
    [string]$TimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"

function Invoke-MoltskinSign {
    param([Parameter(Mandatory = $true)][string]$FilePath)
    if ($SigningMode -eq "none") { return }
    $signtool = Get-Command "signtool.exe" -ErrorAction SilentlyContinue
    if (-not $signtool) {
        throw "signtool.exe not found in PATH (install Windows 10/11 SDK or run from VS Developer PowerShell)"
    }
    Write-Host "    Signing $(Split-Path -Leaf $FilePath) (mode=$SigningMode)..." -ForegroundColor Yellow
    if ($SigningMode -eq "azure") {
        if (-not (Test-Path $AzureDlibPath) -or -not (Test-Path $AzureMetadataJson)) {
            throw "Azure Trusted Signing requires valid -AzureDlibPath and -AzureMetadataJson"
        }
        $ts = if ($TimestampUrl -eq "http://timestamp.digicert.com") { "http://timestamp.acs.microsoft.com" } else { $TimestampUrl }
        & $signtool.Source sign /v /debug /fd SHA256 /tr $ts /td SHA256 /dlib $AzureDlibPath /dmdf $AzureMetadataJson $FilePath
    } elseif ($SigningMode -eq "pfx") {
        if (-not (Test-Path $PfxPath)) { throw "PFX file not found: $PfxPath" }
        $pass = if ($PfxPassword) { $PfxPassword } else { $env:MOLTSKIN_PFX_PASSWORD }
        & $signtool.Source sign /v /fd SHA256 /tr $TimestampUrl /td SHA256 /f $PfxPath /p $pass $FilePath
    } elseif ($SigningMode -eq "thumbprint") {
        if (-not $CertThumbprint) { throw "-CertThumbprint is required for thumbprint signing mode" }
        & $signtool.Source sign /v /fd SHA256 /tr $TimestampUrl /td SHA256 /sha1 $CertThumbprint $FilePath
    }
    if ($LASTEXITCODE -ne 0) { throw "signtool failed for $FilePath (exit=$LASTEXITCODE)" }
    $sig = Get-AuthenticodeSignature -FilePath $FilePath
    if ($sig.Status -ne "Valid") {
        throw "Authenticode verification failed for ${FilePath}: $($sig.Status) ($($sig.StatusMessage))"
    }
    Write-Host "    Verified Authenticode signature: $($sig.SignerCertificate.Subject)" -ForegroundColor Green
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$WinDir = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($Version)) {
    $InitFile = Join-Path $RepoRoot "moltskin\__init__.py"
    if (Test-Path $InitFile) {
        $VersionLine = Select-String -Path $InitFile -Pattern '^__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($VersionLine) { $Version = $VersionLine.Matches[0].Groups[1].Value }
    }
}
if ([string]::IsNullOrWhiteSpace($Version)) {
    throw "Unable to determine Moltskin app version from moltskin\__init__.py; pass -Version explicitly."
}
if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $OutputRoot = Join-Path $RepoRoot "dist"
}
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null

$PythonExe = Join-Path $PythonDir "python.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Portable Python not found: $PythonExe"
}
$DepsCheck = & $PythonExe -c "import fastapi, uvicorn, httpx, cryptography, maxminddb, platformdirs, psutil, PIL, mcp, tzdata; print('ok')" 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Portable Python is missing Moltskin runtime dependencies. Install them first: `"$PythonExe`" -m pip install -r requirements.txt`n$DepsCheck"
}

Write-Host "==> [1/5] Compiling Moltskin.exe launcher with icon & HiDPI manifest..." -ForegroundColor Cyan
$BuildTmp = Join-Path $OutputRoot "_launcher_build"
New-Item -ItemType Directory -Force -Path $BuildTmp | Out-Null
$ResFile = Join-Path $BuildTmp "launcher.res"
$LauncherExe = Join-Path $BuildTmp "Moltskin.exe"

if ([string]::IsNullOrWhiteSpace($ExtensionBundleDir) -and $env:MOLTSKIN_EXTENSION_BUNDLE_DIR) {
    $ExtensionBundleDir = $env:MOLTSKIN_EXTENSION_BUNDLE_DIR
}
if ([string]::IsNullOrWhiteSpace($IconPath) -and $env:MOLTSKIN_WINDOWS_ICO) {
    $IconPath = $env:MOLTSKIN_WINDOWS_ICO
}
if ([string]::IsNullOrWhiteSpace($IconPath) -and -not [string]::IsNullOrWhiteSpace($ExtensionBundleDir)) {
    $ProIco = Join-Path $ExtensionBundleDir "assets\moltskin-pro.ico"
    if (Test-Path $ProIco) { $IconPath = $ProIco }
}

Push-Location $WinDir
try {
    $RcArgs = @("/nologo", "/fo", $ResFile)
    if (-not [string]::IsNullOrWhiteSpace($IconPath) -and (Test-Path $IconPath)) {
        $ResolvedIco = (Resolve-Path $IconPath).Path.Replace('\', '\\')
        $RcArgs += "/DMOLTSKIN_ICON_FILE=`"$ResolvedIco`""
    }
    $RcArgs += "launcher.rc"
    & rc.exe @RcArgs
    if ($LASTEXITCODE -ne 0) { throw "rc.exe failed (run from a VS 2022 x64 Developer PowerShell)" }

    & cl.exe /nologo /O2 /EHsc /MT /DUNICODE /D_UNICODE /Fo"$BuildTmp\" "launcher.cpp" $ResFile /Fe:$LauncherExe /link /SUBSYSTEM:WINDOWS user32.lib
    if ($LASTEXITCODE -ne 0) { throw "cl.exe failed (run from a VS 2022 x64 Developer PowerShell)" }
    Invoke-MoltskinSign -FilePath $LauncherExe
} finally {
    Pop-Location
}

Write-Host "==> [2/5] Assembling portable Windows bundle..." -ForegroundColor Cyan
$BundleDir = Join-Path $OutputRoot "Moltskin-$Version-Windows-x64"
Push-Location $RepoRoot
try {
    & python "chromium\windows_bundle.py" $RuntimeDir `
        --version $Version `
        --output $BundleDir `
        --python $PythonDir `
        --launcher $LauncherExe
    if ($LASTEXITCODE -ne 0) { throw "windows_bundle.py failed" }
    & python "scripts\verify_panel_assets.py" (Join-Path $BundleDir "web")
    if ($LASTEXITCODE -ne 0) { throw "Panel asset verification failed" }
    $PluginsRoot = Join-Path $RepoRoot "moltskin\plugins"
    if (Test-Path $PluginsRoot) {
        Get-ChildItem -Path $PluginsRoot -Directory | ForEach-Object {
            $PluginWeb = Join-Path $_.FullName "web"
            if (Test-Path $PluginWeb) {
                $StagedPluginWeb = Join-Path $BundleDir "moltskin\plugins\$($_.Name)\web"
                & python "scripts\verify_panel_assets.py" $StagedPluginWeb --source $PluginWeb
                if ($LASTEXITCODE -ne 0) { throw "Plugin asset verification failed: $($_.Name)" }
            }
        }
    }
    if (-not (Test-Path (Join-Path $BundleDir "skills\moltskin-browser\SKILL.md"))) {
        throw "Skill assets are missing from the bundle"
    }
    if (-not [string]::IsNullOrWhiteSpace($ExtensionBundleDir) -and (Test-Path $ExtensionBundleDir)) {
        $ExtDest = Join-Path $BundleDir "extensions"
        New-Item -ItemType Directory -Force -Path $ExtDest | Out-Null
        Copy-Item -Recurse -Force (Join-Path $ExtensionBundleDir "*") $ExtDest
    }
    if (-not [string]::IsNullOrWhiteSpace($IconPath) -and (Test-Path $IconPath)) {
        Copy-Item -Force $IconPath (Join-Path $BundleDir "moltskin.ico")
    }
} finally {
    Pop-Location
}

Write-Host "==> [3/5] Compressing portable ZIP archive..." -ForegroundColor Cyan
$ZipPath = Join-Path $OutputRoot "Moltskin-$Version-Windows-x64.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $BundleDir -DestinationPath $ZipPath -CompressionLevel Optimal

$Artifacts = @($ZipPath)

if (-not $SkipInstaller) {
    $IsccCandidates = @(
        (Get-Command "ISCC.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }

    if ($IsccCandidates.Count -gt 0) {
        Write-Host "==> [4/5] Building Moltskin-$Version-Setup-x64.exe via Inno Setup..." -ForegroundColor Cyan
        $Iscc = @($IsccCandidates)[0]
        & $Iscc "/DAppVersion=$Version" "/DBundleDir=$BundleDir" "/DOutputDir=$OutputRoot" (Join-Path $WinDir "MoltskinSetup.iss")
        if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed" }
        $SetupExe = Join-Path $OutputRoot "Moltskin-$Version-Setup-x64.exe"
        if (Test-Path $SetupExe) {
            Invoke-MoltskinSign -FilePath $SetupExe
            $Artifacts += $SetupExe
        }
    } else {
        Write-Warning "[4/5] Inno Setup 6 (ISCC.exe) not found; skipping Setup.exe. Install Inno Setup 6 to build the installer."
    }
}

Write-Host "==> [5/5] Writing SHA256SUMS.txt..." -ForegroundColor Cyan
$SumsPath = Join-Path $OutputRoot "SHA256SUMS.txt"
$Lines = foreach ($file in $Artifacts) {
    $hash = (Get-FileHash -Algorithm SHA256 -Path $file).Hash.ToLowerInvariant()
    "$hash  $(Split-Path -Leaf $file)"
}
Set-Content -Path $SumsPath -Value $Lines -Encoding Ascii

Write-Host "`nDone! Windows release artifacts:" -ForegroundColor Green
$Lines | ForEach-Object { Write-Host "  $_" }
