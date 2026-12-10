"""Avisos da bancada no Telegram (pelo Hermes ou direto pelo bot).

Uma thread olha o estado a cada segundo e avisa quando:
  - ligada: a serial está aberta e o ESP32 está mandando telemetria;
  - desligada: a serial fechou ou a telemetria parou;
  - rotina: uma rotina ou trajetória terminou (ou foi parada), conferindo pela telemetria
    se a plataforma chegou (arrival.py);
  - emergencia: alguém apertou a parada de emergência.

Destino (o primeiro configurado vale):
  STEWART_HERMES_WEBHOOK_URL + STEWART_HERMES_WEBHOOK_SECRET
      rotas de webhook do Hermes com deliver_only (assinatura generic V2); várias URLs
      separadas por vírgula (uma por canal, ex.: Telegram e WhatsApp) com o mesmo segredo;
  STEWART_TELEGRAM_BOT_TOKEN + STEWART_TELEGRAM_CHAT_ID
      direto na API do Telegram.
Opcionais:
  STEWART_NOTIFY_EVENTS  lista separada por vírgula (padrão: ligada,desligada,rotina,emergencia)
  STEWART_NOTIFY_SIM=1   avisa também com a porta SIMULADOR (padrão: só a bancada real)
As variáveis podem ficar em interface/backend/.env (fora do git).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from fastapi import APIRouter, HTTPException

from arrival import ArrivalWatcher

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name(".env"))
except ImportError:  # python-dotenv é opcional
    pass

ALL_EVENTS = ("ligada", "desligada", "rotina", "emergencia")
TELEMETRY_ON_S = 2.0    # telemetria mais nova que isso conta como ligada
OFF_AFTER_S = 5.0       # sem telemetria por esse tempo conta como desligada
CHECK_S = 1.0


def _sign_v2(secret: str, timestamp: str, body: bytes) -> str:
    """Assinatura generic V2 do webhook do Hermes: HMAC-SHA256 hex de "<timestamp>.<body>"."""
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


class Notifier:
    def __init__(self, state: Callable[[], dict]):
        """state() devolve {open, simulated, port, telemetry_ts, routine: {running, routine, name, outcome},
        track: {ts, Y, sp}, sp_cmd_ts}."""
        self._state = state
        self.webhook_urls = [u.strip() for u in os.environ.get("STEWART_HERMES_WEBHOOK_URL", "").split(",") if u.strip()]
        self.webhook_secret = os.environ.get("STEWART_HERMES_WEBHOOK_SECRET", "").strip()
        self.tg_token = os.environ.get("STEWART_TELEGRAM_BOT_TOKEN", "").strip()
        self.tg_chat = os.environ.get("STEWART_TELEGRAM_CHAT_ID", "").strip()
        raw = os.environ.get("STEWART_NOTIFY_EVENTS", ",".join(ALL_EVENTS))
        self.events = {e.strip() for e in raw.split(",") if e.strip() in ALL_EVENTS}
        self.include_sim = os.environ.get("STEWART_NOTIFY_SIM") == "1"
        self.last_error: Optional[str] = None
        self.last_sent: Optional[dict] = None
        self._queue: "queue.Queue[tuple[str, str]]" = queue.Queue(maxsize=50)
        self._powered = False
        self._off_since: Optional[float] = None
        # confere o fim de cada movimento mesmo sem destino de aviso (o MCP lê o resultado)
        self.arrival = ArrivalWatcher()
        self._estop_at = 0.0
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def target(self) -> Optional[str]:
        if self.webhook_urls and self.webhook_secret:
            return "hermes"
        if self.tg_token and self.tg_chat:
            return "telegram"
        return None

    def start(self):
        if self._threads:
            return
        fns = [self._watch] + ([self._deliver] if self.target else [])
        for fn in fns:
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self._threads.append(t)
        if self.target:
            print(f"🔔 Avisos ligados ({self.target}): {', '.join(sorted(self.events))}")

    def stop(self):
        self._stop.set()

    def notify(self, event: str, text: str):
        if event == "emergencia":
            self._estop_at = time.time()
        if self.target is None or event not in self.events:
            return
        try:
            self._queue.put_nowait((event, text))
        except queue.Full:
            pass

    # ---------------- observação do estado ----------------
    def _watch(self):
        while not self._stop.wait(CHECK_S):
            try:
                self.check(time.time())
            except Exception as e:  # a thread não pode morrer por um erro de leitura
                self.last_error = f"watch: {e}"

    def check(self, now: float):
        s = self._state()
        muted = bool(s.get("simulated")) and not self.include_sim
        done = self.arrival.check(now, s)
        if done and not muted and now - self._estop_at > 5.0:  # a emergência já avisou
            self.notify("rotina", done["text"])
        if muted:
            self._powered = False
            return
        ts = s.get("telemetry_ts")
        alive = bool(s.get("open")) and ts is not None and now - ts < TELEMETRY_ON_S
        where = "simulador" if s.get("simulated") else (s.get("port") or "serial")
        if alive:
            self._off_since = None
            if not self._powered:
                self._powered = True
                self.notify("ligada", f"🟢 Plataforma ligada ({where}). Pode mandar comandos.")
        elif self._powered:
            if not s.get("open"):
                self._powered = False
                self.notify("desligada", "🔴 Plataforma desconectada (porta serial fechada).")
            else:
                self._off_since = self._off_since or now
                if now - self._off_since >= OFF_AFTER_S:
                    self._powered = False
                    self.notify("desligada", f"🔴 Plataforma desligada: sem telemetria há {now - self._off_since:.0f} s.")


    # ---------------- envio ----------------
    def _deliver(self):
        while not self._stop.is_set():
            try:
                event, text = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                self.send(event, text)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                print(f"⚠️ Aviso '{event}' não enviado: {self.last_error}")

    def send(self, event: str, text: str) -> dict:
        """Envia já (bloqueia). Levanta exceção se o destino recusar."""
        reqs = []
        if self.target == "hermes":
            # uma rota por canal (ex.: .../stewart-telegram,.../stewart-whatsapp), mesmo segredo
            body = json.dumps({"event": event, "message": text}, ensure_ascii=False).encode()
            ts = str(int(time.time()))
            for url in self.webhook_urls:
                reqs.append(urllib.request.Request(url, data=body, method="POST", headers={
                    "Content-Type": "application/json",
                    "X-Webhook-Timestamp": ts,
                    "X-Webhook-Signature-V2": _sign_v2(self.webhook_secret, ts, body),
                }))
        elif self.target == "telegram":
            body = json.dumps({"chat_id": self.tg_chat, "text": text}).encode()
            reqs.append(urllib.request.Request(
                f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
                data=body, method="POST", headers={"Content-Type": "application/json"},
            ))
        else:
            raise RuntimeError("Nenhum destino de aviso configurado.")
        statuses, errors = [], []
        for req in reqs:
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    statuses.append(resp.status)
            except urllib.error.HTTPError as e:
                errors.append(f"{req.full_url.rsplit('/', 1)[-1]}: HTTP {e.code}")
            except OSError as e:
                errors.append(f"{req.full_url.rsplit('/', 1)[-1]}: {e}")
        if errors:
            raise RuntimeError(f"{self.target} recusou: {'; '.join(errors)}")
        self.last_error = None
        self.last_sent = {"event": event, "text": text, "at": time.time()}
        return {"status": statuses}

    def info(self) -> dict:
        return {
            "target": self.target,
            "events": sorted(self.events),
            "include_sim": self.include_sim,
            "powered": self._powered,
            "last_sent": self.last_sent,
            "last_result": self.arrival.last,
            "last_error": self.last_error,
        }


def create_router(notifier: Notifier) -> APIRouter:
    router = APIRouter(prefix="/notify", tags=["avisos"])

    @router.get("/status")
    def notify_status():
        """Destino configurado, eventos ligados e o último envio."""
        return notifier.info()

    @router.post("/test")
    def notify_test():
        """Manda uma mensagem de teste agora."""
        if notifier.target is None:
            raise HTTPException(status_code=409, detail="Configure STEWART_HERMES_WEBHOOK_URL/SECRET ou STEWART_TELEGRAM_BOT_TOKEN/CHAT_ID.")
        try:
            return notifier.send("teste", "🔔 Teste de aviso da Plataforma de Stewart.")
        except Exception as e:
            raise HTTPException(status_code=502, detail=str(e))

    return router
