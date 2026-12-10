"""Cliente HTTP do backend da plataforma (interface/backend/app.py)."""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError


class StewartError(ToolError):
    """Erro devolvido pelo backend (o texto vem do campo detail) ou falta de conexão.
    Como ToolError, a mensagem chega ao modelo (outras exceções viram só "Error executing tool")."""


class StewartClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or os.environ.get("STEWART_URL", "http://127.0.0.1:8001")).rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout or float(os.environ.get("STEWART_TIMEOUT", "15")),
        )

    async def request(self, method: str, path: str, json: Any = None) -> Any:
        try:
            r = await self._http.request(method, path, json=json)
        except httpx.HTTPError as e:
            raise StewartError(
                f"Backend da plataforma não respondeu em {self.base_url} ({type(e).__name__}). "
                "Ele está rodando (start.bat / run-backend.cmd)?"
            ) from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise StewartError(str(detail))
        return r.json() if r.content else None

    async def get(self, path: str) -> Any:
        return await self.request("GET", path)

    async def post(self, path: str, json: Any = None) -> Any:
        return await self.request("POST", path, json=json)
