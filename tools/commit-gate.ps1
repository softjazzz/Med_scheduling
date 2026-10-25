# Tiered commit gate. Called by tools/commit-checked.sh; rules live in tools/dev/commit_gate.py.
# Stages everything first, checks exactly that, refuses to commit if anything changed while
# the checks ran, and records the scope actually checked in the commit message.
#   full    (default) tools/check.ps1
#   focused static checks (engine, api; web build and unit tests when web/ changed) plus the
#           named test files only - recorded as "not a full gate"
#   docs    Markdown-only change; staged diff check, no tests or solver
param(
    [ValidateSet('full', 'focused', 'docs')][string]$Mode = 'full',
    [string]$Focus = '',
    [Parameter(Mandatory = $true)][string]$MessageFile
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"
$apiEnv = Join-Path $env:LOCALAPPDATA 'nsched\venv-api'
$focusItems = @($Focus -split ',' | Where-Object { $_ })

function Invoke-Checked([string]$Dir, [string]$UvEnv, [string[]]$Command) {
    Push-Location (Join-Path $repo $Dir)
    $saved = $env:UV_PROJECT_ENVIRONMENT
    try {
        if ($UvEnv) { $env:UV_PROJECT_ENVIRONMENT = $UvEnv }
        else { Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue }
        Write-Host "==> [$Dir] $($Command -join ' ')"
        & $Command[0] @($Command | Select-Object -Skip 1)
        if ($LASTEXITCODE -ne 0) { throw "Step failed in ${Dir}: $($Command -join ' ')" }
    }
    finally {
        $env:UV_PROJECT_ENVIRONMENT = $saved
        Pop-Location
    }
}

function Invoke-Gate([string[]]$GateArgs) {
    Invoke-Checked '.' $apiEnv (@('uv', 'run', '--project', 'api', '--offline', 'python', 'tools/dev/commit_gate.py') + $GateArgs)
}

$focusArgs = @($focusItems | ForEach-Object { '--focus', $_ })
git add -A
if ($LASTEXITCODE -ne 0) { throw 'git add failed' }
Invoke-Gate (@('validate', '--mode', $Mode) + $focusArgs)
$tree = (git write-tree).Trim()

switch ($Mode) {
    'full' {
        ./tools/check.ps1
        if ($LASTEXITCODE -ne 0) { throw 'full check failed' }
    }
    'docs' {
        Invoke-Checked '.' $null @('git', 'diff', '--cached', '--check')
    }
    'focused' {
        Invoke-Checked '.' $null @('git', 'diff', '--cached', '--check')
        foreach ($step in @(@('ruff', 'check', '.', '../tools'), @('ruff', 'format', '--check', '.', '../tools'), @('pyright'))) {
            Invoke-Checked 'engine' $null (@('uv', 'run', '--offline') + $step)
        }
        foreach ($step in @(@('ruff', 'check', '.', '../tools/dev'), @('ruff', 'format', '--check', '.', '../tools/dev'), @('pyright'))) {
            Invoke-Checked 'api' $apiEnv (@('uv', 'run', '--offline') + $step)
        }
        $webChanged = @(git diff --cached --name-only -- web).Count -gt 0
        if ($webChanged -or ($focusItems | Where-Object { $_ -like 'web:*' })) {
            Invoke-Checked 'web' $null @('npm.cmd', 'run', 'build')
            Invoke-Checked 'web' $null @('npx.cmd', 'vitest', 'run')
        }
        foreach ($item in $focusItems) {
            $project, $path = $item -split ':', 2
            switch ($project) {
                'engine' { Invoke-Checked 'engine' $null @('uv', 'run', '--offline', 'pytest', $path) }
                'api' { Invoke-Checked 'api' $apiEnv @('uv', 'run', '--offline', 'pytest', $path) }
                'web' { Invoke-Checked 'web' $null @('node', $path) }
            }
        }
    }
}

Invoke-Gate @('verify', '--tree', $tree)
$message = Join-Path ([IO.Path]::GetTempPath()) ("nsched-commit-" + [guid]::NewGuid().ToString('N') + '.txt')
try {
    Invoke-Gate (@('message', '--mode', $Mode, '--source', (Resolve-Path $MessageFile).Path, '--out', $message) + $focusArgs)
    git commit -q -F $message
    if ($LASTEXITCODE -ne 0) { throw 'git commit failed' }
}
finally {
    Remove-Item $message -ErrorAction SilentlyContinue
}
git log --oneline -1
Write-Host "Committed with check scope: $Mode"
