# =============================================================
#  每日 9:00 自动运行入口（由 Windows 任务计划程序调用）
#
#  为什么用 .ps1 而不是 .bat：
#  本机用户目录是中文（C:\Users\万容\...），.bat 用系统默认代码页读文件，
#  中文路径极易被读成乱码导致"找不到 python"。PowerShell 脚本可存 UTF-8 BOM，
#  中文路径稳定可用。
#
#  日志编码：统一用 UTF-8（无 BOM）追加，避免 PowerShell 5.1 用 UTF-16 写导致乱码。
# =============================================================

$ErrorActionPreference = 'Continue'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$utf8 = New-Object System.Text.UTF8Encoding($false)
$LogPath = Join-Path $ProjectRoot 'data\logs\daily.log'
New-Item -ItemType Directory -Force -Path (Split-Path $LogPath) | Out-Null

# 让 Python 的控制台输出按 UTF-8 编码，PowerShell 也按 UTF-8 解码
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
[System.IO.File]::AppendAllText($LogPath, "`r`n===== start $stamp =====", $utf8)

# 优先用装了 requests / reportlab 的解释器（PATH 里可能还有别的 python）
$PythonExe = 'C:\Users\万容\AppData\Local\Programs\Python\Python313\python.exe'
if (-not (Test-Path $PythonExe)) {
    $PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
}
if (-not $PythonExe) {
    [System.IO.File]::AppendAllText($LogPath, "`r`nFATAL: python not found", $utf8)
    exit 1
}

$output = & $PythonExe -m hengke.main 2>&1 | Out-String
$code = $LASTEXITCODE
[System.IO.File]::AppendAllText($LogPath, $output, $utf8)
[System.IO.File]::AppendAllText($LogPath, "`r`n===== end exitcode $code =====", $utf8)

exit $code
