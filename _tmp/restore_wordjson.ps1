$ErrorActionPreference = 'Stop'

$repo = 'd:\CODE\Python\test-data-backup'
Set-Location $repo

$listFile   = Join-Path $repo '_tmp\wordjson_deleted.txt'
$targetRoot = Join-Path $repo 'py\other\json\wordJson_recovered'
$tmpBlob    = Join-Path $repo '_tmp\restore_tmp.bin'

$deleted = Get-Content $listFile | Where-Object { $_.Trim() -ne '' }
$ok = 0
$fail = New-Object System.Collections.Generic.List[string]

foreach ($f in $deleted) {
    $commit = (git log --all -1 --format=%H -- "$f")
    if (-not $commit) { $fail.Add("$f  -> no commit found"); continue }

    $spec = $commit + '^:' + $f
    $blob = (git rev-parse $spec 2>$null)
    if (-not $blob) { $fail.Add("$f  -> not in parent commit"); continue }

    $rel  = $f -replace '^py/other/json/wordJson/', ''
    $dest = Join-Path $targetRoot ($rel -replace '/', '\')
    $dir  = Split-Path $dest -Parent
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }

    cmd /c "git cat-file blob $blob > $tmpBlob"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmpBlob)) { $fail.Add("$f  -> export failed"); continue }

    Move-Item -Path $tmpBlob -Destination $dest -Force
    $ok++
}

Write-Output "RESTORED: $ok / $($deleted.Count)"
if ($fail.Count -gt 0) {
    Write-Output "FAILED $($fail.Count):"
    $fail | ForEach-Object { Write-Output "  $_" }
}
