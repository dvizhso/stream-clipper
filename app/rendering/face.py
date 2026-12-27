"""Необязательное определение лица (OpenCV) для «умного» кадрирования.

Если opencv-python-headless не установлен или лицо не найдено, рендер
автоматически использует безопасный вариант с размытым фоном.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FaceInfo:
    center_x: float
    center_y: float
    face_w: float
    face_h: float
    frame_w: int
    frame_h: int


def detect_face(video_path: Path, start: float, end: float, samples: int = 5) -> FaceInfo | None:
    """Ищет лицо на нескольких кадрах фрагмента и возвращает усреднённое положение."""
    try:
        import cv2  # type: ignore[import-not-found]
    except Exception:
        return None

    try:
        capture = cv2.VideoCapture(str(video_path))
        if not capture.isOpened():
            return None
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if width <= 0 or height <= 0:
            capture.release()
            return None

        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        classifier = cv2.CascadeClassifier(str(cascade_path))
        if classifier.empty():
            capture.release()
            return None

        duration = max(0.1, end - start)
        boxes: list[tuple[int, int, int, int]] = []
        for index in range(max(1, samples)):
            moment = start + duration * (index + 0.5) / max(1, samples)
            capture.set(cv2.CAP_PROP_POS_MSEC, moment * 1000.0)
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = classifier.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(48, 48))
            if len(faces) == 0:
                continue
            # Берём самое крупное лицо на кадре
            x, y, w, h = max(faces, key=lambda item: int(item[2]) * int(item[3]))
            boxes.append((int(x), int(y), int(w), int(h)))
        capture.release()

        if len(boxes) < 2:
            return None
        boxes.sort(key=lambda item: item[0])
        mid = boxes[len(boxes) // 2]
        x, y, w, h = mid
        return FaceInfo(
            center_x=x + w / 2.0,
            center_y=y + h / 2.0,
            face_w=float(w),
            face_h=float(h),
            frame_w=width,
            frame_h=height,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("Определение лица недоступно: %s", exc)
        return None


def _clamp_region(
    cx: float, cy: float, region_w: float, region_h: float, frame_w: int, frame_h: int, aspect: float
) -> tuple[int, int, int, int]:
    """Вписывает прямоугольник нужных пропорций в кадр, сохраняя центр около (cx, cy)."""
    region_w = max(16.0, min(region_w, float(frame_w)))
    region_h = region_w / aspect
    if region_h > frame_h:
        region_h = float(frame_h)
        region_w = region_h * aspect
    if region_w > frame_w:
        region_w = float(frame_w)
        region_h = region_w / aspect

    x = cx - region_w / 2.0
    y = cy - region_h / 2.0
    x = max(0.0, min(x, frame_w - region_w))
    y = max(0.0, min(y, frame_h - region_h))
    x_i, y_i = int(round(x)), int(round(y))
    w_i, h_i = max(2, int(round(region_w))), max(2, int(round(region_h)))
    w_i -= w_i % 2
    h_i -= h_i % 2
    w_i = max(2, min(w_i, frame_w - x_i if frame_w - x_i >= 2 else frame_w))
    h_i = max(2, min(h_i, frame_h - y_i if frame_h - y_i >= 2 else frame_h))
    return x_i, y_i, w_i, h_i


def face_region_for_template(face: FaceInfo, template: str) -> tuple[int, int, int, int]:
    """Прямоугольник исходника (x, y, w, h) для выбранного шаблона."""
    fw, fh = face.face_w, face.face_h
    if template == "facecam_overlay":
        # Широкое «окно веб-камеры» вокруг лица (16:9)
        box_w = max(fw * 3.4, fh * 3.4 * 16 / 9)
        return _clamp_region(face.center_x, face.center_y, box_w, box_w * 9 / 16, face.frame_w, face.frame_h, 16 / 9)
    if template == "facecam_top":
        # Крупный план лица для верхней панели (16:9)
        box_w = max(fw * 3.8, fh * 3.0 * 16 / 9)
        return _clamp_region(face.center_x, face.center_y, box_w, box_w * 9 / 16, face.frame_w, face.frame_h, 16 / 9)
    # auto_face: вертикальный кроп 9:16 вокруг лица
    box_h = max(fh * 3.2, fw * 3.0 * 16 / 9)
    box_w = box_h * 9 / 16
    return _clamp_region(face.center_x, face.center_y, box_w, box_h, face.frame_w, face.frame_h, 9 / 16)
