# Full local check: lint, format check, type check and tests for every project.
# Usage: ./tools/check.ps1
# The api environment lives on C: (D: is short of space): UV_PROJECT_ENVIRONMENT
# defaults to %LOCALAPPDATA%\nsched\venv-api for the api project.
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$projects = @(
    @{ Name = 'engine'; Env = $null; Paths = @('.', '../tools') },
    @{ Name = 'api'; Env = (Join-Path $env:LOCALAPPDATA 'nsched\venv-api'); Paths = @('.', '../tools/dev') }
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
# Web: types, unit tests, production build, browser verification (needs local Chrome).
Push-Location (Join-Path $repo 'web')
try {
    $webSteps = @(
        , @('npx', 'tsc', '-b')
        , @('npx', 'vitest', 'run')
        , @('npx', 'vite', 'build')
        , @('node', 'e2e/run.mjs')
    )
    foreach ($step in $webSteps) {
        Write-Host "==> [web] $($step -join ' ')"
        & $step[0] @($step[1..($step.Length - 1)])
        if ($LASTEXITCODE -ne 0) { throw "Step failed in web: $($step -join ' ')" }
    }
}
finally {
    Pop-Location
}
# Harness: bridge type check and unit tests, in WSL where DSH runs (S05-Q13).
$wslRepo = '/mnt/' + $repo.Substring(0, 1).ToLower() + ($repo.Substring(2) -replace '\\', '/')
$wslDistribution = if ($env:NSCHED_WSL_DISTRO) { $env:NSCHED_WSL_DISTRO } else { 'DSH-Ubuntu' }
Write-Host "==> [harness] wsl -d $wslDistribution harness/check.sh"
wsl -d $wslDistribution -- bash -l "$wslRepo/harness/check.sh"
if ($LASTEXITCODE -ne 0) { throw 'Step failed in harness: check.sh' }
Write-Host 'All checks passed.'
