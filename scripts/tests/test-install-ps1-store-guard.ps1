# Tests for install.ps1's ThorHome/InstallDir separation guard (#124526).
#
# Run from a PowerShell prompt:
#
#   pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/tests/test-install-ps1-store-guard.ps1
#
# Background: passing -ThorHome and -InstallDir as the same path (or a
# ThorHome nested inside -InstallDir) makes the pm tool store land at
# <InstallDir>\tools, INSIDE the checkout. Two failures follow: the
# repository stage's occupied-directory preflight refuses every retry after
# the first run populated the folder ("exists and is not a Thor git
# checkout"), and `git stash --include-untracked` would sweep the toolchain
# into the stash. The installer now refuses the combination up front, before
# any download, unless THOR_RUNTIME_DIR parks the store elsewhere.
#
# HOW THIS RUNS THE CODE: by executing install.ps1 as a real subprocess with
# crafted -ThorHome / -InstallDir arguments. -ShowResolvedPaths is a
# side-effect-free early exit that runs AFTER Initialize-ResolvedPaths, so
# the guard executes exactly as during an install. The refusal is a `throw`,
# which under -File exits the child non-zero before the JSON is printed; the
# accepted configurations print the resolved-path JSON with the requested
# paths intact. Nothing here parses install.ps1's source (AGENTS.md bans
# source-reading tests: they pass on broken code and fail on correct
# refactors).

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$installScript = Join-Path $repoRoot "scripts/install.ps1"

if (-not (Test-Path $installScript)) {
    throw "Could not locate install.ps1 at $installScript"
}

$failures = 0

function Assert-True {
    param([bool]$Condition, [Parameter(Mandatory = $true)][string]$Label)
    if (-not $Condition) {
        Write-Host "FAIL: $Label" -ForegroundColor Red
        $script:failures++
    } else {
        Write-Host "OK: $Label" -ForegroundColor Green
    }
}

# Run install.ps1 -ShowResolvedPaths with explicit -ThorHome/-InstallDir and
# capture (exit code, stdout, stderr). The call operator, not Start-Process:
# `&` inherits this process's environment on every host, and stderr is merged
# so Windows PowerShell 5.1's NativeCommandError records cannot fail the lane.
function Invoke-ResolvedPaths {
    param([string[]]$ExtraArgs = @())

    $psExe = (Get-Process -Id $PID).Path
    $outFile = [System.IO.Path]::GetTempFileName()
    $savedRuntimeDir = [Environment]::GetEnvironmentVariable('THOR_RUNTIME_DIR')
    $savedThorHome = [Environment]::GetEnvironmentVariable('THOR_HOME')
    try {
        if ($null -eq $savedRuntimeDir) {
            Remove-Item Env:THOR_RUNTIME_DIR -ErrorAction SilentlyContinue
        } else {
            $env:THOR_RUNTIME_DIR = $savedRuntimeDir
        }
        if ($null -eq $savedThorHome) {
            Remove-Item Env:THOR_HOME -ErrorAction SilentlyContinue
        } else {
            $env:THOR_HOME = $savedThorHome
        }
        $callArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $installScript) + $ExtraArgs + @('-ShowResolvedPaths')
        $prevEAP = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $global:LASTEXITCODE = 0
        try {
            & $psExe @callArgs *> $outFile
        } finally {
            $ErrorActionPreference = $prevEAP
        }
        $exitCode = $LASTEXITCODE
        $raw = @(Get-Content -LiteralPath $outFile -ErrorAction SilentlyContinue)
        $stdout = ($raw | Where-Object { $_ -notlike '`[thor`]*' }) -join "`n"
        $stderr = ($raw | Where-Object { $_ -like '`[thor`]*' -or $_ -match 'ThorHome|install directory|tool store' }) -join "`n"
        return @{ ExitCode = $exitCode; Stdout = $stdout; All = ($raw -join "`n") }
    } finally {
        if ($null -eq $savedRuntimeDir) {
            Remove-Item Env:THOR_RUNTIME_DIR -ErrorAction SilentlyContinue
        } else {
            $env:THOR_RUNTIME_DIR = $savedRuntimeDir
        }
        if ($null -eq $savedThorHome) {
            Remove-Item Env:THOR_HOME -ErrorAction SilentlyContinue
        } else {
            $env:THOR_HOME = $savedThorHome
        }
        Remove-Item -LiteralPath $outFile -Force -ErrorAction SilentlyContinue
    }
}

$base = Join-Path ([System.IO.Path]::GetTempPath()) ("thor-store-guard-" + [guid]::NewGuid())
$home1 = Join-Path $base 'home1'
$dir1 = Join-Path $base 'checkout1'
$insideHome = Join-Path $base 'checkout2'      # ThorHome nested inside InstallDir
$insideDir = Join-Path $base 'checkout2'       # the InstallDir that contains it

try {
    # 1. Same path for both: refused, before any download.
    $r = Invoke-ResolvedPaths @('-ThorHome', $home1, '-InstallDir', $home1)
    Assert-True ($r.ExitCode -ne 0) 'same ThorHome and InstallDir is refused (non-zero exit)'
    # PowerShell 7 renders a long thrown error wrapped at the console width
    # (80 columns once redirected), so the refusal's phrase can straddle a
    # line break that 5.1's rendering never produces. The assertion is about
    # the words, not the line breaks, so collapse whitespace before matching.
    # rc.6 (run 46403960750, jobs 141797620797 + 141797620849): this assertion
    # failed under pwsh on both lanes while the refusal itself (non-zero
    # exit) passed on both shells -- the thrown text is identical, only its
    # rendering differs between editions.
    # rc.7 (run 46449070764, jobs 141954796356 + 141954796147): the collapse
    # was not enough -- the phrase still never matched under pwsh while 5.1
    # passed, so the rendering mangles more than whitespace: pwsh also wraps
    # the thrown error in ANSI colour codes on hosts with virtual-terminal
    # output, and those bytes survive a whitespace collapse. Strip CSI
    # sequences first. The installer also prints the refusal as one plain
    # stderr line now, so the phrase survives even when the thrown rendering
    # is mangled beyond this.
    $esc = [char]27
    $flatAll = ($r.All -replace "$esc\[[0-9;]*[A-Za-z]", '') -replace '\s+', ' '
    Assert-True ($flatAll -match 'tool store would land inside the checkout') 'refusal names the tool-store cause'

    # 2. ThorHome nested inside InstallDir: refused for the same reason.
    $r = Invoke-ResolvedPaths @('-ThorHome', $insideHome, '-InstallDir', $insideDir)
    Assert-True ($r.ExitCode -ne 0) 'ThorHome inside InstallDir is refused (non-zero exit)'

    # 3. Distinct paths: accepted, and the caller's paths survive verbatim.
    $r = Invoke-ResolvedPaths @('-ThorHome', $home1, '-InstallDir', $dir1)
    Assert-True ($r.ExitCode -eq 0) "distinct paths are accepted (exit $($r.ExitCode))"
    $paths = $null
    try { $paths = $r.Stdout | ConvertFrom-Json } catch { $paths = $null }
    Assert-True ($null -ne $paths) 'accepted run prints the resolved-path JSON'
    if ($paths) {
        Assert-True ("$($paths.thor_home)" -eq $home1) 'thor_home echoes the requested -ThorHome'
        Assert-True ("$($paths.install_dir)" -eq $dir1) 'install_dir echoes the requested -InstallDir'
    }

    # 4. THOR_RUNTIME_DIR outside the checkout lifts the refusal: the store
    #    no longer lands inside InstallDir, so the configuration is legitimate.
    $storeElsewhere = Join-Path $base 'store'
    $saved = $env:THOR_RUNTIME_DIR
    try {
        $env:THOR_RUNTIME_DIR = $storeElsewhere
        $r = Invoke-ResolvedPaths @('-ThorHome', $home1, '-InstallDir', $home1)
        Assert-True ($r.ExitCode -eq 0) "THOR_RUNTIME_DIR outside lifts the refusal (exit $($r.ExitCode))"
    } finally {
        if ($null -eq $saved) {
            Remove-Item Env:THOR_RUNTIME_DIR -ErrorAction SilentlyContinue
        } else {
            $env:THOR_RUNTIME_DIR = $saved
        }
    }

    # 5. Default derivation never trips the guard: InstallDir defaults to
    #    <ThorHome>\thor-agent, which is a child, not a parent.
    $r = Invoke-ResolvedPaths @('-ThorHome', $home1)
    Assert-True ($r.ExitCode -eq 0) "default -InstallDir under -ThorHome stays accepted (exit $($r.ExitCode))"
    $paths = $null
    try { $paths = $r.Stdout | ConvertFrom-Json } catch { $paths = $null }
    if ($paths) {
        Assert-True ("$($paths.install_dir)" -eq (Join-Path $home1 'thor-agent')) 'default install_dir derives under thor_home'
    }
} finally {
    Remove-Item -LiteralPath $base -Recurse -Force -ErrorAction SilentlyContinue
}

if ($failures -gt 0) {
    Write-Host "$failures assertion(s) failed." -ForegroundColor Red
    exit 1
}
Write-Host 'ThorHome/InstallDir separation guard tests passed.' -ForegroundColor Green
exit 0
