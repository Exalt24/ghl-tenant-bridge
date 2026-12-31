# Exports every table of an Access file to UTF-8 CSV, and each saved query's rows beside them, so the
# migration can check its own findings against what Access itself answers.
# DAO 3.6 is 32-bit only:
#   C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe -ExecutionPolicy Bypass -File export_mdb.ps1
param(
    [string]$Database = (Join-Path $PSScriptRoot "sample_legacy.mdb"),
    [string]$OutDir = (Join-Path $PSScriptRoot "export")
)

$ErrorActionPreference = "Stop"
if ([Environment]::Is64BitProcess) { throw "Run this with the 32-bit PowerShell (SysWOW64): DAO 3.6 has no 64-bit build." }
New-Item -ItemType Directory -Force $OutDir | Out-Null

$engine = New-Object -ComObject DAO.DBEngine.36
$db = $engine.OpenDatabase($Database, $false, $true)   # shared, read only: the source file is never written

function Export-Source([string]$Name) {
    $records = $db.OpenRecordset($Name)
    $names = @(for ($i = 0; $i -lt $records.Fields.Count; $i++) { $records.Fields.Item($i).Name })
    $lines = @(($names | ForEach-Object { '"' + $_ + '"' }) -join ",")
    while (-not $records.EOF) {
        $cells = foreach ($n in $names) {
            $value = $records.Fields.Item($n).Value
            if ($null -eq $value -or $value -is [DBNull]) { '' }
            elseif ($value -is [datetime]) { '"' + $value.ToString("yyyy-MM-dd") + '"' }
            else { '"' + ([string]$value).Replace('"', '""') + '"' }
        }
        $lines += ($cells -join ",")
        $records.MoveNext()
    }
    $records.Close()
    [IO.File]::WriteAllText((Join-Path $OutDir "$Name.csv"), (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
    "$Name`: $($lines.Count - 1) rows"
}

try {
    foreach ($table in $db.TableDefs) {
        if ($table.Name -notlike "MSys*") { Export-Source $table.Name }
    }
    foreach ($query in $db.QueryDefs) {
        if ($query.Name -notlike "~*") { Export-Source $query.Name }
    }
}
finally {
    $db.Close()
}
