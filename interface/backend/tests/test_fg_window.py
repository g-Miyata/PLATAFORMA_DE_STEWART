import numpy as np
import pytest

import fg_window

pytestmark = pytest.mark.skipif(not fg_window.available(), reason="captura de janela só no Windows com windows-capture")


def _decode(jpg: bytes) -> np.ndarray:
    import cv2
    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)


def test_encode_crops_to_client_area():
    frame = np.zeros((754, 1282, 4), np.uint8)
    frame[:, :, 2] = 200          # vermelho (BGRA) na janela toda
    frame[33:753, 1:1281, :3] = (40, 160, 40)  # área de desenho em verde
    img = _decode(fg_window.encode(frame, (1, 33, 1281, 753)))
    assert img.shape == (720, 1280, 3)
    b, g, r = img[360, 640]
    assert g > 120 and r < 80  # nada da barra de título vermelha


def test_encode_ignores_bad_crop():
    frame = np.full((100, 200, 4), 128, np.uint8)
    assert _decode(fg_window.encode(frame, (0, 0, 5, 5))).shape == (100, 200, 3)
    assert _decode(fg_window.encode(frame, None)).shape == (100, 200, 3)


def test_mjpeg_frames_parts():
    parts = list(fg_window.mjpeg(iter([b"abc", b"de"])))
    assert parts[0].startswith(b"--" + fg_window.BOUNDARY.encode() + b"\r\nContent-Type: image/jpeg\r\nContent-Length: 3\r\n\r\nabc")
    assert parts[1].endswith(b"de\r\n")


def test_find_window_unknown_pid():
    assert fg_window.find_window(999_999_999) is None
