import sys
import time
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Set

import cv2
import torch
from picamera2 import Picamera2
from libcamera import controls

from app.config import (
    WEIGHTS, DATA, IMG_SZ, CONF_TH, IOU_TH, DEVICE, DNN,
    CAM_SIZE, SAVE_BASE_DIR, DB_PATH
)
from app.storage import init_db, add_detection, save_detection_image

ROOT = Path(__file__).resolve().parents[1]
YOLOV5_DIR = ROOT / "yolov5"
if str(YOLOV5_DIR) not in sys.path:
    sys.path.append(str(YOLOV5_DIR))

from models.common import DetectMultiBackend
from utils.general import check_img_size, non_max_suppression, scale_coords
from utils.augmentations import letterbox
from utils.torch_utils import select_device


@dataclass
class DetectedObject:
    animal: str
    conf: float
    xyxy: Tuple[int, int, int, int]


class DetectorService:
    def __init__(
        self,
        alarm_conf_th: float = 0.75,
        alarm_hold_sec: float = 2.0,
        alarm_cooldown_sec: float = 30.0,
        save_cooldown_sec: float = 30.0,
        infer_interval_sec: float = 0.20,
        is_alarm_enabled: Optional[Callable[[], bool]] = None,
        on_alarm: Optional[Callable[[DetectedObject, str], None]] = None,
        on_saved: Optional[Callable[[DetectedObject, str], None]] = None,
        allowed_animals: Optional[Set[str]] = None,
    ):
        self.device = select_device(DEVICE)
        self.model = DetectMultiBackend(WEIGHTS, device=self.device, dnn=DNN, data=DATA)
        self.stride, self.names = self.model.stride, self.model.names
        self.imgsz = check_img_size(IMG_SZ, s=self.stride)

        self.picam2: Optional[Picamera2] = None

        self._stop_flag = False
        self._frame_lock = threading.Lock()
        self._last_frame_bgr = None

        self.alarm_conf_th = float(alarm_conf_th)
        self.alarm_hold_sec = float(alarm_hold_sec)
        self.alarm_cooldown_sec = float(alarm_cooldown_sec)

        self.save_cooldown_sec = float(save_cooldown_sec)
        self.infer_interval_sec = float(infer_interval_sec)

        self.save_conf_th = 0.70
        self.save_hold_sec = 2.0

        self.is_alarm_enabled = is_alarm_enabled
        self.on_alarm = on_alarm
        self.on_saved = on_saved

        self.allowed_animals = set(allowed_animals) if allowed_animals else None

        self._last_infer_ts = 0.0
        self._last_alarm_ts = 0.0
        self._last_saved: Dict[str, float] = {}

        self._seen_since: Dict[str, float] = {}
        self._seen_best: Dict[str, DetectedObject] = {}
        self._seen_last: Dict[str, float] = {}
        self._miss_tolerance_sec = 0.35

        init_db(DB_PATH)

    def start(self):
        self._stop_flag = False
        self._last_infer_ts = 0.0
        self._seen_since.clear()
        self._seen_best.clear()
        self._seen_last.clear()

        if self.picam2 is None:
            self.picam2 = Picamera2()
            self.picam2.configure(
                self.picam2.create_video_configuration(
                    main={"size": CAM_SIZE, "format": "RGB888"}
                )
            )

        self.picam2.start()

        for _ in range(30):
            try:
                _ = self.picam2.capture_array()
            except Exception:
                break
            time.sleep(0.05)

        try:
            self.picam2.set_controls({
                "AeEnable": True,
                "AwbEnable": True,
                "AwbMode": controls.AwbModeEnum.Tungsten,
                "Brightness": 0.0,
                "Contrast": 1.10,
                "Saturation": 1.05,
                "Sharpness": 1.0,
                "ExposureCompensation": 0,
            })
        except Exception:
            pass

        time.sleep(1.0)

        gains = None
        try:
            meta = self.picam2.capture_metadata()
            gains = meta.get("ColourGains", None)
        except Exception:
            gains = None

        if gains and isinstance(gains, (list, tuple)) and len(gains) == 2:
            try:
                self.picam2.set_controls({
                    "AwbEnable": False,
                    "ColourGains": (float(gains[0]), float(gains[1])),
                })
            except Exception:
                pass

    def stop(self):
        self._stop_flag = True
        try:
            if self.picam2 is not None:
                self.picam2.stop()
        except Exception:
            pass
        try:
            if self.picam2 is not None:
                self.picam2.close()
        except Exception:
            pass
        self.picam2 = None
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass

    def get_last_frame_bgr(self):
        with self._frame_lock:
            if self._last_frame_bgr is None:
                return None
            return self._last_frame_bgr.copy()

    def _infer(self, im0_bgr) -> List[DetectedObject]:
        im = letterbox(im0_bgr, self.imgsz, stride=self.stride, auto=False)[0]
        im = im.transpose((2, 0, 1))[::-1].copy()
        im = torch.from_numpy(im).to(self.device)
        im = im.float() / 255.0
        if im.ndim == 3:
            im = im[None]

        pred = self.model(im, augment=False, visualize=False)
        pred = non_max_suppression(pred, CONF_TH, IOU_TH, classes=None, agnostic=False, max_det=1000)

        out: List[DetectedObject] = []
        for det in pred:
            if len(det):
                det[:, :4] = scale_coords(im.shape[2:], det[:, :4], im0_bgr.shape).round()
                for *xyxy, conf, cls in det:
                    animal = self.names[int(cls)]
                    if self.allowed_animals is not None and animal not in self.allowed_animals:
                        continue
                    x1, y1, x2, y2 = map(int, xyxy)
                    out.append(DetectedObject(animal, float(conf), (x1, y1, x2, y2)))
        return out

    def _can_alarm(self, now: float) -> bool:
        return (now - self._last_alarm_ts) >= self.alarm_cooldown_sec

    def _can_save(self, animal: str, now: float) -> bool:
        last = self._last_saved.get(animal, 0.0)
        return (now - last) >= self.save_cooldown_sec

    def _save_event(self, det: DetectedObject, im0_bgr) -> Optional[str]:
        rel_path = save_detection_image(im0_bgr, base_dir=SAVE_BASE_DIR, animal=det.animal)
        add_detection(DB_PATH, det.animal, float(det.conf), rel_path)
        self._last_saved[det.animal] = time.time()
        return rel_path

    def run(self):
        try:
            while not self._stop_flag:
                now = time.time()

                if (now - self._last_infer_ts) < self.infer_interval_sec:
                    time.sleep(0.01)
                    continue

                if self.picam2 is None:
                    time.sleep(0.02)
                    continue

                frame = self.picam2.capture_array()
                if frame is None:
                    continue

                if frame.ndim == 3 and frame.shape[2] == 4:
                    im0 = cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)
                else:
                    im0 = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)

                with self._frame_lock:
                    self._last_frame_bgr = im0

                self._last_infer_ts = now

                dets = self._infer(im0)

                for d in dets:
                    animal = d.animal
                    self._seen_last[animal] = now

                    if animal not in self._seen_since:
                        self._seen_since[animal] = now
                        self._seen_best[animal] = d
                    else:
                        best = self._seen_best.get(animal)
                        if best is None or d.conf > best.conf:
                            self._seen_best[animal] = d

                for animal in list(self._seen_since.keys()):
                    last = self._seen_last.get(animal, 0.0)
                    if (now - last) > self._miss_tolerance_sec:
                        self._seen_since.pop(animal, None)
                        self._seen_best.pop(animal, None)
                        self._seen_last.pop(animal, None)

                for animal, since in list(self._seen_since.items()):
                    if (now - since) < self.save_hold_sec:
                        continue
                    best = self._seen_best.get(animal)
                    if best is None:
                        continue
                    if best.conf < self.save_conf_th:
                        continue
                    if not self._can_save(animal, now):
                        continue

                    rel_path = self._save_event(best, im0)
                    if rel_path and self.on_saved:
                        try:
                            self.on_saved(best, rel_path)
                        except Exception:
                            pass

                alarm_enabled = True
                if self.is_alarm_enabled is not None:
                    try:
                        alarm_enabled = bool(self.is_alarm_enabled())
                    except Exception:
                        alarm_enabled = True

                if alarm_enabled and self._can_alarm(now):
                    for animal, since in list(self._seen_since.items()):
                        if (now - since) < self.alarm_hold_sec:
                            continue
                        best = self._seen_best.get(animal)
                        if best is None:
                            continue
                        if best.conf < self.alarm_conf_th:
                            continue

                        rel_path = None
                        try:
                            rel_path = self._save_event(best, im0)
                        except Exception:
                            rel_path = save_detection_image(im0, base_dir=SAVE_BASE_DIR, animal=best.animal)

                        if self.on_alarm:
                            try:
                                self.on_alarm(best, rel_path or "")
                            except Exception:
                                pass

                        self._last_alarm_ts = now
                        self._seen_since.pop(animal, None)
                        self._seen_best.pop(animal, None)
                        self._seen_last.pop(animal, None)
                        break
        finally:
            self.stop()
