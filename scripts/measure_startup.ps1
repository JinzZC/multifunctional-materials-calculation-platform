# Measure packaged startup to the first event-loop callback, without showing a window.
# The packaged measurement entry point isolates settings, database and logs.
param([Parameter(Mandatory=$true)][string]$ExePath)
$ErrorActionPreference = 'Stop'
$checks = Get-Content -LiteralPath 'dist/package-checks.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$digest = (Get-FileHash -LiteralPath $ExePath -Algorithm SHA256).Hash
if ($checks.sha256 -notcontains $digest) { throw 'RUN_VERIFY_EXE_FIRST' }
$marker = Join-Path $env:TEMP ('fiber-start-' + [guid]::NewGuid().ToString('N') + '.ready')
$sw = [Diagnostics.Stopwatch]::StartNew()
$p = Start-Process -FilePath $ExePath -ArgumentList @('--measure-startup', ('"' + $marker + '"')) -PassThru -WindowStyle Hidden
do {
    Start-Sleep -Milliseconds 20
    $p.Refresh()
} while (-not $p.HasExited -and -not (Test-Path -LiteralPath $marker) -and $sw.ElapsedMilliseconds -lt 30000)
$sw.Stop()
if (-not $p.WaitForExit(5000)) {
    Stop-Process -Id $p.Id -Force
    throw 'STARTUP_TIMEOUT'
}
if ($p.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $marker)) { throw 'STARTUP_FAILED' }
Remove-Item -LiteralPath $marker
Write-Output ("startup_ms: " + $sw.ElapsedMilliseconds)
