# Verify both packaged variants against synthetic data and temporary settings.
param([string]$ExePath)
$ErrorActionPreference = 'Stop'
$expectedVersion = py -3 -c "from fiber_tensile.config import APP_VERSION; print(APP_VERSION)"
if ($LASTEXITCODE -ne 0) { throw 'VERSION_LOOKUP_FAILED' }
$expectedCommit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'COMMIT_LOOKUP_FAILED' }
$checks = @()
$executables = @()
if ($ExePath) {
    $executables = @((Resolve-Path -LiteralPath $ExePath).Path)
} else {
    foreach ($dir in Get-ChildItem -LiteralPath 'dist' -Directory) {
        $candidate = Join-Path $dir.FullName ($dir.Name + '.exe')
        if (Test-Path -LiteralPath $candidate) { $executables += $candidate }
    }
    $executables += @(Get-ChildItem -LiteralPath 'dist' -Filter '*.exe' -File | ForEach-Object { $_.FullName })
}
if ($executables.Count -eq 0) { throw 'NO_EXE_FOUND' }
$verifyRoot = Join-Path $env:TEMP ('fiber-package-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $verifyRoot | Out-Null
foreach ($executable in $executables) {
    $resultFile = Join-Path $verifyRoot ([guid]::NewGuid().ToString('N') + '.json')
    $process = Start-Process -FilePath $executable -ArgumentList @('--verify-package', ('"' + $resultFile + '"')) -PassThru -WindowStyle Hidden
    if (-not $process.WaitForExit(90000)) {
        Stop-Process -Id $process.Id -Force
        throw ('Verification timed out: ' + $executable)
    }
    if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $resultFile)) {
        throw ('Verification failed: ' + $executable)
    }
    $result = Get-Content -LiteralPath $resultFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($result.version -ne $expectedVersion -or $result.build.commit -ne $expectedCommit) {
        throw ('Unexpected version or commit: ' + $executable)
    }
    if (-not $result.database_isolated -or -not $result.settings_isolated -or $result.navigation -ne 6 -or $result.exports.Count -ne 3 -or -not $result.weibull_gpa -or $result.weibull_line_points -ne 100) {
        throw ('Incomplete verification: ' + $executable)
    }
    $checks += [ordered]@{
        version = $result.version
        commit = $result.build.commit
        dirty = $result.build.dirty
        sha256 = (Get-FileHash -LiteralPath $executable -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    Write-Output ('VERIFIED: ' + $executable)
    Get-Content -LiteralPath $resultFile
}
if (-not $ExePath) {
    if ($checks.Count -ne 2) { throw 'EXPECTED_BOTH_VARIANTS' }
    $checks | ConvertTo-Json | Set-Content -LiteralPath 'dist/package-checks.json' -Encoding UTF8
}
