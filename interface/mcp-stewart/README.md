# Stewart MCP

Servidor MCP (Model Context Protocol) da Plataforma de Stewart. Deixa um agente, como o Hermes no Telegram ou o Claude Code, consultar o estado da bancada e mandar rotinas e poses. Ele conversa com a API do backend (`interface/backend/app.py`, padrão `http://127.0.0.1:8001`). Junto com ele, o backend ganhou avisos no Telegram: plataforma ligada, desligada, rotina terminou e parada de emergência.

Toda ordem de movimento passa antes pela checagem do backend: `/motion/check` para rotinas e trajetória com `dry_run` para poses. Nada que passe do alcance, dos limites da mecânica (curso, cardãs, folga entre pernas) ou da velocidade dos atuadores (~12 mm/s) chega à bancada. Quando uma rotina não cabe, a resposta diz o motivo e até onde dá.

## Ferramentas

| Ferramenta | O que faz |
| --- | --- |
| `status` | Conectada/ligada, pose atual em relação ao home, cursos, rotina em andamento, cueing, calibração e `ultimo_movimento` (se chegou, conferido pela telemetria) |
| `get_limits` | Alcance de cada eixo a partir do home e inclinação máxima |
| `list_routines` | Rotinas prontas (onda, senoides em z/pitch/roll/yaw/x/y, círculo, hélice), com faixas e padrões |
| `routine_options` | Intensidades suave/média/forte que cabem (frequência já ajustada à velocidade dos atuadores) e durações, para virar botões |
| `start_routine` | Inicia uma rotina por nome ou apelido ("onda", "mar", "giro"...) com intensidade e duração; recusa o que não cabe |
| `check_pose` | Confere uma pose sem mover |
| `move_to` | Vai a uma pose (mm e graus em relação ao home) saindo da pose atual, com perfil suave, e fica lá; com `hold_s`, volta ao home depois |
| `sequence` | Passa por várias poses em ordem (cada uma com `hold_s`), sem voltar ao home entre elas; `return_home` termina no home |
| `go_home` / `stop` | Volta ao home (parando a rotina, se houver) |
| `emergency_stop` | Parada de emergência: congela os atuadores onde estão |
| `list_ports` / `connect` | Portas seriais e conexão (inclui `SIMULADOR`) |

Ficam de fora de propósito: comando serial cru, ganhos de PID, geometria, limites e calibração.

Limitações:

- Poses e sequências partem da pose medida agora (`from_current` em `/motion/trajectory`), com a aproximação calculada pelo backend abaixo de ~10 mm/s nas pernas. Sem telemetria recente, ou com a pose atual fora da área segura (ex.: atuadores recolhidos ao ligar), passam pelo home antes. Rotinas sempre começam no home.
- Enquanto um movimento roda, outro é recusado. Para trocar, use `stop` primeiro.

## Instalação

```powershell
cd interface/mcp-stewart
uv sync
```

No Claude Code, o `.mcp.json` da raiz registra o servidor como `stewart` (stdio).

## Hermes numa VPS (Docker / painel)

O Hermes roda num container longe da bancada. O MCP sobe em HTTP neste PC, só em `127.0.0.1`. Um container pequeno de SSH, o `stewart-tunnel`, entra no mesmo compose do Hermes e recebe um túnel do PC:

```
PC (bancada)                                      VPS: compose do Hermes
backend :8001 ◄── stewart-mcp :8765 ◄──── -R ──── stewart-tunnel:8765 ◄── hermes-agent (MCP)
backend (notify.py) ──► 127.0.0.1:8644 ── -L ───► stewart-tunnel ──► hermes-agent:8644 (webhook) ──► Telegram / WhatsApp
                        └──────────── ssh -p 2222 (só a chave ~/.ssh/stewart_tunnel) ────────────┘
```

Só a porta 2222 do `stewart-tunnel` fica pública. Ela aceita apenas a chave do PC e só para esses dois encaminhamentos: sem shell, sem senha, sem outro destino. O MCP e o webhook ficam na rede interna do compose. Os segredos vão nas variáveis do painel, não no chat.

1. No painel, cole o serviço de [deploy/stewart-tunnel.compose.yml](deploy/stewart-tunnel.compose.yml) no compose do Hermes, ajustando:
   - `HERMES_HOSTPORT`: o nome do serviço do Hermes e a porta do webhook;
   - `networks`: as mesmas do serviço do Hermes, se ele declarar alguma.

   A `TUNNEL_PUBKEY` já é a chave pública deste PC.
2. Nas variáveis de ambiente do painel, crie `STEWART_MCP_TOKEN` e `STEWART_WEBHOOK_SECRET` e passe as duas para o serviço do Hermes:

   ```yaml
   environment:
     STEWART_MCP_TOKEN: ${STEWART_MCP_TOKEN}
     STEWART_WEBHOOK_SECRET: ${STEWART_WEBHOOK_SECRET}
   ```

   Os valores são os mesmos de `STEWART_MCP_TOKEN` em `mcp-stewart/.env` e `STEWART_HERMES_WEBHOOK_SECRET` em `backend/.env`.
3. No `~/.hermes/config.yaml`, dentro do container:

   ```yaml
   mcp_servers:
     stewart:
       url: "http://stewart-tunnel:8765/mcp"
       headers:
         Authorization: "Bearer ${STEWART_MCP_TOKEN}"

   platforms:
     webhook:
       enabled: true
       extra:
         port: 8644            # sem host: escuta na rede do compose
         routes:
           stewart-telegram:
             secret: "${STEWART_WEBHOOK_SECRET}"
             signature: generic
             deliver: "telegram"
             deliver_only: true
             prompt: "{message}"
           stewart-whatsapp:
             secret: "${STEWART_WEBHOOK_SECRET}"
             signature: generic
             deliver: "whatsapp"
             deliver_only: true
             prompt: "{message}"
   ```

   Sem `deliver_extra.chat_id`, o Hermes entrega no canal principal de cada plataforma. Para mandar a outro chat, informe o `chat_id`.
4. Deploy no painel. Libere a porta 2222 no firewall da VPS, se houver.
5. Em `mcp-stewart/.env` neste PC, troque `IP_DA_VPS` em `STEWART_VPS_SSH` pelo IP ou domínio da VPS. Depois, com o backend rodando:

   ```powershell
   .\interface\mcp-stewart\start-hermes-link.ps1
   ```

6. Teste o aviso com `POST http://127.0.0.1:8001/notify/test`. `GET /notify/status` mostra o destino e o último erro.

O aviso de fim de movimento confere a posição medida de cada pistão contra o setpoint: espera enquanto o erro ainda cai e só diz "não chegou" quando ele para de diminuir por 3 s. Ajuste com `STEWART_ARRIVE_TOL_MM` (padrão 5 mm) e `STEWART_ARRIVE_WAIT_S` (espera máxima, padrão 30 s) no `backend/.env`.

Sem o Hermes, o backend também avisa direto pelo bot do Telegram, com `STEWART_TELEGRAM_BOT_TOKEN` e `STEWART_TELEGRAM_CHAT_ID` no `backend/.env`.

## Avisos

`notify.py` no backend olha a bancada a cada segundo:

| Evento | Quando |
| --- | --- |
| `ligada` | Serial aberta e o ESP32 mandando telemetria |
| `desligada` | Serial fechada, ou 5 s sem telemetria |
| `rotina` | Rotina, trajetória ou pose terminou |
| `emergencia` | Parada de emergência |

`STEWART_NOTIFY_EVENTS` escolhe os eventos. Com a porta `SIMULADOR`, nada é avisado, a não ser com `STEWART_NOTIFY_SIM=1`.

## Variáveis

| Variável | Padrão | Uso |
| --- | --- | --- |
| `STEWART_URL` | `http://127.0.0.1:8001` | Backend |
| `STEWART_TIMEOUT` | `15` | Timeout das chamadas (s) |
| `STEWART_MCP_TOKEN` | (nenhum) | Obrigatório no modo `--http` |
| `STEWART_MCP_HOST` / `STEWART_MCP_PORT` | `127.0.0.1` / `8765` | Endereço do modo `--http` |

O `start-hermes-link.ps1` lê ainda `STEWART_VPS_SSH`, `STEWART_VPS_SSH_PORT` (2222), `STEWART_SSH_KEY` (`~/.ssh/stewart_tunnel`) e `HERMES_WEBHOOK_TARGET` (`hermes-agent:8644`).
