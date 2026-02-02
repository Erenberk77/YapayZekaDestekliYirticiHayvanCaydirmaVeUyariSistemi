import os

os.environ["LIBCAMERA_RPI_TUNING_FILE"] = "/usr/share/libcamera/ipa/rpi/pisp/imx708.json"

import threading
import subprocess
import smtplib
from email.message import EmailMessage
import sqlite3

import cv2
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk

from app.detector_service import DetectorService, DetectedObject
from app.storage import (
    get_last_detections,
    init_db,
    load_smtp_settings,
    save_smtp_settings,
    delete_all_detections,
)
from app.config import DB_PATH, ANIMALS

ALARM_MP3_PATH = "media/alarm.mp3"


def _kv_get(db_path: str, key: str, default: str = "") -> str:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    cur.execute("SELECT value FROM settings WHERE key=?", (key,))
    row = cur.fetchone()
    con.close()
    if not row or row[0] is None:
        return default
    return str(row[0])


def _kv_set(db_path: str, key: str, value: str) -> None:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    cur.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    con.commit()
    con.close()


def load_animal_filter(db_path: str) -> set[str]:
    raw = _kv_get(db_path, "allowed_animals", "")
    if not raw.strip():
        return set(ANIMALS)
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return set([p for p in parts if p in ANIMALS]) or set(ANIMALS)


def save_animal_filter(db_path: str, allowed: set[str]) -> None:
    _kv_set(db_path, "allowed_animals", ",".join([a for a in ANIMALS if a in allowed]))


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, smtp_initial, allowed_initial: set[str], on_save):
        super().__init__(master)
        self.title("Ayarlar")
        self.resizable(False, False)
        self.on_save = on_save

        self.var_enabled = tk.BooleanVar(value=bool(smtp_initial.get("enabled", False)))
        self.var_host = tk.StringVar(value=str(smtp_initial.get("host", "")))
        self.var_port = tk.StringVar(value=str(smtp_initial.get("port", 587)))
        self.var_user = tk.StringVar(value=str(smtp_initial.get("user", "")))
        self.var_pass = tk.StringVar(value=str(smtp_initial.get("pass", "")))
        self.var_to = tk.StringVar(value=str(smtp_initial.get("to", "")))
        self.var_tls = tk.BooleanVar(value=bool(smtp_initial.get("tls", True)))

        self.animal_vars: dict[str, tk.BooleanVar] = {}
        for a in ANIMALS:
            self.animal_vars[a] = tk.BooleanVar(value=(a in allowed_initial))

        frm = ttk.Frame(self, padding=12)
        frm.grid(row=0, column=0, sticky="nsew")

        smtp_box = ttk.LabelFrame(frm, text="Mail (SMTP)", padding=10)
        smtp_box.grid(row=0, column=0, sticky="ew")
        smtp_box.columnconfigure(1, weight=1)

        r = 0
        ttk.Checkbutton(smtp_box, text="SMTP Aktif", variable=self.var_enabled).grid(row=r, column=0, columnspan=2, sticky="w")
        r += 1

        ttk.Label(smtp_box, text="Host").grid(row=r, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(smtp_box, textvariable=self.var_host, width=35).grid(row=r, column=1, sticky="w", pady=3)
        r += 1

        ttk.Label(smtp_box, text="Port").grid(row=r, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(smtp_box, textvariable=self.var_port, width=10).grid(row=r, column=1, sticky="w", pady=3)
        r += 1

        ttk.Label(smtp_box, text="Kullanici (mail)").grid(row=r, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(smtp_box, textvariable=self.var_user, width=35).grid(row=r, column=1, sticky="w", pady=3)
        r += 1

        ttk.Label(smtp_box, text="Uygulama Sifresi").grid(row=r, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(smtp_box, textvariable=self.var_pass, show="*", width=35).grid(row=r, column=1, sticky="w", pady=3)
        r += 1

        ttk.Label(smtp_box, text="Alici (to)").grid(row=r, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(smtp_box, textvariable=self.var_to, width=35).grid(row=r, column=1, sticky="w", pady=3)
        r += 1

        ttk.Checkbutton(smtp_box, text="TLS Kullan", variable=self.var_tls).grid(row=r, column=0, columnspan=2, sticky="w")
        r += 1

        filter_box = ttk.LabelFrame(frm, text="Hayvan Filtreleri (Sadece secililer tespit edilsin)", padding=10)
        filter_box.grid(row=1, column=0, sticky="ew", pady=(10, 0))

        cols = 3
        for i, a in enumerate(ANIMALS):
            rr = i // cols
            cc = i % cols
            ttk.Checkbutton(filter_box, text=a.capitalize(), variable=self.animal_vars[a]).grid(row=rr, column=cc, sticky="w", padx=6, pady=3)

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="Kaydet", command=self._save).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Iptal", command=self.destroy).pack(side="right")

        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _save(self):
        try:
            port = int(self.var_port.get().strip() or "587")
        except Exception:
            messagebox.showerror("Hata", "Port sayi olmali.")
            return

        allowed = {a for a, v in self.animal_vars.items() if bool(v.get())}
        if not allowed:
            messagebox.showerror("Hata", "En az 1 hayvan secmelisin.")
            return

        payload = {
            "smtp": {
                "enabled": bool(self.var_enabled.get()),
                "host": self.var_host.get().strip(),
                "port": port,
                "user": self.var_user.get().strip(),
                "pass": self.var_pass.get().strip(),
                "to": self.var_to.get().strip(),
                "tls": bool(self.var_tls.get()),
            },
            "allowed_animals": allowed,
        }

        try:
            self.on_save(payload)
            self.destroy()
        except Exception as e:
            messagebox.showerror("Hata", str(e))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Bitirme - Yirtici Tespit Paneli")
        self.geometry("980x680")

        init_db(DB_PATH)

        self.detector: DetectorService | None = None
        self.detector_thread: threading.Thread | None = None
        self.running = False

        self.camera_show = tk.BooleanVar(value=True)
        self.alarm_enabled = tk.BooleanVar(value=True)

        self._smtp = load_smtp_settings(DB_PATH)
        self._allowed_animals = load_animal_filter(DB_PATH)

        self._alarm_proc: subprocess.Popen | None = None

        self._build_ui()
        self._refresh_list()
        self._camera_loop()

    def _build_ui(self):
        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")

        self.btn_start = ttk.Button(top, text="Canli Tespiti Baslat", command=self.start_detection)
        self.btn_start.pack(side="left")

        self.btn_stop = ttk.Button(top, text="Durdur", command=self.stop_detection, state="disabled")
        self.btn_stop.pack(side="left", padx=(8, 0))

        ttk.Checkbutton(top, text="Alarm Aktif", variable=self.alarm_enabled).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(top, text="Kamera Goster", variable=self.camera_show).pack(side="left", padx=(12, 0))

        ttk.Button(top, text="Sustur", command=self.stop_alarm).pack(side="left", padx=(12, 0))

        ttk.Button(top, text="Ayarlar", command=self.open_settings).pack(side="right")
        ttk.Button(top, text="Kayitlari Sil", command=self.clear_records).pack(side="right", padx=(0, 8))

        mid = ttk.Frame(self, padding=10)
        mid.pack(fill="both", expand=True)

        left = ttk.Frame(mid)
        left.pack(side="left", fill="y")

        ttk.Label(left, text="Tespitler").pack(anchor="w")
        self.listbox = tk.Listbox(left, width=42, height=28)
        self.listbox.pack(fill="y", expand=False)
        self.listbox.bind("<<ListboxSelect>>", self.on_select)

        right = ttk.Frame(mid)
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))

        cam_box = ttk.LabelFrame(right, text="Kamera Onizleme", padding=8)
        cam_box.pack(fill="x")
        self.preview_label = ttk.Label(cam_box)
        self.preview_label.pack(fill="x")

        photo_box = ttk.LabelFrame(right, text="Secili Kayit Fotograf", padding=8)
        photo_box.pack(fill="both", expand=True, pady=(10, 0))
        self.photo_label = ttk.Label(photo_box)
        self.photo_label.pack(fill="both", expand=True)

        bottom = ttk.Frame(self, padding=10)
        bottom.pack(fill="x")

        self.status_var = tk.StringVar(value="Durum: Beklemede")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="right")

        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass

    def open_settings(self):
        SettingsDialog(self, self._smtp, self._allowed_animals, self._save_settings)

    def _save_settings(self, payload: dict):
        smtp = payload["smtp"]
        allowed = payload["allowed_animals"]

        save_smtp_settings(DB_PATH, smtp)
        self._smtp = smtp

        save_animal_filter(DB_PATH, allowed)
        self._allowed_animals = allowed

        messagebox.showinfo("OK", "Ayarlar kaydedildi.\n(Degisiklikler sonraki baslatmada gecerli.)")

    def _refresh_list(self):
        try:
            self.listbox.delete(0, tk.END)
            rows = get_last_detections(60, db_path=DB_PATH)
            for r in rows:
                self.listbox.insert(tk.END, f"#{r.id}  {r.created_at}  {r.animal}  %{int(r.confidence*100)}")
        except Exception:
            pass
        self.after(1000, self._refresh_list)

    def on_select(self, evt=None):
        try:
            idx = self.listbox.curselection()
            if not idx:
                return
            rows = get_last_detections(60, db_path=DB_PATH)
            row = rows[idx[0]]
            if row.image_path and os.path.exists(row.image_path):
                img = Image.open(row.image_path)
                img.thumbnail((520, 520))
                tkimg = ImageTk.PhotoImage(img)
                self.photo_label.config(image=tkimg)
                self.photo_label.image = tkimg
        except Exception:
            pass

    def clear_records(self):
        n = delete_all_detections(db_path=DB_PATH, delete_files=True)
        messagebox.showinfo("Temizlendi", f"{n} kayit silindi.")

    def _is_alarm_enabled(self) -> bool:
        return bool(self.alarm_enabled.get())

    def stop_alarm(self):
        try:
            if self._alarm_proc and self._alarm_proc.poll() is None:
                self._alarm_proc.terminate()
        except Exception:
            pass
        finally:
            self._alarm_proc = None

    def _start_alarm(self):
        if self._alarm_proc and self._alarm_proc.poll() is None:
            return
        try:
            self._alarm_proc = subprocess.Popen(["mpg123", "-q", "--loop", "-1", ALARM_MP3_PATH])
        except Exception:
            self._alarm_proc = None

    def _send_email_with_image(self, det: DetectedObject, image_path: str):
        if not self._smtp.get("enabled"):
            return
        if not self._smtp.get("host") or not self._smtp.get("user") or not self._smtp.get("pass") or not self._smtp.get("to"):
            return

        msg = EmailMessage()
        msg["Subject"] = f"Tespit: {det.animal} (%{int(det.conf*100)})"
        msg["From"] = self._smtp["user"]
        msg["To"] = self._smtp["to"]
        msg.set_content(f"{det.animal} tespit edildi. Confidence: {det.conf:.2f}\nFoto: {image_path}")

        try:
            with open(image_path, "rb") as f:
                data = f.read()
            msg.add_attachment(data, maintype="image", subtype="jpeg", filename=os.path.basename(image_path))
        except Exception:
            pass

        try:
            if self._smtp.get("tls", True):
                with smtplib.SMTP(self._smtp["host"], int(self._smtp["port"])) as s:
                    s.starttls()
                    s.login(self._smtp["user"], self._smtp["pass"])
                    s.send_message(msg)
            else:
                with smtplib.SMTP_SSL(self._smtp["host"], int(self._smtp["port"])) as s:
                    s.login(self._smtp["user"], self._smtp["pass"])
                    s.send_message(msg)
        except Exception:
            pass

    def _on_saved(self, det: DetectedObject, image_path: str):
        def _ui():
            if det.conf >= 0.70:
                self._send_email_with_image(det, image_path)
        self.after(0, _ui)

    def _on_alarm(self, det: DetectedObject, image_path: str):
        def _ui():
            self._start_alarm()

            win = tk.Toplevel(self)
            win.title("ALARM")
            win.resizable(False, False)

            ttk.Label(win, text=f"{det.animal} tespit edildi! (%{int(det.conf*100)})", padding=10).pack()

            try:
                if image_path and os.path.exists(image_path):
                    img = Image.open(image_path)
                    img.thumbnail((520, 520))
                    tkimg = ImageTk.PhotoImage(img)
                    lbl = ttk.Label(win, image=tkimg)
                    lbl.image = tkimg
                    lbl.pack(padx=10, pady=(0, 10))
            except Exception:
                pass

            btns = ttk.Frame(win, padding=10)
            btns.pack(fill="x")
            ttk.Button(btns, text="Sustur", command=lambda: (self.stop_alarm(), win.destroy())).pack(side="left")
            ttk.Button(btns, text="Kapat", command=win.destroy).pack(side="right")

            win.grab_set()

        self.after(0, _ui)

    def start_detection(self):
        if self.running:
            return

        self.status_var.set("Durum: Calisiyor")
        self.running = True
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")

        self.detector = DetectorService(
            is_alarm_enabled=self._is_alarm_enabled,
            on_alarm=self._on_alarm,
            on_saved=self._on_saved,
            allowed_animals=set(self._allowed_animals),
        )
        self.detector.start()
        self.detector_thread = threading.Thread(target=self.detector.run, daemon=True)
        self.detector_thread.start()

    def stop_detection(self):
        self.running = False
        self.status_var.set("Durum: Beklemede")
        self.btn_start.config(state="normal")
        self.btn_stop.config(state="disabled")

        self.stop_alarm()

        try:
            if self.detector:
                self.detector.stop()
        except Exception:
            pass
        self.detector = None

    def _camera_loop(self):
        try:
            if self.camera_show.get() and self.detector is not None and self.running:
                frame = self.detector.get_last_frame_bgr()
                if frame is not None:
                    if frame.ndim == 3 and frame.shape[2] == 4:
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGRA2RGB)
                    else:
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

                    img = Image.fromarray(rgb)
                    img.thumbnail((520, 360))
                    tkimg = ImageTk.PhotoImage(img)
                    self.preview_label.config(image=tkimg)
                    self.preview_label.image = tkimg
        except Exception:
            pass

        self.after(120, self._camera_loop)

    def destroy(self):
        try:
            self.stop_detection()
        except Exception:
            pass
        super().destroy()


if __name__ == "__main__":
    App().mainloop()
