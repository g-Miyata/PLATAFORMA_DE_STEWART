# Liga a bancada ao Hermes na VPS.
#
# Sobe o stewart-mcp em HTTP (só em 127.0.0.1 deste PC) e abre um túnel SSH até o
# container stewart-tunnel, que roda no mesmo compose do Hermes
# (deploy/stewart-tunnel.compose.yml):
#   -R  o Hermes alcança o MCP em http://stewart-tunnel:8765/mcp (só na rede do compose)
#   -L  este PC alcança o webhook do Hermes em http://127.0.0.1:8644 (avisos do backend)
# Se a conexão cair, o túnel volta sozinho.
#
# Configuração em interface/mcp-stewart/.env. O backend (start.bat / run-backend.cmd)
# precisa estar rodando à parte.

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

Get-Content (Join-Path $here '.env') | ForEach-Object {
    if ($_ -match '^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*?)\s*$') {
        Set-Item -Path "env:$($Matches[1])" -Value $Matches[2]
    }
}
function Get-Setting([string]$name, [string]$default) {
    $v = [Environment]::GetEnvironmentVariable($name)
    if ($v) { $v } elseif ($default) { $default } else { throw "Falta $name no .env" }
}
$null = Get-Setting 'STEWART_MCP_TOKEN' ''
$target = Get-Setting 'STEWART_VPS_SSH' ''
if ($target -match 'IP_DA_VPS') { throw 'Preencha STEWART_VPS_SSH no .env com o IP ou domínio da VPS.' }
$sshPort = Get-Setting 'STEWART_VPS_SSH_PORT' '2222'
$key = (Get-Setting 'STEWART_SSH_KEY' '~/.ssh/stewart_tunnel') -replace '^~', $HOME
$mcpPort = Get-Setting 'STEWART_MCP_PORT' '8765'
$hookPort = Get-Setting 'HERMES_WEBHOOK_PORT' '8644'
$hookTarget = Get-Setting 'HERMES_WEBHOOK_TARGET' 'hermes-agent:8644'

Write-Host "Subindo stewart-mcp em http://127.0.0.1:$mcpPort/mcp ..."
uv sync --quiet --directory $here
$mcp = Start-Process -FilePath (Join-Path $here '.venv\Scripts\stewart-mcp.exe') -WorkingDirectory $here -NoNewWindow -PassThru `
    -ArgumentList @('--http', '--host', '127.0.0.1', '--port', $mcpPort)

try {
    while ($true) {
        Write-Host "Túnel SSH para ${target}:$sshPort (Ctrl+C para sair) ..."
        ssh -N -p $sshPort -i $key `
            -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new `
            -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 `
            -R "0.0.0.0:${mcpPort}:127.0.0.1:${mcpPort}" `
            -L "127.0.0.1:${hookPort}:${hookTarget}" `
            $target
        Write-Host 'Túnel caiu; tentando de novo em 5 s ...'
        Start-Sleep -Seconds 5
    }
}
finally {
    if (-not $mcp.HasExited) { Stop-Process -Id $mcp.Id -Force }
}
