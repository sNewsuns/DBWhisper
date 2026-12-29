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

Write-Host '启动 DBWhisper 后端：http://127.0.0.1:8000' -ForegroundColor Cyan
$BackendCommand = "Set-Location '$Root'; & '$Python' -m uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000"
Start-Process powershell -ArgumentList '-NoExit', '-Command', $BackendCommand

Write-Host '启动 DBWhisper 前端：http://127.0.0.1:5173' -ForegroundColor Cyan
$FrontendCommand = "`$env:PATH='$NodeBin;' + `$env:PATH; Set-Location '$Root\frontend'; if (Get-Command pnpm -ErrorAction SilentlyContinue) { pnpm dev } else { npm run dev }"
Start-Process powershell -ArgumentList '-NoExit', '-Command', $FrontendCommand

Start-Sleep -Seconds 2
Start-Process 'http://127.0.0.1:5173'
