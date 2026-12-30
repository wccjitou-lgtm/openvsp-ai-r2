# Windows Defender 拦截 vsp.exe 导致桌面快捷方式失效

## 现象

安装时勾选“创建桌面快捷方式”，但双击桌面图标提示：

> 该快捷方式所指向的项目“vsp.exe”已经更改或移动，因此该快捷方式无法正常工作。

菜单里的快捷方式同样可能失效。

## 根因：不是快捷方式路径写错

安装脚本中的快捷方式定义是正确的：

```ini
Name: "{autodesktop}\OpenVSP AI R2"; Filename: "{app}\vsp.exe"; WorkingDir: "{app}"
```

真正的问题是 **Windows Defender 在安装/运行时把 `vsp.exe` 隔离了**，快捷方式的目标文件被删除，所以 Windows 报“目标已更改或移动”。

本机复现证据：

- Defender 保护历史中出现：
  - 名称：`Behavior:Win32/CommandAndControl.A!ml`
  - ThreatID：`2147739630`
  - 时间：2026-11-04 12:21 与 13:15
- 被处理资源包括：
  - `D:\Programs\OpenVSP AI R2\vsp.exe`
  - 桌面/开始菜单的 `OpenVSP AI R2.lnk`
  - 该版本的卸载注册表项
- 安装目录仍存在，但 `vsp.exe` 已消失；卸载项也随之消失。

这属于**基于行为的机器学习判定**。OpenVSP AI R2 包含网络模型调用、Python 子进程、MCP 本地服务和未签名二进制，容易被行为规则误判；但**是否误报必须用哈希和官方来源复核，不能直接关闭杀毒软件**。

## 立即修复（推荐顺序）

### 1. 先恢复被隔离的 vsp.exe

打开：

`Windows 安全中心 → 病毒和威胁防护 → 保护历史记录`

找到 `Behavior:Win32/CommandAndControl.A!ml`（ThreatID 2147739630）：

- 若提供“还原/允许在设备上” → 选择还原或允许；
- 如果没有还原按钮，继续第 2 步。

### 2. 添加安装目录排除项

仅在你确认安装包来源和 SHA-256 后操作：

`Windows 安全中心 → 病毒和威胁防护 → 管理设置 → 排除项 → 添加或删除排除项 → 添加文件夹`

排除实际安装目录，例如：

```text
D:\Programs\OpenVSP AI R2
```

或使用**管理员 PowerShell**：

```powershell
Add-MpPreference -ExclusionPath "D:\Programs\OpenVSP AI R2"
```

### 3. 重新安装并确认文件存在

重新运行安装程序；安装完成后确认：

```powershell
$app = "D:\Programs\OpenVSP AI R2"
Test-Path "$app\vsp.exe"
Get-Item "$app\vsp.exe" | Select-Object FullName, Length
```

只有 `Test-Path` 返回 `True`，快捷方式才可能正常启动。

### 4. 重建快捷方式

如果快捷方式已被 Defender 删除：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\repair_shortcuts.ps1 -InstallDir "D:\Programs\OpenVSP AI R2"
```

也可以手动：右键 `vsp.exe` → 发送到 → 桌面快捷方式。

## 长期处理

1. 将 `vsp.exe`、安装程序和 SHA-256 提交微软误报：
   `https://www.microsoft.com/en-us/wdsi/filesubmission`
2. 对安装程序和 `vsp.exe` 做代码签名（EV/OV 证书），可显著降低行为误报。
3. 在发布页同时给出：
   - 文件名
   - SHA-256
   - 版本号
   - VirusTotal 链接
4. **不要**为了安装长期关闭实时保护；优先“确认哈希 + 添加单目录排除 + 提交误报”。

## 如果文件反复被删除

说明排除项没有生效，或设备被组织策略管理。此时应联系管理员下发白名单，而不是反复重装。

## 注意

- 该问题只影响被隔离的安装目录和快捷方式，不影响已保存的 `.vsp3` 文件；
- 不要从非官方来源重新下载 `vsp.exe`；
- 若哈希与发布页不一致，应停止使用并重新获取安装包。
