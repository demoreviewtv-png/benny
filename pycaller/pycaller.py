# python -m pip install aiortc av numpy sounddevice pillow soundfile

import asyncio
import base64
import collections
import ctypes
import fractions
import hashlib
import importlib.util
import io
import json
import os
import re
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave

REQUIRED_SPECS: list[tuple[str, str, bool]] = [
    ("aiortc", "aiortc", True),
    ("av", "av", True),
    ("numpy", "numpy", True),
    ("sounddevice", "sounddevice", True),
    ("PIL", "pillow", False),
    ("soundfile", "soundfile", False),
]


def _check_dependencies() -> tuple[list[str], list[str], str]:
    missing_core: list[str] = []
    missing_optional: list[str] = []
    for mod_name, pip_pkg, is_core in REQUIRED_SPECS:
        if importlib.util.find_spec(mod_name) is None:
            if is_core:
                missing_core.append(pip_pkg)
            else:
                missing_optional.append(pip_pkg)
    all_missing = missing_core + missing_optional
    cmd = f'"{sys.executable}" -m pip install ' + " ".join(all_missing) if all_missing else ""
    return missing_core, missing_optional, cmd


_MISSING_CORE, _MISSING_OPTIONAL, INSTALL_ALL_CMD = _check_dependencies()

try:
    import numpy as np
    import sounddevice as sd
    HAS_AUDIO_CORE = True
except ImportError:
    np = None  # type: ignore[assignment]
    sd = None  # type: ignore[assignment]
    HAS_AUDIO_CORE = False
try:
    from aiortc import (
        MediaStreamTrack,
        RTCConfiguration,
        RTCIceServer,
        RTCPeerConnection,
        RTCSessionDescription,
    )
    import av
    HAS_WEBRTC = True
except ImportError:
    RTCPeerConnection = None
    RTCConfiguration = None
    RTCIceServer = None
    RTCSessionDescription = None
    MediaStreamTrack = object  # type: ignore[misc,assignment]
    av = None
    HAS_WEBRTC = False

try:
    from PIL import Image, ImageDraw, ImageGrab, ImageTk
    HAS_PIL = True
except ImportError:
    Image = None
    ImageDraw = None
    ImageGrab = None
    ImageTk = None
    HAS_PIL = False

try:
    import soundfile as sf
    HAS_SOUNDFILE = True
except ImportError:
    sf = None
    HAS_SOUNDFILE = False

SAMPLE_RATE = 48000
CHANNELS = 1
BLOCKSIZE = 960  # 20ms frames at 48kHz
JITTER_BUFFER_MAX = 30
VIDEO_FPS = 15
VIDEO_WIDTH = 640
VIDEO_HEIGHT = 360
MAX_FILE_BYTES = 8 * 1024 * 1024  # 8 MB safety limit for RTDB chunks

DEFAULT_FIREBASE_DB_URL = "https://voxelcraft-ef33f-default-rtdb.firebaseio.com"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = os.path.join(APP_DIR, "pulsecall_contacts.json")
SETTINGS_FILE = os.path.join(APP_DIR, "pulsecall_settings.json")
RECORDINGS_DIR = os.path.join(APP_DIR, "pulsecall_recordings")
FILES_DIR = os.path.join(APP_DIR, "pulsecall_files")

RINGTONE_MODES = ["Classic", "Chime", "Pulse", "Custom File"]

BG_DARK = "#12161f"
BG_CARD = "#1b2230"
BG_INPUT = "#252e40"
FG_TEXT = "#eef2f7"
FG_MUTED = "#94a3b8"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
DANGER = "#ef4444"
DANGER_HOVER = "#dc2626"
SUCCESS = "#22c55e"
WARN = "#f59e0b"


def _ensure_console_window() -> None:
    if os.name != "nt":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        if kernel32.GetConsoleWindow() == 0:
            kernel32.AllocConsole()
            sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
    except Exception:
        pass


def _print_install_notice() -> None:
    if not INSTALL_ALL_CMD:
        return
    print("\n[!] Missing packages detected:")
    if _MISSING_CORE:
        print(f"    Required: {', '.join(_MISSING_CORE)}")
    if _MISSING_OPTIONAL:
        print(f"    Optional (avatars / screen share / MP3/OGG/FLAC ringtones): {', '.join(_MISSING_OPTIONAL)}")
    print("    Run this command to install them all:\n")
    print(f"    {INSTALL_ALL_CMD}\n")


def _load_json_file(path: str, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def _save_json_file(path: str, data) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def _sanitize_fb_key(value: str) -> str:
    cleaned = re.sub(r"[.#$\[\]/\s]+", "_", value.strip())
    return cleaned[:64] or "user"


def _dm_room_id(uid_a: str, uid_b: str) -> str:
    pair = sorted([_sanitize_fb_key(uid_a), _sanitize_fb_key(uid_b)])
    return f"dm_{pair[0]}__{pair[1]}"


def _encode_avatar_file(path: str, size: int = 64) -> str:
    if not path or not os.path.isfile(path):
        return ""
    if HAS_PIL:
        try:
            img = Image.open(path).convert("RGBA")
            img.thumbnail((size, size))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            pass
    try:
        if os.path.getsize(path) <= 120_000:
            with open(path, "rb") as f:
                return base64.b64encode(f.read()).decode("ascii")
    except Exception:
        pass
    return ""


def _decode_avatar_photo(b64_data: str, size: int = 48):
    if not b64_data:
        return None
    try:
        raw = base64.b64decode(b64_data)
        if HAS_PIL:
            img = Image.open(io.BytesIO(raw)).convert("RGBA").resize((size, size))
            mask = Image.new("L", (size, size), 0)
            draw = ImageDraw.Draw(mask)
            draw.ellipse((0, 0, size - 1, size - 1), fill=255)
            out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            out.paste(img, (0, 0), mask)
            return ImageTk.PhotoImage(out)
        else:
            return tk.PhotoImage(data=b64_data)
    except Exception:
        return None


def _avatar_color_for_name(name: str) -> str:
    palette = ["#3b82f6", "#8b5cf6", "#ec4899", "#10b981", "#f59e0b", "#06b6d4", "#ef4444"]
    digest = hashlib.md5((name or "u").encode("utf-8")).hexdigest()
    return palette[int(digest[:2], 16) % len(palette)]


def _list_audio_devices() -> tuple[list[tuple[int | None, str]], list[tuple[int | None, str]]]:
    inputs: list[tuple[int | None, str]] = [(None, "System Default Mic")]
    outputs: list[tuple[int | None, str]] = [(None, "System Default Speaker")]
    if not HAS_AUDIO_CORE:
        return inputs, outputs
    try:
        devices = sd.query_devices()
        for idx, dev in enumerate(devices):
            name = str(dev.get("name") or f"Device {idx}")
            in_ch = int(dev.get("max_input_channels") or 0)
            out_ch = int(dev.get("max_output_channels") or 0)
            if in_ch > 0:
                inputs.append((idx, f"[{idx}] {name}"))
            if out_ch > 0:
                outputs.append((idx, f"[{idx}] {name}"))
    except Exception:
        pass
    return inputs, outputs


def _load_ringtone_audio(path: str):
    if not path or not os.path.isfile(path) or not HAS_AUDIO_CORE:
        return None
    if HAS_SOUNDFILE:
        try:
            data, sr = sf.read(path, dtype="float32", always_2d=True)
            return data, int(sr)
        except Exception:
            pass
    if path.lower().endswith(".wav"):
        try:
            with wave.open(path, "rb") as wf:
                sr = wf.getframerate()
                n_ch = wf.getnchannels()
                sw = wf.getsampwidth()
                raw = wf.readframes(wf.getnframes())
            if sw == 2:
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 1:
                arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif sw == 4:
                arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                return None
            return arr.reshape(-1, n_ch), int(sr)
        except Exception:
            return None
    return None


def _builtin_ringtone_wave(style_name: str):
    sr = SAMPLE_RATE
    if style_name == "Chime":
        notes = [523.25, 659.25, 783.99]
        parts = []
        for freq in notes:
            t = np.linspace(0, 0.22, int(sr * 0.22), endpoint=False, dtype=np.float32)
            env = np.exp(-t * 8.0)
            parts.append((0.20 * env * np.sin(2 * np.pi * freq * t)).reshape(-1, 1))
        return np.vstack(parts), sr
    elif style_name == "Pulse":
        t = np.linspace(0, 0.14, int(sr * 0.14), endpoint=False, dtype=np.float32)
        beep = (0.16 * np.sin(2 * np.pi * 880 * t)).reshape(-1, 1)
        gap = np.zeros((int(sr * 0.08), 1), dtype=np.float32)
        return np.vstack([beep, gap, beep, gap, beep]), sr
    else:
        t = np.linspace(0, 0.22, int(sr * 0.22), endpoint=False, dtype=np.float32)
        tone = (0.14 * np.sin(2 * np.pi * 660 * t)).reshape(-1, 1)
        gap = np.zeros((int(sr * 0.12), 1), dtype=np.float32)
        return np.vstack([tone, gap, tone]), sr


class FirebaseSignalingClient:
    def __init__(self, db_url: str, auth_token: str = "", log_fn=None) -> None:
        self.db_url = (db_url or "").strip().rstrip("/")
        self.auth_token = (auth_token or "").strip()
        self._log = log_fn or (lambda _m: None)

    @property
    def enabled(self) -> bool:
        return bool(self.db_url)

    def _build_url(self, path: str) -> str:
        clean_path = path.lstrip("/")
        if not clean_path.endswith(".json"):
            clean_path += ".json"
        url = f"{self.db_url}/{clean_path}"
        if self.auth_token:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}auth={urllib.parse.quote(self.auth_token)}"
        return url

    def _request(self, method: str, path: str, payload=None, timeout: float = 4.0):
        if not self.enabled:
            return None
        url = self._build_url(path)
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore").strip()
                if not raw or raw == "null":
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            self._log(f"Firebase HTTP {exc.code} on {path}")
            return None
        except Exception as exc:
            self._log(f"Firebase error on {path}: {exc}")
            return None

    def put_user_presence(
        self,
        uid: str,
        username: str,
        online: bool = True,
        in_call: bool = False,
        bio: str = "",
        avatar_b64: str = "",
    ) -> None:
        safe_uid = _sanitize_fb_key(uid)
        self._request(
            "PUT",
            f"pulsecall/users/{safe_uid}",
            {
                "uid": uid,
                "username": username,
                "online": online,
                "in_call": in_call,
                "bio": bio[:80],
                "avatar_b64": avatar_b64,
                "updated_at": time.time(),
            },
        )

    def get_all_users(self) -> dict[str, dict]:
        res = self._request("GET", "pulsecall/users")
        return res if isinstance(res, dict) else {}

    def send_signal(self, target_uid: str, msg_id: str, payload: dict) -> None:
        safe_uid = _sanitize_fb_key(target_uid)
        safe_id = _sanitize_fb_key(msg_id)
        self._request("PUT", f"pulsecall/signals/{safe_uid}/{safe_id}", payload)

    def poll_signals(self, my_uid: str) -> dict[str, dict]:
        safe_uid = _sanitize_fb_key(my_uid)
        res = self._request("GET", f"pulsecall/signals/{safe_uid}")
        return res if isinstance(res, dict) else {}

    def delete_signal(self, my_uid: str, msg_id: str) -> None:
        safe_uid = _sanitize_fb_key(my_uid)
        safe_id = _sanitize_fb_key(msg_id)
        self._request("DELETE", f"pulsecall/signals/{safe_uid}/{safe_id}")

    def send_chat_message(self, room_id: str, msg_id: str, payload: dict) -> None:
        safe_room = _sanitize_fb_key(room_id)
        safe_id = _sanitize_fb_key(msg_id)
        self._request("PUT", f"pulsecall/chats/{safe_room}/{safe_id}", payload)

    def get_chat_messages(self, room_id: str) -> list[dict]:
        safe_room = _sanitize_fb_key(room_id)
        res = self._request("GET", f"pulsecall/chats/{safe_room}")
        if not isinstance(res, dict):
            return []
        msgs = [m for m in res.values() if isinstance(m, dict)]
        msgs.sort(key=lambda m: float(m.get("ts") or 0.0))
        return msgs[-80:]

    def send_file_transfer(self, room_id: str, file_id: str, payload: dict) -> None:
        safe_room = _sanitize_fb_key(room_id)
        safe_id = _sanitize_fb_key(file_id)
        self._request("PUT", f"pulsecall/files/{safe_room}/{safe_id}", payload, timeout=8.0)

    def get_file_transfers(self, room_id: str) -> dict[str, dict]:
        safe_room = _sanitize_fb_key(room_id)
        res = self._request("GET", f"pulsecall/files/{safe_room}", timeout=6.0)
        return res if isinstance(res, dict) else {}


class MicrophoneTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self, frame_queue: asyncio.Queue, sample_rate: int = SAMPLE_RATE, blocksize: int = BLOCKSIZE) -> None:
        super().__init__()
        self._queue = frame_queue
        self._sample_rate = sample_rate
        self._blocksize = blocksize
        self._pts = 0

    async def recv(self) -> "av.AudioFrame":
        if self.readyState != "live":
            raise MediaStreamTrack._MediaStreamError("Track ended")  # type: ignore[attr-defined]
        try:
            pcm_1d = await asyncio.wait_for(self._queue.get(), timeout=0.05)
        except asyncio.TimeoutError:
            pcm_1d = np.zeros((self._blocksize,), dtype=np.int16)

        pcm_2d = pcm_1d.reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(pcm_2d, format="s16", layout="mono")
        frame.sample_rate = self._sample_rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self._sample_rate)
        self._pts += len(pcm_1d)
        return frame


class LiveVideoTrack(MediaStreamTrack):
    """Streams either camera frames or screen-share frames (with fallback frame)."""

    kind = "video"

    def __init__(self, mode: str, preview_cb=None, log_fn=None) -> None:
        super().__init__()
        self.mode = mode  # "camera" or "screen"
        self._preview_cb = preview_cb
        self._log = log_fn or (lambda _m: None)
        self._pts = 0
        self._start = time.monotonic()
        self._screen_warned = False
        self._cam_container = None
        self._cam_iter = None
        if self.mode == "camera" and os.name == "nt" and av is not None:
            try:
                self._cam_container = av.open(
                    "video=Integrated Camera",
                    format="dshow",
                    options={"video_size": f"{VIDEO_WIDTH}x{VIDEO_HEIGHT}"},
                )
                self._cam_iter = self._cam_container.decode(video=0)
            except Exception:
                self._cam_container = None
                self._cam_iter = None

    def _make_fallback_rgb(self) -> np.ndarray:
        elapsed = time.monotonic() - self._start
        if HAS_PIL:
            img = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (27, 34, 48))
            draw = ImageDraw.Draw(img)
            x = int((elapsed * 140) % max(1, VIDEO_WIDTH - 60))
            draw.rectangle((x, 140, x + 60, 200), fill=(59, 130, 246))
            label = "SCREEN SHARE (FALLBACK)" if self.mode == "screen" else "CAMERA (NO WEBCAM)"
            draw.text((20, 20), f"{label}  {elapsed:04.1f}s", fill=(238, 242, 247))
            return np.asarray(img, dtype=np.uint8)
        arr = np.zeros((VIDEO_HEIGHT, VIDEO_WIDTH, 3), dtype=np.uint8)
        arr[:, :, 0] = 27
        arr[:, :, 1] = 34
        arr[:, :, 2] = 48
        return arr

    def _grab_screen_image(self):
        if not HAS_PIL or ImageGrab is None:
            return None
        try:
            return ImageGrab.grab(all_screens=True)
        except TypeError:
            try:
                return ImageGrab.grab()
            except Exception:
                return None
        except Exception:
            try:
                return ImageGrab.grab()
            except Exception:
                return None

    def _capture_rgb_frame(self) -> np.ndarray:
        if self.mode == "screen":
            if not HAS_PIL or ImageGrab is None:
                if not self._screen_warned:
                    self._screen_warned = True
                    self._log(f"Pillow required for desktop capture. Install with: {INSTALL_ALL_CMD}")
                return self._make_fallback_rgb()
            shot = self._grab_screen_image()
            if shot is not None:
                try:
                    resized = shot.convert("RGB").resize((VIDEO_WIDTH, VIDEO_HEIGHT))
                    return np.asarray(resized, dtype=np.uint8)
                except Exception as exc:
                    if not self._screen_warned:
                        self._screen_warned = True
                        self._log(f"Screen frame error: {exc}")
            elif not self._screen_warned:
                self._screen_warned = True
                self._log("Screen grab unavailable — using fallback frame.")
            return self._make_fallback_rgb()

        if self.mode == "camera" and self._cam_iter is not None:
            try:
                vframe = next(self._cam_iter)
                rgb = vframe.to_ndarray(format="rgb24")
                if HAS_PIL:
                    img = Image.fromarray(rgb).resize((VIDEO_WIDTH, VIDEO_HEIGHT))
                    return np.asarray(img, dtype=np.uint8)
                return rgb
            except Exception:
                pass

        return self._make_fallback_rgb()

    async def recv(self) -> "av.VideoFrame":
        if self.readyState != "live":
            raise MediaStreamTrack._MediaStreamError("Track ended")  # type: ignore[attr-defined]
        interval = 1.0 / VIDEO_FPS
        target = self._start + (self._pts + 1) * interval
        delay = target - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        rgb = self._capture_rgb_frame()
        if self._preview_cb:
            try:
                self._preview_cb(rgb)
            except Exception:
                pass
        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, VIDEO_FPS)
        self._pts += 1
        return frame

    def stop(self) -> None:
        if self._cam_container is not None:
            try:
                self._cam_container.close()
            except Exception:
                pass
            self._cam_container = None
            self._cam_iter = None
        super().stop()


class WebRTCFirebaseVoiceEngine:
    def __init__(self, log_fn, on_incoming_ring=None, on_call_state_change=None, on_video_frame=None) -> None:
        self._log = log_fn
        self._on_incoming_ring = on_incoming_ring
        self._on_call_state_change = on_call_state_change
        self._on_video_frame = on_video_frame

        os.makedirs(RECORDINGS_DIR, exist_ok=True)
        os.makedirs(FILES_DIR, exist_ok=True)
        self.recordings_dir = RECORDINGS_DIR
        self.files_dir = FILES_DIR

        settings = _load_json_file(SETTINGS_FILE, {})
        saved_uid = str(settings.get("user_id") or "").strip()
        if not saved_uid:
            saved_uid = f"pc-{uuid.uuid4().hex[:12]}"
        self.user_id: str = saved_uid
        self.username: str = str(settings.get("username") or settings.get("caller_name") or socket.gethostname())
        self.bio: str = str(settings.get("bio") or "Available on PulseCall")
        self.avatar_b64: str = str(settings.get("avatar_b64") or "")
        self.ringtone_mode: str = str(settings.get("ringtone_mode") or "Classic")
        self.ringtone_file: str = str(settings.get("ringtone_file") or "")
        self.ringtone_volume: float = float(settings.get("ringtone_volume", 0.8))
        raw_fb_url = settings.get("firebase_db_url")
        self.firebase_db_url: str = (
            DEFAULT_FIREBASE_DB_URL if raw_fb_url is None else str(raw_fb_url).strip()
        )
        self.firebase_auth_token: str = str(settings.get("firebase_auth_token") or "")

        self.input_device: int | None = settings.get("input_device")
        self.output_device: int | None = settings.get("output_device")
        self.mic_gain: float = float(settings.get("mic_gain", 1.2))
        self.speaker_volume: float = float(settings.get("speaker_volume", 1.0))
        self.ptt_enabled: bool = bool(settings.get("ptt_enabled", False))
        self.ptt_held: bool = False
        self.auto_answer: bool = bool(settings.get("auto_answer", False))
        self.dnd_enabled: bool = bool(settings.get("dnd_enabled", False))
        self.record_calls: bool = bool(settings.get("record_calls", True))
        self.auto_save_contacts: bool = bool(settings.get("auto_save_contacts", True))
        self.save_settings()

        self.firebase = FirebaseSignalingClient(
            db_url=self.firebase_db_url,
            auth_token=self.firebase_auth_token,
            log_fn=self._log,
        )
        self.contacts: list[dict] = self._load_contacts()

        self.shutdown_event = threading.Event()
        self.call_stop_event = threading.Event()
        self.ring_stop_event = threading.Event()
        self.call_lock = threading.Lock()

        self.muted = False
        self.deafened = False
        self.camera_enabled = False
        self.screen_sharing = False
        self.noise_gate = 0.012
        self.level_pct = 0.0

        self.in_call = False
        self.self_loopback_active = False
        self.ringing_out = False
        self.ringing_in = False
        self.call_start_time: float | None = None
        self.pending_ring: dict | None = None
        self.current_recording_path: str | None = None

        self.peers: dict[str, dict] = {}
        self.peers_lock = threading.Lock()
        self.peer_buffers: dict[str, collections.deque] = {}
        self.buffers_lock = threading.Lock()

        self._record_lock = threading.Lock()
        self._recorded_chunks: list = []
        self._saved_file_ids: set[str] = set()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._rtc_thread: threading.Thread | None = None
        self._mic_queues: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self._mic_queues_lock = threading.Lock()
        self._video_track: LiveVideoTrack | None = None

        self.presence_thread: threading.Thread | None = None
        self.mic_capture_thread: threading.Thread | None = None
        self.speaker_thread: threading.Thread | None = None
        self.ringer_thread: threading.Thread | None = None

    def save_settings(self) -> None:
        _save_json_file(
            SETTINGS_FILE,
            {
                "user_id": self.user_id,
                "username": self.username,
                "caller_name": self.username,
                "bio": self.bio,
                "avatar_b64": self.avatar_b64,
                "ringtone_mode": self.ringtone_mode,
                "ringtone_file": self.ringtone_file,
                "ringtone_volume": self.ringtone_volume,
                "firebase_db_url": self.firebase_db_url,
                "firebase_auth_token": self.firebase_auth_token,
                "input_device": self.input_device,
                "output_device": self.output_device,
                "mic_gain": self.mic_gain,
                "speaker_volume": self.speaker_volume,
                "ptt_enabled": self.ptt_enabled,
                "auto_answer": self.auto_answer,
                "dnd_enabled": self.dnd_enabled,
                "record_calls": self.record_calls,
                "auto_save_contacts": self.auto_save_contacts,
            },
        )

    def _load_contacts(self) -> list[dict]:
        data = _load_json_file(CONTACTS_FILE, None)
        cleaned: list[dict] = []
        if isinstance(data, list):
            for c in data:
                if not isinstance(c, dict):
                    continue
                uid = str(c.get("uid") or c.get("ip") or "").strip()
                uname = str(c.get("username") or c.get("name") or uid).strip()
                fav = bool(c.get("favorite", False))
                ringtone = str(c.get("ringtone") or "Default").strip() or "Default"
                ringtone_file = str(c.get("ringtone_file") or "").strip()
                if uid:
                    cleaned.append(
                        {
                            "username": uname,
                            "uid": uid,
                            "favorite": fav,
                            "ringtone": ringtone,
                            "ringtone_file": ringtone_file,
                        }
                    )
        return self._sort_contacts(cleaned)

    @staticmethod
    def _sort_contacts(items: list[dict]) -> list[dict]:
        return sorted(items, key=lambda x: (0 if x.get("favorite") else 1, str(x.get("username", "")).lower()))

    def save_contacts(self) -> None:
        self.contacts = self._sort_contacts(self.contacts)
        _save_json_file(CONTACTS_FILE, self.contacts)

    def add_or_update_contact(self, username: str, uid: str, favorite: bool | None = None) -> None:
        clean_uid = uid.strip()
        if not clean_uid:
            return
        clean_name = username.strip() or clean_uid
        for c in self.contacts:
            if c["uid"].lower() == clean_uid.lower():
                c["username"] = clean_name
                c["uid"] = clean_uid
                if favorite is not None:
                    c["favorite"] = favorite
                break
        else:
            self.contacts.append(
                {
                    "username": clean_name,
                    "uid": clean_uid,
                    "favorite": bool(favorite),
                    "ringtone": "Default",
                    "ringtone_file": "",
                }
            )
        self.save_contacts()

    def set_contact_ringtone(self, uid: str, mode: str, file_path: str = "") -> None:
        for c in self.contacts:
            if c["uid"].lower() == uid.lower():
                c["ringtone"] = mode or "Default"
                c["ringtone_file"] = file_path or ""
                self.save_contacts()
                break

    def get_contact_ringtone(self, uid: str) -> tuple[str, str]:
        for c in self.contacts:
            if c["uid"].lower() == uid.lower():
                mode = str(c.get("ringtone") or "Default")
                rf = str(c.get("ringtone_file") or "")
                if mode != "Default":
                    return mode, rf
                break
        return self.ringtone_mode, self.ringtone_file

    def toggle_favorite_contact(self, uid: str) -> bool:
        for c in self.contacts:
            if c["uid"] == uid:
                c["favorite"] = not bool(c.get("favorite"))
                self.save_contacts()
                return bool(c["favorite"])
        return False

    def remove_contact_by_uid(self, uid: str) -> None:
        self.contacts = [c for c in self.contacts if c["uid"] != uid]
        self.save_contacts()

    def push_my_profile_now(self) -> None:
        if self.firebase.enabled:
            threading.Thread(
                target=lambda: self.firebase.put_user_presence(
                    uid=self.user_id,
                    username=self.username,
                    online=True,
                    in_call=self.in_call,
                    bio=self.bio,
                    avatar_b64=self.avatar_b64,
                ),
                daemon=True,
            ).start()

    def fetch_online_users(self) -> list[dict]:
        if not self.firebase.enabled:
            return []
        raw = self.firebase.get_all_users()
        now = time.time()
        users: list[dict] = []
        for info in raw.values():
            if not isinstance(info, dict):
                continue
            uid = str(info.get("uid") or "").strip()
            if not uid:
                continue
            uname = str(info.get("username") or info.get("name") or uid).strip()
            updated = float(info.get("updated_at") or 0.0)
            is_online = bool(info.get("online", False)) and ((now - updated) < 45.0 if updated > 0 else True)
            users.append(
                {
                    "uid": uid,
                    "username": uname,
                    "online": is_online,
                    "in_call": bool(info.get("in_call", False)),
                    "bio": str(info.get("bio") or ""),
                    "avatar_b64": str(info.get("avatar_b64") or ""),
                    "is_self": uid == self.user_id,
                }
            )
        users.sort(key=lambda u: (0 if u["online"] else 1, 0 if u["is_self"] else 1, u["username"].lower()))
        return users

    def lookup_by_username(self, username: str) -> list[dict]:
        needle = username.strip().lstrip("@").lower()
        if not needle:
            return []
        if needle == self.username.lower() or needle == self.user_id.lower():
            return [{"username": self.username, "uid": self.user_id, "online": True, "source": "self"}]

        matches: list[dict] = []
        seen_uids: set[str] = set()

        for c in self.contacts:
            uname = str(c.get("username", "")).strip()
            uid = str(c.get("uid", "")).strip()
            if uname.lower() == needle or needle in uname.lower():
                key = uid.lower()
                if key and key not in seen_uids:
                    seen_uids.add(key)
                    matches.append({"username": uname or uid, "uid": uid, "online": None, "source": "contact"})

        if self.firebase.enabled:
            users = self.firebase.get_all_users()
            for info in users.values():
                if not isinstance(info, dict):
                    continue
                uname = str(info.get("username") or info.get("name") or "").strip()
                uid = str(info.get("uid", "")).strip()
                if not uid:
                    continue
                if uname.lower() == needle or needle in uname.lower() or uid.lower() == needle:
                    key = uid.lower()
                    if key not in seen_uids:
                        seen_uids.add(key)
                        matches.append(
                            {
                                "username": uname or uid,
                                "uid": uid,
                                "online": bool(info.get("online", False)),
                                "source": "firebase",
                            }
                        )

        matches.sort(key=lambda m: (0 if m["username"].lower() == needle else 1, m["username"].lower()))
        return matches

    def resolve_target_uid(self, raw_target: str) -> tuple[str, str] | None:
        token = raw_target.strip()
        if not token:
            return None
        matches = self.lookup_by_username(token)
        if matches:
            return matches[0]["username"], matches[0]["uid"]
        for c in self.contacts:
            if c["uid"].lower() == token.lower():
                return c["username"], c["uid"]
        if re.fullmatch(r"pc-[0-9a-fA-F]{6,32}", token):
            return token, token
        return None

    def send_chat(self, room_id: str, text: str) -> None:
        clean = text.strip()
        if not clean or not self.firebase.enabled:
            return
        msg_id = f"m_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        self.firebase.send_chat_message(
            room_id,
            msg_id,
            {
                "from_uid": self.user_id,
                "from_username": self.username,
                "text": clean[:600],
                "ts": time.time(),
            },
        )

    def fetch_chat(self, room_id: str) -> list[dict]:
        return self.firebase.get_chat_messages(room_id)

    def send_local_file(self, room_id: str, file_path: str) -> bool:
        if not os.path.isfile(file_path) or not self.firebase.enabled:
            return False
        size = os.path.getsize(file_path)
        if size > MAX_FILE_BYTES:
            self._log(f"File too large ({size} bytes). Max is {MAX_FILE_BYTES} bytes.")
            return False
        filename = os.path.basename(file_path)
        with open(file_path, "rb") as f:
            b64_data = base64.b64encode(f.read()).decode("ascii")
        file_id = f"f_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        self._saved_file_ids.add(file_id)
        self.firebase.send_file_transfer(
            room_id,
            file_id,
            {
                "file_id": file_id,
                "from_uid": self.user_id,
                "from_username": self.username,
                "filename": filename,
                "size": size,
                "data_b64": b64_data,
                "ts": time.time(),
            },
        )
        self.send_chat(room_id, f"[Sent file: {filename} ({size} bytes)]")
        self._log(f"Sent file '{filename}' ({size} bytes)")
        return True

    def sync_incoming_files(self, room_id: str) -> list[str]:
        if not self.firebase.enabled:
            return []
        os.makedirs(self.files_dir, exist_ok=True)
        items = self.firebase.get_file_transfers(room_id)
        saved_paths: list[str] = []
        for fid, info in items.items():
            if not isinstance(info, dict):
                continue
            key = str(info.get("file_id") or fid)
            if key in self._saved_file_ids:
                continue
            self._saved_file_ids.add(key)
            b64_data = str(info.get("data_b64") or "")
            raw_name = os.path.basename(str(info.get("filename") or f"{key}.bin"))
            if not b64_data:
                continue
            try:
                raw_bytes = base64.b64decode(b64_data)
                out_path = os.path.join(self.files_dir, f"{int(time.time())}_{raw_name}")
                with open(out_path, "wb") as f:
                    f.write(raw_bytes)
                saved_paths.append(out_path)
                self._log(f"Saved file locally: {os.path.basename(out_path)} ({len(raw_bytes)} bytes)")
            except Exception as exc:
                self._log(f"Failed saving file '{raw_name}': {exc}")
        return saved_paths

    def toggle_camera(self) -> None:
        if not HAS_WEBRTC:
            self._log(f"Missing packages. Install with: {INSTALL_ALL_CMD}")
            return
        if not self.in_call:
            self._start_local_media_if_needed()
        if self.camera_enabled:
            self.camera_enabled = False
            self._stop_video_track()
            self._log("Camera turned off.")
        else:
            self.screen_sharing = False
            self.camera_enabled = True
            self._start_video_track("camera")
            self._log("Camera turned on.")
        self._notify_state()

    def toggle_screen_share(self) -> None:
        if not HAS_WEBRTC:
            self._log(f"Missing packages. Install with: {INSTALL_ALL_CMD}")
            return
        if not self.in_call:
            self._start_local_media_if_needed()
        if self.screen_sharing:
            self.screen_sharing = False
            self._stop_video_track()
            self._log("Screen sharing stopped.")
        else:
            self.camera_enabled = False
            self.screen_sharing = True
            self._start_video_track("screen")
            self._log("Screen sharing started.")
        self._notify_state()

    def _start_video_track(self, mode: str) -> None:
        self._stop_video_track()
        if not HAS_WEBRTC:
            return
        self._video_track = LiveVideoTrack(
            mode=mode,
            preview_cb=self._on_video_frame,
            log_fn=self._log,
        )
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._attach_video_track_to_peers(self._video_track), self._loop)

    async def _attach_video_track_to_peers(self, track: LiveVideoTrack) -> None:
        with self.peers_lock:
            peer_items = [(uid, dict(info)) for uid, info in self.peers.items() if uid != self.user_id]
        for peer_uid, info in peer_items:
            pc = info.get("pc")
            peer_username = info.get("username") or peer_uid
            if pc is None:
                continue
            try:
                pc.addTrack(track)
                offer = await pc.createOffer()
                await pc.setLocalDescription(offer)
                await asyncio.sleep(0.3)
                local_desc = pc.localDescription
                if local_desc:
                    self.firebase.send_signal(
                        peer_uid,
                        f"reneg_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                        {
                            "type": "RENEGOTIATE_OFFER",
                            "from_uid": self.user_id,
                            "from_username": self.username,
                            "sdp": local_desc.sdp,
                            "sdp_type": local_desc.type,
                        },
                    )
                    self._log(f"Sent screen/video update to @{peer_username}")
            except Exception as exc:
                self._log(f"Video renegotiation error with @{peer_username}: {exc}")

    def _stop_video_track(self) -> None:
        if self._video_track is not None:
            try:
                self._video_track.stop()
            except Exception:
                pass
            self._video_track = None

    def start_firebase_listener(self) -> bool:
        if not HAS_WEBRTC or not HAS_AUDIO_CORE:
            self._log(f"Missing packages. Install with: {INSTALL_ALL_CMD}")
            return False
        if not self.firebase.enabled:
            self._log("Firebase DB URL is not configured.")
            return False

        self._ensure_rtc_loop()
        self._log(f"User ID: {self.user_id} | Username: @{self.username} | Files: {self.files_dir}")

        if self.presence_thread is None or not self.presence_thread.is_alive():
            self.presence_thread = threading.Thread(target=self._firebase_signal_loop, daemon=True)
            self.presence_thread.start()
            self._log("Connected to Firebase WebRTC signaling + Chat + File Transfer.")
        return True

    def _ensure_rtc_loop(self) -> None:
        if self._loop is not None and self._loop.is_running():
            return
        self._loop_ready.clear()

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._loop_ready.set()
            loop.run_forever()

        self._rtc_thread = threading.Thread(target=_runner, daemon=True)
        self._rtc_thread.start()
        self._loop_ready.wait(timeout=3.0)

    def _run_rtc(self, coro) -> None:
        self._ensure_rtc_loop()
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self._loop)

    def _firebase_signal_loop(self) -> None:
        last_presence = 0.0
        while not self.shutdown_event.is_set():
            now = time.monotonic()
            if now - last_presence >= 12.0:
                self.firebase.put_user_presence(
                    uid=self.user_id,
                    username=self.username,
                    online=True,
                    in_call=self.in_call,
                    bio=self.bio,
                    avatar_b64=self.avatar_b64,
                )
                last_presence = now

            inbox = self.firebase.poll_signals(self.user_id)
            for msg_id, msg in inbox.items():
                if not isinstance(msg, dict):
                    self.firebase.delete_signal(self.user_id, msg_id)
                    continue
                sender_uid = str(msg.get("from_uid") or "").strip()
                sender_name = str(msg.get("from_username") or sender_uid or "Peer").strip()
                msg_type = str(msg.get("type") or "").strip()
                if sender_uid:
                    self._handle_signal(msg_type, sender_uid, sender_name, msg)
                self.firebase.delete_signal(self.user_id, msg_id)

            self.shutdown_event.wait(0.8)

    def _register_peer_entry(self, peer_uid: str, peer_username: str, pc=None, state: str = "pending") -> None:
        with self.peers_lock:
            existing = self.peers.get(peer_uid, {})
            self.peers[peer_uid] = {
                "uid": peer_uid,
                "username": peer_username or existing.get("username") or peer_uid,
                "pc": pc if pc is not None else existing.get("pc"),
                "state": state,
            }
        with self.buffers_lock:
            if peer_uid not in self.peer_buffers:
                self.peer_buffers[peer_uid] = collections.deque(maxlen=JITTER_BUFFER_MAX)
        self._notify_state()

    def _handle_signal(self, msg_type: str, sender_uid: str, sender_name: str, msg: dict) -> None:
        is_self = sender_uid == self.user_id

        if msg_type == "RING":
            if self.dnd_enabled and not is_self:
                self._log(f"DND active — auto-declined @{sender_name}.")
                self.firebase.send_signal(
                    sender_uid,
                    f"dec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                    {"type": "DECLINE", "from_uid": self.user_id, "from_username": self.username},
                )
                return

            if self.auto_save_contacts and not is_self:
                self.add_or_update_contact(sender_name, sender_uid)

            if self.in_call and not is_self:
                self._log(f"@{sender_name} joined your group call — connecting WebRTC...")
                self._register_peer_entry(sender_uid, sender_name, state="offering")
                self._run_rtc(self._connect_to_peer_as_offerer(sender_uid, sender_name))
                return

            if self.ringing_in:
                return

            self.ringing_in = True
            self.pending_ring = {"uid": sender_uid, "username": sender_name}
            self.ring_stop_event.clear()

            mode, rfile = self.get_contact_ringtone(sender_uid)
            ring_label = os.path.basename(rfile) if (mode == "Custom File" and rfile) else mode
            self._log(f"Incoming call from @{sender_name} ({sender_uid}) [ringtone: {ring_label}]...")

            if self.auto_answer:
                self._log(f"Auto-answering @{sender_name}...")
                self.accept_pending_ring()
                return

            self.ringer_thread = threading.Thread(
                target=self._play_ringtone_loop,
                args=(mode, rfile),
                daemon=True,
            )
            self.ringer_thread.start()
            self._notify_state()

            if self._on_incoming_ring:
                self._on_incoming_ring(sender_uid, sender_name)

        elif msg_type == "ACCEPT":
            if is_self:
                self.ringing_out = False
                self.ring_stop_event.set()
                self.start_self_loopback()
                return
            if self.auto_save_contacts:
                self.add_or_update_contact(sender_name, sender_uid)
            self._register_peer_entry(sender_uid, sender_name, state="connecting")
            self.ringing_out = False
            self.ring_stop_event.set()
            self._log(f"@{sender_name} accepted — sending WebRTC offer...")
            self._start_local_media_if_needed()
            self._run_rtc(self._connect_to_peer_as_offerer(sender_uid, sender_name))

        elif msg_type == "OFFER":
            if is_self:
                return
            sdp = msg.get("sdp")
            sdp_type = msg.get("sdp_type")
            if isinstance(sdp, str) and isinstance(sdp_type, str):
                self._register_peer_entry(sender_uid, sender_name, state="answering")
                self._start_local_media_if_needed()
                self._run_rtc(self._handle_remote_offer(sender_uid, sender_name, sdp, sdp_type))

        elif msg_type == "RENEGOTIATE_OFFER":
            if is_self:
                return
            sdp = msg.get("sdp")
            sdp_type = msg.get("sdp_type")
            if isinstance(sdp, str) and isinstance(sdp_type, str):
                self._run_rtc(self._handle_renegotiate_offer(sender_uid, sender_name, sdp, sdp_type))

        elif msg_type == "ANSWER":
            if is_self:
                return
            sdp = msg.get("sdp")
            sdp_type = msg.get("sdp_type")
            if isinstance(sdp, str) and isinstance(sdp_type, str):
                self._run_rtc(self._handle_remote_answer(sender_uid, sender_name, sdp, sdp_type))

        elif msg_type == "DECLINE":
            self._log(f"@{sender_name} declined the call.")
            with self.peers_lock:
                self.peers.pop(sender_uid, None)
                remaining = len(self.peers)
            self._notify_state()
            if remaining == 0 and not self.in_call:
                self.hang_up(quiet=True)

        elif msg_type == "BYE":
            self._log(f"@{sender_name} left the call.")
            self._run_rtc(self._close_single_peer(sender_uid))
            with self.peers_lock:
                self.peers.pop(sender_uid, None)
                remaining = len(self.peers)
            with self.buffers_lock:
                self.peer_buffers.pop(sender_uid, None)
            if remaining == 0 and (self.in_call or self.ringing_out):
                self.hang_up()
            else:
                self._notify_state()

    def _create_peer_connection(self, peer_uid: str, peer_username: str) -> "RTCPeerConnection":
        config = RTCConfiguration(
            iceServers=[
                RTCIceServer(urls=["stun:stun.l.google.com:19302"]),
                RTCIceServer(urls=["stun:stun1.l.google.com:19302"]),
            ]
        )
        pc = RTCPeerConnection(configuration=config)

        q: asyncio.Queue = asyncio.Queue(maxsize=30)
        loop = asyncio.get_running_loop()
        with self._mic_queues_lock:
            self._mic_queues.append((loop, q))
        pc.addTrack(MicrophoneTrack(q))

        if self._video_track is not None and (self.camera_enabled or self.screen_sharing):
            pc.addTrack(self._video_track)

        @pc.on("track")
        def on_track(track) -> None:
            if track.kind == "audio":
                self._log(f"Voice stream connected from @{peer_username}")
                asyncio.ensure_future(self._consume_remote_audio_track(peer_uid, peer_username, track))
            elif track.kind == "video":
                self._log(f"Video/screen stream connected from @{peer_username}")
                asyncio.ensure_future(self._consume_remote_video_track(peer_uid, peer_username, track))

        @pc.on("connectionstatechange")
        async def on_connectionstatechange() -> None:
            state = pc.connectionState
            with self.peers_lock:
                if peer_uid in self.peers:
                    self.peers[peer_uid]["state"] = state
            self._notify_state()
            if state == "failed":
                self._log(f"Connection failed with @{peer_username}")

        self._register_peer_entry(peer_uid, peer_username, pc=pc, state="connecting")
        return pc

    async def _connect_to_peer_as_offerer(self, peer_uid: str, peer_username: str) -> None:
        pc = self._create_peer_connection(peer_uid, peer_username)
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        await asyncio.sleep(0.5)
        local_desc = pc.localDescription
        if local_desc:
            self.firebase.send_signal(
                peer_uid,
                f"offer_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                {
                    "type": "OFFER",
                    "from_uid": self.user_id,
                    "from_username": self.username,
                    "sdp": local_desc.sdp,
                    "sdp_type": local_desc.type,
                },
            )
            self._log(f"Sent WebRTC offer to @{peer_username}")

    async def _handle_remote_offer(self, peer_uid: str, peer_username: str, sdp: str, sdp_type: str) -> None:
        pc = self._create_peer_connection(peer_uid, peer_username)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await asyncio.sleep(0.5)
        local_desc = pc.localDescription
        if local_desc:
            self.firebase.send_signal(
                peer_uid,
                f"ans_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                {
                    "type": "ANSWER",
                    "from_uid": self.user_id,
                    "from_username": self.username,
                    "sdp": local_desc.sdp,
                    "sdp_type": local_desc.type,
                },
            )
            self._log(f"Sent WebRTC answer to @{peer_username}")

    async def _handle_renegotiate_offer(self, peer_uid: str, peer_username: str, sdp: str, sdp_type: str) -> None:
        with self.peers_lock:
            info = self.peers.get(peer_uid)
            pc = info.get("pc") if info else None
        if pc is None:
            pc = self._create_peer_connection(peer_uid, peer_username)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await asyncio.sleep(0.3)
        local_desc = pc.localDescription
        if local_desc:
            self.firebase.send_signal(
                peer_uid,
                f"ans_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                {
                    "type": "ANSWER",
                    "from_uid": self.user_id,
                    "from_username": self.username,
                    "sdp": local_desc.sdp,
                    "sdp_type": local_desc.type,
                },
            )

    async def _handle_remote_answer(self, peer_uid: str, peer_username: str, sdp: str, sdp_type: str) -> None:
        with self.peers_lock:
            info = self.peers.get(peer_uid)
            pc = info.get("pc") if info else None
        if pc is not None:
            await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))
            self._register_peer_entry(peer_uid, peer_username, pc=pc, state="connected")
            self._log(f"Connected to @{peer_username}")

    async def _consume_remote_audio_track(self, peer_uid: str, peer_username: str, track) -> None:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        logged_first_packet = False
        while not self.call_stop_event.is_set() and not self.shutdown_event.is_set():
            try:
                frame = await asyncio.wait_for(track.recv(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except Exception:
                break

            try:
                resampled_frames = resampler.resample(frame)
            except Exception as exc:
                self._log(f"Audio resample error: {exc}")
                continue

            for rf in resampled_frames:
                pcm = rf.to_ndarray()
                if pcm.size == 0:
                    continue
                if not logged_first_packet:
                    logged_first_packet = True
                    self._log(f"Receiving voice packets from @{peer_username}")
                mono_float = pcm.reshape(-1).astype(np.float32) / 32768.0
                with self.buffers_lock:
                    if peer_uid not in self.peer_buffers:
                        self.peer_buffers[peer_uid] = collections.deque(maxlen=JITTER_BUFFER_MAX)
                    self.peer_buffers[peer_uid].append(mono_float)

    async def _consume_remote_video_track(self, peer_uid: str, peer_username: str, track) -> None:
        while not self.call_stop_event.is_set() and not self.shutdown_event.is_set():
            try:
                frame = await asyncio.wait_for(track.recv(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except Exception:
                break
            try:
                rgb = frame.to_ndarray(format="rgb24")
                if self._on_video_frame:
                    self._on_video_frame(rgb)
            except Exception:
                pass

    async def _close_single_peer(self, peer_uid: str) -> None:
        with self.peers_lock:
            info = self.peers.pop(peer_uid, None)
        pc = info.get("pc") if info else None
        if pc is not None:
            try:
                await pc.close()
            except Exception:
                pass

    async def _close_all_peers(self) -> None:
        with self.peers_lock:
            pcs = [p.get("pc") for p in self.peers.values() if p.get("pc") is not None]
            self.peers.clear()
        for pc in pcs:
            try:
                await pc.close()
            except Exception:
                pass
        with self._mic_queues_lock:
            self._mic_queues.clear()

    def start_self_loopback(self) -> None:
        self.ring_stop_event.set()
        self.ringing_in = False
        self.ringing_out = False
        self.pending_ring = None
        self.self_loopback_active = True
        self._register_peer_entry(self.user_id, f"{self.username} (Self Loopback)", state="connected")
        self._start_local_media_if_needed()
        self._log("Self loopback active — speak to hear yourself & test mic/recording.")

    def accept_pending_ring(self) -> bool:
        ring = self.pending_ring
        self.ring_stop_event.set()
        self.ringing_in = False
        self.pending_ring = None
        if not ring:
            return False

        if ring["uid"] == self.user_id:
            self.start_self_loopback()
            return True

        self._register_peer_entry(ring["uid"], ring["username"], state="connecting")
        self._start_local_media_if_needed()
        self.firebase.send_signal(
            ring["uid"],
            f"acc_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
            {"type": "ACCEPT", "from_uid": self.user_id, "from_username": self.username},
        )
        self._log(f"Answered @{ring['username']}")
        return True

    def decline_pending_ring(self) -> None:
        ring = self.pending_ring
        self.ring_stop_event.set()
        self.ringing_in = False
        self.pending_ring = None
        if ring and ring["uid"] != self.user_id:
            self.firebase.send_signal(
                ring["uid"],
                f"dec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                {"type": "DECLINE", "from_uid": self.user_id, "from_username": self.username},
            )
            self._log(f"Declined call from @{ring['username']}")
        self._notify_state()

    def ring_targets(self, targets: list[tuple[str, str]], add_to_existing: bool = False) -> bool:
        if not HAS_WEBRTC or not HAS_AUDIO_CORE:
            self._log(f"Missing packages. Install with: {INSTALL_ALL_CMD}")
            return False
        if not targets or not self.firebase.enabled:
            return False

        valid_targets: list[tuple[str, str]] = []
        for uname, uid in targets:
            clean_uid = (uid or "").strip()
            if not clean_uid:
                continue
            valid_targets.append(((uname or clean_uid).strip(), clean_uid))

        if not valid_targets:
            self._log("No valid target user to ring.")
            return False

        if not add_to_existing and (self.in_call or self.ringing_out or self.ringing_in):
            self.hang_up(quiet=True)

        self.call_stop_event.clear()
        self.ring_stop_event.clear()

        if len(valid_targets) == 1 and valid_targets[0][1] == self.user_id and not self.in_call:
            self.start_self_loopback()
            return True

        sent_any = False
        for uname, uid in valid_targets:
            if uid == self.user_id:
                self.self_loopback_active = True
                self._register_peer_entry(self.user_id, f"{self.username} (Self Loopback)", state="connected")
                self._start_local_media_if_needed()
                sent_any = True
                continue
            with self.peers_lock:
                if uid in self.peers and add_to_existing:
                    continue
            self._register_peer_entry(uid, uname, state="ringing")
            self.firebase.send_signal(
                uid,
                f"ring_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                {"type": "RING", "from_uid": self.user_id, "from_username": self.username},
            )
            self._log(f"Ringing @{uname} ({uid})...")
            sent_any = True

        if sent_any and not self.in_call:
            self.ringing_out = True
        self._notify_state()
        return sent_any

    def _start_local_media_if_needed(self) -> None:
        if self.in_call:
            return
        self.call_stop_event.clear()
        self.in_call = True
        self.call_start_time = time.monotonic()
        with self._record_lock:
            self._recorded_chunks.clear()
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.current_recording_path = os.path.join(self.recordings_dir, f"call_{stamp}.wav") if self.record_calls else None
        self._notify_state()

        self.mic_capture_thread = threading.Thread(target=self._capture_mic_loop, daemon=True)
        self.speaker_thread = threading.Thread(target=self._play_and_record_loop, daemon=True)
        self.mic_capture_thread.start()
        self.speaker_thread.start()

    def _push_mic_frame_to_peers(self, pcm_i16) -> None:
        if self.self_loopback_active:
            mono_float = pcm_i16.astype(np.float32) / 32768.0
            with self.buffers_lock:
                if self.user_id not in self.peer_buffers:
                    self.peer_buffers[self.user_id] = collections.deque(maxlen=JITTER_BUFFER_MAX)
                self.peer_buffers[self.user_id].append(mono_float)

        with self._mic_queues_lock:
            queues = list(self._mic_queues)
        for loop, q in queues:
            if not loop.is_closed():
                def _put(target_q=q, chunk=pcm_i16.copy()):
                    if target_q.full():
                        try:
                            target_q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        target_q.put_nowait(chunk)
                    except asyncio.QueueFull:
                        pass
                try:
                    loop.call_soon_threadsafe(_put)
                except RuntimeError:
                    pass

    def _capture_mic_loop(self) -> None:
        silence_i16 = np.zeros((BLOCKSIZE,), dtype=np.int16)
        try:
            stream_kwargs = {
                "samplerate": SAMPLE_RATE,
                "channels": CHANNELS,
                "dtype": "float32",
                "blocksize": BLOCKSIZE,
                "latency": "low",
            }
            if self.input_device is not None:
                stream_kwargs["device"] = self.input_device

            with sd.InputStream(**stream_kwargs) as mic_stream:
                while not self.call_stop_event.is_set() and not self.shutdown_event.is_set():
                    data, _ = mic_stream.read(BLOCKSIZE)
                    rms = float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0
                    self.level_pct = min(100.0, (rms / 0.12) * 100.0)

                    ptt_blocked = self.ptt_enabled and (not self.ptt_held)
                    if self.muted or ptt_blocked or rms < self.noise_gate:
                        self._push_mic_frame_to_peers(silence_i16)
                    else:
                        shaped = np.tanh(data.reshape(-1) * float(self.mic_gain))
                        pcm_i16 = np.clip(shaped * 32767.0, -32768.0, 32767.0).astype(np.int16)
                        self._push_mic_frame_to_peers(pcm_i16)
        except Exception as exc:
            if not self.call_stop_event.is_set():
                self._log(f"Mic capture error: {exc}")

    def _open_output_stream(self):
        base_kwargs = {
            "samplerate": SAMPLE_RATE,
            "dtype": "float32",
            "blocksize": BLOCKSIZE,
            "latency": "low",
        }
        if self.output_device is not None:
            base_kwargs["device"] = self.output_device
        try:
            return sd.OutputStream(channels=1, **base_kwargs), 1
        except Exception:
            return sd.OutputStream(channels=2, **base_kwargs), 2

    def _play_and_record_loop(self) -> None:
        try:
            speaker_stream, out_channels = self._open_output_stream()
        except Exception as exc:
            if not self.call_stop_event.is_set():
                self._log(f"Speaker playback error: {exc}")
            return

        silence_out = np.zeros((BLOCKSIZE, out_channels), dtype=np.float32)
        try:
            with speaker_stream:
                while not self.call_stop_event.is_set() and not self.shutdown_event.is_set():
                    mixed = np.zeros((BLOCKSIZE,), dtype=np.float32)
                    active = 0

                    with self.buffers_lock:
                        for buf in self.peer_buffers.values():
                            if not buf:
                                continue
                            chunk = buf[0]
                            n = min(BLOCKSIZE, len(chunk))
                            mixed[:n] += chunk[:n]
                            if len(chunk) > BLOCKSIZE:
                                buf[0] = chunk[BLOCKSIZE:]
                            else:
                                buf.popleft()
                            active += 1

                    if active > 0:
                        mixed_norm = np.tanh(mixed / max(1.0, np.sqrt(active))).astype(np.float32)
                        if self.record_calls:
                            with self._record_lock:
                                self._recorded_chunks.append(mixed_norm.copy())
                        if self.deafened:
                            speaker_stream.write(silence_out)
                        else:
                            mono_scaled = np.clip(mixed_norm * float(self.speaker_volume), -1.0, 1.0).astype(np.float32)
                            if out_channels == 1:
                                speaker_stream.write(mono_scaled.reshape(-1, 1))
                            else:
                                stereo_out = np.column_stack([mono_scaled, mono_scaled])
                                speaker_stream.write(stereo_out)
                    else:
                        speaker_stream.write(silence_out)
        except Exception as exc:
            if not self.call_stop_event.is_set():
                self._log(f"Speaker playback error: {exc}")

    def _save_call_recording_to_folder(self) -> None:
        with self._record_lock:
            chunks = list(self._recorded_chunks)
            self._recorded_chunks.clear()
        path = self.current_recording_path
        self.current_recording_path = None
        if not path or not chunks or not self.record_calls or not HAS_AUDIO_CORE:
            return
        try:
            os.makedirs(self.recordings_dir, exist_ok=True)
            audio_f32 = np.clip(np.concatenate(chunks), -1.0, 1.0)
            audio_i16 = (audio_f32 * 32767.0).astype(np.int16)
            with wave.open(path, "wb") as wf:
                wf.setnchannels(CHANNELS)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(audio_i16.tobytes())
            self._log(f"Saved recording to folder: {os.path.basename(path)}")
        except Exception as exc:
            self._log(f"Failed to save recording: {exc}")

    def preview_ringtone(self, mode: str | None = None, file_path: str | None = None) -> None:
        if not HAS_AUDIO_CORE:
            self._log(f"Missing packages. Install with: {INSTALL_ALL_CMD}")
            return
        use_mode = mode if mode is not None else self.ringtone_mode
        use_file = file_path if file_path is not None else self.ringtone_file
        threading.Thread(target=self._play_ringtone_once, args=(use_mode, use_file), daemon=True).start()

    def _get_ringtone_clip(self, mode: str | None = None, file_path: str | None = None):
        use_mode = mode if mode is not None else self.ringtone_mode
        use_file = file_path if file_path is not None else self.ringtone_file
        if use_mode == "Custom File" and use_file:
            loaded = _load_ringtone_audio(use_file)
            if loaded is not None:
                return loaded
        return _builtin_ringtone_wave(use_mode)

    def _play_ringtone_once(self, mode: str | None = None, file_path: str | None = None) -> None:
        if not HAS_AUDIO_CORE:
            return
        clip, sr = self._get_ringtone_clip(mode, file_path)
        vol = max(0.0, min(1.0, float(self.ringtone_volume)))
        scaled = np.clip(clip * vol, -1.0, 1.0).astype(np.float32)
        try:
            sd.play(scaled, samplerate=sr, blocking=True, device=self.output_device)
        except Exception:
            pass

    def _play_ringtone_loop(self, mode: str | None = None, file_path: str | None = None) -> None:
        if not HAS_AUDIO_CORE:
            return
        clip, sr = self._get_ringtone_clip(mode, file_path)
        vol = max(0.0, min(1.0, float(self.ringtone_volume)))
        scaled = np.clip(clip * vol, -1.0, 1.0).astype(np.float32)
        try:
            while not self.ring_stop_event.is_set() and not self.shutdown_event.is_set():
                sd.play(scaled, samplerate=sr, blocking=False, device=self.output_device)
                duration = len(scaled) / max(1, sr)
                if self.ring_stop_event.wait(duration + 1.1):
                    sd.stop()
                    break
        except Exception:
            pass

    def hang_up(self, quiet: bool = False) -> None:
        with self.call_lock:
            self.ring_stop_event.set()
            self.call_stop_event.set()
            self.ringing_out = False
            self.ringing_in = False
            self.self_loopback_active = False
            self.pending_ring = None
            self.in_call = False
            self.camera_enabled = False
            self.screen_sharing = False
            self.call_start_time = None
            self.level_pct = 0.0
            self.muted = False
            self.ptt_held = False
            self._stop_video_track()

            with self.peers_lock:
                peer_uids = [u for u in self.peers.keys() if u != self.user_id]

            for uid in peer_uids:
                self.firebase.send_signal(
                    uid,
                    f"bye_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
                    {"type": "BYE", "from_uid": self.user_id, "from_username": self.username},
                )

            if self._loop and self._loop.is_running():
                fut = asyncio.run_coroutine_threadsafe(self._close_all_peers(), self._loop)
                try:
                    fut.result(timeout=2.0)
                except Exception:
                    pass

            with self.buffers_lock:
                self.peer_buffers.clear()

            for t in (self.mic_capture_thread, self.speaker_thread):
                if t and t.is_alive() and t is not threading.current_thread():
                    t.join(timeout=1.2)
            self.mic_capture_thread = None
            self.speaker_thread = None

            self._save_call_recording_to_folder()
            self.call_stop_event.clear()

        self._notify_state()
        if not quiet:
            self._log("Call ended. Ready for next call.")

    def shutdown(self) -> None:
        self.shutdown_event.set()
        self.hang_up(quiet=True)
        if self.firebase.enabled:
            try:
                self.firebase.put_user_presence(
                    uid=self.user_id,
                    username=self.username,
                    online=False,
                    in_call=False,
                    bio=self.bio,
                    avatar_b64=self.avatar_b64,
                )
            except Exception:
                pass
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)

    def _notify_state(self) -> None:
        if self._on_call_state_change:
            self._on_call_state_change()


class PulseCallGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("PulseCall — Voice, Video, Screen Share, Files, Chat & Profiles")
        self.root.configure(bg=BG_DARK)
        self.root.resizable(False, False)

        self._video_photo_ref = None
        self._last_video_ts = 0.0

        self.engine = WebRTCFirebaseVoiceEngine(
            log_fn=self.log,
            on_incoming_ring=self._on_incoming_ring,
            on_call_state_change=self._on_state_change,
            on_video_frame=self._on_video_frame,
        )

        self._input_devices, self._output_devices = _list_audio_devices()
        self._visible_contacts: list[dict] = []
        self._online_users_cache: list[dict] = []
        self._avatar_photo_refs: dict[str, object] = {}
        self._active_chat_room: str = "global"
        self._active_chat_label: str = "Global Chat"
        self._last_chat_fingerprint: str = ""

        self._configure_styles()
        self._build_ui()
        if INSTALL_ALL_CMD:
            self.log(f"Missing packages. Install all with: {INSTALL_ALL_CMD}")
        self._render_my_avatar()
        self._refresh_contact_list()
        self.refresh_online_users()
        self.engine.start_firebase_listener()
        self._bind_ptt_keys()
        self._schedule_timers()
        self._poll_chat_loop()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("App.TFrame", background=BG_DARK)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 9, "bold"))
        style.configure("Muted.TLabel", background=BG_CARD, foreground=FG_MUTED, font=("Segoe UI", 8))
        style.configure("Header.TLabel", background=BG_DARK, foreground=FG_TEXT, font=("Segoe UI", 11, "bold"))
        style.configure("Timer.TLabel", background=BG_DARK, foreground=FG_MUTED, font=("Consolas", 10))
        style.configure("Status.TLabel", background=BG_DARK, foreground=SUCCESS, font=("Segoe UI", 10, "bold"))

        style.configure(
            "Dark.TEntry",
            fieldbackground=BG_INPUT,
            foreground=FG_TEXT,
            insertcolor=FG_TEXT,
            borderwidth=0,
            padding=4,
        )
        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=FG_TEXT,
            arrowcolor=FG_TEXT,
            borderwidth=0,
            padding=2,
        )
        style.configure("Dark.TCheckbutton", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 8))
        style.map("Dark.TCheckbutton", background=[("active", BG_CARD)])

        style.configure(
            "Primary.TButton",
            background=ACCENT,
            foreground="#ffffff",
            font=("Segoe UI", 9, "bold"),
            borderwidth=0,
            padding=(8, 6),
        )
        style.map("Primary.TButton", background=[("active", ACCENT_HOVER), ("disabled", "#334155")])

        style.configure(
            "Danger.TButton",
            background=DANGER,
            foreground="#ffffff",
            font=("Segoe UI", 9, "bold"),
            borderwidth=0,
            padding=(8, 6),
        )
        style.map("Danger.TButton", background=[("active", DANGER_HOVER), ("disabled", "#334155")])

        style.configure(
            "Secondary.TButton",
            background=BG_INPUT,
            foreground=FG_TEXT,
            font=("Segoe UI", 8),
            borderwidth=0,
            padding=(7, 5),
        )
        style.map("Secondary.TButton", background=[("active", "#334155"), ("disabled", "#1e293b")])

        style.configure(
            "Level.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=SUCCESS,
            borderwidth=0,
            thickness=8,
        )

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, style="App.TFrame", padding=12)
        outer.grid(row=0, column=0, sticky="nsew")

        top_bar = ttk.Frame(outer, style="App.TFrame")
        top_bar.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        top_bar.columnconfigure(1, weight=1)

        self.my_avatar_canvas = tk.Canvas(top_bar, width=44, height=44, bg=BG_DARK, highlightthickness=0)
        self.my_avatar_canvas.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        self.my_avatar_canvas.bind("<Button-1>", lambda _e: self.change_profile_picture())

        ttk.Label(
            top_bar,
            text=f"@{self.engine.username}  ({self.engine.user_id})",
            style="Header.TLabel",
        ).grid(row=0, column=1, sticky="w")

        self.bio_var = tk.StringVar(value=self.engine.bio)
        bio_row = ttk.Frame(top_bar, style="App.TFrame")
        bio_row.grid(row=1, column=1, sticky="w")
        ttk.Entry(bio_row, textvariable=self.bio_var, style="Dark.TEntry", width=28).grid(row=0, column=0, padx=(0, 4))
        ttk.Button(bio_row, text="Set Bio", style="Secondary.TButton", command=self.save_bio).grid(row=0, column=1, padx=(0, 4))
        ttk.Button(bio_row, text="Change Pic", style="Secondary.TButton", command=self.change_profile_picture).grid(
            row=0, column=2
        )

        ttk.Button(top_bar, text="Copy ID", style="Secondary.TButton", command=self.copy_my_id).grid(
            row=0, column=2, padx=(0, 4)
        )
        ttk.Button(top_bar, text="Copy @User", style="Secondary.TButton", command=self.copy_my_username).grid(
            row=0, column=3, padx=(0, 10)
        )

        self.status_var = tk.StringVar(value="● Ready")
        self.status_lbl = ttk.Label(top_bar, textvariable=self.status_var, style="Status.TLabel")
        self.status_lbl.grid(row=0, column=4, padx=(0, 10))

        self.timer_var = tk.StringVar(value="00:00")
        ttk.Label(top_bar, textvariable=self.timer_var, style="Timer.TLabel").grid(row=0, column=5)

        left_col = ttk.Frame(outer, style="App.TFrame")
        left_col.grid(row=1, column=0, sticky="ns", padx=(0, 8))

        contacts_card = ttk.Frame(left_col, style="Card.TFrame", padding=10)
        contacts_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))

        ttk.Label(contacts_card, text="Contacts (Ctrl+Click for Group)", style="Card.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_args: self._refresh_contact_list())
        ttk.Entry(contacts_card, textvariable=self.filter_var, style="Dark.TEntry", width=26).grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(0, 5)
        )
        self.contacts_listbox = tk.Listbox(
            contacts_card,
            selectmode=tk.EXTENDED,
            width=28,
            height=6,
            bg=BG_INPUT,
            fg=FG_TEXT,
            selectbackground=ACCENT,
            selectforeground="#ffffff",
            relief="flat",
            highlightthickness=0,
            font=("Segoe UI", 9),
        )
        self.contacts_listbox.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 5))

        c_btns = ttk.Frame(contacts_card, style="Card.TFrame")
        c_btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 5))
        c_btns.columnconfigure((0, 1, 2, 3), weight=1)
        ttk.Button(c_btns, text="★ Fav", style="Secondary.TButton", command=self.toggle_favorite).grid(
            row=0, column=0, sticky="ew", padx=(0, 2)
        )
        ttk.Button(c_btns, text="DM", style="Primary.TButton", command=self.open_dm_with_selected_contact).grid(
            row=0, column=1, sticky="ew", padx=2
        )
        ttk.Button(c_btns, text="Ringtone", style="Secondary.TButton", command=self.open_contact_ringtone_dialog).grid(
            row=0, column=2, sticky="ew", padx=2
        )
        ttk.Button(c_btns, text="Del", style="Secondary.TButton", command=self.remove_contact).grid(
            row=0, column=3, sticky="ew", padx=(2, 0)
        )

        self.name_var = tk.StringVar()
        self.uid_var = tk.StringVar()
        ttk.Entry(contacts_card, textvariable=self.name_var, style="Dark.TEntry", width=11).grid(
            row=4, column=0, sticky="w", padx=(0, 4), pady=(0, 4)
        )
        ttk.Entry(contacts_card, textvariable=self.uid_var, style="Dark.TEntry", width=14).grid(
            row=4, column=1, sticky="w", pady=(0, 4)
        )
        ttk.Button(contacts_card, text="Add Contact (Name / ID)", style="Secondary.TButton", command=self.add_contact).grid(
            row=5, column=0, columnspan=2, sticky="ew"
        )

        online_card = ttk.Frame(left_col, style="Card.TFrame", padding=10)
        online_card.grid(row=1, column=0, sticky="ew")

        oh = ttk.Frame(online_card, style="Card.TFrame")
        oh.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        oh.columnconfigure(0, weight=1)
        ttk.Label(oh, text="Online Users", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(oh, text="↻", style="Secondary.TButton", command=self.refresh_online_users).grid(row=0, column=1)

        self.online_listbox = tk.Listbox(
            online_card,
            width=28,
            height=5,
            bg=BG_INPUT,
            fg=FG_TEXT,
            selectbackground=ACCENT,
            selectforeground="#ffffff",
            relief="flat",
            highlightthickness=0,
            font=("Segoe UI", 9),
        )
        self.online_listbox.grid(row=1, column=0, sticky="ew", pady=(0, 5))
        self.online_listbox.bind("<<ListboxSelect>>", self._on_select_online_user)

        self.peer_card = ttk.Frame(online_card, style="Card.TFrame")
        self.peer_card.grid(row=2, column=0, sticky="ew", pady=(0, 5))
        self.peer_avatar_canvas = tk.Canvas(self.peer_card, width=36, height=36, bg=BG_CARD, highlightthickness=0)
        self.peer_avatar_canvas.grid(row=0, column=0, rowspan=2, padx=(0, 8))
        self.peer_name_var = tk.StringVar(value="Select a user")
        self.peer_bio_var = tk.StringVar(value="Profile preview")
        ttk.Label(self.peer_card, textvariable=self.peer_name_var, style="Card.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(self.peer_card, textvariable=self.peer_bio_var, style="Muted.TLabel").grid(row=1, column=1, sticky="w")

        o_btns = ttk.Frame(online_card, style="Card.TFrame")
        o_btns.grid(row=3, column=0, sticky="ew")
        o_btns.columnconfigure((0, 1), weight=1)
        ttk.Button(o_btns, text="Call / Add", style="Primary.TButton", command=self.call_selected_online).grid(
            row=0, column=0, sticky="ew", padx=(0, 3)
        )
        ttk.Button(o_btns, text="Open DM", style="Secondary.TButton", command=self.dm_selected_online).grid(
            row=0, column=1, sticky="ew", padx=(3, 0)
        )

        center_col = ttk.Frame(outer, style="App.TFrame")
        center_col.grid(row=1, column=1, sticky="nsew", padx=(0, 8))

        video_card = ttk.Frame(center_col, style="Card.TFrame", padding=8)
        video_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(video_card, text="Video & Screen Share Preview", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.video_canvas = tk.Canvas(video_card, width=340, height=130, bg=BG_INPUT, highlightthickness=0)
        self.video_canvas.grid(row=1, column=0, sticky="ew")
        self._reset_video_canvas()

        chat_card = ttk.Frame(center_col, style="Card.TFrame", padding=10)
        chat_card.grid(row=1, column=0, sticky="nsew")

        chat_hdr = ttk.Frame(chat_card, style="Card.TFrame")
        chat_hdr.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        chat_hdr.columnconfigure(0, weight=1)
        self.chat_title_var = tk.StringVar(value="💬 Global Chat")
        ttk.Label(chat_hdr, textvariable=self.chat_title_var, style="Card.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(chat_hdr, text="Send File", style="Secondary.TButton", command=self.send_file_dialog).grid(
            row=0, column=1, padx=(0, 4)
        )
        ttk.Button(chat_hdr, text="Global", style="Secondary.TButton", command=self.switch_to_global_chat).grid(
            row=0, column=2, padx=(0, 4)
        )
        ttk.Button(chat_hdr, text="Refresh", style="Secondary.TButton", command=self.refresh_chat_now).grid(row=0, column=3)

        self.chat_text = tk.Text(
            chat_card,
            width=44,
            height=11,
            state="disabled",
            wrap="word",
            bg=BG_INPUT,
            fg=FG_TEXT,
            relief="flat",
            font=("Segoe UI", 9),
            padx=8,
            pady=6,
        )
        self.chat_text.grid(row=1, column=0, columnspan=4, sticky="nsew", pady=(0, 6))
        self.chat_text.tag_configure("me", foreground="#60a5fa", font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_configure("other", foreground="#4ade80", font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_configure("time", foreground=FG_MUTED, font=("Segoe UI", 7))

        self.chat_input_var = tk.StringVar()
        chat_entry = ttk.Entry(chat_card, textvariable=self.chat_input_var, style="Dark.TEntry", width=33)
        chat_entry.grid(row=2, column=0, columnspan=3, sticky="ew", padx=(0, 6))
        chat_entry.bind("<Return>", lambda _e: self.send_chat_message())
        ttk.Button(chat_card, text="Send", style="Primary.TButton", command=self.send_chat_message).grid(row=2, column=3)

        right_col = ttk.Frame(outer, style="App.TFrame")
        right_col.grid(row=1, column=2, sticky="ns")

        call_card = ttk.Frame(right_col, style="Card.TFrame", padding=10)
        call_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))

        ttk.Label(call_card, text="Voice, Video & Group Call", style="Card.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.quick_target_var = tk.StringVar()
        qe = ttk.Entry(call_card, textvariable=self.quick_target_var, style="Dark.TEntry", width=26)
        qe.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        qe.bind("<Return>", lambda _e: self.ring_selected())

        c_row = ttk.Frame(call_card, style="Card.TFrame")
        c_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        c_row.columnconfigure((0, 1), weight=1)
        self.call_btn = ttk.Button(c_row, text="Ring Selected", style="Primary.TButton", command=self.ring_selected)
        self.call_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.hangup_btn = ttk.Button(c_row, text="End Call", style="Danger.TButton", command=self.hang_up, state="disabled")
        self.hangup_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        g_row = ttk.Frame(call_card, style="Card.TFrame")
        g_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        g_row.columnconfigure((0, 1), weight=1)
        self.add_peer_btn = ttk.Button(g_row, text="Add to Call", style="Secondary.TButton", command=self.add_selected_to_call)
        self.add_peer_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.self_test_btn = ttk.Button(g_row, text="Self Test", style="Secondary.TButton", command=self.call_self_test)
        self.self_test_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        v_row = ttk.Frame(call_card, style="Card.TFrame")
        v_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        v_row.columnconfigure((0, 1), weight=1)
        self.cam_btn = ttk.Button(v_row, text="Camera", style="Secondary.TButton", command=self.engine.toggle_camera)
        self.cam_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.screen_btn = ttk.Button(v_row, text="Share Screen", style="Secondary.TButton", command=self.engine.toggle_screen_share)
        self.screen_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        m_row = ttk.Frame(call_card, style="Card.TFrame")
        m_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        m_row.columnconfigure((0, 1), weight=1)
        self.mute_btn = ttk.Button(m_row, text="Mute Mic", style="Secondary.TButton", command=self.toggle_mute, state="disabled")
        self.mute_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.deafen_btn = ttk.Button(m_row, text="Deafen", style="Secondary.TButton", command=self.toggle_deafen)
        self.deafen_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        self.peers_lbl_var = tk.StringVar(value="Peers: none")
        ttk.Label(call_card, textvariable=self.peers_lbl_var, style="Muted.TLabel", wraplength=210).grid(
            row=6, column=0, columnspan=2, sticky="w"
        )

        audio_card = ttk.Frame(right_col, style="Card.TFrame", padding=10)
        audio_card.grid(row=1, column=0, sticky="ew")

        ttk.Label(audio_card, text="Audio, Ringtones & Toggles", style="Card.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        in_labels = [lbl for _id, lbl in self._input_devices]
        cur_in_lbl = next((lbl for dev_id, lbl in self._input_devices if dev_id == self.engine.input_device), in_labels[0])
        self.in_dev_var = tk.StringVar(value=cur_in_lbl)
        in_combo = ttk.Combobox(audio_card, textvariable=self.in_dev_var, values=in_labels, state="readonly", style="Dark.TCombobox", width=26)
        in_combo.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        in_combo.bind("<<ComboboxSelected>>", self._on_device_change)

        out_labels = [lbl for _id, lbl in self._output_devices]
        cur_out_lbl = next((lbl for dev_id, lbl in self._output_devices if dev_id == self.engine.output_device), out_labels[0])
        self.out_dev_var = tk.StringVar(value=cur_out_lbl)
        out_combo = ttk.Combobox(audio_card, textvariable=self.out_dev_var, values=out_labels, state="readonly", style="Dark.TCombobox", width=26)
        out_combo.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        out_combo.bind("<<ComboboxSelected>>", self._on_device_change)

        ttk.Label(audio_card, text="Mic Level", style="Muted.TLabel").grid(row=3, column=0, sticky="w")
        ttk.Label(audio_card, text="Noise Gate", style="Muted.TLabel").grid(row=3, column=1, sticky="w")
        self.level_var = tk.DoubleVar(value=0.0)
        ttk.Progressbar(audio_card, variable=self.level_var, maximum=100.0, style="Level.Horizontal.TProgressbar", length=100).grid(
            row=4, column=0, padx=(0, 6), pady=(0, 5)
        )
        self.gate_var = tk.DoubleVar(value=self.engine.noise_gate)
        ttk.Scale(audio_card, from_=0.0, to=0.08, variable=self.gate_var, orient="horizontal", length=100).grid(
            row=4, column=1, pady=(0, 5)
        )

        ttk.Label(audio_card, text="Mic Gain", style="Muted.TLabel").grid(row=5, column=0, sticky="w")
        ttk.Label(audio_card, text="Speaker Vol", style="Muted.TLabel").grid(row=5, column=1, sticky="w")
        self.mic_gain_var = tk.DoubleVar(value=self.engine.mic_gain)
        ttk.Scale(audio_card, from_=0.2, to=3.0, variable=self.mic_gain_var, orient="horizontal", length=100, command=lambda _v: self._sync_prefs()).grid(
            row=6, column=0, padx=(0, 6), pady=(0, 6)
        )
        self.spk_vol_var = tk.DoubleVar(value=self.engine.speaker_volume)
        ttk.Scale(audio_card, from_=0.0, to=1.5, variable=self.spk_vol_var, orient="horizontal", length=100, command=lambda _v: self._sync_prefs()).grid(
            row=6, column=1, pady=(0, 6)
        )

        ttk.Label(audio_card, text="Default Ringtone", style="Muted.TLabel").grid(row=7, column=0, sticky="w")
        ttk.Label(audio_card, text="Ring Vol", style="Muted.TLabel").grid(row=7, column=1, sticky="w")
        self.ring_mode_var = tk.StringVar(value=self.engine.ringtone_mode if self.engine.ringtone_mode in RINGTONE_MODES else "Classic")
        ring_combo = ttk.Combobox(audio_card, textvariable=self.ring_mode_var, values=RINGTONE_MODES, state="readonly", style="Dark.TCombobox", width=13)
        ring_combo.grid(row=8, column=0, sticky="ew", padx=(0, 4), pady=(0, 4))
        ring_combo.bind("<<ComboboxSelected>>", lambda _e: self._sync_prefs())

        self.ring_vol_var = tk.DoubleVar(value=self.engine.ringtone_volume)
        ttk.Scale(audio_card, from_=0.0, to=1.0, variable=self.ring_vol_var, orient="horizontal", length=100, command=lambda _v: self._sync_prefs()).grid(
            row=8, column=1, pady=(0, 4)
        )

        self.ring_file_lbl_var = tk.StringVar(
            value=os.path.basename(self.engine.ringtone_file) if self.engine.ringtone_file else "No custom file"
        )
        ttk.Label(audio_card, textvariable=self.ring_file_lbl_var, style="Muted.TLabel").grid(row=9, column=0, sticky="w", pady=(0, 4))
        ttk.Button(audio_card, text="Pick File...", style="Secondary.TButton", command=self.pick_default_ringtone_file).grid(
            row=9, column=1, sticky="ew", pady=(0, 4)
        )

        self.ptt_var = tk.BooleanVar(value=self.engine.ptt_enabled)
        ttk.Checkbutton(audio_card, text="PTT (Space)", variable=self.ptt_var, style="Dark.TCheckbutton", command=self._sync_prefs).grid(row=10, column=0, sticky="w")
        self.auto_ans_var = tk.BooleanVar(value=self.engine.auto_answer)
        ttk.Checkbutton(audio_card, text="Auto-Answer", variable=self.auto_ans_var, style="Dark.TCheckbutton", command=self._sync_prefs).grid(row=10, column=1, sticky="w")
        self.dnd_var = tk.BooleanVar(value=self.engine.dnd_enabled)
        ttk.Checkbutton(audio_card, text="DND", variable=self.dnd_var, style="Dark.TCheckbutton", command=self._sync_prefs).grid(row=11, column=0, sticky="w")
        self.rec_var = tk.BooleanVar(value=self.engine.record_calls)
        ttk.Checkbutton(audio_card, text="Save WAV", variable=self.rec_var, style="Dark.TCheckbutton", command=self._sync_prefs).grid(row=11, column=1, sticky="w")

        ttk.Button(audio_card, text="Test Ringtone", style="Secondary.TButton", command=self.test_ringtone).grid(
            row=12, column=0, sticky="ew", padx=(0, 3), pady=(6, 0)
        )
        ttk.Button(audio_card, text="Files Folder", style="Secondary.TButton", command=self.open_files_folder).grid(
            row=12, column=1, sticky="ew", padx=(3, 0), pady=(6, 0)
        )

        log_hdr = ttk.Frame(outer, style="App.TFrame")
        log_hdr.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 4))
        log_hdr.columnconfigure(0, weight=1)
        ttk.Label(log_hdr, text="Activity Log", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(log_hdr, text="Export Log", style="Secondary.TButton", command=self.export_log).grid(row=0, column=1, padx=(0, 4))
        ttk.Button(log_hdr, text="Clear", style="Secondary.TButton", command=self.clear_log).grid(row=0, column=2)

        self.log_text = tk.Text(
            outer,
            width=118,
            height=4,
            state="disabled",
            wrap="word",
            bg=BG_CARD,
            fg=FG_MUTED,
            relief="flat",
            font=("Consolas", 8),
            padx=8,
            pady=4,
        )
        self.log_text.grid(row=3, column=0, columnspan=3, sticky="ew")

    def _reset_video_canvas(self) -> None:
        self._video_photo_ref = None
        self.video_canvas.delete("all")
        self.video_canvas.create_text(170, 65, text="No active video/screen stream", fill=FG_MUTED, font=("Segoe UI", 9))

    def _on_video_frame(self, rgb_arr) -> None:
        if not HAS_PIL or (not self.engine.camera_enabled and not self.engine.screen_sharing and not self.engine.in_call):
            return
        now = time.monotonic()
        if now - self._last_video_ts < 0.08:
            return
        self._last_video_ts = now

        def _paint() -> None:
            if not self.root.winfo_exists():
                return
            if not self.engine.camera_enabled and not self.engine.screen_sharing and not self.engine.in_call:
                self._reset_video_canvas()
                return
            try:
                img = Image.fromarray(rgb_arr).resize((340, 130))
                photo = ImageTk.PhotoImage(img)
                self._video_photo_ref = photo
                self.video_canvas.delete("all")
                self.video_canvas.create_image(170, 65, image=photo)
            except Exception:
                pass

        try:
            self.root.after(0, _paint)
        except tk.TclError:
            pass

    def send_file_dialog(self) -> None:
        path = filedialog.askopenfilename(title="Select File to Send")
        if not path:
            return
        room = self._active_chat_room

        def _worker() -> None:
            if self.engine.send_local_file(room, path):
                self.refresh_chat_now()

        threading.Thread(target=_worker, daemon=True).start()

    def open_files_folder(self) -> None:
        os.makedirs(self.engine.files_dir, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(self.engine.files_dir)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                os.system(f'open "{self.engine.files_dir}"')
            else:
                os.system(f'xdg-open "{self.engine.files_dir}"')
        except Exception as exc:
            self.log(f"Could not open files folder: {exc}")

    def pick_default_ringtone_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Default Ringtone Audio",
            filetypes=[("Audio Files", "*.wav *.mp3 *.ogg *.flac"), ("All Files", "*.*")],
        )
        if not path:
            return
        self.engine.ringtone_file = path
        self.engine.ringtone_mode = "Custom File"
        self.ring_mode_var.set("Custom File")
        self.ring_file_lbl_var.set(os.path.basename(path))
        self.engine.save_settings()
        self.log(f"Default ringtone set to {os.path.basename(path)}")

    def open_contact_ringtone_dialog(self) -> None:
        sel = self.contacts_listbox.curselection()
        if not sel:
            messagebox.showinfo("Contact Ringtone", "Select a contact first.")
            return
        contact = self._visible_contacts[sel[0]]
        uid = contact["uid"]
        uname = contact["username"]
        cur_mode = str(contact.get("ringtone") or "Default")
        cur_file = str(contact.get("ringtone_file") or "")

        win = tk.Toplevel(self.root)
        win.title(f"Ringtone for @{uname}")
        win.configure(bg=BG_CARD)
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        frame = ttk.Frame(win, style="Card.TFrame", padding=14)
        frame.grid(row=0, column=0, sticky="nsew")

        ttk.Label(frame, text=f"Custom ringtone for @{uname}", style="Card.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )

        modes = ["Default"] + RINGTONE_MODES
        mode_var = tk.StringVar(value=cur_mode if cur_mode in modes else "Default")
        file_var = tk.StringVar(value=cur_file)
        file_lbl_var = tk.StringVar(value=os.path.basename(cur_file) if cur_file else "No file selected")

        ttk.Label(frame, text="Ringtone:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 6))
        ttk.Combobox(frame, textvariable=mode_var, values=modes, state="readonly", style="Dark.TCombobox", width=18).grid(
            row=1, column=1, sticky="ew", pady=(0, 6)
        )

        ttk.Label(frame, textvariable=file_lbl_var, style="Muted.TLabel").grid(row=2, column=0, sticky="w", padx=(0, 6))

        def _browse() -> None:
            path = filedialog.askopenfilename(
                title=f"Select Ringtone for @{uname}",
                filetypes=[("Audio Files", "*.wav *.mp3 *.ogg *.flac"), ("All Files", "*.*")],
            )
            if path:
                file_var.set(path)
                file_lbl_var.set(os.path.basename(path))
                mode_var.set("Custom File")

        ttk.Button(frame, text="Pick Audio File...", style="Secondary.TButton", command=_browse).grid(
            row=2, column=1, sticky="ew", pady=(0, 10)
        )

        def _preview() -> None:
            m = mode_var.get()
            if m == "Default":
                self.engine.preview_ringtone()
            else:
                self.engine.preview_ringtone(m, file_var.get())

        def _save() -> None:
            self.engine.set_contact_ringtone(uid, mode_var.get(), file_var.get())
            self._refresh_contact_list()
            self.log(f"Set ringtone for @{uname} -> {mode_var.get()}")
            win.destroy()

        btn_row = ttk.Frame(frame, style="Card.TFrame")
        btn_row.grid(row=3, column=0, columnspan=2, sticky="ew")
        btn_row.columnconfigure((0, 1, 2), weight=1)
        ttk.Button(btn_row, text="Test", style="Secondary.TButton", command=_preview).grid(row=0, column=0, sticky="ew", padx=(0, 3))
        ttk.Button(btn_row, text="Save", style="Primary.TButton", command=_save).grid(row=0, column=1, sticky="ew", padx=3)
        ttk.Button(btn_row, text="Cancel", style="Secondary.TButton", command=win.destroy).grid(row=0, column=2, sticky="ew", padx=(3, 0))

    def _draw_avatar(self, canvas: tk.Canvas, size: int, name: str, avatar_b64: str, key: str) -> None:
        canvas.delete("all")
        photo = _decode_avatar_photo(avatar_b64, size=size) if avatar_b64 else None
        if photo is not None:
            self._avatar_photo_refs[key] = photo
            canvas.create_image(size // 2, size // 2, image=photo)
        else:
            color = _avatar_color_for_name(name)
            initials = (name[:2] if name else "??").upper()
            canvas.create_oval(1, 1, size - 2, size - 2, fill=color, outline="")
            canvas.create_text(size // 2, size // 2, text=initials, fill="#ffffff", font=("Segoe UI", max(8, size // 3), "bold"))

    def _render_my_avatar(self) -> None:
        self._draw_avatar(self.my_avatar_canvas, 44, self.engine.username, self.engine.avatar_b64, "me")

    def change_profile_picture(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Profile Picture",
            filetypes=[("Image Files", "*.png *.jpg *.jpeg *.gif *.webp"), ("All Files", "*.*")],
        )
        if not path:
            return
        b64 = _encode_avatar_file(path, size=64)
        if not b64:
            messagebox.showerror("Profile Picture", f"Could not load that image. Install missing packages with:\n{INSTALL_ALL_CMD}")
            return
        self.engine.avatar_b64 = b64
        self.engine.save_settings()
        self.engine.push_my_profile_now()
        self._render_my_avatar()
        self.log(f"Updated profile picture from {os.path.basename(path)}")

    def save_bio(self) -> None:
        self.engine.bio = self.bio_var.get().strip()[:80]
        self.engine.save_settings()
        self.engine.push_my_profile_now()
        self.log(f"Updated bio: {self.engine.bio}")

    def switch_to_global_chat(self) -> None:
        self._active_chat_room = "global"
        self._active_chat_label = "💬 Global Chat"
        self._last_chat_fingerprint = ""
        self.chat_title_var.set(self._active_chat_label)
        self.refresh_chat_now()

    def _open_dm(self, target_uid: str, target_name: str) -> None:
        self._active_chat_room = _dm_room_id(self.engine.user_id, target_uid)
        self._active_chat_label = f"💬 DM with @{target_name}"
        self._last_chat_fingerprint = ""
        self.chat_title_var.set(self._active_chat_label)
        self.refresh_chat_now()

    def open_dm_with_selected_contact(self) -> None:
        sel = self.contacts_listbox.curselection()
        if not sel:
            messagebox.showinfo("Direct Message", "Select a contact first.")
            return
        c = self._visible_contacts[sel[0]]
        self._open_dm(c["uid"], c["username"])

    def dm_selected_online(self) -> None:
        sel = self.online_listbox.curselection()
        if not sel:
            messagebox.showinfo("Direct Message", "Select an online user first.")
            return
        u = self._online_users_cache[sel[0]]
        self._open_dm(u["uid"], u["username"])

    def send_chat_message(self) -> None:
        msg = self.chat_input_var.get().strip()
        if not msg:
            return
        self.chat_input_var.set("")
        room = self._active_chat_room

        def _worker() -> None:
            self.engine.send_chat(room, msg)
            self.refresh_chat_now()

        threading.Thread(target=_worker, daemon=True).start()

    def refresh_chat_now(self) -> None:
        room = self._active_chat_room

        def _worker() -> None:
            self.engine.sync_incoming_files(room)
            msgs = self.engine.fetch_chat(room)
            fp = f"{room}:{len(msgs)}:{msgs[-1].get('ts') if msgs else 0}"
            if fp == self._last_chat_fingerprint:
                return
            self._last_chat_fingerprint = fp

            def _apply() -> None:
                if not self.root.winfo_exists() or room != self._active_chat_room:
                    return
                self.chat_text.configure(state="normal")
                self.chat_text.delete("1.0", "end")
                for m in msgs:
                    sender = str(m.get("from_username") or "Peer")
                    is_me = m.get("from_uid") == self.engine.user_id
                    ts = float(m.get("ts") or 0.0)
                    t_str = time.strftime("%H:%M", time.localtime(ts)) if ts else ""
                    body = str(m.get("text") or "")
                    self.chat_text.insert("end", f"@{sender} ", "me" if is_me else "other")
                    if t_str:
                        self.chat_text.insert("end", f"{t_str}\n", "time")
                    else:
                        self.chat_text.insert("end", "\n")
                    self.chat_text.insert("end", f"{body}\n\n")
                self.chat_text.see("end")
                self.chat_text.configure(state="disabled")

            try:
                self.root.after(0, _apply)
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _poll_chat_loop(self) -> None:
        self.refresh_chat_now()
        self.root.after(2000, self._poll_chat_loop)

    def _on_select_online_user(self, _event=None) -> None:
        sel = self.online_listbox.curselection()
        if not sel:
            return
        u = self._online_users_cache[sel[0]]
        self.peer_name_var.set(f"@{u['username']}")
        self.peer_bio_var.set(u.get("bio") or ("Online" if u["online"] else "Offline"))
        self._draw_avatar(self.peer_avatar_canvas, 36, u["username"], u.get("avatar_b64", ""), f"peer_{u['uid']}")

    def _bind_ptt_keys(self) -> None:
        self.root.bind_all("<KeyPress-space>", self._on_ptt_press)
        self.root.bind_all("<KeyRelease-space>", self._on_ptt_release)

    def _on_ptt_press(self, event) -> None:
        if isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text, tk.Listbox)):
            return
        if self.engine.ptt_enabled:
            self.engine.ptt_held = True

    def _on_ptt_release(self, event) -> None:
        if isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text, tk.Listbox)):
            return
        self.engine.ptt_held = False

    def _on_device_change(self, _event=None) -> None:
        in_lbl = self.in_dev_var.get()
        out_lbl = self.out_dev_var.get()
        self.engine.input_device = next((dev_id for dev_id, lbl in self._input_devices if lbl == in_lbl), None)
        self.engine.output_device = next((dev_id for dev_id, lbl in self._output_devices if lbl == out_lbl), None)
        self.engine.save_settings()
        self.log(f"Audio devices updated: {in_lbl} | {out_lbl}")

    def _sync_prefs(self) -> None:
        self.engine.ringtone_mode = self.ring_mode_var.get()
        self.engine.ringtone_volume = float(self.ring_vol_var.get())
        self.engine.mic_gain = float(self.mic_gain_var.get())
        self.engine.speaker_volume = float(self.spk_vol_var.get())
        self.engine.ptt_enabled = bool(self.ptt_var.get())
        self.engine.auto_answer = bool(self.auto_ans_var.get())
        self.engine.dnd_enabled = bool(self.dnd_var.get())
        self.engine.record_calls = bool(self.rec_var.get())
        self.engine.save_settings()

    def copy_my_id(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.engine.user_id)
        self.log(f"Copied User ID: {self.engine.user_id}")

    def copy_my_username(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.engine.username)
        self.log(f"Copied username: @{self.engine.username}")

    def export_log(self) -> None:
        content = self.log_text.get("1.0", "end").strip()
        os.makedirs(self.engine.recordings_dir, exist_ok=True)
        out_path = os.path.join(self.engine.recordings_dir, f"log_{time.strftime('%Y%m%d_%H%M%S')}.txt")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content + "\n")
        self.log(f"Exported log to {os.path.basename(out_path)}")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def refresh_online_users(self) -> None:
        def _worker() -> None:
            users = self.engine.fetch_online_users()

            def _apply() -> None:
                if not self.root.winfo_exists():
                    return
                self._online_users_cache = users
                self.online_listbox.delete(0, "end")
                for u in users:
                    dot = "🟢" if u["online"] else "⚪"
                    you_tag = " (You)" if u.get("is_self") else ""
                    call_tag = " [Call]" if u["in_call"] else ""
                    self.online_listbox.insert("end", f"{dot} @{u['username']}{you_tag}{call_tag}")

            try:
                self.root.after(0, _apply)
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def call_selected_online(self) -> None:
        sel = self.online_listbox.curselection()
        if not sel:
            messagebox.showinfo("Online Users", "Select an online user to call.")
            return
        u = self._online_users_cache[sel[0]]
        if not u.get("online"):
            self.log(f"Warning: @{u['username']} appears offline.")
        if self.engine.auto_save_contacts and not u.get("is_self"):
            self.engine.add_or_update_contact(u["username"], u["uid"])
            self._refresh_contact_list()
        self.engine.ring_targets([(u["username"], u["uid"])], add_to_existing=self.engine.in_call)

    def call_self_test(self) -> None:
        self._sync_prefs()
        self.engine.ring_targets([(self.engine.username, self.engine.user_id)], add_to_existing=self.engine.in_call)

    def add_selected_to_call(self) -> None:
        self._ring_helper(add_to_existing=True)

    def test_ringtone(self) -> None:
        self._sync_prefs()
        self.engine.preview_ringtone()

    def _refresh_contact_list(self) -> None:
        needle = self.filter_var.get().strip().lower()
        self._visible_contacts = [
            c
            for c in self.engine.contacts
            if not needle or needle in c["username"].lower() or needle in c["uid"].lower()
        ]
        self.contacts_listbox.delete(0, "end")
        for c in self._visible_contacts:
            star = "★ " if c.get("favorite") else ""
            rt = str(c.get("ringtone") or "Default")
            rt_tag = "" if rt == "Default" else f" [🔔 {rt}]"
            self.contacts_listbox.insert("end", f"{star}@{c['username']} ({c['uid']}){rt_tag}")

    def add_contact(self) -> None:
        uid = self.uid_var.get().strip()
        if not uid:
            messagebox.showerror("Missing User ID", "Enter a User ID to save.")
            return
        uname = self.name_var.get().strip() or uid
        self.engine.add_or_update_contact(uname, uid)
        self._refresh_contact_list()
        self.name_var.set("")
        self.uid_var.set("")
        self.log(f"Saved contact: @{uname} ({uid})")

    def toggle_favorite(self) -> None:
        sel = self.contacts_listbox.curselection()
        if not sel:
            return
        c = self._visible_contacts[sel[0]]
        fav = self.engine.toggle_favorite_contact(c["uid"])
        self._refresh_contact_list()
        self.log(f"{'Favorited' if fav else 'Unfavorited'} @{c['username']}")

    def remove_contact(self) -> None:
        sel = list(self.contacts_listbox.curselection())
        if not sel:
            return
        for idx in reversed(sel):
            c = self._visible_contacts[idx]
            self.engine.remove_contact_by_uid(c["uid"])
            self.log(f"Removed contact: @{c['username']}")
        self._refresh_contact_list()

    def ring_selected(self) -> None:
        self._ring_helper(add_to_existing=False)

    def _ring_helper(self, add_to_existing: bool = False) -> None:
        self._sync_prefs()
        selected_targets: list[tuple[str, str]] = []
        seen_uids: set[str] = set()
        for idx in self.contacts_listbox.curselection():
            c = self._visible_contacts[idx]
            if c["uid"] not in seen_uids:
                seen_uids.add(c["uid"])
                selected_targets.append((c["username"], c["uid"]))

        extra_raw = self.quick_target_var.get().strip()

        def _resolve_and_ring() -> None:
            targets = list(selected_targets)
            if extra_raw:
                resolved = self.engine.resolve_target_uid(extra_raw)
                if resolved:
                    uname, uid = resolved
                    if uid not in seen_uids:
                        seen_uids.add(uid)
                        targets.append((uname, uid))
                else:
                    self.log(f"Could not find user '{extra_raw}'. Select from Contacts or Online Users.")

            def _launch() -> None:
                if not targets:
                    messagebox.showinfo("Select Target", "Select one or more contacts (Ctrl+Click) or enter a valid pc-... ID.")
                    return
                self.engine.ring_targets(targets, add_to_existing=add_to_existing)

            try:
                self.root.after(0, _launch)
            except tk.TclError:
                pass

        threading.Thread(target=_resolve_and_ring, daemon=True).start()

    def toggle_mute(self) -> None:
        self.engine.muted = not self.engine.muted
        self.mute_btn.configure(text="Unmute Mic" if self.engine.muted else "Mute Mic")
        self.log("Microphone muted." if self.engine.muted else "Microphone active.")

    def toggle_deafen(self) -> None:
        self.engine.deafened = not self.engine.deafened
        self.deafen_btn.configure(text="Undeafen" if self.engine.deafened else "Deafen")
        self.log("Speaker deafened." if self.engine.deafened else "Speaker active.")

    def hang_up(self) -> None:
        threading.Thread(target=self.engine.hang_up, daemon=True).start()

    def _on_incoming_ring(self, sender_uid: str, sender_name: str) -> None:
        def _prompt() -> None:
            if not self.root.winfo_exists():
                return
            ans = messagebox.askyesno("Incoming Call", f"@{sender_name} ({sender_uid}) is calling.\nAnswer?")
            if ans:
                self.engine.accept_pending_ring()
            else:
                self.engine.decline_pending_ring()

        try:
            self.root.after(0, _prompt)
        except tk.TclError:
            pass

    def _on_state_change(self) -> None:
        def _sync() -> None:
            if not self.root.winfo_exists():
                return
            self.cam_btn.configure(text="Stop Cam" if self.engine.camera_enabled else "Camera")
            self.screen_btn.configure(text="Stop Share" if self.engine.screen_sharing else "Share Screen")
            if not self.engine.camera_enabled and not self.engine.screen_sharing and not self.engine.in_call:
                self._reset_video_canvas()

            with self.engine.peers_lock:
                peer_list = list(self.engine.peers.values())
            cnt = len(peer_list)
            if peer_list:
                roster = ", ".join(f"@{p['username']} ({p.get('state', 'pending')})" for p in peer_list)
                self.peers_lbl_var.set(f"Peers ({cnt}): {roster}")
            else:
                self.peers_lbl_var.set("Peers: none")

            if self.engine.in_call:
                self.status_var.set(f"● In Call ({cnt})")
                self.status_lbl.configure(foreground=SUCCESS)
                self.call_btn.configure(state="disabled")
                self.mute_btn.configure(state="normal")
                self.hangup_btn.configure(state="normal")
            elif self.engine.ringing_out:
                self.status_var.set("● Ringing...")
                self.status_lbl.configure(foreground=WARN)
                self.call_btn.configure(state="disabled")
                self.hangup_btn.configure(state="normal")
            elif self.engine.ringing_in:
                self.status_var.set("● Incoming")
                self.status_lbl.configure(foreground=WARN)
                self.call_btn.configure(state="disabled")
                self.hangup_btn.configure(state="normal")
            else:
                self.status_var.set("● Ready")
                self.status_lbl.configure(foreground=SUCCESS)
                self.call_btn.configure(state="normal")
                self.mute_btn.configure(text="Mute Mic", state="disabled")
                self.hangup_btn.configure(state="disabled")

        try:
            self.root.after(0, _sync)
        except tk.TclError:
            pass

    def _schedule_timers(self) -> None:
        self.engine.noise_gate = float(self.gate_var.get())
        self.level_var.set(self.engine.level_pct)
        if self.engine.in_call and self.engine.call_start_time is not None:
            elapsed = int(time.monotonic() - self.engine.call_start_time)
            mins, secs = divmod(elapsed, 60)
            self.timer_var.set(f"{mins:02d}:{secs:02d}")
        else:
            self.timer_var.set("00:00")
        self.root.after(100, self._schedule_timers)

    def log(self, message: str) -> None:
        def _append() -> None:
            if not self.root.winfo_exists():
                return
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"• {message}\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        try:
            self.root.after(0, _append)
        except tk.TclError:
            pass

    def on_close(self) -> None:
        self.engine.shutdown()
        self.root.destroy()


def run_text_mode() -> None:
    _ensure_console_window()
    _print_install_notice()
    print("=== PulseCall Text Mode ===")
    print("Commands: online | self | cam | screen | sendfile <path> | chat <msg> | dm <uid> <msg> | bio <text> | ring <user> | add <user> | accept | decline | bye | quit\n")
    engine = WebRTCFirebaseVoiceEngine(log_fn=lambda msg: print(f"[{time.strftime('%H:%M:%S')}] {msg}"))
    if not engine.start_firebase_listener():
        return
    try:
        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                break
            if not line:
                continue
            parts = line.split()
            cmd = parts[0].lower()
            if cmd == "online":
                for u in engine.fetch_online_users():
                    print(f"  {'ONLINE' if u['online'] else 'OFFLINE'} @{u['username']} ({u['uid']}) - {u['bio']}")
            elif cmd == "self":
                engine.start_self_loopback()
            elif cmd == "cam":
                engine.toggle_camera()
            elif cmd == "screen":
                engine.toggle_screen_share()
            elif cmd == "sendfile" and len(parts) >= 2:
                engine.send_local_file("global", " ".join(parts[1:]))
            elif cmd == "chat" and len(parts) >= 2:
                engine.send_chat("global", " ".join(parts[1:]))
                print("Sent to Global Chat.")
            elif cmd == "dm" and len(parts) >= 3:
                engine.send_chat(_dm_room_id(engine.user_id, parts[1]), " ".join(parts[2:]))
                print(f"Sent DM to {parts[1]}.")
            elif cmd == "bio" and len(parts) >= 2:
                engine.bio = " ".join(parts[1:])[:80]
                engine.save_settings()
                engine.push_my_profile_now()
                print(f"Bio set to: {engine.bio}")
            elif cmd == "ring" and len(parts) >= 2:
                resolved = engine.resolve_target_uid(" ".join(parts[1:]))
                if resolved:
                    engine.ring_targets([resolved])
                else:
                    print("User not found.")
            elif cmd == "add" and len(parts) >= 2:
                resolved = engine.resolve_target_uid(" ".join(parts[1:]))
                if resolved:
                    engine.ring_targets([resolved], add_to_existing=True)
                else:
                    print("User not found.")
            elif cmd == "accept":
                engine.accept_pending_ring()
            elif cmd == "decline":
                engine.decline_pending_ring()
            elif cmd == "bye":
                engine.hang_up()
            elif cmd in ("quit", "exit"):
                break
    except KeyboardInterrupt:
        pass
    finally:
        engine.shutdown()


def prompt_startup() -> str:
    settings = _load_json_file(SETTINGS_FILE, {})
    user_id = str(settings.get("user_id") or "").strip() or f"pc-{uuid.uuid4().hex[:12]}"
    varname = str(settings.get("username") or settings.get("caller_name") or socket.gethostname()).strip() or socket.gethostname()
    raw_fb_url = settings.get("firebase_db_url")
    fb_url = DEFAULT_FIREBASE_DB_URL if raw_fb_url is None else str(raw_fb_url).strip()
    fb_auth = str(settings.get("firebase_auth_token") or "").strip()

    print(f'Saved User ID: "{user_id}"')
    try:
        ans = input(f'Use saved username "{varname}"? [Y/n]: ').strip().lower()
    except EOFError:
        ans = "y"
    if ans in ("n", "no", "change", "c"):
        new_name = input("Enter new username: ").strip()
        if new_name:
            varname = new_name

    settings["user_id"] = user_id
    settings["username"] = varname
    settings["caller_name"] = varname
    settings["firebase_db_url"] = fb_url
    settings["firebase_auth_token"] = fb_auth
    _save_json_file(SETTINGS_FILE, settings)

    mode = ""
    while mode not in ("gui", "text"):
        try:
            choice = input("Choose mode [gui / text]: ").strip().lower()
        except EOFError:
            choice = "gui"
        if choice in ("g", "gui"):
            mode = "gui"
        elif choice in ("t", "text", "cli"):
            mode = "text"
    return mode


def main() -> None:
    _ensure_console_window()
    _print_install_notice()
    print("=== PulseCall Launcher (Voice + Video + Screen Share + Files + Chat + Profiles) ===")
    try:
        mode = prompt_startup()
        if mode == "gui":
            root = tk.Tk()
            if _MISSING_CORE:
                root.withdraw()
                messagebox.showwarning(
                    "Missing Required Packages",
                    f"Some required packages are not installed:\n{', '.join(_MISSING_CORE)}\n\n"
                    f"Run this command to install everything:\n{INSTALL_ALL_CMD}",
                )
                root.deiconify()
            PulseCallGUI(root)
            root.mainloop()
        elif mode == "text":
            run_text_mode()
    except Exception as exc:
        err_root = tk.Tk()
        err_root.withdraw()
        messagebox.showerror("PulseCall Error", f"{type(exc).__name__}: {exc}")
        err_root.destroy()


if __name__ == "__main__":
    main()
