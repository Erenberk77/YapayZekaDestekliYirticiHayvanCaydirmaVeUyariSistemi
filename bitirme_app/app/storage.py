import os
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List


@dataclass
class DetectionRow:
    id: int
    created_at: str
    animal: str
    confidence: float
    image_path: str


def init_db(db_path: str) -> None:
    con = sqlite3.connect(db_path)
    cur = con.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS detections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            animal TEXT NOT NULL,
            confidence REAL NOT NULL,
            image_path TEXT
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    con.commit()
    con.close()


def add_detection(*args, **kwargs) -> None:
    db_path = kwargs.get("db_path")

    if len(args) == 4:
        db_path, animal, confidence, image_path = args
    elif len(args) == 3 and db_path:
        animal, confidence, image_path = args
    else:
        raise TypeError("add_detection expects (db_path, animal, confidence, image_path)")

    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute(
        "INSERT INTO detections(created_at, animal, confidence, image_path) "
        "VALUES(datetime('now','localtime'), ?, ?, ?)",
        (str(animal), float(confidence), str(image_path or "")),
    )
    con.commit()
    con.close()


def get_last_detections(limit: int, db_path: str = "data.db") -> List[DetectionRow]:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute(
        "SELECT id, created_at, animal, confidence, image_path "
        "FROM detections ORDER BY id DESC LIMIT ?",
        (int(limit),),
    )
    rows = cur.fetchall()
    con.close()

    out: List[DetectionRow] = []
    for r in rows:
        out.append(
            DetectionRow(
                int(r[0]),
                str(r[1]),
                str(r[2]),
                float(r[3]),
                str(r[4] or ""),
            )
        )
    return out


def _resolve_path(db_path: str, p: str) -> str:
    if not p:
        return p
    if os.path.isabs(p):
        return p
    base = os.path.dirname(os.path.abspath(db_path))
    return os.path.abspath(os.path.join(base, p))


def delete_all_detections(db_path: str = "data.db", delete_files: bool = True) -> int:
    con = sqlite3.connect(db_path)
    cur = con.cursor()

    paths: List[str] = []
    if delete_files:
        cur.execute(
            "SELECT image_path FROM detections "
            "WHERE image_path IS NOT NULL AND image_path != ''"
        )
        paths = [str(x[0]) for x in cur.fetchall()]

    cur.execute("SELECT COUNT(*) FROM detections")
    n = int(cur.fetchone()[0])

    cur.execute("DELETE FROM detections")
    con.commit()
    con.close()

    if delete_files:
        for p in paths:
            try:
                fp = _resolve_path(db_path, p)
                if fp and os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass

    return n


def _set_kv(db_path: str, key: str, value: str) -> None:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    con.commit()
    con.close()


def _get_kv(db_path: str, key: str, default: str = "") -> str:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("SELECT value FROM settings WHERE key=?", (key,))
    row = cur.fetchone()
    con.close()
    if not row or row[0] is None:
        return default
    return str(row[0])


def save_smtp_settings(db_path: str, s: Dict[str, Any]) -> None:
    _set_kv(db_path, "smtp_enabled", "1" if bool(s.get("enabled", False)) else "0")
    _set_kv(db_path, "smtp_host", str(s.get("host", "") or ""))
    _set_kv(db_path, "smtp_port", str(s.get("port", "") or "587"))
    _set_kv(db_path, "smtp_user", str(s.get("user", "") or ""))
    _set_kv(db_path, "smtp_pass", str(s.get("pass", "") or ""))
    _set_kv(db_path, "smtp_to", str(s.get("to", "") or ""))
    _set_kv(db_path, "smtp_tls", "1" if bool(s.get("tls", True)) else "0")


def load_smtp_settings(db_path: str) -> Dict[str, Any]:
    enabled = _get_kv(db_path, "smtp_enabled", "0") == "1"
    host = _get_kv(db_path, "smtp_host", "")
    port = int(_get_kv(db_path, "smtp_port", "587") or "587")
    user = _get_kv(db_path, "smtp_user", "")
    pw = _get_kv(db_path, "smtp_pass", "")
    to = _get_kv(db_path, "smtp_to", "")
    tls = _get_kv(db_path, "smtp_tls", "1") == "1"
    return {
        "enabled": enabled,
        "host": host,
        "port": port,
        "user": user,
        "pass": pw,
        "to": to,
        "tls": tls,
    }


def save_animal_filter(db_path: str, animals: List[str]) -> None:
    val = ",".join([a.strip() for a in (animals or []) if a and a.strip()])
    _set_kv(db_path, "animal_filter", val)


def load_animal_filter(db_path: str) -> List[str]:
    val = (_get_kv(db_path, "animal_filter", "") or "").strip()
    if not val:
        return []
    return [x.strip() for x in val.split(",") if x.strip()]


def save_detection_image(im0_bgr, base_dir: str, animal: str) -> str:
    import time
    import cv2

    date_str = time.strftime("%Y-%m-%d")
    ts = time.strftime("%Y%m%d_%H%M%S")

    out_dir = os.path.join(base_dir, date_str)
    os.makedirs(out_dir, exist_ok=True)

    fn = f"{animal}_{ts}_{int(time.time() * 1000) % 1000}.jpg"
    abs_path = os.path.join(out_dir, fn)

    cv2.imwrite(abs_path, im0_bgr)

    try:
        rel_path = os.path.relpath(abs_path, start=os.getcwd())
    except Exception:
        rel_path = abs_path

    return rel_path
