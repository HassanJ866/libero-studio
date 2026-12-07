param([int]$Port = 8771)
$ErrorActionPreference = 'Stop'
$repository = Split-Path $PSScriptRoot -Parent
$pythonWindowless = 'C:\Python312\pythonw.exe'
$logDirectory = Join-Path $PSScriptRoot 'runs\studio'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)"
    if ($existing.CommandLine -notmatch 'dashboard[/\\]server.py' -or $existing.CommandLine -notmatch "--listen-port $Port") {
        throw "Port $Port belongs to another process; leaving it running."
    }
    Stop-Process -Id $existing.ProcessId
}
$process = Start-Process -FilePath $pythonWindowless -ArgumentList @('-B','dashboard/server.py','--client-container','mosaico-libero-client','--host','mosaicod','--listen-port',"$Port") -WorkingDirectory $repository -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDirectory 'server.log') -RedirectStandardError (Join-Path $logDirectory 'server-error.log') -PassThru
Write-Output "Studio PID $($process.Id), http://127.0.0.1:$Port/"
