# =============================================================
#  注册"每周一至周五 09:00 自动生成并发送报告"的 Windows 计划任务
#
#  用法（普通 PowerShell 窗口即可，不必管理员）：
#      cd C:\python_learn\github_datahorse\scripts
#      powershell -ExecutionPolicy Bypass -File .\register_task.ps1
#
#  想改时间：改 $RunAt（如 '08:40'）
#  想周末也跑：把 $trigger 换成 -Daily
#  删除任务：Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
# =============================================================

$ErrorActionPreference = 'Stop'

$TaskName    = 'HengkeDailyReport'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$WorkerPath  = Join-Path $PSScriptRoot 'run_daily.ps1'
$RunAt       = '09:00'

if (-not (Test-Path $WorkerPath)) {
    throw "找不到 $WorkerPath"
}

# 已存在同名任务先移除，避免重复注册
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "已移除旧任务 $TaskName"
}

# 用 PowerShell 调用 worker 脚本：中文路径与编码都更稳
$action = New-ScheduledTaskAction `
    -Execute 'powershell.exe' `
    -Argument ('-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $WorkerPath) `
    -WorkingDirectory $ProjectRoot

# 港股交易日为周一至周五，周末不跑
$trigger = New-ScheduledTaskTrigger -Weekly `
    -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $RunAt

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings `
    -Description '恒生科技指数每日跟踪日报：09:00 生成 PDF/HTML 并发邮件、推微信' | Out-Null

Write-Host "已注册任务：$TaskName，每周一至周五 $RunAt 运行"
Write-Host "错过时间会在下次开机补跑（StartWhenAvailable）"
Write-Host "手动测试：Start-ScheduledTask -TaskName $TaskName"
