$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

$runtime = Join-Path $projectRoot '.runtime'
New-Item -ItemType Directory -Force -Path $runtime | Out-Null

try {
    $lock = [System.IO.File]::Open(
        (Join-Path $runtime 'proxy-start.lock'),
        'OpenOrCreate',
        'ReadWrite',
        'None'
    )
} catch [System.IO.IOException] {
    exit 0
}

try {
    if (Test-Path -LiteralPath '.runtime/paused') { exit 0 }
    $pythonw = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonw)) {
        throw "Project virtual environment missing at $pythonw"
    }

    $watcher = $null
    $watchPidPath = Join-Path $runtime 'watch.pid'
    if (Test-Path -LiteralPath $watchPidPath) {
        $watcherId = (Get-Content -LiteralPath $watchPidPath -Raw).Trim()
        if ($watcherId -match '^\d+$') {
            $watcher = Get-CimInstance Win32_Process -Filter "ProcessId=$watcherId" -ErrorAction SilentlyContinue |
                Where-Object { $_.CommandLine -match 'ngrok_reverse_proxy\.tunnel.*watch' }
        }
    }
    if (-not $watcher) {
        Start-Process -FilePath $pythonw `
            -ArgumentList @('-m', 'ngrok_reverse_proxy.tunnel', 'watch') `
            -WorkingDirectory $projectRoot `
            -WindowStyle Hidden `
            -RedirectStandardError (Join-Path $runtime 'proxy-watch.stderr.log')
    }

    # Supervise shared Finance / Portfolio Dashboard upstream on port 8785 (crash-isolated)
    try {
        $financePort = if ($env:FINANCE_PORT) { [int]$env:FINANCE_PORT } else { 8785 }
        $financeDir = if ($env:FINANCE_APP_DIR) { $env:FINANCE_APP_DIR } else { 'D:\modular-finance-workbench' }
        if (Test-Path -LiteralPath $financeDir) {
            $financeListener = Get-NetTCPConnection -State Listen -LocalPort $financePort -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if (-not $financeListener) {
                $financeVenvPython = Join-Path $financeDir '.venv\Scripts\pythonw.exe'
                $financePython = if (Test-Path -LiteralPath $financeVenvPython) { $financeVenvPython } else { $pythonw }
                $financeLog = Join-Path $runtime 'upstream-finance.stderr.log'
                $financeOutLog = Join-Path $runtime 'upstream-finance.stdout.log'
                $env:QPA_HOST = '127.0.0.1'
                $env:QPA_PORT = "$financePort"
                $env:PYTHONPATH = Join-Path $financeDir 'portfolio-analytics\src'
                $financeArgs = if (Test-Path -LiteralPath (Join-Path $financeDir 'portfolio-analytics\src\quant_portfolio_analytics\cli.py')) {
                    @('-m', 'quant_portfolio_analytics.cli')
                } elseif (Test-Path -LiteralPath (Join-Path $financeDir 'src\finance\main.py')) {
                    @('-m', 'uvicorn', 'finance.main:app', '--host', '127.0.0.1', '--port', "$financePort", '--no-access-log')
                } else {
                    @('-m', 'quant_portfolio_analytics.cli')
                }
                Start-Process -FilePath $financePython `
                    -ArgumentList $financeArgs `
                    -WorkingDirectory $financeDir `
                    -WindowStyle Hidden `
                    -RedirectStandardOutput $financeOutLog `
                    -RedirectStandardError $financeLog
            }
        }
    } catch {
        ('{0:o} [finance-upstream] {1}' -f (Get-Date), $_.Exception.Message) |
            Add-Content -LiteralPath (Join-Path $runtime 'upstream-finance.stderr.log') -ErrorAction SilentlyContinue
    }

    # Supervise shared Structure Eval MCP upstream on port 8765 (crash-isolated)
    try {
        $mcpPort = if ($env:FINANCE_MCP_PORT) { [int]$env:FINANCE_MCP_PORT } else { 8765 }
        $financeDir = if ($env:FINANCE_APP_DIR) { $env:FINANCE_APP_DIR } else { 'D:\modular-finance-workbench' }
        if (Test-Path -LiteralPath $financeDir) {
            $mcpListener = Get-NetTCPConnection -State Listen -LocalPort $mcpPort -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if (-not $mcpListener) {
                $financeVenvPython = Join-Path $financeDir '.venv\Scripts\pythonw.exe'
                $financePython = if (Test-Path -LiteralPath $financeVenvPython) { $financeVenvPython } else { $pythonw }
                $mcpLog = Join-Path $runtime 'upstream-structure-mcp.stderr.log'
                $mcpOutLog = Join-Path $runtime 'upstream-structure-mcp.stdout.log'
                $env:MSEE_TRANSPORT = 'streamable-http'
                $env:MSEE_HOST = '127.0.0.1'
                $env:MSEE_PORT = "$mcpPort"
                $env:PYTHONPATH = Join-Path $financeDir 'src'
                Start-Process -FilePath $financePython `
                    -ArgumentList @('-m', 'market_structure_evidence_engine.mcp_server') `
                    -WorkingDirectory $financeDir `
                    -WindowStyle Hidden `
                    -RedirectStandardOutput $mcpOutLog `
                    -RedirectStandardError $mcpLog
            }
        }
    } catch {
        ('{0:o} [structure-mcp-upstream] {1}' -f (Get-Date), $_.Exception.Message) |
            Add-Content -LiteralPath (Join-Path $runtime 'upstream-structure-mcp.stderr.log') -ErrorAction SilentlyContinue
    }
} catch {
    ('{0:o} {1}' -f (Get-Date), $_.Exception.Message) |
        Add-Content -LiteralPath (Join-Path $runtime 'proxy-start-errors.log') -ErrorAction SilentlyContinue
    throw
} finally {
    $lock.Dispose()
}
