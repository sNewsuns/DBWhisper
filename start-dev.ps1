param(
    # -Stable：后端不带 --reload，改过 backend/*.py 后需手动重启才会生效。
    # 日常联调建议用稳定模式，避免 reload 旧 worker 迟迟不退造成误判。
    [switch]$Stable
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = 'python' }

$NodeBin = ''
$Node = Get-Command node -ErrorAction SilentlyContinue
if ($Node) {
    $NodeBin = Split-Path -Parent $Node.Source
} else {
    $Runtime = Get-ChildItem "$env:LOCALAPPDATA\OpenAI\Codex\runtimes\cua_node\*\bin\node.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($Runtime) { $NodeBin = $Runtime.Directory.FullName }
}
if (-not $NodeBin) { throw '未找到 Node.js。请先安装 Node.js 20+，再运行本脚本。' }

$ReloadFlag = if ($Stable) { '' } else { ' --reload' }
Write-Host "启动 DBWhisper 后端：http://127.0.0.1:8000  (模式: $(if ($Stable) { '稳定' } else { '开发 reload' }))" -ForegroundColor Cyan
$BackendCommand = "Set-Location '$Root'; & '$Python' -m uvicorn backend.main:app$ReloadFlag --host 0.0.0.0 --port 8000"
Start-Process powershell -ArgumentList '-NoExit', '-Command', $BackendCommand

Write-Host '启动 DBWhisper 前端：http://127.0.0.1:5173' -ForegroundColor Cyan
# 统一用 npm（仓库锁定 frontend/package-lock.json，CI 也用 npm ci），避免两套锁文件漂移
$FrontendCommand = "`$env:PATH='$NodeBin;' + `$env:PATH; Set-Location '$Root\frontend'; npm run dev"
Start-Process powershell -ArgumentList '-NoExit', '-Command', $FrontendCommand

Start-Sleep -Seconds 2
Start-Process 'http://127.0.0.1:5173'
