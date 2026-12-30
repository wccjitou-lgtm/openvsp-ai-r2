#requires -Version 5.1
<#
.SYNOPSIS
  重建 OpenVSP AI R2 系列的桌面和开始菜单快捷方式。
.DESCRIPTION
  当 vsp.exe 存在但快捷方式被删除/损坏时使用。
  如果 vsp.exe 不存在，通常说明安全软件隔离了旧版本；
  本脚本不会绕过或关闭安全软件，只会给出排查提示。
.PARAMETER InstallDir
  OpenVSP AI 安装目录；省略时自动探测常见位置（优先 R2.3）。
.PARAMETER NoDesktop
  不创建桌面快捷方式。
.PARAMETER NoStartMenu
  不创建开始菜单快捷方式。
#>
[CmdletBinding()]
param(
  [string]$InstallDir,
  [switch]$NoDesktop,
  [switch]$NoStartMenu
)

$ErrorActionPreference = "Stop"

function Find-InstallDir {
  $candidates = @()
  if ($InstallDir) { $candidates += $InstallDir }
  $candidates += @(
    (Join-Path $env:LOCALAPPDATA "Programs\OpenVSP AI R2.3"),
    "D:\Programs\OpenVSP AI R2.3",
    "C:\OpenVSP AI R2.3",
    (Join-Path $env:ProgramFiles "OpenVSP AI R2.3"),
    (Join-Path $env:LOCALAPPDATA "Programs\OpenVSP AI R2.2"),
    (Join-Path $env:LOCALAPPDATA "Programs\OpenVSP AI R2.1"),
    (Join-Path $env:LOCALAPPDATA "Programs\OpenVSP AI R2"),
    "D:\Programs\OpenVSP AI R2.2",
    "D:\Programs\OpenVSP AI R2",
    "C:\OpenVSP AI R2.2",
    "C:\OpenVSP AI R2",
    (Join-Path $env:ProgramFiles "OpenVSP AI R2.2"),
    (Join-Path $env:ProgramFiles "OpenVSP AI R2")
  )
  foreach ($dir in $candidates) {
    if ([string]::IsNullOrWhiteSpace($dir)) { continue }
    $exe = Join-Path $dir "vsp.exe"
    if (Test-Path -LiteralPath $exe -PathType Leaf) {
      return (Resolve-Path -LiteralPath $dir).Path
    }
  }
  return $null
}

$resolved = Find-InstallDir
if (-not $resolved) {
  Write-Host ""
  Write-Host "未找到可用的 vsp.exe。" -ForegroundColor Yellow
  Write-Host "若使用旧版本，可能被安全软件隔离；请更新至 R2.3。" -ForegroundColor Yellow
  Write-Host ""
  Write-Host "排查步骤：" -ForegroundColor Cyan
  Write-Host "  1. 打开 Windows 安全中心 -> 病毒和威胁防护 -> 保护历史记录"
  Write-Host "  2. 如发现旧版误报条目，按需还原或卸载旧版并安装 OpenVSP AI R2.3"
  Write-Host "  3. 确认 Test-Path '<安装目录>\vsp.exe' 返回 True，再运行本脚本"
  exit 2
}

$exe = Join-Path $resolved "vsp.exe"
$icon = Join-Path $resolved "vsp.ico"
if (-not (Test-Path -LiteralPath $icon)) { $icon = $exe }
$label = if ($resolved -match "R2\.[123]\b") { "OpenVSP AI $($Matches[0].ToUpperInvariant())" } else { "OpenVSP AI R2" }
Write-Host "安装目录：$resolved"
Write-Host "目标程序：$exe"

$shell = New-Object -ComObject WScript.Shell
function New-Shortcut([string]$LinkPath, [string]$Target, [string]$WorkDir, [string]$Description, [string]$IconPath) {
  $linkDir = Split-Path -Parent $LinkPath
  if (-not (Test-Path -LiteralPath $linkDir)) {
    New-Item -ItemType Directory -Path $linkDir -Force | Out-Null
  }
  $sc = $shell.CreateShortcut($LinkPath)
  $sc.TargetPath = $Target
  $sc.WorkingDirectory = $WorkDir
  $sc.Description = $Description
  $sc.IconLocation = "$IconPath,0"
  $sc.Save()
  Write-Host "已创建：$LinkPath" -ForegroundColor Green
}

if (-not $NoDesktop) {
  $desktop = [Environment]::GetFolderPath("Desktop")
  New-Shortcut (Join-Path $desktop "$label.lnk") $exe $resolved $label $icon
}

if (-not $NoStartMenu) {
  $programs = [Environment]::GetFolderPath("Programs")
  New-Shortcut (Join-Path $programs "$label\$label.lnk") $exe $resolved $label $icon
}

Write-Host ""
Write-Host "完成。" -ForegroundColor Cyan
