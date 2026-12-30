# Build the Windows installer with Inno Setup 6.
param(
    [string]$PayloadDir = ""
)
$ErrorActionPreference = "Stop"
$Iscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $Iscc)) {
    $Iscc = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
}
if (-not (Test-Path $Iscc)) { throw "ISCC.exe not found; install Inno Setup 6" }
$iss = Join-Path $PSScriptRoot "OpenVSP-AI-R2.iss"
if ($PayloadDir) {
    & $Iscc "/DPayloadDir=$PayloadDir" $iss
} else {
    & $Iscc $iss
}
if ($LASTEXITCODE -ne 0) { throw "ISCC failed: $LASTEXITCODE" }
$name = "OpenVSP-AI-V3.1-Setup.exe"
$setup = Get-Item -LiteralPath (Join-Path $PSScriptRoot "..\dist\installer\$name")
$hash = (Get-FileHash -LiteralPath $setup.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $name" | Set-Content -LiteralPath ($setup.FullName + ".sha256") -Encoding ascii
Write-Host "Built $name SHA256=$hash"
