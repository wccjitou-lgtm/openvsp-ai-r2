param(
  [string]$MdbPath = "",
  [string]$OutFile = ""
)
$ErrorActionPreference = "Stop"
if (-not $MdbPath) {
  $candidates = @(
    "D:\ProfiliV2\InstLibraries\Profili.mdb",
    "C:\Program Files\ProfiliV2\InstLibraries\Profili.mdb",
    "C:\Program Files (x86)\ProfiliV2\InstLibraries\Profili.mdb"
  )
  $MdbPath = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $MdbPath -or -not (Test-Path $MdbPath)) { throw "Profili.mdb not found; pass -MdbPath" }
if (-not $OutFile) {
  $base = Join-Path $env:LOCALAPPDATA "OpenVSP-R2\airfoils"
  New-Item -ItemType Directory -Force -Path $base | Out-Null
  $OutFile = Join-Path $base "profili_library.json"
} else {
  New-Item -ItemType Directory -Force -Path (Split-Path $OutFile) | Out-Null
}
$connStr = "Driver={Microsoft Access Driver (*.mdb, *.accdb)};Dbq=$MdbPath;"
$conn = New-Object System.Data.Odbc.OdbcConnection($connStr)
$conn.Open()
# metadata
$meta = @{}
$cmd = $conn.CreateCommand(); $cmd.CommandText = "SELECT Id, Nome, MaxWidth, MaxCamber, MaxCamberSuCorda FROM Profili"
$r = $cmd.ExecuteReader()
while ($r.Read()) {
  $id = [int]$r.GetValue(0)
  $meta[$id] = [pscustomobject]@{
    Name = [string]$r.GetValue(1)
    Thickness = [double]$r.GetValue(2)
    Camber = [double]$r.GetValue(3)
    CamberPos = [double]$r.GetValue(4)
  }
}
$r.Close()
# coordinates
$coords = @{}
$cmd = $conn.CreateCommand(); $cmd.CommandText = "SELECT Fk_Id_Profilo, FlagSopraSotto, X, Y FROM Coordinate ORDER BY Fk_Id_Profilo, FlagSopraSotto, X"
$r = $cmd.ExecuteReader()
while ($r.Read()) {
  $id = [int]$r.GetValue(0); $flag = [int]$r.GetValue(1); $x = [double]$r.GetValue(2); $y = [double]$r.GetValue(3)
  if (-not $coords.ContainsKey($id)) { $coords[$id] = New-Object System.Collections.ArrayList }
  [void]$coords[$id].Add([pscustomobject]@{ Flag=$flag; X=$x; Y=$y })
}
$r.Close(); $conn.Close()
function Escape-JsonString([string]$s) {
  if ($null -eq $s) { return "" }
  $sb = New-Object System.Text.StringBuilder($s.Length + 4)
  foreach ($ch in $s.ToCharArray()) {
    switch ([int]$ch) {
      0x22 { [void]$sb.Append('\"') }
      0x5C { [void]$sb.Append('\\') }
      0x08 { [void]$sb.Append('\b') }
      0x0C { [void]$sb.Append('\f') }
      0x0A { [void]$sb.Append('\n') }
      0x0D { [void]$sb.Append('\r') }
      0x09 { [void]$sb.Append('\t') }
      default {
        if ([int]$ch -lt 0x20) {
          [void]$sb.Append(('\u{0:x4}' -f [int]$ch))
        } else {
          [void]$sb.Append($ch)
        }
      }
    }
  }
  return $sb.ToString()
}
$validAirfoils = New-Object System.Collections.ArrayList
foreach ($id in ($coords.Keys | Sort-Object)) {
  $m = $meta[$id]; if (-not $m) { continue }
  $upper = @($coords[$id] | Where-Object { $_.Flag -eq 0 } | Sort-Object X)
  $lower = @($coords[$id] | Where-Object { $_.Flag -eq 1 } | Sort-Object X)
  if ($upper.Count -lt 5 -or $lower.Count -lt 5) { continue }
  [void]$validAirfoils.Add([pscustomobject]@{ Id=$id; Meta=$m; Upper=$upper; Lower=$lower })
}
$out = [System.IO.StreamWriter]::new($OutFile, $false, [System.Text.UTF8Encoding]::new($false))
try {
  $mdbEsc = Escape-JsonString $MdbPath
  $out.Write('{"format":1,"source":"Profili 2.x local database","mdb":"' + $mdbEsc + '","count":' + $validAirfoils.Count + ',"airfoils":[')
  $first = $true
  foreach ($entry in $validAirfoils) {
    $id = $entry.Id; $m = $entry.Meta; $upper = $entry.Upper; $lower = $entry.Lower
    if (-not $first) { $out.Write(',') }; $first = $false
    $name = Escape-JsonString $m.Name
    $out.Write('{"id":' + $id + ',"name":"' + $name + '","thickness_pct":' + $m.Thickness.ToString('0.####',[Globalization.CultureInfo]::InvariantCulture) + ',"camber_pct":' + $m.Camber.ToString('0.####',[Globalization.CultureInfo]::InvariantCulture) + ',"camber_pos_pct":' + $m.CamberPos.ToString('0.####',[Globalization.CultureInfo]::InvariantCulture) + ',"upper":[')
    $ufirst = $true
    foreach ($p in $upper) { if (-not $ufirst) { $out.Write(',') }; $ufirst=$false; $out.Write('[' + ($p.X/100.0).ToString('0.#####',[Globalization.CultureInfo]::InvariantCulture) + ',' + ($p.Y/100.0).ToString('0.#####',[Globalization.CultureInfo]::InvariantCulture) + ']') }
    $out.Write('],"lower":[')
    $lfirst = $true
    foreach ($p in $lower) { if (-not $lfirst) { $out.Write(',') }; $lfirst=$false; $out.Write('[' + ($p.X/100.0).ToString('0.#####',[Globalization.CultureInfo]::InvariantCulture) + ',' + ($p.Y/100.0).ToString('0.#####',[Globalization.CultureInfo]::InvariantCulture) + ']') }
    $out.Write(']}')
  }
  $out.Write(']}')
} finally { $out.Close() }
Write-Host "Wrote $OutFile ($([math]::Round((Get-Item $OutFile).Length/1MB,2)) MB)"
