param(
    [Parameter(Mandatory=$true)][string]$JobFile,
    [int]$WaitSeconds = 15,
    [string]$TaskName = 'SanguoShadowLaunch',
    [switch]$KeepTask
)
$ErrorActionPreference = 'Stop'
$log = 'D:\sanguo_daemon\logs\elevate_shadow.log'
$result = 'D:\sanguo_daemon\tmp\elevate_shadow_result.json'
$py = 'D:\sanguo_daemon\.venv\Scripts\python.exe'
$bat = 'D:\sanguo_daemon\tmp\shadow_task.bat'

function Log([string]$m) {
    Add-Content -Path $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8
}

try {
    $job = [IO.File]::ReadAllText($JobFile, [Text.Encoding]::UTF8) | ConvertFrom-Json
    $outPath = [string]$job.out
    if (Test-Path -LiteralPath $outPath) { Remove-Item -LiteralPath $outPath -Force }

    $batBody = "@echo off`r`ncd /d D:\sanguo_daemon`r`n`"$py`" -B `"D:\sanguo_daemon\tools\shadow_launch.py`" --job-file `"$JobFile`" > `"D:\sanguo_daemon\logs\shadow_task_stdout.txt`" 2>&1`r`n"
    [IO.File]::WriteAllText($bat, $batBody, [Text.Encoding]::Default)

    $c1 = & schtasks.exe /Create /TN $taskName /TR $bat /SC ONCE /ST 23:59 /RU SYSTEM /RL HIGHEST /F 2>&1 | Out-String
    Log ("create: " + $c1.Trim())
    $c2 = & schtasks.exe /Run /TN $taskName 2>&1 | Out-String
    Log ("run: " + $c2.Trim())

    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline -and -not (Test-Path -LiteralPath $outPath)) {
        Start-Sleep -Milliseconds 400
    }

    $c3 = ''
    if (-not $KeepTask) {
        $c3 = & schtasks.exe /Delete /TN $taskName /F 2>&1 | Out-String
        Log ("delete: " + $c3.Trim())
    }

    $outContent = $null
    if (Test-Path -LiteralPath $outPath) {
        $outContent = [IO.File]::ReadAllText($outPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
    }
    $res = [ordered]@{
        ok = ($null -ne $outContent)
        wait_seconds = $WaitSeconds
        create = $c1.Trim()
        run = $c2.Trim()
        delete = $c3.Trim()
        out = $outContent
        stdout = if (Test-Path 'D:\sanguo_daemon\logs\shadow_task_stdout.txt') { [IO.File]::ReadAllText('D:\sanguo_daemon\logs\shadow_task_stdout.txt', [Text.Encoding]::UTF8) } else { '' }
    }
    [IO.File]::WriteAllText($result, ($res | ConvertTo-Json -Depth 8), [Text.Encoding]::UTF8)
    Log 'done'
} catch {
    $res = [ordered]@{ ok = $false; error = ($_ | Out-String) }
    [IO.File]::WriteAllText($result, ($res | ConvertTo-Json -Depth 4), [Text.Encoding]::UTF8)
    Log ("ERROR: " + ($_ | Out-String))
}