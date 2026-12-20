<#
.SYNOPSIS
    Measure real Windows GPU Adapter VRAM + per-process VRAM and optionally perform a manual,
    session-scoped dwm.exe restart when a verified non-LLM VRAM leak exists.
.DESCRIPTION
    Manual-only diagnostic and recovery helper (no Scheduled Task, no background elevation):
      1. Measures TRUE total GPU Adapter Dedicated/Shared/Committed VRAM first
         (`\GPU Adapter Memory(*)`) alongside per-process counters (`\GPU Process Memory(*)`),
         because `dwm.exe` per-process counters often double-count shared WDDM surfaces.
      2. Refuses to restart `dwm.exe` unless counters are available AND estimated real non-LLM,
         non-browser Dedicated VRAM meets `-MinDwmGb` (default 1.5 GB), unless `-Force` is passed.
      3. Uses absolute `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe` and
         active-console-session scoping (`WTSGetActiveConsoleSessionId`) if the user manually
         confirms UAC elevation.
.EXAMPLE
    .\scripts\cleanup-vram.ps1 -StatusOnly
.EXAMPLE
    .\scripts\cleanup-vram.ps1
.EXAMPLE
    .\scripts\cleanup-vram.ps1 -Force
#>
[CmdletBinding()]
param(
    [switch]$StatusOnly,
    [switch]$Force,
    [switch]$NoElevationPrompt,
    [double]$MinDwmGb = 1.5
)

$ErrorActionPreference = "Stop"
$PowerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

$BrowserNames = @("firefox", "chrome", "msedge", "brave", "opera")
$LlmNames = @("strata-poly", "strata", "llama-server")

function Test-IsAdministrator {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-VramSnapshot {
    $adapterDedicated = 0.0
    $adapterShared = 0.0
    $adapterCommitted = 0.0
    $adapterAvailable = $false

    $adapterCounters = Get-Counter `
        '\GPU Adapter Memory(*)\Dedicated Usage', `
        '\GPU Adapter Memory(*)\Shared Usage', `
        '\GPU Adapter Memory(*)\Total Committed' `
        -ErrorAction SilentlyContinue

    if ($null -ne $adapterCounters) {
        foreach ($sample in $adapterCounters.CounterSamples) {
            $gb = [double]$sample.CookedValue / 1GB
            if ($sample.Path -like '*Dedicated Usage') {
                if ($gb -gt $adapterDedicated) { $adapterDedicated = $gb }
                $adapterAvailable = $true
            } elseif ($sample.Path -like '*Shared Usage') {
                if ($gb -gt $adapterShared) { $adapterShared = $gb }
            } elseif ($sample.Path -like '*Total Committed') {
                if ($gb -gt $adapterCommitted) { $adapterCommitted = $gb }
            }
        }
    }

    $agg = @{}
    $procCounters = Get-Counter `
        '\GPU Process Memory(*)\Dedicated Usage', `
        '\GPU Process Memory(*)\Shared Usage' `
        -ErrorAction SilentlyContinue
    $procAvailable = ($null -ne $procCounters)

    if ($procAvailable) {
        foreach ($sample in $procCounters.CounterSamples) {
            if ($sample.CookedValue -le 100MB) { continue }
            $m = [regex]::Match($sample.InstanceName, 'pid_(\d+)_')
            if (-not $m.Success) { continue }
            $procId = [int]$m.Groups[1].Value
            if (-not $agg.ContainsKey($procId)) {
                $procName = (Get-Process -Id $procId -ErrorAction SilentlyContinue).ProcessName
                if (-not $procName) { $procName = "?" }
                $agg[$procId] = [PSCustomObject]@{
                    Name        = $procName
                    PID         = $procId
                    DedicatedGB = 0.0
                    SharedGB    = 0.0
                }
            }
            $gb = [math]::Round($sample.CookedValue / 1GB, 3)
            if ($sample.Path -like '*Dedicated Usage') {
                $agg[$procId].DedicatedGB += $gb
            } elseif ($sample.Path -like '*Shared Usage') {
                $agg[$procId].SharedGB += $gb
            }
        }
    }

    $procs = @($agg.Values | Sort-Object DedicatedGB -Descending)
    $dwmReported = ($procs | Where-Object { $_.Name -ieq "dwm" } | Measure-Object -Property DedicatedGB -Sum).Sum
    if ($null -eq $dwmReported) { $dwmReported = 0.0 }
    $llmDedicated = ($procs | Where-Object { $LlmNames -contains $_.Name.ToLowerInvariant() } | Measure-Object -Property DedicatedGB -Sum).Sum
    if ($null -eq $llmDedicated) { $llmDedicated = 0.0 }
    $browserDedicated = ($procs | Where-Object { $BrowserNames -contains $_.Name.ToLowerInvariant() } | Measure-Object -Property DedicatedGB -Sum).Sum
    if ($null -eq $browserDedicated) { $browserDedicated = 0.0 }

    $nonLlmReal = if ($adapterAvailable) { [math]::Max(0.0, $adapterDedicated - $llmDedicated) } else { -1.0 }
    $dwmUnexplained = if ($adapterAvailable) { [math]::Max(0.0, $nonLlmReal - $browserDedicated) } else { -1.0 }

    return [PSCustomObject]@{
        AdapterAvailable    = $adapterAvailable
        ProcessAvailable    = $procAvailable
        AdapterDedicatedGB  = [math]::Round($adapterDedicated, 3)
        AdapterSharedGB     = [math]::Round($adapterShared, 3)
        AdapterCommittedGB  = [math]::Round($adapterCommitted, 3)
        DwmReportedGB       = [math]::Round([double]$dwmReported, 3)
        LlmDedicatedGB      = [math]::Round([double]$llmDedicated, 3)
        BrowserDedicatedGB  = [math]::Round([double]$browserDedicated, 3)
        NonLlmRealGB        = [math]::Round($nonLlmReal, 3)
        DwmUnexplainedGB    = [math]::Round($dwmUnexplained, 3)
        Processes           = $procs
    }
}

function Show-VramSnapshot {
    param(
        [string]$Label,
        [PSCustomObject]$Snap
    )
    Write-Host ""
    Write-Host "=== GPU VRAM Snapshot ($Label) ===" -ForegroundColor Cyan
    if ($Snap.AdapterAvailable) {
        Write-Host ("  [Adapter TOTAL]    Dedicated={0,6:N2} GB   Shared={1,6:N2} GB   Committed={2,6:N2} GB" -f `
            $Snap.AdapterDedicatedGB, $Snap.AdapterSharedGB, $Snap.AdapterCommittedGB) -ForegroundColor White
        Write-Host ("  [Real non-LLM]     Total non-LLM={0,5:N2} GB   (Browsers={1,5:N2} GB, Unexplained/DWM ceiling={2,5:N2} GB)" -f `
            $Snap.NonLlmRealGB, $Snap.BrowserDedicatedGB, $Snap.DwmUnexplainedGB) -ForegroundColor Gray
    } else {
        Write-Host "  [Adapter TOTAL]    (GPU Adapter Memory counters unavailable)" -ForegroundColor Yellow
    }

    if (-not $Snap.ProcessAvailable) {
        Write-Host "  (GPU Process Memory counters unavailable)" -ForegroundColor Yellow
        return
    }
    if ($Snap.Processes.Count -eq 0) {
        Write-Host "  (No process > 100 MB VRAM)" -ForegroundColor Green
        return
    }
    foreach ($p in $Snap.Processes) {
        $line = "  {0,-18} PID={1,-7} Dedicated={2,6:N2} GB   Shared={3,6:N2} GB" -f $p.Name, $p.PID, $p.DedicatedGB, $p.SharedGB
        if ($p.Name -ieq "dwm" -and $p.DedicatedGB -ge $MinDwmGb) {
            if ($Snap.AdapterAvailable -and $Snap.DwmUnexplainedGB -lt $MinDwmGb) {
                Write-Host ($line + "  [likely WDDM shared-surface double-count]") -ForegroundColor DarkYellow
            } else {
                Write-Host $line -ForegroundColor Yellow
            }
        } else {
            Write-Host $line
        }
    }
}

function Invoke-SelfElevated {
    param([string[]]$ExtraArgs)
    if ($NoElevationPrompt) {
        throw "Administrator privileges required and -NoElevationPrompt was specified."
    }
    $argList = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", ('"' + $PSCommandPath + '"')
    ) + $ExtraArgs
    Write-Host "Requesting manual Administrator elevation via UAC ($PowerShellExe)..." -ForegroundColor Cyan
    $proc = Start-Process -FilePath $PowerShellExe -ArgumentList $argList -Verb RunAs -Wait -PassThru
    return $proc.ExitCode
}

function Stop-ActiveSessionDwmDirect {
    Add-Type -Namespace Win32Native -Name Kernel32Wts -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll")]
public static extern uint WTSGetActiveConsoleSessionId();
'@ -ErrorAction SilentlyContinue

    $sessionId = [Win32Native.Kernel32Wts]::WTSGetActiveConsoleSessionId()
    $targets = @(Get-Process -Name "dwm" -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -eq $sessionId })
    if ($targets.Count -eq 0) {
        Write-Host "No dwm.exe found in active console session $sessionId." -ForegroundColor Yellow
        return $false
    }
    foreach ($t in $targets) {
        Write-Host "Stopping dwm.exe PID=$($t.Id) in active console session $sessionId..." -ForegroundColor Cyan
        Stop-Process -Id $t.Id -Force -ErrorAction Stop
    }
    return $true
}

if ($StatusOnly) {
    $snap = Get-VramSnapshot
    Show-VramSnapshot -Label "Current" -Snap $snap
    exit 0
}

$before = Get-VramSnapshot
Show-VramSnapshot -Label "Before" -Snap $before

if (-not $Force) {
    if (-not $before.AdapterAvailable -or -not $before.ProcessAvailable) {
        Write-Host ""
        Write-Host "SKIPPED: GPU performance counters are unavailable. Pass -Force to restart dwm.exe anyway." -ForegroundColor Yellow
        exit 0
    }
    if ($before.DwmReportedGB -lt $MinDwmGb) {
        Write-Host ""
        Write-Host ("SKIPPED: dwm.exe reported Dedicated VRAM ({0:N2} GB) is below threshold ({1:N2} GB). Pass -Force to override." -f $before.DwmReportedGB, $MinDwmGb) -ForegroundColor Green
        exit 0
    }
    if ($before.DwmUnexplainedGB -lt $MinDwmGb) {
        Write-Host ""
        Write-Host ("SKIPPED: dwm.exe reports {0:N2} GB per-process, but real Adapter Dedicated minus LLM & browsers is only {1:N2} GB (< {2:N2} GB)." -f `
            $before.DwmReportedGB, $before.DwmUnexplainedGB, $MinDwmGb) -ForegroundColor Yellow
        Write-Host "This is likely WDDM shared-surface double-counting rather than a real leak. Pass -Force to run a manual verification restart and measure true adapter delta." -ForegroundColor Yellow
        exit 0
    }
}

if (Test-IsAdministrator) {
    $ok = Stop-ActiveSessionDwmDirect
    if (-not $ok) {
        exit 1
    }
} else {
    $extra = @("-NoElevationPrompt")
    if ($Force) { $extra += "-Force" }
    $exitCode = Invoke-SelfElevated -ExtraArgs $extra
    if ($exitCode -ne 0) {
        Write-Host "Manual UAC elevation cancelled or failed (exit $exitCode)." -ForegroundColor Red
        exit $exitCode
    }
}

Start-Sleep -Seconds 2
$after = Get-VramSnapshot
Show-VramSnapshot -Label "After" -Snap $after

if ($before.AdapterAvailable -and $after.AdapterAvailable) {
    $delta = [math]::Round($after.AdapterDedicatedGB - $before.AdapterDedicatedGB, 3)
    $color = if ($delta -le -0.5) { "Green" } else { "Yellow" }
    Write-Host ""
    Write-Host ("True Adapter Dedicated VRAM delta: {0:N2} GB -> {1:N2} GB ({2:+0.00;-0.00;0.00} GB)" -f `
        $before.AdapterDedicatedGB, $after.AdapterDedicatedGB, $delta) -ForegroundColor $color
}
exit 0
