# Full local check for the engine: lint, format check, type check, tests.
# Usage: ./tools/check.ps1
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Push-Location (Join-Path $repo 'engine')
try {
    $steps = @(
        @('ruff', 'check', '.', '../tools'),
        @('ruff', 'format', '--check', '.', '../tools'),
        @('pyright'),
        @('pytest')
    )
    foreach ($step in $steps) {
        Write-Host "==> uv run $($step -join ' ')"
        uv run @step
        if ($LASTEXITCODE -ne 0) { throw "Step failed: $($step -join ' ')" }
    }
    Write-Host 'All checks passed.'
}
finally {
    Pop-Location
}
