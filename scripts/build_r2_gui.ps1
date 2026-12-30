# Rebuild the local GUI overlay against a completed VS 2022 x64 Release build.
[CmdletBinding()]
param(
    [string]$Source = 'D:\Zcoding\OpenVSP-3.51.3-win64\work\OpenVSP-3.51.3-src'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$overlay = Join-Path $root 'patches\source-changes\src'
$build = Join-Path $Source 'build\vsp\src'
$out = (New-Item -ItemType Directory -Force -Path (Join-Path $root 'work\v3.1-build')).FullName
if (-not $env:VCToolsInstallDir) {
    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    $vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (!$vs) { throw 'VS 2022 C++ Build Tools required' }
    Import-Module "$vs\Common7\Tools\Microsoft.VisualStudio.DevShell.dll"
    Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64'
}

function Invoke-Tool([string]$Tool, [string]$Arguments, [string]$Directory) {
    $info = [Diagnostics.ProcessStartInfo]::new((Get-Command $Tool -CommandType Application).Source, $Arguments)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.WorkingDirectory = $Directory
    $proc = [Diagnostics.Process]::Start($info)
    $proc.WaitForExit()
    if ($proc.ExitCode) { throw "$Tool failed: $($proc.ExitCode)" }
}

# Reuse the exact include paths, ABI flags and library order of the base build.
$cl = Get-Content "$build\gui_and_draw\gui_and_draw.dir\Release\*.tlog\CL.command.1.tlog" -Encoding Unicode
$objects = foreach ($name in 'AIDesignWindow', 'AIForwardPanels', 'MainVSPScreen') {
    $record = $cl | Select-String -Pattern "^\^.*\\$name\.CPP$" | Select-Object -First 1
    if (!$record) { throw "Missing Release compile record for $name" }
    $original = $record.Line.Substring(1)
    $flags = $cl[$record.LineNumber]
    if (!$flags.EndsWith($original, [StringComparison]::OrdinalIgnoreCase)) { throw "Unexpected input for $name" }
    $flags = $flags.Substring(0, $flags.Length - $original.Length) -replace '/F[od]"[^"]+"',''
    $obj = Join-Path $out "$name.obj"
    Write-Host "Compiling $name.cpp"
    Invoke-Tool 'cl.exe' "$flags /Fo`"$obj`" /Fd`"$out\$name.pdb`" `"$overlay\gui_and_draw\$name.cpp`"" $out
    "`"$obj`""
}
Invoke-Tool 'rc.exe' "/nologo /fo `"$out\vsp.res`" `"$overlay\vsp\vsp.rc`"" $out
$link = (Get-Content "$build\vsp\vsp.dir\Release\*.tlog\link.command.1.tlog" -Encoding Unicode | Select-Object -Skip 1) -join ' '
if ($link -notmatch 'VSP\.DIR\\RELEASE\\VSP\.RES' -or $link -notmatch 'GUI_AND_DRAW\.LIB') {
    throw 'Unexpected base link inputs'
}
$link = $link -replace '/(OUT|PDB|IMPLIB):"[^"]+"','' -replace 'VSP\.DIR\\RELEASE\\VSP\.RES',''
$outputs = "/OUT:`"$out\vsp.exe`" /PDB:`"$out\vsp.pdb`" /IMPLIB:`"$out\vsp.lib`""
Invoke-Tool 'link.exe' "$($objects -join ' ') `"$out\vsp.res`" $link $outputs" "$build\vsp"
$exe = Get-Item -LiteralPath "$out\vsp.exe"
if ($exe.VersionInfo.ProductVersion -ne 'V3.1' -or $exe.VersionInfo.ProductName -ne 'OpenVSP AI V3.1') { throw "Unexpected version info: $($exe.VersionInfo.ProductName) $($exe.VersionInfo.ProductVersion)" }
Write-Host "Built $($exe.FullName) $($exe.VersionInfo.ProductName) $($exe.VersionInfo.ProductVersion) ($($exe.VersionInfo.FileVersion))"
