"""Imagem do FlightGear capturada direto da janela do processo (Windows Graphics Capture).

O backend já sabe o PID do FlightGear que abriu: acha a janela dele, captura só a
área do desenho (sem barra de título) e serve como MJPEG. Não depende de seletor
do navegador nem de a janela estar visível: funciona com um monitor só, com a
janela atrás de outras e com a página aberta em outro aparelho da rede local.
Minimizada, a janela não gera quadros; aí ela é restaurada atrás de todas, sem
roubar o foco.

Sem Windows ou sem os pacotes windows-capture/opencv-python, available() é False e o /fg/stream
continua com o MJPEG do próprio FlightGear (~7 fps).
"""
from __future__ import annotations

import atexit
import os
import sys
import threading
import time
import weakref
from typing import Iterator, Optional

FPS = float(os.getenv("FG_CAPTURE_FPS", "30"))
JPEG_QUALITY = int(os.getenv("FG_CAPTURE_QUALITY", "80"))
BOUNDARY = "fgframe"

try:
    if sys.platform != "win32":
        raise ImportError("só no Windows")
    import ctypes
    from ctypes import wintypes

    import cv2
    import numpy as np
    from windows_capture import WindowsCapture

    _user32 = ctypes.windll.user32
    _dwmapi = ctypes.windll.dwmapi
    _IMPORT_ERROR: Optional[str] = None
except Exception as exc:  # pragma: no cover - depende da máquina
    _IMPORT_ERROR = str(exc)

_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DPI_PER_MONITOR_V2 = -4
_SW_SHOWNOACTIVATE = 4
_HWND_BOTTOM = 1
_SWP_FLAGS = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE


def available() -> bool:
    return _IMPORT_ERROR is None


def _dpi_aware() -> None:
    """Coordenadas reais da tela (sem a virtualização de DPI) nesta thread."""
    try:
        _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(_DPI_PER_MONITOR_V2))
    except Exception:
        pass


def find_window(pid: int) -> Optional[int]:
    """Maior janela visível do processo, ou None."""
    if not available():
        return None
    found: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _):
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            r = wintypes.RECT()
            _user32.GetWindowRect(hwnd, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > 0:
                found.append((area, int(hwnd)))
        return True

    _user32.EnumWindows(_cb, 0)
    return max(found)[1] if found else None


def client_crop(hwnd: int) -> Optional[tuple[int, int, int, int]]:
    """(x0, y0, x1, y1) da área de desenho dentro do quadro capturado, que cobre os
    limites estendidos da janela (borda e barra de título incluídas)."""
    ext = wintypes.RECT()
    if _dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), _DWMWA_EXTENDED_FRAME_BOUNDS,
                                     ctypes.byref(ext), ctypes.sizeof(ext)) != 0:
        return None
    cr = wintypes.RECT()
    if not _user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(cr)):
        return None
    tl = wintypes.POINT(0, 0)
    _user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(tl))
    x0, y0 = tl.x - ext.left, tl.y - ext.top
    return x0, y0, x0 + cr.right, y0 + cr.bottom


def is_minimized(hwnd: int) -> bool:
    return bool(_user32.IsIconic(wintypes.HWND(hwnd)))


def restore_behind(hwnd: int) -> None:
    """Desminimiza sem ativar e manda para trás de todas as janelas."""
    _user32.ShowWindow(wintypes.HWND(hwnd), _SW_SHOWNOACTIVATE)
    _user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(_HWND_BOTTOM), 0, 0, 0, 0, _SWP_FLAGS)


def encode(frame_bgra, crop: Optional[tuple[int, int, int, int]]) -> bytes:
    h, w = frame_bgra.shape[:2]
    if crop:
        x0, y0, x1, y1 = crop
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w, x1), min(h, y1)
        if x1 - x0 > 16 and y1 - y0 > 16:
            frame_bgra = frame_bgra[y0:y1, x0:x1]
    ok, buf = cv2.imencode(".jpg", np.ascontiguousarray(frame_bgra[:, :, :3]), [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise RuntimeError("falha ao codificar o JPEG")
    return buf.tobytes()


_streams: "weakref.WeakSet[WindowStream]" = weakref.WeakSet()


def shutdown_all() -> None:
    """Para todas as capturas. A thread da captura é nativa: se ainda estiver rodando
    quando o Python encerra, o processo não sai (e o --reload do uvicorn trava)."""
    for ws in list(_streams):
        ws.stop()


atexit.register(shutdown_all)


class WindowStream:
    """Uma captura por janela, dividida entre todos os clientes do MJPEG.
    Liga no primeiro cliente e desliga quando o último sai."""

    def __init__(self, fps: float = FPS):
        _streams.add(self)
        self.interval = 1.0 / max(1.0, fps)
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.hwnd: Optional[int] = None
        self.control = None
        self.clients = 0
        self.jpeg: Optional[bytes] = None
        self.seq = 0
        self.closed = False
        self.gen = 0
        self._last = 0.0

    # ---- captura ----
    # control.stop() espera a thread da captura terminar, e essa thread precisa de
    # self.cond para entregar um quadro: parar sempre FORA do lock (senão trava os dois).
    def _start(self, hwnd: int) -> None:
        """Chamado com self.cond tomado."""
        self.gen += 1
        gen = self.gen
        self.hwnd, self.jpeg, self.seq, self.closed, self._last = hwnd, None, 0, False, 0.0
        cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd)

        @cap.event
        def on_frame_arrived(frame, control):
            if gen != self.gen:  # captura antiga ainda terminando
                return
            now = time.perf_counter()
            if now < self._last:
                return
            # agenda pelo relógio (não "desde o último quadro"): com a janela a ~45 fps,
            # a média fica no alvo em vez de cair para um quadro sim, um não
            self._last = max(self._last + self.interval, now - self.interval)
            _dpi_aware()
            try:
                data = encode(frame.frame_buffer, client_crop(hwnd))
            except Exception as exc:  # pragma: no cover
                print(f"⚠️ Captura do FlightGear: {exc}")
                return
            with self.cond:
                if gen != self.gen:
                    return
                self.jpeg = data
                self.seq += 1
                self.cond.notify_all()

        @cap.event
        def on_closed():
            with self.cond:
                if gen == self.gen:
                    self.closed = True
                    self.cond.notify_all()

        self.control = cap.start_free_threaded()

    def _detach(self):
        """Com self.cond tomado: solta a captura atual e devolve o controle para parar fora do lock."""
        control, self.control, self.hwnd = self.control, None, None
        self.gen += 1
        return control

    @staticmethod
    def _halt(control) -> None:
        if control is not None:
            try:
                control.stop()
            except Exception:
                pass

    def stop(self) -> None:
        with self.cond:
            control = self._detach()
            self.closed = True
            self.cond.notify_all()
        self._halt(control)

    # ---- clientes ----
    def frames(self, hwnd: int, first_frame_timeout: float = 5.0) -> Iterator[bytes]:
        """JPEGs novos conforme chegam. Termina quando a janela fecha ou o cliente sai."""
        old = None
        with self.cond:
            if self.hwnd != hwnd or self.control is None or self.closed:
                old = self._detach()
                self._start(hwnd)
            self.clients += 1
            gen = self.gen
        self._halt(old)
        seen = 0
        waited = 0.0
        try:
            while True:
                with self.cond:
                    if self.closed or self.gen != gen:
                        return
                    if self.seq == seen:
                        self.cond.wait(timeout=1.0)
                    data, seq = self.jpeg, self.seq
                if seq != seen and data is not None:
                    seen, waited = seq, 0.0
                    yield data
                    continue
                waited += 1.0
                _dpi_aware()
                if is_minimized(hwnd):
                    restore_behind(hwnd)
                elif seen == 0 and waited >= first_frame_timeout:
                    return
                elif seen and data is not None and waited >= 1.0:
                    # janela parada (sem quadros novos): reenvia o último para o
                    # navegador não achar que a conexão caiu
                    yield data
        finally:
            control = None
            with self.cond:
                self.clients = max(0, self.clients - 1)
                if self.clients == 0 and self.gen == gen:
                    control = self._detach()
            self._halt(control)


def mjpeg(frames: Iterator[bytes]) -> Iterator[bytes]:
    for jpg in frames:
        yield (b"--" + BOUNDARY.encode() + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
               + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
