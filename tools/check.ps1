# Full local check: lint, format check, type check and tests for every project.
# Usage: ./tools/check.ps1
# The api environment lives on C: (D: is short of space): UV_PROJECT_ENVIRONMENT
# defaults to %LOCALAPPDATA%\nsched\venv-api for the api project.
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$projects = @(
    @{ Name = 'engine'; Env = $null; Paths = @('.', '../tools') },
    @{ Name = 'api'; Env = (Join-Path $env:LOCALAPPDATA 'nsched\venv-api'); Paths = @('.') }
)
foreach ($project in $projects) {
    Push-Location (Join-Path $repo $project.Name)
    $saved = $env:UV_PROJECT_ENVIRONMENT
    try {
        if ($project.Env) { $env:UV_PROJECT_ENVIRONMENT = $project.Env }
        else { Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue }
        # Parenthesised: the comma operator binds tighter than +.
        $steps = @(
            , (@('ruff', 'check') + $project.Paths)
            , (@('ruff', 'format', '--check') + $project.Paths)
            , @('pyright')
            , @('pytest')
        )
        foreach ($step in $steps) {
            Write-Host "==> [$($project.Name)] uv run $($step -join ' ')"
            uv run @step
            if ($LASTEXITCODE -ne 0) { throw "Step failed in $($project.Name): $($step -join ' ')" }
        }
    }
    finally {
        $env:UV_PROJECT_ENVIRONMENT = $saved
        Pop-Location
    }
}
Write-Host 'All checks passed.'
