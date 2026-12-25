# =============================================================
#  每日 9:00 自动运行入口（由 Windows 任务计划程序调用）
#
#  设计要点
#  1. 不写死个人安装路径：优先项目内 .venv，其次 py 启动器，最后 PATH 里的 python。
#     换一台机器只要装好依赖就能跑，不需要改脚本。
#  2. 单实例锁：任务计划可能被手动触发与定时触发撞在一起，
#     两个进程同时写 data/state 会互相覆盖，所以用独占文件锁挡住第二个。
#  3. 日志统一 UTF-8（无 BOM）追加：
#     Windows PowerShell 5.1 的 *>> 默认写 UTF-16，日志会变成乱码。
#  4. 失败不静默：退出码透传，Python 侧负责发微信告警（数据异常/取数失败）。
#
#  为什么用 .ps1 而不是 .bat：本机用户目录含中文，
#  .bat 按系统代码页解析，中文路径容易被读成乱码导致"找不到 python"。
# =============================================================

# 允许从命令行额外传参（例如 -ExtraArgs '--no-deliver' 做冒烟测试）；
# 定时任务不传参，走默认行为（生成 + 投递）。
param(
    [string[]]$ExtraArgs = @()
)

$ErrorActionPreference = 'Continue'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$utf8 = New-Object System.Text.UTF8Encoding($false)
$LogPath = Join-Path $ProjectRoot 'data\logs\daily.log'
New-Item -ItemType Directory -Force -Path (Split-Path $LogPath) | Out-Null

# 让 Python 的控制台输出按 UTF-8 编码，PowerShell 也按 UTF-8 解码
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-Log([string]$text) {
    [System.IO.File]::AppendAllText($LogPath, $text, $utf8)
}

# ---------------- 单实例锁
# 锁文件里写"谁持有"（pid + 一次性 token + 开始时间）。
# 为什么需要 token：旧版结束时无条件 Remove-Item 锁文件，
# 于是 A 超时被判陈旧 → B 接管并建新锁 → A 结束时把 B 的锁删掉 → C 又能进来，
# 两个进程同时写 data/state。现在只删"确认是自己的"那把锁。
$LockPath = Join-Path $ProjectRoot 'data\logs\run.lock'
$lockStream = $null
$LockToken = [guid]::NewGuid().ToString('N')
$StaleLockHours = 6      # 超过这个时长还挂着的锁，视为上次进程崩溃留下的

function Open-Lock {
    param([string]$Path, [string]$Token)
    $stream = [System.IO.File]::Open($Path, 'CreateNew', 'Write', 'None')
    $content = "pid=$PID`ntoken=$Token`nstart=$((Get-Date).ToString('s'))"
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($content)
    $stream.Write($bytes, 0, $bytes.Length)
    $stream.Flush()
    return $stream
}

function Get-LockToken {
    param([string]$Path)
    try {
        $text = [System.IO.File]::ReadAllText($Path)
    } catch {
        return ''
    }
    $match = [regex]::Match($text, 'token=([0-9a-f]+)')
    if ($match.Success) { return $match.Groups[1].Value }
    return ''
}

function Close-Lock {
    # 只释放并删除"自己的"锁；别人的锁留在原地，交给它的持有者或下一轮判定
    if ($lockStream) { $lockStream.Close(); $lockStream = $null }
    if ((Test-Path $LockPath) -and ((Get-LockToken -Path $LockPath) -eq $LockToken)) {
        Remove-Item $LockPath -Force -ErrorAction SilentlyContinue
    }
}

try {
    $lockStream = Open-Lock -Path $LockPath -Token $LockToken
} catch {
    # 锁文件存在：先判断是"真的在跑"还是"上次崩了留下的"
    $ageHours = 0
    if (Test-Path $LockPath) {
        $ageHours = ((Get-Date) - (Get-Item $LockPath).LastWriteTime).TotalHours
    }
    if ($ageHours -ge $StaleLockHours) {
        Write-Log "`r`n===== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')：发现陈旧锁（$([math]::Round($ageHours,1)) 小时），判定上次异常退出，接管运行 ====="
        # 先拿旧 token 记一笔，接管成功后属于"新锁"，失败则什么都不删
        Remove-Item $LockPath -Force -ErrorAction SilentlyContinue
        if (Test-Path $LockPath) {
            Write-Log "`r`n===== skip：陈旧锁被别的进程占用，无法删除，放弃本次运行 ====="
            exit 0
        }
        try {
            $lockStream = Open-Lock -Path $LockPath -Token $LockToken
        } catch {
            Write-Log "`r`n===== skip：陈旧锁清理后仍无法获取锁，放弃本次运行 ====="
            exit 1
        }
    } else {
        Write-Log "`r`n===== skip $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')：已有实例在运行（锁 $([math]::Round($ageHours,1)) 小时） ====="
        exit 0
    }
}

# ---------------- 解释器定位（按优先级，不写死用户名）
$PyArgs = @()
$PythonExe = $null
foreach ($item in @(
    (Join-Path $ProjectRoot '.venv\Scripts\python.exe'),
    (Join-Path $ProjectRoot 'venv\Scripts\python.exe')
)) {
    if (Test-Path $item) { $PythonExe = $item; break }
}
if (-not $PythonExe) {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $PythonExe = $pyLauncher.Source
        $PyArgs = @('-3')
    }
}
if (-not $PythonExe) {
    $PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
}
if (-not $PythonExe) {
    Write-Log "`r`nFATAL: python not found（请先创建 .venv 或安装 Python）"
    Close-Lock
    exit 1
}

$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
Write-Log "`r`n===== start $stamp ====="
Write-Log "`r`ninterpreter: $PythonExe $($PyArgs -join ' ')"

# 默认要出报告的标的：恒生科技（主标的+持仓）与科创100（用户实际持有的 ETF 标的）。
# 放在这里而不是写进 settings.json 的 portfolio.instrument：后者是"默认单标的"，
# 多标的靠 --symbols 表达。ExtraArgs 在其后传入，命令行显式给 --symbols 时以命令行为准。
$DefaultSymbols = 'hstech,kc100'

$output = & $PythonExe @PyArgs -m hengke.main --symbols $DefaultSymbols @ExtraArgs 2>&1 | Out-String
$code = $LASTEXITCODE
Write-Log $output
Write-Log "`r`n===== end exitcode $code ====="

# ---------------- 释放锁（只删自己的那把）
Close-Lock

exit $code
