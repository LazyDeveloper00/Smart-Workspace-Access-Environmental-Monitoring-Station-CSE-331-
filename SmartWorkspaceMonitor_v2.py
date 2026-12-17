import ctypes
from ctypes import wintypes
import json
import os
import threading
import time
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk
import serial
import serial.tools.list_ports
import psutil
import pystray
from PIL import Image, ImageDraw
import subprocess

# Prevent any child process (like nvidia-smi via GPUtil) from flashing a CMD window in --windowed .exe
_orig_popen = subprocess.Popen
class _NoConsolePopen(_orig_popen):
    def __init__(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x08000000  # CREATE_NO_WINDOW
        super().__init__(*args, **kwargs)
subprocess.Popen = _NoConsolePopen
try:
    import GPUtil
except ImportError:
    GPUtil = None

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

LOCAL_CFG_FILE = "workspace_net_config.json"

# Win32 Session Notification Constants
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
NOTIFY_FOR_THIS_SESSION = 0
HWND_MESSAGE = -3


class SmartWorkspaceApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Smart Workspace Security & Telemetry")
        self.geometry("860x770")
        self.resizable(False, False)

        self.ser = None
        self.running = True
        self.is_locked = False
        self.last_rfid_auth_time = 0.0
        self.last_auto_lock_time = 0.0

        self.wifi_ssid = ""
        self.wifi_pass = ""
        self.tg_token = ""
        self.tg_chat_id = ""
        self.win_pass = ""
        self._load_local_cfg()

        self._build_ui()
        self._start_session_listener()

        threading.Thread(target=self._serial_loop, daemon=True).start()
        threading.Thread(target=self._telemetry_loop, daemon=True).start()

        self.protocol("WM_DELETE_WINDOW", self._quit_app)

    # ---------------- LOCAL CONFIG ----------------
    def _load_local_cfg(self):
        if os.path.exists(LOCAL_CFG_FILE):
            try:
                with open(LOCAL_CFG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.wifi_ssid = data.get("ssid", "")
                    self.wifi_pass = data.get("wpass", "")
                    self.tg_token = data.get("token", "")
                    self.tg_chat_id = data.get("chat_id", "")
                    self.win_pass = data.get("win_pass", "")
            except Exception:
                pass

    def _save_local_cfg(self):
        try:
            with open(LOCAL_CFG_FILE, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "ssid": self.wifi_ssid,
                        "wpass": self.wifi_pass,
                        "token": self.tg_token,
                        "chat_id": self.tg_chat_id,
                        "win_pass": self.win_pass,
                    },
                    f,
                )
        except Exception:
            pass

    # ---------------- HELPER: PASSWORD ENTRY + SHOW/HIDE ----------------
    def _create_secret_entry(self, parent, placeholder, initial_value="", width=None, expand=False, padx=(0, 8)):
        wrapper = ctk.CTkFrame(parent, fg_color="transparent")
        wrapper.pack(side="left", fill="x" if expand else "none", expand=expand, padx=padx)

        entry_kwargs = {"show": "•", "placeholder_text": placeholder}
        if width is not None:
            entry_kwargs["width"] = width

        entry = ctk.CTkEntry(wrapper, **entry_kwargs)
        entry.pack(side="left", fill="x" if expand else "none", expand=expand)
        if initial_value:
            entry.insert(0, initial_value)

        state = {"visible": False}

        def toggle_visibility():
            state["visible"] = not state["visible"]
            if state["visible"]:
                entry.configure(show="")
                btn.configure(text="Hide")
            else:
                entry.configure(show="•")
                btn.configure(text="Show")

        btn = ctk.CTkButton(
            wrapper, text="Show", width=48, height=28,
            fg_color="#2C3E50", hover_color="#1A252F",
            command=toggle_visibility
        )
        btn.pack(side="left", padx=(4, 0))
        return entry

    # ---------------- UI CONSTRUCTION ----------------
    def _build_ui(self):
        header = ctk.CTkFrame(self, height=55, corner_radius=0, fg_color="#161922")
        header.pack(fill="x")
        ctk.CTkLabel(
            header, text="SMART WORKSPACE STATION",
            font=ctk.CTkFont(size=18, weight="bold")
        ).pack(side="left", padx=20, pady=12)

        ctk.CTkButton(
            header, text="Minimize to Tray", width=120, height=28,
            fg_color="#2C3E50", hover_color="#1A252F",
            command=self.hide_to_tray
        ).pack(side="right", padx=(6, 18))

        self.conn_badge = ctk.CTkLabel(
            header, text="● DISCONNECTED", text_color="#FF5555",
            font=ctk.CTkFont(size=13, weight="bold")
        )
        self.conn_badge.pack(side="right", padx=10)

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=18, pady=12)

        # 1. Sensor Health Card
        health_card = ctk.CTkFrame(main, corner_radius=12)
        health_card.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            health_card, text="Hardware Sensor Diagnostics",
            font=ctk.CTkFont(size=14, weight="bold")
        ).pack(anchor="w", padx=15, pady=(8, 4))

        badges_row = ctk.CTkFrame(health_card, fg_color="transparent")
        badges_row.pack(fill="x", padx=15, pady=(0, 10))

        self.sensor_labels = {}
        sensors = [
            ("radar", "LD2410C Radar"),
            ("rfid", "MFRC522 RFID"),
            ("dht11", "DHT11 Climate"),
            ("mq135", "MQ-135 Air"),
            ("oled", "SSD1306 OLED"),
        ]
        for key, label in sensors:
            box = ctk.CTkFrame(badges_row, fg_color="#232734", corner_radius=8)
            box.pack(side="left", expand=True, fill="x", padx=4)
            ctk.CTkLabel(box, text=label, font=ctk.CTkFont(size=11)).pack(pady=(5, 0))
            lbl = ctk.CTkLabel(
                box, text="UNKNOWN", text_color="#AAAAAA",
                font=ctk.CTkFont(size=12, weight="bold")
            )
            lbl.pack(pady=(0, 5))
            self.sensor_labels[key] = lbl

        # 2. ESP32 Wi-Fi & Telegram Push Configuration Card
        net_card = ctk.CTkFrame(main, corner_radius=12)
        net_card.pack(fill="x", pady=(0, 10))

        net_header = ctk.CTkFrame(net_card, fg_color="transparent")
        net_header.pack(fill="x", padx=15, pady=(8, 4))
        ctk.CTkLabel(
            net_header, text="ESP32 Wi-Fi & Telegram Settings (Saved to ESP32 Flash)",
            font=ctk.CTkFont(size=14, weight="bold")
        ).pack(side="left")

        self.esp_status_lbl = ctk.CTkLabel(
            net_header, text="ESP32 Wi-Fi: Waiting...", text_color="#AAAAAA",
            font=ctk.CTkFont(size=12, weight="bold")
        )
        self.esp_status_lbl.pack(side="right")

        # Row A: Wi-Fi Credentials (2.4 GHz)
        wifi_row = ctk.CTkFrame(net_card, fg_color="transparent")
        wifi_row.pack(fill="x", padx=15, pady=(4, 6))

        self.wifi_ssid_entry = ctk.CTkEntry(
            wifi_row, width=250, placeholder_text="2.4GHz Wi-Fi / Hotspot SSID"
        )
        self.wifi_ssid_entry.pack(side="left", padx=(0, 8))
        if self.wifi_ssid:
            self.wifi_ssid_entry.insert(0, self.wifi_ssid)

        self.wifi_pass_entry = self._create_secret_entry(
            wifi_row,
            placeholder="Wi-Fi Password",
            initial_value=self.wifi_pass,
            width=210,
            padx=(0, 8),
        )

        ctk.CTkButton(
            wifi_row, text="Save Wi-Fi to ESP32", width=260, command=self.save_wifi_settings
        ).pack(side="left")

        # Row B: Telegram Credentials
        tg_row = ctk.CTkFrame(net_card, fg_color="transparent")
        tg_row.pack(fill="x", padx=15, pady=(0, 10))

        self.tg_token_entry = self._create_secret_entry(
            tg_row,
            placeholder="Telegram Bot Token (@BotFather)",
            initial_value=self.tg_token,
            width=250,
            padx=(0, 8),
        )

        self.tg_chat_entry = ctk.CTkEntry(
            tg_row, width=210, placeholder_text="Numeric Chat ID"
        )
        self.tg_chat_entry.pack(side="left", padx=(0, 8))
        if self.tg_chat_id:
            self.tg_chat_entry.insert(0, self.tg_chat_id)

        ctk.CTkButton(
            tg_row, text="Save Telegram", width=126, command=self.save_telegram_settings
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            tg_row, text="Send Test Alert", width=126, fg_color="#2E7D32", hover_color="#1B5E20",
            command=self.send_test_telegram
        ).pack(side="left")

        # 3. Bottom Two-Column Grid
        mid_row = ctk.CTkFrame(main, fg_color="transparent")
        mid_row.pack(fill="both", expand=True)

        # Left Column: Security, Grace Period & OLED Switch
        sec_card = ctk.CTkFrame(mid_row, corner_radius=12, width=380)
        sec_card.pack(side="left", fill="both", expand=True, padx=(0, 8))

        ctk.CTkLabel(
            sec_card, text="Access, Auto-Lock & Display Control",
            font=ctk.CTkFont(size=14, weight="bold")
        ).pack(anchor="w", padx=15, pady=(10, 6))

        ctk.CTkLabel(sec_card, text="Windows Unlock PIN / Password:", font=ctk.CTkFont(size=12)).pack(anchor="w", padx=15)

        pass_row = ctk.CTkFrame(sec_card, fg_color="transparent")
        pass_row.pack(fill="x", padx=15, pady=(4, 8))

        self.pass_entry = self._create_secret_entry(
            pass_row,
            placeholder="Enter Windows PIN/Password",
            initial_value=self.win_pass,
            expand=True,
            padx=(0, 0),
        )

        ctk.CTkButton(
            sec_card, text="Save Windows Password", command=self.save_password, height=32
        ).pack(fill="x", padx=15, pady=(0, 12))

        self.grace_var = tk.IntVar(value=15)
        self.grace_lbl = ctk.CTkLabel(
            sec_card, text="Auto-Lock Grace Period: 15s (0m 15s)",
            font=ctk.CTkFont(size=12, weight="bold")
        )
        self.grace_lbl.pack(anchor="w", padx=15)

        self.grace_slider = ctk.CTkSlider(
            sec_card, from_=15, to=300, number_of_steps=57,
            variable=self.grace_var, command=self._on_slider_move
        )
        self.grace_slider.pack(fill="x", padx=15, pady=(6, 8))

        ctk.CTkButton(
            sec_card, text="Apply Grace Period", command=self.save_grace_period, height=32
        ).pack(fill="x", padx=15, pady=(0, 10))

        ctk.CTkButton(
            sec_card, text="Switch OLED Page (Weather / Telemetry)",
            fg_color="#34495E", hover_color="#2C3E50",
            command=self.toggle_oled_page, height=32
        ).pack(fill="x", padx=15, pady=(0, 8))

        self.telem_lbl = ctk.CTkLabel(
            sec_card, text="Live PC: CPU 0% | RAM 0% | GPU 0%",
            text_color="#64B5F6", font=ctk.CTkFont(size=12)
        )
        self.telem_lbl.pack(side="bottom", pady=8)

        # Right Column: RFID Card Manager
        rfid_card = ctk.CTkFrame(mid_row, corner_radius=12, width=390)
        rfid_card.pack(side="right", fill="both", expand=True, padx=(8, 0))

        ctk.CTkLabel(
            rfid_card, text="Authorized RFID Cards",
            font=ctk.CTkFont(size=14, weight="bold")
        ).pack(anchor="w", padx=15, pady=(10, 6))

        add_row = ctk.CTkFrame(rfid_card, fg_color="transparent")
        add_row.pack(fill="x", padx=15, pady=(0, 8))

        self.new_user_entry = ctk.CTkEntry(add_row, placeholder_text="User Name (e.g. Aritra)")
        self.new_user_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.enroll_btn = ctk.CTkButton(
            add_row, text="+ Scan Card", width=105, command=self.start_enroll
        )
        self.enroll_btn.pack(side="right")

        self.rfid_list_frame = ctk.CTkScrollableFrame(rfid_card, fg_color="#1E222D")
        self.rfid_list_frame.pack(fill="both", expand=True, padx=15, pady=(0, 10))

    # ---------------- ACTIONS ----------------
    def save_wifi_settings(self):
        ssid = self.wifi_ssid_entry.get().strip()
        wpass = self.wifi_pass_entry.get().strip()
        if not ssid:
            messagebox.showwarning("Missing SSID", "Please enter your 2.4 GHz Wi-Fi or Hotspot name.")
            return
        self.wifi_ssid = ssid
        self.wifi_pass = wpass
        self._save_local_cfg()
        self.esp_status_lbl.configure(text="ESP32 Wi-Fi: Connecting...", text_color="#F1C40F")
        self._send_json({"cmd": "SET_WIFI", "ssid": ssid, "wpass": wpass})
        messagebox.showinfo("Wi-Fi Synced", f"Sent '{ssid}' to ESP32 flash memory. It will connect shortly.")

    def save_telegram_settings(self):
        token = self.tg_token_entry.get().strip()
        chat_id = self.tg_chat_entry.get().strip()
        if not token or not chat_id:
            messagebox.showwarning("Missing Fields", "Please enter both your Telegram Bot Token and numeric Chat ID.")
            return
        self.tg_token = token
        self.tg_chat_id = chat_id
        self._save_local_cfg()
        self._send_json({"cmd": "SET_TG", "token": token, "chat_id": chat_id})
        messagebox.showinfo("Telegram Synced", "Telegram credentials saved locally and pushed to ESP32 flash.")

    def send_test_telegram(self):
        if not self.tg_token or not self.tg_chat_id:
            messagebox.showwarning("Not Configured", "Save your Bot Token and Chat ID first.")
            return
        self._send_json({"cmd": "TEST_TG"})
        messagebox.showinfo("Test Sent", "Test notification command sent to ESP32!")

    def toggle_oled_page(self):
        self._send_json({"cmd": "TOGGLE_PAGE"})

    def _on_slider_move(self, val):
        sec = int(val)
        mins, rem = divmod(sec, 60)
        self.grace_lbl.configure(text=f"Auto-Lock Grace Period: {sec}s ({mins}m {rem:02d}s)")

    def save_password(self):
        pwd = self.pass_entry.get().strip()
        if not pwd:
            messagebox.showwarning("Input Required", "Please enter your Windows login PIN or password.")
            return
        self.win_pass = pwd
        self._save_local_cfg()
        self._send_json({"cmd": "SET_PASS", "pass": pwd})
        messagebox.showinfo("Saved", "Windows unlock password saved to Pico flash memory.")

    def save_grace_period(self):
        sec = int(self.grace_var.get())
        self._send_json({"cmd": "SET_GRACE", "sec": sec})
        messagebox.showinfo("Updated", f"Auto-lock grace period set to {sec} seconds.")

    def start_enroll(self):
        name = self.new_user_entry.get().strip()
        if not name:
            messagebox.showwarning("Name Required", "Enter a user name before scanning a new RFID card.")
            return
        self._send_json({"cmd": "ENROLL_START", "name": name})
        self.enroll_btn.configure(text="Tap Card...", fg_color="#E67E22")

    def delete_rfid(self, uid):
        self._send_json({"cmd": "DEL_RFID", "uid": uid})

    def _refresh_rfid_list(self, users):
        for w in self.rfid_list_frame.winfo_children():
            w.destroy()
        if not users:
            ctk.CTkLabel(
                self.rfid_list_frame, text="No RFID cards registered yet.",
                text_color="#888888"
            ).pack(pady=20)
            return

        for u in users:
            row = ctk.CTkFrame(self.rfid_list_frame, fg_color="#282C3A", corner_radius=8)
            row.pack(fill="x", pady=4)
            ctk.CTkLabel(
                row, text=f"{u['name']}  ({u['uid']})",
                font=ctk.CTkFont(size=12, weight="bold")
            ).pack(side="left", padx=10, pady=6)
            ctk.CTkButton(
                row, text="Remove", width=65, height=24,
                fg_color="#C0392B", hover_color="#962D22",
                command=lambda card_uid=u["uid"]: self.delete_rfid(card_uid)
            ).pack(side="right", padx=8, pady=6)

    # ---------------- SERIAL & TELEMETRY ----------------
    def _find_pico_port(self):
        for port in serial.tools.list_ports.comports():
            desc = (port.description or "").lower()
            if "pico" in desc or "rp2040" in desc or "usb serial" in desc or port.vid == 0x2E8A:
                return port.device
        return None

    def _send_json(self, payload):
        if self.ser and self.ser.is_open:
            try:
                self.ser.write((json.dumps(payload) + "\n").encode("utf-8"))
            except Exception:
                pass

    def _serial_loop(self):
        while self.running:
            if not self.ser or not self.ser.is_open:
                port = self._find_pico_port()
                if port:
                    try:
                        self.ser = serial.Serial(port, 115200, timeout=0.5)
                        time.sleep(1.5)
                        self.after(0, lambda p=port: self.conn_badge.configure(
                            text=f"● CONNECTED ({p})", text_color="#2ECC71"
                        ))
                        self._send_json({"cmd": "GET_STATUS"})
                        self._send_json({"cmd": "SYNC_LOCK", "locked": self.is_locked})
                        if self.tg_token and self.tg_chat_id:
                            self._send_json({"cmd": "SET_TG", "token": self.tg_token, "chat_id": self.tg_chat_id})
                    except Exception:
                        self.ser = None
                time.sleep(2)
                continue

            try:
                line = self.ser.readline().decode("utf-8", errors="ignore").strip()
                if line:
                    self._handle_pico_message(line)
            except Exception:
                self.ser = None
                self.after(0, lambda: self.conn_badge.configure(text="● DISCONNECTED", text_color="#FF5555"))

    def _handle_pico_message(self, line):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return

        if data.get("esp") == "ONLINE":
            self.after(0, lambda: self.esp_status_lbl.configure(
                text="ESP32 Wi-Fi: ONLINE", text_color="#2ECC71"
            ))
            return
        elif data.get("esp") == "WIFI_ERR":
            self.after(0, lambda: self.esp_status_lbl.configure(
                text="ESP32 Wi-Fi: FAILED (Check 2.4GHz)", text_color="#FF5555"
            ))
            return

        evt = data.get("event")
        if evt == "AUTH_UNLOCK":
            self.last_rfid_auth_time = time.time()
        elif evt == "AUTO_LOCK":
            self.last_auto_lock_time = time.time()
        elif evt == "ENROLLED":
            self.after(0, lambda: self.enroll_btn.configure(text="+ Scan Card", fg_color=["#3B8ED0", "#1F6AA5"]))
            self.after(0, lambda: self.new_user_entry.delete(0, "end"))
        elif evt == "STATUS":
            sensors = data.get("sensors", {})
            users = data.get("users", [])
            grace = data.get("grace", 15)

            def update_ui():
                for k, lbl in self.sensor_labels.items():
                    ok = sensors.get(k, False)
                    lbl.configure(
                        text="ONLINE" if ok else "ERROR",
                        text_color="#2ECC71" if ok else "#FF5555"
                    )
                self.grace_var.set(grace)
                self._on_slider_move(grace)
                self._refresh_rfid_list(users)

            self.after(0, update_ui)

    def _telemetry_loop(self):
        while self.running:
            cpu = int(psutil.cpu_percent(interval=1))
            ram = int(psutil.virtual_memory().percent)
            gpu = 0
            if GPUtil:
                try:
                    gpus = GPUtil.getGPUs()
                    if gpus:
                        gpu = int(gpus[0].load * 100)
                except Exception:
                    gpu = 0

            self.after(0, lambda c=cpu, r=ram, g=gpu: self.telem_lbl.configure(
                text=f"Live PC: CPU {c}% | RAM {r}% | GPU {g}%"
            ))
            self._send_json({"cmd": "TELEMETRY", "cpu": cpu, "ram": ram, "gpu": gpu})
            time.sleep(1.5)

    # ---------------- NATIVE WIN32 SESSION LOCK/UNLOCK LISTENER ----------------
    def _start_session_listener(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        wtsapi32 = ctypes.windll.wtsapi32

        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_WTSSESSION_CHANGE:
                if wparam == WTS_SESSION_LOCK and not self.is_locked:
                    self.is_locked = True
                    # Only send MANUAL_LOCK if the Pico didn't just trigger AUTO_LOCK
                    if (time.time() - self.last_auto_lock_time) > 5.0:
                        self._send_json({"cmd": "MANUAL_LOCK"})
                elif wparam == WTS_SESSION_UNLOCK and self.is_locked:
                    self.is_locked = False
                    # Only send UNAUTH_KEY_UNLOCK if an authorized RFID card wasn't just tapped
                    if (time.time() - self.last_rfid_auth_time) > 10.0:
                        self._send_json({"cmd": "UNAUTH_KEY_UNLOCK"})
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        def listener_thread():
            hinst = kernel32.GetModuleHandleW(None)
            class_name = "SmartWorkspaceWin32SessionListener"
            self._wnd_proc_ref = WNDPROC(wnd_proc)  # Keep reference alive so GC never collects it

            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wnd_proc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name

            user32.RegisterClassExW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(
                0, class_name, "SessionListener", 0, 0, 0, 0, 0,
                wintypes.HWND(HWND_MESSAGE), None, hinst, None
            )
            wtsapi32.WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION)

            msg = wintypes.MSG()
            while self.running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            wtsapi32.WTSUnRegisterSessionNotification(hwnd)

        threading.Thread(target=listener_thread, daemon=True).start()

    # ---------------- SYSTEM TRAY & CLEAN EXIT ----------------
    def hide_to_tray(self):
        self.withdraw()
        img = Image.new("RGB", (64, 64), "#1F6AA5")
        d = ImageDraw.Draw(img)
        d.rectangle([16, 16, 48, 48], fill="#FFFFFF")

        menu = pystray.Menu(
            pystray.MenuItem("Open Dashboard", self._show_from_tray, default=True),
            pystray.MenuItem("Exit", self._quit_app)
        )
        self.tray_icon = pystray.Icon("SmartWorkspace", img, "Smart Workspace", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def _show_from_tray(self, icon=None, item=None):
        if hasattr(self, "tray_icon"):
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.after(0, self.deiconify)

    def _quit_app(self, icon=None, item=None):
        self.running = False
        if self.ser and self.ser.is_open:
            try:
                self.ser.close()
            except Exception:
                pass
        if hasattr(self, "tray_icon"):
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.destroy()
        os._exit(0)


if __name__ == "__main__":
    app = SmartWorkspaceApp()
    app.mainloop()