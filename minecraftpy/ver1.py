#!/usr/bin/env python3
"""Minecraft Server Manager (Bedrock + Java/Paper + Floodgate Crossplay + Multi-World + Auto-Fix + Connect QR + State of Life).

Run:  python bedrock_gui.py
"""
import json
import os
import platform
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urljoin
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

BASE = os.path.dirname(os.path.abspath(__file__))
BEDROCK_DIR = os.path.join(BASE, "bedrock-server")
JAVA_DIR = os.path.join(BASE, "java-server")
GEYSER_DIR = os.path.join(BASE, "geyser-bridge")
BACKUP_DIR = os.path.join(BASE, "backups")
CFG_PATH = os.path.join(BASE, "gui_config.json")

BEDROCK_PROPS = os.path.join(BEDROCK_DIR, "server.properties")
JAVA_PROPS = os.path.join(JAVA_DIR, "server.properties")
JAVA_EULA = os.path.join(JAVA_DIR, "eula.txt")
JAVA_JAR = os.path.join(JAVA_DIR, "server.jar")
JAVA_PLUGINS_DIR = os.path.join(JAVA_DIR, "plugins")
FLOODGATE_JAR = os.path.join(JAVA_PLUGINS_DIR, "floodgate-spigot.jar")
FLOODGATE_KEY_SRC = os.path.join(JAVA_PLUGINS_DIR, "floodgate", "key.pem")

GEYSER_JAR = os.path.join(GEYSER_DIR, "Geyser-Standalone.jar")
GEYSER_CFG = os.path.join(GEYSER_DIR, "config.yml")
FLOODGATE_KEY_DST = os.path.join(GEYSER_DIR, "key.pem")

IS_WIN = platform.system() == "Windows"
BEDROCK_EXE = os.path.join(BEDROCK_DIR, "bedrock_server.exe" if IS_WIN else "bedrock_server")

BEDROCK_API = "https://net-secondary.web.minecraft-services.net/api/v1.0/download/links"
MOJANG_MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
PAPER_API_VERSIONS = "https://api.papermc.io/v2/projects/paper"
GEYSER_DOWNLOAD_URL = (
    "https://download.geysermc.org/v2/projects/geyser/versions/latest/builds/latest/downloads/standalone"
)
FLOODGATE_SPIGOT_URL = (
    "https://download.geysermc.org/v2/projects/floodgate/versions/latest/builds/latest/downloads/spigot"
)

UA = {"User-Agent": "Mozilla/5.0"}
BEDROCK_PRESERVE = {"server.properties", "allowlist.json", "permissions.json", "whitelist.json"}
KEEP_BACKUPS = 10

BOOL = ["true", "false"]
BEDROCK_FIELDS = [
    ("server-name", "Server name", "str", None),
    ("level-name", "World folder", "str", None),
    ("level-seed", "Seed", "str", None),
    ("gamemode", "Game mode", "choice", ["survival", "creative", "adventure"]),
    ("difficulty", "Difficulty", "choice", ["peaceful", "easy", "normal", "hard"]),
    ("max-players", "Max players", "int", None),
    ("server-port", "Bedrock IPv4 port (UDP/TCP)", "int", None),
    ("server-portv6", "Bedrock IPv6 port (UDP)", "int", None),
    ("online-mode", "Require Xbox login", "choice", BOOL),
    ("allow-list", "Allowlist only", "choice", BOOL),
    ("allow-cheats", "Allow cheats", "choice", BOOL),
    ("view-distance", "View distance", "int", None),
    ("tick-distance", "Simulation distance", "int", None),
    ("default-player-permission-level", "Default permission", "choice",
     ["visitor", "member", "operator"]),
    ("player-idle-timeout", "Idle kick (min, 0=off)", "int", None),
    ("texturepack-required", "Require texture pack", "choice", BOOL),
]

JAVA_FIELDS = [
    ("motd", "Server MOTD", "str", None),
    ("level-name", "World folder", "str", None),
    ("level-seed", "Seed", "str", None),
    ("gamemode", "Game mode", "choice", ["survival", "creative", "adventure", "spectator"]),
    ("difficulty", "Difficulty", "choice", ["peaceful", "easy", "normal", "hard"]),
    ("max-players", "Max players", "int", None),
    ("online-mode", "Online mode (Mojang auth)", "choice", BOOL),
    ("white-list", "Java whitelist only", "choice", BOOL),
    ("enforce-whitelist", "Enforce whitelist", "choice", BOOL),
    ("allow-flight", "Allow flight", "choice", BOOL),
    ("pvp", "Allow PvP", "choice", BOOL),
    ("view-distance", "View distance", "int", None),
    ("simulation-distance", "Simulation distance", "int", None),
    ("spawn-protection", "Spawn protection radius", "int", None),
]

DEFAULT_CFG = {
    "version": None,
    "java_version": None,
    "java_exe": None,
    "geyser_installed": False,
    "eula": False,
    "bedrock_enabled": False,
    "java_enabled": True,
    "crossplay_enabled": True,
    "auto_fix": True,
    "java_port": "25565",
    "java_ram_mb": 1536,
    "low_memory_mode": False,
    "active_world": "world",
    "worlds": ["world"],
    "auto_restart": True,
    "autostart": False,
    "check_updates": True,
    "backup_minutes": 30,
    "auto_upnp": False,
    "life_mood": "Thriving",
    "life_note": "",
}

CONNECT_RE = re.compile(r"Player connected: (.+?), xuid: (\d*)")
DISCONNECT_RE = re.compile(r"Player disconnected: (.+?), xuid: (\d*)")
JAVA_JOIN_RE = re.compile(r":\s+([A-Za-z0-9_]+) joined the game")
JAVA_LEAVE_RE = re.compile(r":\s+([A-Za-z0-9_]+) left the game")

STATE_COLORS = {
    "stopped": "#c0392b",
    "starting": "#d97706",
    "running": "#16a34a",
    "stopping": "#d97706",
    "disabled": "#64748b",
}

JAVA_NON_WORLD_DIRS = {
    "libraries", "logs", "plugins", "config", "versions", "crash-reports", "cache", "defaultconfigs"
}


def fetch(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60)


def latest_bedrock_info():
    kind = "serverBedrockWindows" if IS_WIN else "serverBedrockLinux"
    links = json.load(fetch(BEDROCK_API))["result"]["links"]
    url = next(item["downloadUrl"] for item in links if item["downloadType"] == kind)
    m = re.search(r"bedrock-server-([\d.]+)\.zip", url)
    return url, (m.group(1) if m else "unknown")


def latest_java_info():
    manifest = json.load(fetch(MOJANG_MANIFEST_URL))
    release_ver = manifest["latest"]["release"]
    ver_entry = next(v for v in manifest["versions"] if v["id"] == release_ver)
    ver_meta = json.load(fetch(ver_entry["url"]))
    srv = ver_meta["downloads"]["server"]
    return srv["url"], release_ver


def _probe_java_exe(exe_path):
    if not exe_path:
        return None
    if os.path.isabs(exe_path) and not os.path.exists(exe_path):
        return None
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}
    try:
        r = subprocess.run(
            [exe_path, "-version"],
            capture_output=True, text=True, timeout=4, **kw
        )
        out = f"{r.stdout}\n{r.stderr}"
        m = re.search(r'version\s+"(\d+)(?:\.(\d+))?', out)
        if not m:
            return None
        major = int(m.group(1))
        if major == 1 and m.group(2):
            return int(m.group(2))
        return major
    except Exception:  # noqa: BLE001
        return None


def find_java_runtimes():
    candidates = []
    seen = set()
    exe_name = "java.exe" if IS_WIN else "java"

    def add_candidate(path):
        if not path:
            return
        norm = os.path.normpath(path) if os.path.isabs(path) else path
        key = norm.lower() if IS_WIN else norm
        if key in seen:
            return
        seen.add(key)
        major = _probe_java_exe(norm)
        if major is not None:
            candidates.append((major, norm))

    which_java = shutil.which("java")
    if which_java:
        add_candidate(which_java)
    add_candidate("java")

    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        add_candidate(os.path.join(java_home, "bin", exe_name))

    jvm_dirs = []
    if IS_WIN:
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            base_dir = os.environ.get(env_key)
            if base_dir and os.path.isdir(base_dir):
                for vendor in ("Java", "Eclipse Adoptium", "Microsoft", "Semeru", "BellSoft", "Zulu", "Amazon Corretto"):
                    vdir = os.path.join(base_dir, vendor)
                    if os.path.isdir(vdir):
                        jvm_dirs.append(vdir)
    elif platform.system() == "Darwin":
        jvm_dirs.extend(["/Library/Java/JavaVirtualMachines", "/opt/homebrew/opt"])
    else:
        jvm_dirs.extend(["/usr/lib/jvm", "/opt/java"])

    for jdir in jvm_dirs:
        if not os.path.isdir(jdir):
            continue
        try:
            entries = os.listdir(jdir)
        except OSError:
            continue
        for entry in entries[:40]:
            sub = os.path.join(jdir, entry)
            for candidate_bin in (
                os.path.join(sub, "bin", exe_name),
                os.path.join(sub, "Contents", "Home", "bin", exe_name),
            ):
                if os.path.exists(candidate_bin):
                    add_candidate(candidate_bin)

    return candidates


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _qr_modules_from_text(payload):
    size = 25
    data = payload.encode("utf-8")[:32]
    bits = [0, 1, 0, 0]
    cc = len(data)
    for shift in range(7, -1, -1):
        bits.append((cc >> shift) & 1)
    for b in data:
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)
    bits.extend([0, 0, 0, 0])
    while len(bits) % 8 != 0:
        bits.append(0)
    pad_bytes = [0xEC, 0x11]
    p_idx = 0
    while len(bits) < 272:
        pb = pad_bytes[p_idx % 2]
        p_idx += 1
        for shift in range(7, -1, -1):
            bits.append((pb >> shift) & 1)

    grid = [[None for _ in range(size)] for _ in range(size)]
    reserved = [[False for _ in range(size)] for _ in range(size)]

    def place_finder(r0, c0):
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc_i = r0 + r, c0 + c
                if 0 <= rr < size and 0 <= cc_i < size:
                    in_outer = r in (0, 6) or c in (0, 6)
                    in_inner = 2 <= r <= 4 and 2 <= c <= 4
                    border = r == -1 or r == 7 or c == -1 or c == 7
                    grid[rr][cc_i] = (in_outer or in_inner) and not border
                    reserved[rr][cc_i] = True

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    for r in range(-2, 3):
        for c in range(-2, 3):
            rr, cc_i = 18 + r, 18 + c
            if not reserved[rr][cc_i]:
                grid[rr][cc_i] = max(abs(r), abs(c)) != 1
                reserved[rr][cc_i] = True

    for i in range(8, size - 8):
        if not reserved[6][i]:
            grid[6][i] = (i % 2 == 0)
            reserved[6][i] = True
        if not reserved[i][6]:
            grid[i][6] = (i % 2 == 0)
            reserved[i][6] = True

    grid[17][8] = True
    reserved[17][8] = True

    for i in range(9):
        if i < size:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if c < 0 or reserved[r][c]:
                    continue
                b = bits[bit_idx] if bit_idx < len(bits) else 0
                bit_idx += 1
                val = bool(b)
                if (r + c) % 2 == 0:
                    val = not val
                grid[r][c] = val
        col -= 2
        upward = not upward

    fmt_bits = [int(ch) for ch in "111011111000100"]
    for i in range(6):
        grid[8][i] = bool(fmt_bits[i])
    grid[8][7] = bool(fmt_bits[6])
    grid[8][8] = bool(fmt_bits[7])
    grid[7][8] = bool(fmt_bits[8])
    for i in range(9, 15):
        grid[14 - i][8] = bool(fmt_bits[i])
    for i in range(8):
        grid[8][size - 1 - i] = bool(fmt_bits[i])
    for i in range(8, 15):
        grid[size - 15 + i][8] = bool(fmt_bits[i])

    return [[bool(cell) for cell in row] for row in grid]


def quote(name):
    return f'"{name}"'


def is_private(ip):
    m = re.match(r"(\d+)\.(\d+)\.", ip or "")
    if not m:
        return False
    a, b = int(m.group(1)), int(m.group(2))
    return (
        a == 10
        or (a == 172 and 16 <= b <= 31)
        or (a == 192 and b == 168)
        or (a == 100 and 64 <= b <= 127)
        or a == 127
    )


def upnp_find():
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
        "MX: 2\r\nST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n"
    ).encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    locations = []
    try:
        try:
            s.bind((local_ip(), 0))
        except OSError:
            pass
        s.sendto(msg, ("239.255.255.250", 1900))
        while True:
            data, _ = s.recvfrom(65535)
            m = re.search(r"(?im)^location:\s*(\S+)", data.decode(errors="ignore"))
            if m and m.group(1) not in locations:
                locations.append(m.group(1))
    except (socket.timeout, OSError):
        pass
    finally:
        s.close()
    for loc in locations:
        try:
            root = ET.fromstring(fetch(loc).read())
            for svc in root.iter():
                if svc.tag.endswith("service"):
                    st, cu = svc.find("{*}serviceType"), svc.find("{*}controlURL")
                    if st is not None and cu is not None and (
                        "WANIPConnection" in st.text or "WANPPPConnection" in st.text
                    ):
                        return urljoin(loc, cu.text), st.text
        except Exception:  # noqa: BLE001
            continue
    return None


def upnp_call(ctrl, stype, action, args):
    body = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    env = (
        '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
        f'<u:{action} xmlns:u="{stype}">{body}</u:{action}></s:Body></s:Envelope>'
    ).encode()
    req = urllib.request.Request(
        ctrl,
        data=env,
        headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{stype}#{action}"',
        },
    )
    try:
        return urllib.request.urlopen(req, timeout=10).read().decode(errors="ignore")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="ignore")
        m = re.search(r"<errorDescription>(.*?)</errorDescription>", detail)
        raise RuntimeError(m.group(1) if m else f"HTTP {e.code}") from None


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Minecraft Server Manager • Paper + Floodgate + NetherNet + Auto-Fix + Connect QR")
        self.geometry("1280x820")
        self.minsize(1020, 640)

        self.cfg = dict(DEFAULT_CFG)
        try:
            self.cfg.update(json.load(open(CFG_PATH, encoding="utf-8")))
        except (OSError, ValueError):
            pass

        if self.cfg.get("active_world") not in self.cfg["worlds"]:
            self.cfg["worlds"].insert(0, self.cfg.get("active_world") or "world")

        self.q = queue.Queue()
        self.procs = {"bedrock": None, "java": None, "geyser": None}
        self.states = {"bedrock": "stopped", "java": "stopped"}
        self.stopping = {"bedrock": False, "java": False}
        self.restart_after_stop = {"bedrock": False, "java": False}
        self.restart_jobs = {"bedrock": None, "java": None}
        self.crashes = {"bedrock": 0, "java": 0}
        self.autofix_count = 0
        self.start_times = {"bedrock": 0, "java": 0}
        self._autofix_cooldown = {}
        self._msg_cooldown = {}
        self._log_entries = []
        self._corrupt_detected = {"bedrock": False, "java": False}
        self._java_27_fallback_tried = False
        self._cached_runtimes = None

        self.busy = False
        self.last_backup = time.time()
        self.players = {}
        self.history, self.hist_pos = [], 0
        self.save_ready = threading.Event()
        self.vars = {}
        self.java_vars = {}
        self.port = "19132"
        self.max_players = "?"
        self.public_ip = None
        self.upnp = None
        self.mapped = set()

        self.apply_theme()
        self.build_ui()
        self.load_props()
        self.sync_edition_toggles_ui()
        self.refresh_states()
        self.refresh_worlds_ui()
        self.refresh_life_state()
        self.refresh_qr()

        if "\\Temp\\" in BASE or "/Temp/" in BASE or "MicrosoftEdgeDownloads" in BASE:
            self.record_diag(
                f"Running inside temporary folder: {BASE}",
                "Temporary/download folders can be cleaned up or restricted by Windows.",
                "Move bedrock_gui.py to a permanent folder like C:\\MinecraftServer and relaunch."
            )

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)
        self.after(1000, self.tick)
        self.after(1200, self.startup)
        self.after(1800, self.refresh_network)

    # -------------------------------------------------------- java runtime helper
    def _get_java_runtimes(self, force_rescan=False):
        if self._cached_runtimes is not None and not force_rescan:
            return self._cached_runtimes
        configured = self.cfg.get("java_exe")
        if configured and not force_rescan:
            major = _probe_java_exe(configured)
            if major is not None:
                self._cached_runtimes = [(major, configured)]
                return self._cached_runtimes
        runtimes = find_java_runtimes()
        self._cached_runtimes = runtimes
        return runtimes

    def _resolve_java_executable(self, prefer_25_if_27=False, force_rescan=False):
        runtimes = self._get_java_runtimes(force_rescan=force_rescan)
        if not runtimes:
            return None, None

        configured = self.cfg.get("java_exe")
        if configured and not force_rescan:
            major = _probe_java_exe(configured)
            if major is not None:
                if prefer_25_if_27 and major >= 27:
                    j25 = next((path for maj, path in runtimes if maj == 25), None)
                    if j25:
                        return j25, 25
                return configured, major

        if prefer_25_if_27:
            j25 = next((path for maj, path in runtimes if maj == 25), None)
            if j25:
                return j25, 25

        for maj, path in runtimes:
            if maj == 25:
                return path, maj
        return runtimes[0][1], runtimes[0][0]

    def _fast_java_bin(self):
        cfg_exe = self.cfg.get("java_exe")
        if cfg_exe and (not os.path.isabs(cfg_exe) or os.path.exists(cfg_exe)):
            return cfg_exe
        if self._cached_runtimes:
            return self._cached_runtimes[0][1]
        return shutil.which("java") or "java"

    # ------------------------------------------------------------------ theme & UI
    def apply_theme(self):
        self.configure(bg="#0f172a")
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        bg, panel, fg, accent = "#0f172a", "#1e293b", "#f1f5f9", "#38bdf8"
        style.configure(".", background=bg, foreground=fg, fieldbackground="#1e293b", bordercolor="#334155")
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=fg)
        style.configure("TLabelframe", background=panel, foreground=fg, bordercolor="#334155")
        style.configure("TLabelframe.Label", background=panel, foreground=accent, font=("TkDefaultFont", 9, "bold"))
        style.configure("TButton", background="#334155", foreground=fg, padding=(8, 4))
        style.map("TButton", background=[("active", "#475569"), ("disabled", "#1e293b")],
                  foreground=[("disabled", "#64748b")])
        style.configure("TCheckbutton", background=bg, foreground=fg)
        style.configure("TNotebook", background=bg, bordercolor="#334155")
        style.configure("TNotebook.Tab", background="#1e293b", foreground="#94a3b8", padding=(12, 6))
        style.map("TNotebook.Tab", background=[("selected", "#334155")], foreground=[("selected", "#ffffff")])
        style.configure("Treeview", background="#1e293b", foreground=fg, fieldbackground="#1e293b", rowheight=24)
        style.configure("Treeview.Heading", background="#334155", foreground=fg)
        style.configure("Horizontal.TProgressbar", troughcolor="#1e293b", background="#22c55e")

    def build_ui(self):
        top = ttk.Frame(self, padding=(8, 6))
        top.pack(fill="x")

        self.btn_start = ttk.Button(top, text="▶ Start Enabled", command=self.start_enabled_servers)
        self.btn_stop = ttk.Button(top, text="■ Stop All", command=self.stop_all_servers)
        self.btn_restart = ttk.Button(top, text="⟳ Restart All", command=self.restart_all_servers)
        self.btn_kill = ttk.Button(top, text="✖ Kill All", command=self.kill_all_servers)
        for b in (self.btn_start, self.btn_stop, self.btn_restart, self.btn_kill):
            b.pack(side="left", padx=2)

        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=6)

        self.bedrock_on_var = tk.BooleanVar(value=bool(self.cfg["bedrock_enabled"]))
        self.java_on_var = tk.BooleanVar(value=bool(self.cfg["java_enabled"]))
        self.crossplay_var = tk.BooleanVar(value=bool(self.cfg["crossplay_enabled"]))
        self.autofix_var = tk.BooleanVar(value=bool(self.cfg.get("auto_fix", True)))

        ttk.Checkbutton(top, text="Bedrock", variable=self.bedrock_on_var, command=self.toggle_bedrock_enabled).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="Java/Paper", variable=self.java_on_var, command=self.toggle_java_enabled).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="Geyser", variable=self.crossplay_var, command=self.toggle_crossplay_enabled).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="Auto-Fix", variable=self.autofix_var, command=self.toggle_autofix).pack(side="left", padx=2)

        self.bedrock_status = tk.Label(
            top, text="BEDROCK: STOPPED", fg="white", bg=STATE_COLORS["stopped"],
            padx=7, pady=2, font=("TkDefaultFont", 8, "bold")
        )
        self.bedrock_status.pack(side="left", padx=3)

        self.java_status = tk.Label(
            top, text="JAVA: STOPPED", fg="white", bg=STATE_COLORS["stopped"],
            padx=7, pady=2, font=("TkDefaultFont", 8, "bold")
        )
        self.java_status.pack(side="left", padx=3)

        self.life_pill = tk.Label(
            top, text="LIFE: 100%", fg="#0f172a", bg="#4ade80",
            padx=8, pady=2, font=("TkDefaultFont", 8, "bold")
        )
        self.life_pill.pack(side="left", padx=4)

        self.world_badge = ttk.Label(top, text="World: world", font=("TkDefaultFont", 9, "bold"))
        self.world_badge.pack(side="left", padx=6)
        self.uptime = ttk.Label(top, text="Uptime: --")
        self.uptime.pack(side="left", padx=5)
        self.count_lbl = ttk.Label(top, text="Players: 0")
        self.count_lbl.pack(side="left", padx=5)
        self.addr_lbl = ttk.Label(top, text="", foreground="#94a3b8")
        self.addr_lbl.pack(side="right")

        pane = ttk.PanedWindow(self, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=8, pady=4)
        nb = ttk.Notebook(pane)
        pane.add(nb, weight=4)
        right = ttk.Frame(pane, padding=(8, 0))
        pane.add(right, weight=1)

        self.build_console(nb)
        self.build_life_tab(nb)
        self.build_worlds_tab(nb)
        self.build_diagnostics_tab(nb)
        self.build_bedrock_settings(nb)
        self.build_java_settings(nb)
        self.build_options(nb)
        self.build_network(nb)
        self.build_qr_tab(nb)
        self.build_players(right)

        bar = ttk.Frame(self, padding=(8, 4))
        bar.pack(fill="x")
        self.progress = ttk.Progressbar(bar, length=220, maximum=100)
        self.progress.pack(side="right")
        self.msg = ttk.Label(bar, text="Ready.", foreground="#94a3b8")
        self.msg.pack(side="left")

    def build_console(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text="Console")

        flt = ttk.Frame(f)
        flt.pack(fill="x", pady=(0, 4))
        ttk.Label(flt, text="Filter:").pack(side="left")
        self.filter_var = tk.StringVar(value="ALL")
        cb = ttk.Combobox(
            flt, textvariable=self.filter_var,
            values=["ALL", "JAVA", "BEDROCK", "GEYSER", "AUTO-FIX", "ERRORS"],
            state="readonly", width=11
        )
        cb.pack(side="left", padx=(4, 10))
        cb.bind("<<ComboboxSelected>>", lambda e: self.redraw_console())

        ttk.Label(flt, text="Search:").pack(side="left")
        self.search_var = tk.StringVar()
        se = ttk.Entry(flt, textvariable=self.search_var, width=24)
        se.pack(side="left", padx=4)
        se.bind("<KeyRelease>", lambda e: self.redraw_console())
        ttk.Button(flt, text="Reset", command=self.reset_console_filter).pack(side="left", padx=2)

        box = ttk.Frame(f)
        box.pack(fill="both", expand=True)
        self.console = tk.Text(
            box, bg="#0b1120", fg="#e2e8f0", insertbackground="white",
            font=("Consolas" if IS_WIN else "monospace", 10),
            wrap="word", state="disabled", relief="flat", padx=8, pady=6
        )
        sb = ttk.Scrollbar(box, command=self.console.yview)
        self.console.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.console.pack(side="left", fill="both", expand=True)
        for tag, color in {
            "err": "#f87171", "warn": "#fbbf24", "join": "#4ade80",
            "leave": "#60a5fa", "cmd": "#c084fc", "sys": "#38bdf8",
            "java": "#fb923c", "bedrock": "#2dd4bf", "fix": "#86efac",
        }.items():
            self.console.tag_config(tag, foreground=color)

        quick = ttk.Frame(f)
        quick.pack(fill="x", pady=(6, 0))
        for label, cmd in [
            ("Day", "time set day"), ("Night", "time set night"),
            ("Clear", "weather clear"), ("Rain", "weather rain"),
            ("Keep Inv ON", "gamerule keepInventory true"),
            ("Save Hold", "save hold"), ("Save Resume", "save resume"),
            ("Door / Ports", "door"),
            ("List", "list"),
        ]:
            ttk.Button(quick, text=label, command=lambda c=cmd: self.send_cmd(c)).pack(side="left", padx=2)
        ttk.Button(quick, text="Auto-Fix Scan", command=self.run_autofix_scan).pack(side="right", padx=2)
        ttk.Button(quick, text="Clear", command=self.clear_console).pack(side="right")

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="Target:").pack(side="left")
        self.target_var = tk.StringVar(value="auto")
        ttk.Combobox(
            row, textvariable=self.target_var, values=["auto", "bedrock", "java"],
            state="readonly", width=9
        ).pack(side="left", padx=(4, 8))

        ttk.Label(row, text="Command:").pack(side="left")
        self.entry = ttk.Entry(row)
        self.entry.pack(side="left", fill="x", expand=True, padx=4)
        self.entry.bind("<Return>", self.submit_cmd)
        self.entry.bind("<Up>", lambda e: self.hist_move(-1))
        self.entry.bind("<Down>", lambda e: self.hist_move(1))
        ttk.Button(row, text="Send", command=self.submit_cmd).pack(side="left")

    def build_life_tab(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="State of Life")

        top_card = ttk.LabelFrame(f, text="Server & Session State of Life", padding=12)
        top_card.pack(fill="x", pady=(0, 10))

        self.life_score_lbl = ttk.Label(
            top_card, text="State of Life Score: 100 / 100",
            font=("TkDefaultFont", 14, "bold"), foreground="#4ade80"
        )
        self.life_score_lbl.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        self.life_bars = {}
        self.life_vals = {}
        metrics = [
            ("stability", "Stability (No locks / port conflicts)"),
            ("backup", "Backup Freshness (Save protection)"),
            ("pacing", "Uptime Pacing (Session fatigue)"),
            ("presence", "World Presence (Active players)"),
        ]
        for idx, (key, label) in enumerate(metrics, start=1):
            ttk.Label(top_card, text=label).grid(row=idx, column=0, sticky="w", pady=4, padx=(0, 12))
            pb = ttk.Progressbar(top_card, length=260, maximum=100)
            pb.grid(row=idx, column=1, sticky="w", pady=4)
            vl = ttk.Label(top_card, text="100%", width=8)
            vl.grid(row=idx, column=2, sticky="w", padx=8)
            self.life_bars[key] = pb
            self.life_vals[key] = vl

        sys_card = ttk.LabelFrame(f, text="Host Vitals & Rituals", padding=12)
        sys_card.pack(fill="x", pady=(0, 10))

        self.vitals_lbl = ttk.Label(sys_card, text="CPU: --% | RAM: -- | Auto-Fixes Applied: 0")
        self.vitals_lbl.pack(anchor="w", pady=(0, 8))

        r_row = ttk.Frame(sys_card)
        r_row.pack(fill="x", pady=2)
        ttk.Label(r_row, text="Vibe / Mood:").pack(side="left")
        self.mood_var = tk.StringVar(value=self.cfg.get("life_mood", "Thriving"))
        mood_cb = ttk.Combobox(
            r_row, textvariable=self.mood_var,
            values=["Thriving", "Cozy & Calm", "High Energy", "Maintenance Mode", "Needs Rest"],
            state="readonly", width=18
        )
        mood_cb.pack(side="left", padx=(6, 14))
        mood_cb.bind("<<ComboboxSelected>>", lambda e: self.save_life_checkin())

        ttk.Label(r_row, text="Session Note:").pack(side="left")
        self.life_note_var = tk.StringVar(value=self.cfg.get("life_note", ""))
        ttk.Entry(r_row, textvariable=self.life_note_var, width=36).pack(side="left", padx=6, fill="x", expand=True)
        ttk.Button(r_row, text="Save Check-In", command=self.save_life_checkin).pack(side="left", padx=4)

        act_row = ttk.Frame(sys_card)
        act_row.pack(fill="x", pady=(8, 0))
        ttk.Button(act_row, text="Take Care Backup Now", command=self.backup).pack(side="left", padx=2)
        ttk.Button(act_row, text="Gentle World Refresh", command=self.gentle_refresh).pack(side="left", padx=2)
        ttk.Button(act_row, text="Sync Geyser Auth Now", command=lambda: self._configure_geyser_floodgate(log_changes=True)).pack(side="left", padx=2)
        ttk.Button(act_row, text="Run Auto-Fix Scan", command=self.run_autofix_scan).pack(side="left", padx=2)

        adv_card = ttk.LabelFrame(f, text="State of Life Guidance", padding=12)
        adv_card.pack(fill="both", expand=True)
        self.life_advice = tk.Text(
            adv_card, bg="#0b1120", fg="#cbd5e1", height=6, wrap="word",
            state="disabled", relief="flat", padx=8, pady=6
        )
        self.life_advice.pack(fill="both", expand=True)

    def build_diagnostics_tab(self, nb):
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Diagnostics")

        top_row = ttk.Frame(f)
        top_row.pack(fill="x", pady=(0, 6))
        ttk.Button(top_row, text="Run Auto-Fix Scan Now", command=self.run_autofix_scan).pack(side="left", padx=2)
        ttk.Button(top_row, text="Clear Diagnostics", command=self.clear_diag).pack(side="left", padx=2)

        self.diag_box = tk.Text(
            f, bg="#0b1120", fg="#e2e8f0", wrap="word", state="disabled",
            font=("Consolas" if IS_WIN else "monospace", 10), relief="flat", padx=8, pady=6
        )
        sb = ttk.Scrollbar(f, command=self.diag_box.yview)
        self.diag_box.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.diag_box.pack(side="left", fill="both", expand=True)

    def build_worlds_tab(self, nb):
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Worlds")

        ttk.Label(
            f, text="All Worlds on Server (Bedrock & Java/Paper)",
            font=("TkDefaultFont", 10, "bold")
        ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 6))

        self.world_list = tk.Listbox(
            f, height=13, width=46, bg="#1e293b", fg="#f1f5f9",
            selectbackground="#38bdf8", selectforeground="#0f172a"
        )
        self.world_list.grid(row=1, column=0, rowspan=9, columnspan=2, sticky="nsew", padx=(0, 10))
        f.columnconfigure(1, weight=1)
        f.rowconfigure(9, weight=1)

        ttk.Button(f, text="Refresh World List", command=self.refresh_worlds_ui).grid(row=1, column=2, sticky="ew", pady=2)
        ttk.Button(f, text="Set Active World", command=self.activate_selected_world).grid(row=2, column=2, sticky="ew", pady=2)
        ttk.Button(f, text="New World…", command=self.create_world_dialog).grid(row=3, column=2, sticky="ew", pady=2)
        ttk.Button(f, text="Import World Folder…", command=self.import_world_folder).grid(row=4, column=2, sticky="ew", pady=2)
        ttk.Button(f, text="Send User to World…", command=self.send_user_to_selected_world_dialog).grid(
            row=5, column=2, sticky="ew", pady=2
        )
        ttk.Button(f, text="Backup Active World", command=self.backup).grid(row=6, column=2, sticky="ew", pady=2)
        ttk.Button(f, text="Open Worlds Folder", command=self.open_worlds_dir).grid(row=7, column=2, sticky="ew", pady=2)
        ttk.Button(f, text="Clear Server Worlds", command=self.clear_server_worlds).grid(row=8, column=2, sticky="ew", pady=(10, 2))

        self.active_world_lbl = ttk.Label(f, text="Active world: world", foreground="#4ade80")
        self.active_world_lbl.grid(row=10, column=0, columnspan=3, sticky="w", pady=(10, 2))
        ttk.Label(
            f,
            text="Command tip: type  sendworld <player> <world_or_dimension>  in Console (e.g., sendworld Steve overworld or sendworld Steve nether).",
            wraplength=680, foreground="#94a3b8"
        ).grid(row=11, column=0, columnspan=3, sticky="w")

    def build_bedrock_settings(self, nb):
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Bedrock Settings")
        for i, (key, label, kind, opts) in enumerate(BEDROCK_FIELDS):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", pady=2, padx=(0, 12))
            var = tk.StringVar()
            self.vars[key] = var
            if kind == "choice":
                w = ttk.Combobox(f, textvariable=var, values=opts, state="readonly", width=28)
            else:
                w = ttk.Entry(f, textvariable=var, width=31)
            w.grid(row=i, column=1, sticky="w")

        row = ttk.Frame(f)
        row.grid(row=len(BEDROCK_FIELDS), column=0, columnspan=2, pady=10, sticky="w")
        ttk.Button(row, text="Save Bedrock settings", command=self.save_bedrock_props).pack(side="left", padx=2)
        ttk.Button(row, text="Reload from file", command=self.load_props).pack(side="left", padx=2)
        ttk.Button(row, text="Open Bedrock folder", command=lambda: self.open_folder(BEDROCK_DIR)).pack(side="left", padx=2)

    def build_java_settings(self, nb):
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Java Settings")
        for i, (key, label, kind, opts) in enumerate(JAVA_FIELDS):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", pady=2, padx=(0, 12))
            var = tk.StringVar()
            self.java_vars[key] = var
            if kind == "choice":
                w = ttk.Combobox(f, textvariable=var, values=opts, state="readonly", width=28)
            else:
                w = ttk.Entry(f, textvariable=var, width=31)
            w.grid(row=i, column=1, sticky="w")

        base_row = len(JAVA_FIELDS)
        ttk.Label(f, text="Java port (TCP)").grid(row=base_row, column=0, sticky="w", pady=2, padx=(0, 12))
        self.java_port_var = tk.StringVar(value=str(self.cfg.get("java_port", "25565")))
        ttk.Entry(f, textvariable=self.java_port_var, width=31).grid(row=base_row, column=1, sticky="w")

        ttk.Label(f, text="Java RAM (MB)").grid(row=base_row + 1, column=0, sticky="w", pady=2, padx=(0, 12))
        self.java_ram_var = tk.StringVar(value=str(self.cfg.get("java_ram_mb", 1536)))
        ttk.Entry(f, textvariable=self.java_ram_var, width=31).grid(row=base_row + 1, column=1, sticky="w")

        row = ttk.Frame(f)
        row.grid(row=base_row + 2, column=0, columnspan=2, pady=10, sticky="w")
        ttk.Button(row, text="Save Java settings", command=self.save_java_props).pack(side="left", padx=2)
        ttk.Button(row, text="Reload from file", command=self.load_props).pack(side="left", padx=2)
        ttk.Button(row, text="Open Java folder", command=lambda: self.open_folder(JAVA_DIR)).pack(side="left", padx=2)

    def build_options(self, nb):
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Manager")
        self.ver_lbl = ttk.Label(f, text="")
        self.ver_lbl.grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 6))

        ttk.Button(f, text="Install / update Bedrock", command=self.install_bedrock_clicked).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Button(f, text="Install / update Paper + Floodgate", command=self.install_java_clicked).grid(row=1, column=1, sticky="w", padx=6)
        ttk.Button(f, text="Install / update Geyser", command=self.install_geyser_clicked).grid(row=1, column=2, sticky="w", padx=6)
        ttk.Button(f, text="Check updates", command=self.check_update).grid(row=1, column=3, sticky="w", padx=6)

        self.opt_vars = {}
        for i, (key, text) in enumerate([
            ("auto_restart", "Auto-restart if a server crashes"),
            ("autostart", "Start enabled servers when this app opens"),
            ("check_updates", "Check for updates on launch"),
        ]):
            v = tk.BooleanVar(value=self.cfg[key])
            self.opt_vars[key] = v
            ttk.Checkbutton(f, text=text, variable=v, command=self.save_cfg_from_ui).grid(
                row=2 + i, column=0, columnspan=4, sticky="w", pady=2
            )

        ttk.Separator(f).grid(row=5, column=0, columnspan=4, sticky="ew", pady=10)
        ttk.Label(f, text="Auto-backup every (minutes, 0 = off):").grid(row=6, column=0, columnspan=2, sticky="w")
        self.backup_var = tk.StringVar(value=str(self.cfg["backup_minutes"]))
        sp = ttk.Spinbox(
            f, from_=0, to=1440, width=6, textvariable=self.backup_var,
            command=self.save_cfg_from_ui
        )
        sp.grid(row=6, column=2, sticky="w", padx=6)
        sp.bind("<FocusOut>", lambda e: self.save_cfg_from_ui())
        ttk.Button(f, text="Backup now", command=self.backup).grid(row=7, column=0, sticky="w", pady=6)
        ttk.Button(f, text="Open backups folder", command=lambda: self.open_folder(BACKUP_DIR)).grid(
            row=7, column=1, sticky="w", padx=6
        )
        ttk.Button(f, text="Reinstall Software", command=self.reinstall_software).grid(
            row=7, column=2, sticky="w", padx=6
        )
        self.refresh_version_label()

    def build_players(self, parent):
        ttk.Label(parent, text="Online players", font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
        self.tree = ttk.Treeview(parent, columns=("edition_xuid", "joined"), height=12)
        self.tree.heading("#0", text="Name")
        self.tree.heading("edition_xuid", text="Edition / XUID")
        self.tree.heading("joined", text="Joined")
        self.tree.column("#0", width=120)
        self.tree.column("edition_xuid", width=120)
        self.tree.column("joined", width=60)
        self.tree.pack(fill="both", expand=True, pady=4)
        self.tree.bind("<Button-3>", self.player_menu)
        self.tree.bind("<Button-2>", self.player_menu)

        grid = ttk.Frame(parent)
        grid.pack(fill="x")
        actions = [
            ("Kick", self.p_kick), ("Message", self.p_msg),
            ("OP", lambda: self.p_cmd("op {}")), ("DeOP", lambda: self.p_cmd("deop {}")),
            ("Teleport…", self.p_tp), ("Send to World…", self.p_send_world),
        ]
        for i, (t, c) in enumerate(actions):
            ttk.Button(grid, text=t, command=c).grid(row=i // 2, column=i % 2, sticky="ew", padx=2, pady=2)
        grid.columnconfigure((0, 1), weight=1)

        self.menu = tk.Menu(self, tearoff=0)
        for t, c in actions + [("Kick + unlist", self.p_kick_unlist)]:
            self.menu.add_command(label=t, command=c)
        gm = tk.Menu(self.menu, tearoff=0)
        for m in ("survival", "creative", "adventure"):
            gm.add_command(label=m, command=lambda m=m: self.p_cmd("gamemode " + m + " {}"))
        self.menu.add_cascade(label="Game mode", menu=gm)

        ttk.Separator(parent).pack(fill="x", pady=8)
        ttk.Label(parent, text="Allowlist", font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
        self.allow_var = tk.StringVar()
        ttk.Entry(parent, textvariable=self.allow_var).pack(fill="x", pady=2)
        row = ttk.Frame(parent)
        row.pack(fill="x")
        for t, c in [("Add", self.allow_add), ("Remove", self.allow_remove),
                     ("List", lambda: self.send_cmd("allowlist list"))]:
            ttk.Button(row, text=t, command=c, width=7).pack(side="left", padx=2)

    # ------------------------------------------------------- state of life
    def save_life_checkin(self):
        self.cfg["life_mood"] = self.mood_var.get()
        self.cfg["life_note"] = self.life_note_var.get().strip()
        self.save_cfg()
        self.refresh_life_state()
        self.msg.config(text="State of Life check-in saved.")

    def gentle_refresh(self):
        self.send_cmd("save-all", echo=False, force_kind="java")
        self.send_cmd("save hold", echo=False, force_kind="bedrock")
        self.after(800, lambda: self.send_cmd("save resume", echo=False, force_kind="bedrock"))
        self.log("State of Life: ran gentle world save & flush.", "sys")
        self.refresh_life_state()

    def refresh_life_state(self):
        crash_penalty = min(40, (self.crashes["bedrock"] + self.crashes["java"]) * 12)
        stability = max(15, 100 - crash_penalty)

        mins_since_backup = max(0.0, (time.time() - self.last_backup) / 60.0)
        backup_score = max(10, int(100 - min(90, mins_since_backup * 1.5)))

        active_starts = [
            self.start_times[k] for k in ("bedrock", "java")
            if self.states[k] == "running" and self.start_times[k]
        ]
        uptime_hrs = ((time.time() - min(active_starts)) / 3600.0) if active_starts else 0.0
        pacing = max(25, int(100 - min(75, uptime_hrs * 8)))

        p_count = len(self.players)
        presence = min(100, 40 + p_count * 15) if active_starts else 50

        overall = int((stability * 0.35) + (backup_score * 0.25) + (pacing * 0.20) + (presence * 0.20))

        if hasattr(self, "life_pill"):
            color = "#4ade80" if overall >= 75 else ("#fbbf24" if overall >= 50 else "#f87171")
            self.life_pill.config(text=f"LIFE: {overall}%", bg=color)

        if hasattr(self, "life_score_lbl"):
            mood = self.cfg.get("life_mood", "Thriving")
            self.life_score_lbl.config(text=f"State of Life Score: {overall} / 100  •  Mood: {mood}")
            for k, val in (("stability", stability), ("backup", backup_score), ("pacing", pacing), ("presence", presence)):
                self.life_bars[k]["value"] = val
                self.life_vals[k].config(text=f"{val}%")

            cpu_str, ram_str, disk_str = "--%", "--", "--"
            try:
                free_gb = shutil.disk_usage(BASE).free / (1024 ** 3)
                disk_str = f"{free_gb:.1f} GB free"
            except OSError:
                pass
            if psutil is not None:
                try:
                    cpu_str = f"{psutil.cpu_percent(interval=None):.0f}%"
                    vm = psutil.virtual_memory()
                    ram_str = f"{vm.percent:.0f}% ({vm.used // (1024**2)}/{vm.total // (1024**2)} MB)"
                except Exception:  # noqa: BLE001
                    pass
            self.vitals_lbl.config(
                text=f"Host CPU: {cpu_str} | Host RAM: {ram_str} | Disk: {disk_str} | Auto-Fixes: {self.autofix_count}"
            )

            tips = []
            try:
                free_gb = shutil.disk_usage(BASE).free / (1024 ** 3)
                if free_gb < 2.0:
                    tips.append(f"• Low disk space ({free_gb:.1f} GB free)—world saves can corrupt when disk is nearly full.")
            except OSError:
                pass
            if mins_since_backup >= 30 and active_starts:
                tips.append("• It has been 30+ minutes since your last backup—consider running 'Take Care Backup Now'.")
            if uptime_hrs >= 6:
                tips.append("• The server has been running for 6+ hours—a scheduled rest/restart keeps memory tidy.")
            if self.cfg.get("low_memory_mode"):
                tips.append("• Low-Memory JVM mode is active to protect against Windows pagefile limits.")
            if self.cfg.get("crossplay_enabled") and not os.path.exists(FLOODGATE_KEY_SRC):
                tips.append("• Floodgate key.pem not found; Geyser uses 'online' auth automatically until Floodgate generates key.pem.")
            if self.cfg.get("life_note"):
                tips.append(f"• Note: {self.cfg['life_note']}")
            if not tips:
                tips.append("• Everything looks steady and well-paced. Keep backups regular and enjoy the world.")

            self.life_advice.configure(state="normal")
            self.life_advice.delete("1.0", "end")
            self.life_advice.insert("end", "\n".join(tips))
            self.life_advice.configure(state="disabled")

    # ------------------------------------------------- diagnostics & auto-fix
    def _log_throttled(self, key, text, tag="warn", interval=15.0):
        now = time.time()
        if now - self._msg_cooldown.get(key, 0) >= interval:
            self._msg_cooldown[key] = now
            self.log(text, tag)

    def record_diag(self, issue, diagnosis, action):
        self.autofix_count += 1
        ts = datetime.now().strftime("%H:%M:%S")
        entry = f"[{ts}] ISSUE: {issue}\n  DIAGNOSIS: {diagnosis}\n  AUTO-FIX: {action}\n\n"
        self.log(f"[AUTO-FIX] {diagnosis} -> {action}", "fix")
        self.q.put(("call", lambda e=entry: self._append_diag(e)))
        self.q.put(("call", self.refresh_life_state))

    def _append_diag(self, text):
        self.diag_box.configure(state="normal")
        self.diag_box.insert("end", text)
        self.diag_box.see("end")
        self.diag_box.configure(state="disabled")

    def clear_diag(self):
        self.diag_box.configure(state="normal")
        self.diag_box.delete("1.0", "end")
        self.diag_box.configure(state="disabled")

    def _can_autofix(self, key, cooldown=8.0):
        if not self.cfg.get("auto_fix", True):
            return False
        now = time.time()
        last = self._autofix_cooldown.get(key, 0)
        if now - last < cooldown:
            return False
        self._autofix_cooldown[key] = now
        return True

    def _find_free_tcp_port(self, start_port, max_tries=25):
        for port in range(start_port, start_port + max_tries):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind(("0.0.0.0", port))
                    return str(port)
                except OSError:
                    continue
        return None

    def _restore_default_java_port_if_free(self):
        if self.procs.get("java") is not None:
            return
        cur = str(self.cfg.get("java_port", "25565"))
        if cur != "25565" and self._find_free_tcp_port(25565, 1) == "25565":
            self.cfg["java_port"] = "25565"
            self.save_cfg()
            self._write_props_key(JAVA_PROPS, "server-port", "25565")
            self._sync_geyser_remote_port("25565")
            self.q.put(("call", lambda: self.java_port_var.set("25565") if hasattr(self, "java_port_var") else None))
            self.q.put(("call", self.update_addr))

    def _sync_geyser_remote_port(self, port_str):
        """Update java.port in Geyser config-version 12 (with fallback for older remote.port)."""
        if not os.path.exists(GEYSER_CFG):
            return False
        try:
            text = open(GEYSER_CFG, encoding="utf-8").read()
            new_text, n = re.subn(
                r"(?ms)(^java:\s*\n(?:[ \t]+.*\n)*?[ \t]+port:\s*)\d+",
                rf"\g<1>{port_str}",
                text,
                count=1,
            )
            if n == 0:
                new_text, n = re.subn(
                    r"(?ms)(^remote:\s*\n(?:[ \t]+.*\n)*?[ \t]+port:\s*)\d+",
                    rf"\g<1>{port_str}",
                    text,
                    count=1,
                )
            if n > 0 and new_text != text:
                open(GEYSER_CFG, "w", encoding="utf-8").write(new_text)
                return True
        except OSError:
            pass
        return False

    def _set_geyser_auth_type(self, auth_mode):
        if not os.path.exists(GEYSER_CFG):
            return False
        try:
            text = open(GEYSER_CFG, encoding="utf-8").read()
            new_text, n = re.subn(
                r"(?m)^([ \t]*auth-type:\s*)(?:online|offline|floodgate)",
                rf"\g<1>{auth_mode}",
                text,
                count=1,
            )
            if n > 0 and new_text != text:
                open(GEYSER_CFG, "w", encoding="utf-8").write(new_text)
                return True
        except OSError:
            pass
        return False

    def _configure_geyser_nethernet(self):
        """Ensure Geyser config-version 12 uses NetherNet cleanly on its own port (default 19132)."""
        if not os.path.exists(GEYSER_CFG):
            return False
        b_port = self.read_props().get("server-port", "19132")
        j_port = str(self.cfg.get("java_port", "25565"))
        try:
            text = open(GEYSER_CFG, encoding="utf-8").read()
            new_text = text

            new_text = re.sub(
                r"(?m)^([ \t]*signaling:)[ \t]+\S+",
                r"\1",
                new_text,
            )

            new_text = re.sub(
                r"(?ms)(^  signaling:\s*\n(?:[ \t]+.*\n)*?[ \t]+mode:\s*)\S+",
                r"\g<1>hybrid",
                new_text,
                count=1,
            )

            new_text = re.sub(
                r"(?m)^([ \t]*transport:\s*)\S+",
                r"\g<1>nethernet",
                new_text,
                count=1,
            )
            new_text = re.sub(
                r"(?m)^([ \t]*webrtc-port:\s*)\d+",
                r"\g<1>0",
                new_text,
                count=1,
            )

            new_text = re.sub(
                r"(?ms)(^bedrock:\s*\n(?:[ \t]+.*\n)*?[ \t]+port:\s*)\d+",
                rf"\g<1>{b_port}",
                new_text,
                count=1,
            )

            new_text = re.sub(
                r"(?ms)(^java:\s*\n(?:[ \t]+.*\n)*?[ \t]+port:\s*)\d+",
                rf"\g<1>{j_port}",
                new_text,
                count=1,
            )

            if new_text != text:
                open(GEYSER_CFG, "w", encoding="utf-8").write(new_text)
                return True
        except OSError:
            pass
        return False

    def _configure_geyser_floodgate(self, log_changes=False, force_mode=None):
        changed = self._configure_geyser_nethernet()
        has_key = os.path.exists(FLOODGATE_KEY_SRC)
        if has_key:
            os.makedirs(GEYSER_DIR, exist_ok=True)
            try:
                if not os.path.exists(FLOODGATE_KEY_DST) or (
                    os.path.getmtime(FLOODGATE_KEY_SRC) != os.path.getmtime(FLOODGATE_KEY_DST)
                ):
                    shutil.copy2(FLOODGATE_KEY_SRC, FLOODGATE_KEY_DST)
                    changed = True
            except OSError:
                pass
        desired_mode = force_mode or ("floodgate" if (has_key or os.path.exists(FLOODGATE_KEY_DST)) else "online")
        if self._set_geyser_auth_type(desired_mode):
            changed = True
        if changed and log_changes and self._can_autofix("geyser_auth_log", 20.0):
            self.log(
                f"[AUTO-FIX] Synced Geyser NetherNet config (v12) and auth-type: {desired_mode}.",
                "fix",
            )
        return changed, desired_mode

    def _auto_resolve_port_conflict(self, quiet_if_ok=False):
        if not self.cfg.get("auto_fix", True):
            return False
        if self.cfg.get("java_enabled") and self.cfg.get("crossplay_enabled") and self.cfg.get("bedrock_enabled"):
            self.cfg["bedrock_enabled"] = False
            self.save_cfg()
            if hasattr(self, "bedrock_on_var"):
                self.bedrock_on_var.set(False)
            if self.procs.get("bedrock"):
                self.stop_edition("bedrock")
            if self._can_autofix("port_19132_conflict", 10.0):
                self.record_diag(
                    "Bedrock Server and Geyser Crossplay both enabled on port 19132.",
                    "Both default to port 19132.",
                    "Disabled Bedrock Server automatically so Geyser can bind port 19132 cleanly."
                )
            return True
        return False

    def _kill_orphan_servers_if_needed(self, target_kind=None):
        if not IS_WIN:
            return
        targets = []
        if target_kind in ("java", None) and self.procs.get("java") is None and self.procs.get("geyser") is None:
            targets.append("java.exe")
        if target_kind in ("bedrock", None) and self.procs.get("bedrock") is None:
            targets.append("bedrock_server.exe")
        for exe_name in targets:
            try:
                subprocess.run(
                    ["taskkill", "/IM", exe_name, "/F"],
                    capture_output=True, text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW
                )
            except Exception:  # noqa: BLE001
                pass

    def _remove_java_session_locks(self):
        if self.procs["java"] is not None:
            return 0
        count = 0
        for root, _, files in os.walk(JAVA_DIR):
            if "session.lock" in files:
                p = os.path.join(root, "session.lock")
                try:
                    os.remove(p)
                    count += 1
                except OSError:
                    pass
        return count

    def _java_jvm_args(self, ram_mb):
        base = ["-Dlog4j.skipJansi=true"]
        if self.cfg.get("low_memory_mode", False):
            heap = max(256, min(int(ram_mb), 768))
            return base + [
                f"-Xmx{heap}M", f"-Xms{min(heap, 256)}M",
                "-XX:MaxMetaspaceSize=192m", "-XX:CompressedClassSpaceSize=64m",
                "-XX:+UseSerialGC",
            ]
        heap = max(512, int(ram_mb))
        return base + [f"-Xmx{heap}M", f"-Xms{min(heap, 1024)}M"]

    def _is_valid_win32_pe(self, exe_path):
        try:
            with open(exe_path, "rb") as f:
                return f.read(2) == b"MZ"
        except OSError:
            return False

    def _quarantine_corrupt_bedrock_world(self):
        active = self.cfg.get("active_world", "world")
        b_world = os.path.join(BEDROCK_DIR, "worlds", active)
        if not os.path.isdir(b_world):
            return False
        quarantine_name = f"{active}_corrupt_{datetime.now().strftime('%H%M%S')}"
        quarantine_path = os.path.join(BEDROCK_DIR, "worlds", quarantine_name)
        try:
            shutil.move(b_world, quarantine_path)
            os.makedirs(b_world, exist_ok=True)
            return True
        except OSError:
            return False

    def _worker_switch_to_java25_and_restart(self, kind):
        j25, major = self._resolve_java_executable(prefer_25_if_27=True, force_rescan=True)
        if j25 and major == 25:
            self._java_27_fallback_tried = True
            self.cfg["java_exe"] = j25
            self.save_cfg()
            self.record_diag(
                f"{kind.upper()} hit a Java runtime compatibility issue.",
                "Newer Java runtime clashed with server or plugin classes.",
                f"Switched automatically to Java 25 ({j25}) and restarting {kind.upper()}."
            )
            if kind == "java":
                self.restart_after_stop["java"] = True
                if self.procs["java"]:
                    self.stop_edition("java")
                else:
                    self.restart_jobs["java"] = self.after(1500, lambda: self.start_edition("java"))
            elif kind == "geyser" and self.procs.get("geyser"):
                self.stop_geyser()
                self.after(2000, self.start_geyser)
        else:
            self.record_diag(
                f"{kind.upper()} hit a Java runtime compatibility issue.",
                "No Java 25 installation was found on the system.",
                "Install Java 25 (e.g. Temurin/OpenJDK 25) and click Auto-Fix Scan."
            )

    def inspect_and_autofix_line(self, kind, line):
        if not self.cfg.get("auto_fix", True):
            return

        if kind in ("java", "geyser") and (
            "UnsupportedClassVersionError" in line
            or "NoSuchMethodError" in line
            or "InaccessibleObjectException" in line
        ) and not self._java_27_fallback_tried:
            if self._can_autofix("java_27_compat", 15.0):
                threading.Thread(target=self._worker_switch_to_java25_and_restart, args=(kind,), daemon=True).start()
            return

        if "Login is required" in line:
            if self._can_autofix("geyser_login_required", 12.0):
                self._configure_geyser_floodgate(log_changes=False, force_mode="online")
                self.record_diag(
                    "Geyser disconnected a player with 'Login is required'.",
                    "Geyser was set to floodgate without a matching Floodgate key.pem from a Paper/Floodgate server.",
                    "Switched Geyser auth-type to 'online' and restarting Geyser automatically."
                )
                if self.procs.get("geyser"):
                    self.stop_geyser()
                    self.after(2000, self.start_geyser)
            return

        if "Low disk space!" in line:
            if self._can_autofix("low_disk_space", 20.0):
                free_gb = shutil.disk_usage(BASE).free / (1024 ** 3)
                self.record_diag(
                    f"Low disk space warning ({free_gb:.2f} GB free).",
                    "Low disk space risks chunk/LevelDB write failures and world corruption.",
                    "Free up disk space on the drive hosting the server and avoid running multiple servers at once."
                )
            return

        if "Level corruption detected" in line:
            self._corrupt_detected[kind] = True
            if self._can_autofix("level_corruption", 12.0):
                moved = self._quarantine_corrupt_bedrock_world() if kind == "bedrock" else False
                action = (
                    "Quarantined corrupted Bedrock world folder and created a fresh empty world folder; restarting cleanly."
                    if moved else
                    "Flagged corrupted world DB; free disk space and clear/recreate the affected world folder."
                )
                self.record_diag(
                    f"{kind.upper()} reported 'Level corruption detected'.",
                    "World database or chunk files were damaged (often due to low disk space or abrupt shutdown).",
                    action
                )
            return

        if (
            "The paging file is too small for this operation to complete" in line
            or "insufficient memory for the Java Runtime Environment" in line
            or "Native memory allocation (mmap) failed" in line
            or "OutOfMemoryError" in line
        ):
            if self._can_autofix("paging_file_oom", 12.0):
                self.cfg["low_memory_mode"] = True
                new_ram = min(int(self.cfg.get("java_ram_mb", 1536)), 768)
                self.cfg["java_ram_mb"] = new_ram
                self.save_cfg()
                self.java_ram_var.set(str(new_ram))
                self.record_diag(
                    "Java/Geyser hit a memory or Windows paging file limit.",
                    "System commit charge (RAM + pagefile) or heap limit was exceeded during JVM execution.",
                    f"Enabled Low-Memory JVM mode (-Xmx{new_ram}M, SerialGC) automatically."
                )
            return

        if "Invalid or corrupt jarfile" in line:
            if self._can_autofix("corrupt_jar", 10.0):
                if kind == "geyser" and os.path.exists(GEYSER_JAR):
                    try:
                        os.remove(GEYSER_JAR)
                    except OSError:
                        pass
                    self.record_diag(
                        "Corrupt or incomplete Geyser-Standalone.jar.",
                        "Download was interrupted or launched while still writing.",
                        "Removed corrupt Geyser JAR and queued a fresh download."
                    )
                    if not self.busy:
                        self.busy = True
                        threading.Thread(
                            target=self._run_single_install, args=(self._download_geyser, True), daemon=True
                        ).start()
                elif kind == "java" and os.path.exists(JAVA_JAR):
                    try:
                        os.remove(JAVA_JAR)
                    except OSError:
                        pass
                    self.record_diag(
                        "Corrupt or incomplete Java server.jar.",
                        "Download was interrupted or incomplete.",
                        "Removed corrupt Java JAR and queued a fresh download."
                    )
                    if not self.busy:
                        self.busy = True
                        threading.Thread(
                            target=self._run_single_install, args=(self._download_java, True), daemon=True
                        ).start()
            return

        if kind == "java" and ("FAILED TO BIND TO PORT" in line or "java.net.BindException" in line):
            if self._can_autofix("java_port_conflict", 10.0):
                old_port = int(self.cfg.get("java_port", "25565"))
                new_port = self._find_free_tcp_port(old_port + 1)
                if new_port:
                    self.cfg["java_port"] = new_port
                    self.save_cfg()
                    self._write_props_key(JAVA_PROPS, "server-port", new_port)
                    synced = self._sync_geyser_remote_port(new_port)
                    self.java_port_var.set(new_port)
                    self.update_addr()
                    self.crashes["java"] = 0
                    extra = " and updated Geyser remote port" if synced else ""
                    self.record_diag(
                        f"Java TCP port {old_port} was already in use.",
                        "Another process held the configured Java server port.",
                        f"Switched Java port {old_port} -> {new_port}{extra} and scheduled restart."
                    )
                    if self.cfg.get("auto_upnp"):
                        self.open_port()
                    if self.cfg.get("java_enabled"):
                        self.restart_after_stop["java"] = True
                        if self.procs["java"]:
                            self.stop_edition("java")
                        else:
                            self.restart_jobs["java"] = self.after(2000, lambda: self.start_edition("java"))
            return

        if "Address already in use: bind" in line or "Failed to bind HTTP signaling" in line:
            if self._can_autofix("port_conflict", 10.0) and self.cfg.get("bedrock_enabled"):
                self.cfg["bedrock_enabled"] = False
                self.save_cfg()
                self.bedrock_on_var.set(False)
                self.record_diag(
                    "Port conflict on 19132 between Bedrock Server and Geyser Crossplay.",
                    "Both Bedrock Server and Geyser attempted to bind port 19132.",
                    "Disabled Bedrock Server toggle and stopped Bedrock so Geyser can bind port 19132."
                )
                if self.procs["bedrock"]:
                    self.stop_edition("bedrock")
                self.refresh_states()
                if self.cfg.get("java_enabled") and self.cfg.get("crossplay_enabled") and not self.procs["geyser"]:
                    self.after(2000, self.start_geyser)

        if "DirectoryLock.create" in line or ("another process has locked a portion of the file" in line and kind == "java"):
            if self._can_autofix("java_lock", 6.0):
                removed = self._remove_java_session_locks()
                self.crashes["java"] = 0
                self.record_diag(
                    "Java world directory lock contention.",
                    "A previous Java process or lock file blocked world access.",
                    f"Cleaned {removed} stale session.lock file(s) and reset Java crash counter."
                )
                if self.cfg.get("java_enabled") and not self.procs["java"]:
                    self.restart_jobs["java"] = self.after(1500, lambda: self.start_edition("java"))

        if "Unable to delete file" in line and "latest.log" in line:
            if self._can_autofix("log_lock", 8.0):
                self.crashes["java"] = 0
                self.record_diag(
                    "Log rotation lock on latest.log.",
                    "Another Java/Geyser instance still held a file lock on logs/latest.log.",
                    "Reset crash counter and spaced out restarts so file handles can release."
                )

    def run_autofix_scan(self):
        threading.Thread(target=self._worker_autofix_scan, daemon=True).start()

    def _worker_autofix_scan(self):
        fixes = []
        if IS_WIN and not any(self.procs.values()):
            self._kill_orphan_servers_if_needed()
            fixes.append("Cleared any stray background server processes")

        exe, major = self._resolve_java_executable(prefer_25_if_27=False, force_rescan=True)
        if exe and self.cfg.get("java_exe") != exe:
            self.cfg["java_exe"] = exe
            self.save_cfg()
            fixes.append(f"Detected Java {major} at {exe}")

        self._restore_default_java_port_if_free()

        removed = self._remove_java_session_locks()
        if removed:
            fixes.append(f"Removed {removed} stale Java session.lock file(s)")

        if self.cfg.get("crossplay_enabled"):
            changed, mode = self._configure_geyser_floodgate(log_changes=False)
            if changed:
                fixes.append(f"Configured Geyser NetherNet (v12) and auth-type: {mode}")

        if self._auto_resolve_port_conflict(quiet_if_ok=False):
            fixes.append("Turned Bedrock Server OFF to prevent port 19132 conflict with Geyser crossplay")

        self.crashes["bedrock"] = 0
        self.crashes["java"] = 0
        self.q.put(("call", self.refresh_states))

        if not fixes:
            self.record_diag(
                "Manual diagnostic scan completed.",
                f"Java runtime: {exe or 'not found'}. No stale locks or active port conflicts detected.",
                "Reset crash counters and verified configuration."
            )
        else:
            self.record_diag(
                "Manual diagnostic scan found issues.",
                ", ".join(fixes),
                "Applied automatic fixes and updated server states."
            )

    # --------------------------------------------------------- edition toggles
    def sync_edition_toggles_ui(self):
        self.bedrock_on_var.set(bool(self.cfg["bedrock_enabled"]))
        self.java_on_var.set(bool(self.cfg["java_enabled"]))
        self.crossplay_var.set(bool(self.cfg["crossplay_enabled"]))
        self.autofix_var.set(bool(self.cfg.get("auto_fix", True)))

    def toggle_autofix(self):
        self.cfg["auto_fix"] = self.autofix_var.get()
        self.save_cfg()
        if self.cfg["auto_fix"]:
            self._auto_resolve_port_conflict()
            self.refresh_states()

    def toggle_bedrock_enabled(self):
        enabled = self.bedrock_on_var.get()
        if enabled and self.cfg.get("auto_fix", True) and self.cfg.get("java_enabled") and self.cfg.get("crossplay_enabled"):
            self.cfg["bedrock_enabled"] = False
            self.bedrock_on_var.set(False)
            self.save_cfg()
            self.record_diag(
                "Bedrock Server enabled while Geyser Crossplay is active.",
                "Both default to port 19132.",
                "Kept Bedrock Server OFF so Geyser can bind port 19132 cleanly."
            )
            self.refresh_states()
            return

        self.cfg["bedrock_enabled"] = enabled
        self.save_cfg()
        if not enabled and self.procs["bedrock"]:
            self.stop_edition("bedrock")
        elif enabled and not self.procs["bedrock"] and self.states["bedrock"] == "stopped":
            self.start_edition("bedrock")
        self.refresh_states()

    def toggle_java_enabled(self):
        enabled = self.java_on_var.get()
        self.cfg["java_enabled"] = enabled
        self.save_cfg()
        if not enabled:
            if self.procs["java"]:
                self.stop_edition("java")
            self.stop_geyser()
        else:
            if not self.procs["java"]:
                self.start_edition("java")
            if self.cfg["crossplay_enabled"]:
                self._configure_geyser_floodgate(log_changes=True)
                self.start_geyser()
        self.refresh_states()

    def toggle_crossplay_enabled(self):
        enabled = self.crossplay_var.get()
        self.cfg["crossplay_enabled"] = enabled
        self.save_cfg()
        if enabled and self.cfg["java_enabled"]:
            self._auto_resolve_port_conflict()
            self._configure_geyser_floodgate(log_changes=True)
            self.start_geyser()
        else:
            self.stop_geyser()
        self.refresh_states()

    # --------------------------------------------------------- thread-safe log
    def log(self, text, tag=None):
        self.q.put(("log", text, tag))

    def _matches_filter(self, text, tag):
        flt = self.filter_var.get() if hasattr(self, "filter_var") else "ALL"
        q = (self.search_var.get() if hasattr(self, "search_var") else "").strip().lower()
        if flt == "JAVA" and not text.startswith("[JAVA]") and tag != "java":
            return False
        if flt == "BEDROCK" and (text.startswith("[JAVA]") or text.startswith("[GEYSER]") or text.startswith("[AUTO-FIX]")):
            return False
        if flt == "GEYSER" and not text.startswith("[GEYSER]"):
            return False
        if flt == "AUTO-FIX" and not text.startswith("[AUTO-FIX]") and tag != "fix":
            return False
        if flt == "ERRORS" and tag not in ("err", "warn"):
            return False
        if q and q not in text.lower():
            return False
        return True

    def append(self, text, tag=None):
        self._log_entries.append((text, tag))
        if len(self._log_entries) > 6000:
            self._log_entries = self._log_entries[-4000:]
        if not self._matches_filter(text, tag):
            return
        at_end = self.console.yview()[1] > 0.98
        self.console.configure(state="normal")
        self.console.insert("end", text + "\n", tag or ())
        self.console.configure(state="disabled")
        if at_end:
            self.console.see("end")

    def redraw_console(self):
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        for text, tag in self._log_entries:
            if self._matches_filter(text, tag):
                self.console.insert("end", text + "\n", tag or ())
        self.console.see("end")
        self.console.configure(state="disabled")

    def reset_console_filter(self):
        self.filter_var.set("ALL")
        self.search_var.set("")
        self.redraw_console()

    def clear_console(self):
        self._log_entries.clear()
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")

    def poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "line":
                    self.on_line(item[1], item[2])
                elif kind == "log":
                    self.append(item[1], item[2])
                elif kind == "exit":
                    self.on_exit(item[1], item[2], item[3])
                elif kind == "progress":
                    self.progress["value"] = item[1]
                elif kind == "call":
                    item[1]()
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def tick(self):
        active_starts = [
            self.start_times[k] for k in ("bedrock", "java")
            if self.states[k] == "running" and self.start_times[k]
        ]
        if active_starts:
            s = int(time.time() - min(active_starts))
            self.uptime.config(text=f"Uptime: {s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}")
            mins = int(self.cfg.get("backup_minutes") or 0)
            if mins and not self.busy and time.time() - self.last_backup >= mins * 60:
                self.backup()
        else:
            self.uptime.config(text="Uptime: --")
        if int(time.time()) % 5 == 0:
            self.refresh_life_state()
        self.after(1000, self.tick)

    # ------------------------------------------------------------------ config
    def save_cfg(self):
        try:
            json.dump(self.cfg, open(CFG_PATH, "w", encoding="utf-8"), indent=2)
        except OSError:
            pass

    def save_cfg_from_ui(self):
        for k, v in self.opt_vars.items():
            self.cfg[k] = v.get()
        try:
            self.cfg["backup_minutes"] = max(0, int(self.backup_var.get()))
        except ValueError:
            pass
        self.save_cfg()

    def refresh_version_label(self):
        b_ver = self.cfg.get("version") if os.path.exists(BEDROCK_EXE) else None
        j_ver = self.cfg.get("java_version") if os.path.exists(JAVA_JAR) else None
        g_ok = os.path.exists(GEYSER_JAR)
        fg_ok = os.path.exists(FLOODGATE_JAR)
        self.ver_lbl.config(
            text=f"Bedrock: {b_ver or 'not installed'} | Java: {j_ver or 'not installed'} | "
                 f"Floodgate: {'installed' if fg_ok else 'not installed'} | "
                 f"Geyser: {'installed' if g_ok else 'not installed'}"
        )

    # ------------------------------------------------------------ multi-world
    def discover_server_worlds(self):
        active = self.cfg.get("active_world", "world")
        found = set(self.cfg.get("worlds", []))
        found.add(active)

        b_worlds_dir = os.path.join(BEDROCK_DIR, "worlds")
        b_set = set()
        if os.path.isdir(b_worlds_dir):
            for entry in os.listdir(b_worlds_dir):
                if os.path.isdir(os.path.join(b_worlds_dir, entry)):
                    found.add(entry)
                    b_set.add(entry)

        j_set = set()
        if os.path.isdir(JAVA_DIR):
            for entry in os.listdir(JAVA_DIR):
                full = os.path.join(JAVA_DIR, entry)
                if (
                    os.path.isdir(full)
                    and entry not in JAVA_NON_WORLD_DIRS
                    and not entry.endswith("_nether")
                    and not entry.endswith("_the_end")
                ):
                    if os.path.exists(os.path.join(full, "level.dat")) or entry == active:
                        found.add(entry)
                        j_set.add(entry)

        ordered = [active] + sorted(w for w in found if w != active)
        self.cfg["worlds"] = ordered
        return ordered, b_set, j_set

    def refresh_worlds_ui(self):
        active = self.cfg.get("active_world", "world")
        worlds, b_set, j_set = self.discover_server_worlds()
        self.world_list.delete(0, "end")
        for w in worlds:
            tags = []
            if w == active:
                tags.append("ACTIVE")
            if w in b_set:
                tags.append("Bedrock")
            if w in j_set:
                tags.append("Java")
            suffix = f"  [{', '.join(tags)}]" if tags else ""
            self.world_list.insert("end", f"{w}{suffix}")
        self.active_world_lbl.config(text=f"Active world: {active}  •  Total worlds: {len(worlds)}")
        self.world_badge.config(text=f"World: {active}")

    def selected_world_name(self):
        sel = self.world_list.curselection()
        if not sel:
            messagebox.showinfo("Worlds", "Select a world from the list first.")
            return None
        return self.cfg["worlds"][sel[0]]

    def activate_selected_world(self):
        w = self.selected_world_name()
        if not w:
            return
        self.set_active_world(w)

    def set_active_world(self, world_name):
        world_name = world_name.strip()
        if not world_name:
            return
        self.cfg["active_world"] = world_name
        if world_name not in self.cfg["worlds"]:
            self.cfg["worlds"].append(world_name)
        self.save_cfg()

        if "level-name" in self.vars:
            self.vars["level-name"].set(world_name)
        if "level-name" in self.java_vars:
            self.java_vars["level-name"].set(world_name)
        self._write_props_key(BEDROCK_PROPS, "level-name", world_name)
        self._write_props_key(JAVA_PROPS, "level-name", world_name)
        os.makedirs(os.path.join(BEDROCK_DIR, "worlds", world_name), exist_ok=True)
        os.makedirs(os.path.join(JAVA_DIR, world_name), exist_ok=True)

        self.refresh_worlds_ui()
        self.log(f"Active world switched to '{world_name}'.", "sys")
        if any(self.procs.values()) and messagebox.askyesno(
            "Switch World", f"Restart running server(s) to load '{world_name}'?"
        ):
            self.restart_all_servers()

    def create_world_dialog(self):
        name = simpledialog.askstring("New World", "Enter a new world folder name:", parent=self)
        if not name:
            return
        safe = re.sub(r"[^A-Za-z0-9_\- ]", "", name).strip()
        if not safe:
            messagebox.showerror("New World", "Invalid world name.")
            return
        self.set_active_world(safe)

    def import_world_folder(self):
        folder = filedialog.askdirectory(title="Select existing world folder to import", parent=self)
        if not folder:
            return
        name = os.path.basename(os.path.normpath(folder))
        if not name:
            return
        dst_bedrock = os.path.join(BEDROCK_DIR, "worlds", name)
        dst_java = os.path.join(JAVA_DIR, name)
        try:
            if self.cfg["bedrock_enabled"] or os.path.isdir(BEDROCK_DIR):
                os.makedirs(os.path.dirname(dst_bedrock), exist_ok=True)
                if not os.path.exists(dst_bedrock):
                    shutil.copytree(folder, dst_bedrock)
            if self.cfg["java_enabled"] or os.path.isdir(JAVA_DIR):
                if not os.path.exists(dst_java):
                    shutil.copytree(folder, dst_java)
            self.set_active_world(name)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Import World", f"Could not import world: {e}")

    def send_user_to_world(self, player_name, world_or_dim):
        player = (player_name or "").strip()
        target = (world_or_dim or "").strip()
        if not player or not target:
            self.append("[WORLD] Usage: sendworld <player> <world_or_dimension>", "warn")
            return False

        dim_map = {
            "overworld": ("minecraft:overworld", "overworld"),
            "minecraft:overworld": ("minecraft:overworld", "overworld"),
            "nether": ("minecraft:the_nether", "nether"),
            "the_nether": ("minecraft:the_nether", "the_nether"),
            "minecraft:the_nether": ("minecraft:the_nether", "the_nether"),
            "end": ("minecraft:the_end", "the_end"),
            "the_end": ("minecraft:the_end", "the_end"),
            "minecraft:the_end": ("minecraft:the_end", "the_end"),
        }
        key = target.lower()
        if key in dim_map:
            java_dim, bedrock_dim = dim_map[key]
            if self.procs["java"] and self.procs["java"].poll() is None:
                self.send_cmd(f"execute as {quote(player)} in {java_dim} run tp @s 0 80 0", force_kind="java")
                return True
            if self.procs["bedrock"] and self.procs["bedrock"].poll() is None:
                self.send_cmd(f"execute as {quote(player)} in {bedrock_dim} run tp @s 0 80 0", force_kind="bedrock")
                return True
            self.append("[WORLD] No running server to execute dimension teleport.", "warn")
            return False

        if target != self.cfg.get("active_world"):
            self.cfg["active_world"] = target
            if target not in self.cfg["worlds"]:
                self.cfg["worlds"].append(target)
            self.save_cfg()
            self._write_props_key(BEDROCK_PROPS, "level-name", target)
            self._write_props_key(JAVA_PROPS, "level-name", target)
            os.makedirs(os.path.join(BEDROCK_DIR, "worlds", target), exist_ok=True)
            os.makedirs(os.path.join(JAVA_DIR, target), exist_ok=True)
            self.refresh_worlds_ui()

        sent = False
        if self.procs["java"] and self.procs["java"].poll() is None:
            sent = self.send_cmd(f"tp {quote(player)} 0 80 0", force_kind="java") or sent
        if self.procs["bedrock"] and self.procs["bedrock"].poll() is None:
            sent = self.send_cmd(f"tp {quote(player)} 0 80 0", force_kind="bedrock") or sent
        if not sent:
            self.append(f"[WORLD] Set active world to '{target}' (start server to teleport {player}).", "sys")
        return sent

    def send_user_to_selected_world_dialog(self):
        w = self.selected_world_name() or self.cfg.get("active_world", "world")
        online_list = ", ".join(self.players.keys())
        prompt = f"Enter player name to send to '{w}' (or @a for all):"
        if online_list:
            prompt += f"\nOnline: {online_list}"
        default_player = next(iter(self.players.keys()), "@a")
        player = simpledialog.askstring("Send User to World", prompt, initialvalue=default_player, parent=self)
        if not player:
            return
        dest = simpledialog.askstring(
            "Destination World / Dimension",
            "World name or dimension (e.g. world, overworld, nether, the_end):",
            initialvalue=w,
            parent=self
        )
        if dest:
            self.send_user_to_world(player, dest)

    def clear_server_worlds(self):
        if not messagebox.askyesno(
            "Clear Server Worlds",
            "This will stop running servers, back up your current active world first, and DELETE all "
            "world folders on Bedrock and Java/Paper (including Nether/End folders).\n\nContinue?"
        ):
            return

        if any(self.procs.values()):
            self.stop_all_servers()
            self.log("[WORLDS] Stopping running servers before clearing worlds...", "sys")
            self.after(2500, self._perform_clear_server_worlds)
        else:
            self._perform_clear_server_worlds()

    def _perform_clear_server_worlds(self):
        if any(self.procs.values()):
            self.kill_all_servers()

        active = self.cfg.get("active_world", "world")
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        for label, path in (
            (f"bedrock-{active}", os.path.join(BEDROCK_DIR, "worlds", active)),
            (f"java-{active}", os.path.join(JAVA_DIR, active)),
        ):
            if os.path.isdir(path):
                try:
                    self._zip_folder_safe(path, os.path.join(BACKUP_DIR, f"preclear-{label}-{stamp}.zip"))
                except Exception:  # noqa: BLE001
                    pass

        deleted = 0
        b_worlds_dir = os.path.join(BEDROCK_DIR, "worlds")
        if os.path.isdir(b_worlds_dir):
            for entry in os.listdir(b_worlds_dir):
                full = os.path.join(b_worlds_dir, entry)
                if os.path.isdir(full):
                    shutil.rmtree(full, ignore_errors=True)
                    deleted += 1

        if os.path.isdir(JAVA_DIR):
            for entry in os.listdir(JAVA_DIR):
                full = os.path.join(JAVA_DIR, entry)
                if os.path.isdir(full) and entry not in JAVA_NON_WORLD_DIRS:
                    shutil.rmtree(full, ignore_errors=True)
                    deleted += 1

        self.cfg["active_world"] = "world"
        self.cfg["worlds"] = ["world"]
        self.save_cfg()
        if "level-name" in self.vars:
            self.vars["level-name"].set("world")
        if "level-name" in self.java_vars:
            self.java_vars["level-name"].set("world")
        self._write_props_key(BEDROCK_PROPS, "level-name", "world")
        self._write_props_key(JAVA_PROPS, "level-name", "world")
        os.makedirs(os.path.join(BEDROCK_DIR, "worlds", "world"), exist_ok=True)
        os.makedirs(os.path.join(JAVA_DIR, "world"), exist_ok=True)

        self.refresh_worlds_ui()
        self.record_diag(
            f"Cleared {deleted} server world folder(s).",
            "User requested a clean wipe of server worlds with pre-clear backup.",
            "Removed old world folders and reset active world to a fresh 'world'."
        )
        messagebox.showinfo("Worlds Cleared", f"Cleared {deleted} world folder(s) and reset active world to 'world'.")

    def reinstall_software(self):
        if self.busy:
            messagebox.showinfo("Reinstall Software", "A background task is already running. Wait a moment and try again.")
            return
        if not messagebox.askyesno(
            "Reinstall Software",
            "This will stop running servers, delete cached server files/worlds (bedrock-server, "
            "java-server, geyser-bridge, and downloaded zip archives), reset all settings and worlds "
            "to defaults, and reinstall enabled components.\n\n"
            "Your 'backups/' folder will be preserved.\n\nContinue?"
        ):
            return

        if any(self.procs.values()):
            self.stop_all_servers()
            self.log("[REINSTALL] Stopping running servers before clean reinstall...", "sys")
            self.after(2500, self._perform_reinstall_software)
        else:
            self._perform_reinstall_software()

    def _perform_reinstall_software(self):
        if any(self.procs.values()):
            self.kill_all_servers()
        self._kill_orphan_servers_if_needed()

        for folder in (BEDROCK_DIR, JAVA_DIR, GEYSER_DIR):
            if os.path.isdir(folder):
                shutil.rmtree(folder, ignore_errors=True)
        for stray in ("bedrock_download.zip", "bedrock_download.zip.part"):
            p = os.path.join(BASE, stray)
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

        self.cfg = dict(DEFAULT_CFG)
        self.cfg["worlds"] = list(DEFAULT_CFG["worlds"])
        self.save_cfg()
        self._cached_runtimes = None

        self.players.clear()
        self.refresh_players()
        self.crashes = {"bedrock": 0, "java": 0}
        self.autofix_count = 0
        self.mapped.clear()
        self.clear_diag()

        self.sync_edition_toggles_ui()
        if hasattr(self, "opt_vars"):
            for k, v in self.opt_vars.items():
                v.set(bool(self.cfg.get(k, False)))
        if hasattr(self, "backup_var"):
            self.backup_var.set(str(self.cfg.get("backup_minutes", 30)))
        if hasattr(self, "upnp_var"):
            self.upnp_var.set(bool(self.cfg.get("auto_upnp", False)))
        if hasattr(self, "mood_var"):
            self.mood_var.set(self.cfg.get("life_mood", "Thriving"))
        if hasattr(self, "life_note_var"):
            self.life_note_var.set(self.cfg.get("life_note", ""))

        self.load_props()
        self.refresh_worlds_ui()
        self.refresh_version_label()
        self.refresh_states()
        self.refresh_life_state()
        self.refresh_qr()

        self.record_diag(
            "Full software reinstall requested.",
            "Cleared cached server binaries, plugin/bridge caches, world folders, and reset settings.",
            "Re-initializing fresh server files for enabled components."
        )

        need_bedrock = bool(self.cfg["bedrock_enabled"])
        need_java = bool(self.cfg["java_enabled"])
        need_geyser = bool(self.cfg["java_enabled"] and self.cfg["crossplay_enabled"])
        if need_bedrock or need_java or need_geyser:
            self.busy = True
            threading.Thread(
                target=self._install_missing,
                args=(need_bedrock, need_java, need_geyser, False),
                daemon=True
            ).start()
        else:
            messagebox.showinfo("Reinstall Complete", "All settings and worlds have been reset to defaults.")

    def open_worlds_dir(self):
        w = self.cfg.get("active_world", "world")
        path = os.path.join(BEDROCK_DIR, "worlds", w)
        os.makedirs(path, exist_ok=True)
        self.open_folder(path)

    # ------------------------------------------------------- server.properties
    def _read_props_file(self, path):
        props = {}
        try:
            for line in open(path, encoding="utf-8"):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    props[k] = v
        except OSError:
            pass
        return props

    def _write_props_key(self, path, key, val):
        if not os.path.exists(os.path.dirname(path)):
            return
        lines, seen = [], False
        existing = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
        for line in existing:
            s = line.strip()
            if s and not s.startswith("#") and "=" in s and s.split("=", 1)[0] == key:
                lines.append(f"{key}={val}")
                seen = True
            else:
                lines.append(line)
        if not seen:
            lines.append(f"{key}={val}")
        open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")

    def _merge_props_file(self, path, updates):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lines, seen = [], set()
        existing = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
        for line in existing:
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k = s.split("=", 1)[0]
                if k in updates:
                    lines.append(f"{k}={updates[k]}")
                    seen.add(k)
                    continue
            lines.append(line)
        lines += [f"{k}={v}" for k, v in updates.items() if k not in seen]
        open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")

    def read_props(self):
        return self._read_props_file(BEDROCK_PROPS)

    def read_java_props(self):
        return self._read_props_file(JAVA_PROPS)

    def load_props(self):
        props = self.read_props()
        jprops = self.read_java_props()
        active_world = self.cfg.get("active_world", "world")
        for key, var in self.vars.items():
            default = active_world if key == "level-name" else ""
            var.set(props.get(key, default))
        for key, var in self.java_vars.items():
            default = active_world if key == "level-name" else ("false" if key in ("white-list", "enforce-whitelist") else "")
            var.set(jprops.get(key, default))
        self.port = props.get("server-port", "19132")
        self.max_players = props.get("max-players", jprops.get("max-players", "?"))
        self.java_port_var.set(str(self.cfg.get("java_port", "25565")))
        self.java_ram_var.set(str(self.cfg.get("java_ram_mb", 1536)))
        self.update_addr()
        self.update_count()

    def save_bedrock_props(self):
        new = {}
        for key, label, kind, _ in BEDROCK_FIELDS:
            val = self.vars[key].get().strip()
            if kind == "int" and val and not val.isdigit():
                messagebox.showerror("Bedrock Settings", f"'{label}' must be a number.")
                return
            if val != "" or key in self.read_props():
                new[key] = val

        if new.get("level-name"):
            self.cfg["active_world"] = new["level-name"]
            if new["level-name"] not in self.cfg["worlds"]:
                self.cfg["worlds"].append(new["level-name"])

        self.save_cfg()
        self.refresh_worlds_ui()
        self._merge_props_file(BEDROCK_PROPS, new)
        if new.get("server-port"):
            self._configure_geyser_nethernet()

        if new.get("allow-list") == "false":
            self._merge_props_file(JAVA_PROPS, {"white-list": "false", "enforce-whitelist": "false"})
            if "white-list" in self.java_vars:
                self.java_vars["white-list"].set("false")
            if self.procs["java"] and self.procs["java"].poll() is None:
                self.send_cmd("whitelist off", force_kind="java")

        self.load_props()
        self.msg.config(text="Bedrock settings saved.")
        if any(self.procs.values()) and messagebox.askyesno(
            "Restart?", "Restart running server(s) to apply Bedrock changes?"
        ):
            self.restart_all_servers()

    def save_java_props(self):
        j_port = self.java_port_var.get().strip()
        j_ram = self.java_ram_var.get().strip()
        if not j_port.isdigit() or not j_ram.isdigit():
            messagebox.showerror("Java Settings", "Java port and Java RAM must be numbers.")
            return

        new_java = {"server-port": j_port}
        for key, label, kind, _ in JAVA_FIELDS:
            val = self.java_vars[key].get().strip()
            if kind == "int" and val and not val.isdigit():
                messagebox.showerror("Java Settings", f"'{label}' must be a number.")
                return
            if val != "" or key in self.read_java_props():
                new_java[key] = val

        self.cfg["java_port"] = j_port
        self.cfg["java_ram_mb"] = int(j_ram)
        if new_java.get("level-name"):
            self.cfg["active_world"] = new_java["level-name"]
            if new_java["level-name"] not in self.cfg["worlds"]:
                self.cfg["worlds"].append(new_java["level-name"])

        self.save_cfg()
        self.refresh_worlds_ui()
        self._merge_props_file(JAVA_PROPS, new_java)
        self._sync_geyser_remote_port(j_port)

        if self.procs["java"] and self.procs["java"].poll() is None:
            wl = new_java.get("white-list")
            if wl == "false":
                self.send_cmd("whitelist off", force_kind="java")
            elif wl == "true":
                self.send_cmd("whitelist on", force_kind="java")

        self.load_props()
        self.msg.config(text="Java settings saved.")
        if any(self.procs.values()) and messagebox.askyesno(
            "Restart?", "Restart running server(s) to apply Java changes?"
        ):
            self.restart_all_servers()

    def open_folder(self, path=BEDROCK_DIR):
        os.makedirs(path, exist_ok=True)
        if IS_WIN:
            os.startfile(path)
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    # ----------------------------------------------------------------- network
    def build_network(self, nb):
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Network")
        self.net_lbl = {}
        for i, (k, t) in enumerate([
            ("public", "Public address (share this)"),
            ("lan", "LAN address"),
            ("router", "Router WAN IP"),
            ("upnp", "Port forwarding"),
        ]):
            ttk.Label(f, text=t).grid(row=i, column=0, sticky="w", pady=3, padx=(0, 14))
            lbl = ttk.Label(f, text="checking...")
            lbl.grid(row=i, column=1, sticky="w")
            self.net_lbl[k] = lbl

        row = ttk.Frame(f)
        row.grid(row=4, column=0, columnspan=2, sticky="w", pady=10)
        for text, cmd in [
            ("Copy Bedrock addr", self.copy_addr),
            ("Open ports (UPnP)", self.open_port),
            ("Close ports", lambda: threading.Thread(target=self._close_port, daemon=True).start()),
            ("Firewall rule", self.add_firewall),
            ("Refresh", self.refresh_network),
        ]:
            ttk.Button(row, text=text, command=cmd).pack(side="left", padx=2)

        self.upnp_var = tk.BooleanVar(value=self.cfg["auto_upnp"])
        ttk.Checkbutton(
            f,
            text="Open ports automatically (UPnP) when servers start, close when this app quits",
            variable=self.upnp_var, command=self.save_upnp_opt
        ).grid(row=5, column=0, columnspan=2, sticky="w")

        self.net_note = ttk.Label(f, text="", wraplength=580, justify="left", foreground="#f87171")
        self.net_note.grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(
            f, justify="left", wraplength=580, foreground="#94a3b8",
            text=(
                "NetherNet uses TCP for signaling and UDP for WebRTC traffic on the Bedrock/Geyser port "
                "(default 19132). Java players join via TCP port (default 25565). With Paper + Floodgate + "
                "Geyser enabled, Bedrock-only players can join without a Java Edition account."
            )
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(10, 0))

    def save_upnp_opt(self):
        self.cfg["auto_upnp"] = self.upnp_var.get()
        self.save_cfg()

    def update_addr(self):
        j_port = self.cfg.get("java_port", "25565")
        ip = local_ip()
        text = f"LAN Bedrock/NetherNet: {ip}:{self.port} | Java: {ip}:{j_port}"
        if self.public_ip:
            text += f"    Public: {self.public_ip}"
        self.addr_lbl.config(text=text)
        self.refresh_qr()

    def copy_addr(self):
        if self.public_ip:
            self.clipboard_clear()
            self.clipboard_append(f"{self.public_ip}:{self.port}")
            self.msg.config(text="Public Bedrock address copied.")
        else:
            self.msg.config(text="Public IP not known yet; press Refresh.")

    def set_map_text(self, text):
        self.q.put(("call", lambda: self.net_lbl["upnp"].config(text=text)))

    def refresh_network(self):
        threading.Thread(target=self._refresh_network, daemon=True).start()

    def _refresh_network(self):
        try:
            pub = fetch("https://api.ipify.org").read().decode().strip()
        except Exception:  # noqa: BLE001
            pub = None
        router = None
        found = upnp_find()
        if found:
            try:
                r = upnp_call(found[0], found[1], "GetExternalIPAddress", {})
                m = re.search(r"<NewExternalIPAddress>(.*?)</NewExternalIPAddress>", r)
                router = m.group(1) if m else None
            except Exception:  # noqa: BLE001
                pass
        self.upnp = found
        self.q.put(("call", lambda: self.show_network(pub, router, bool(found))))

    def show_network(self, pub, router, upnp_ok):
        self.public_ip = pub
        self.net_lbl["public"].config(text=f"{pub}:{self.port}" if pub else "unknown (no internet?)")
        self.net_lbl["lan"].config(text=f"{local_ip()}:{self.port}")
        self.net_lbl["router"].config(text=router or ("unknown" if upnp_ok else "n/a"))
        if self.mapped:
            self.net_lbl["upnp"].config(text=f"Forwarded: {', '.join(sorted(self.mapped))}")
        else:
            self.net_lbl["upnp"].config(
                text="router supports UPnP (ports not opened yet)" if upnp_ok
                else "no UPnP router found; forward ports manually"
            )
        note = ""
        if router and router != "0.0.0.0" and (is_private(router) or (pub and router != pub)):
            note = (
                "Your router's WAN IP differs from your public IP (CGNAT). Standard port forwarding "
                "may not work; Geyser's NXS signaling / assisted joins or a tunnel can help."
            )
        self.net_note.config(text=note)
        self.update_addr()

    def open_port(self):
        threading.Thread(target=self._open_port, daemon=True).start()

    def _map_single(self, found, port, proto, lan, desc):
        err = None
        for lease in (0, 86400):
            try:
                upnp_call(found[0], found[1], "AddPortMapping", {
                    "NewRemoteHost": "", "NewExternalPort": port, "NewProtocol": proto,
                    "NewInternalPort": port, "NewInternalClient": lan, "NewEnabled": 1,
                    "NewPortMappingDescription": desc, "NewLeaseDuration": lease,
                })
                return
            except RuntimeError as e:
                err = e
        if err:
            raise err

    def _open_port(self):
        b_port = self.read_props().get("server-port", "19132")
        j_port = str(self.cfg.get("java_port", "25565"))
        lan = local_ip()
        try:
            found = self.upnp or upnp_find()
            if not found:
                self._log_throttled(
                    "no_upnp",
                    f"UPnP: no compatible router found. Forward UDP+TCP {b_port} & TCP {j_port} manually.",
                    "warn",
                    30.0,
                )
                self.set_map_text("no UPnP router found; forward ports manually")
                return
            self.upnp = found
            mapped_now = set()

            if self.cfg["bedrock_enabled"] or (self.cfg["java_enabled"] and self.cfg["crossplay_enabled"]):
                self._map_single(found, b_port, "UDP", lan, "Minecraft Bedrock/Geyser UDP")
                mapped_now.add(f"{b_port}/UDP")
                if self.cfg["java_enabled"] and self.cfg["crossplay_enabled"]:
                    self._map_single(found, b_port, "TCP", lan, "Geyser NetherNet Signaling TCP")
                    mapped_now.add(f"{b_port}/TCP")

            if self.cfg["java_enabled"] and os.path.exists(JAVA_JAR):
                self._map_single(found, j_port, "TCP", lan, "Minecraft Java")
                mapped_now.add(f"{j_port}/TCP")

            self.mapped = mapped_now
            if mapped_now:
                self._log_throttled("upnp_ok", f"UPnP: forwarded {', '.join(sorted(mapped_now))} -> {lan}", "sys", 20.0)
                self.set_map_text(f"Forwarded: {', '.join(sorted(mapped_now))}")
        except Exception as e:  # noqa: BLE001
            self._log_throttled("upnp_err", f"UPnP failed: {e}", "err", 30.0)
            self.set_map_text("UPnP failed; forward ports manually")

    def _close_port(self):
        if not (self.mapped and self.upnp):
            return
        for entry in list(self.mapped):
            port, proto = entry.split("/")
            try:
                upnp_call(self.upnp[0], self.upnp[1], "DeletePortMapping", {
                    "NewRemoteHost": "", "NewExternalPort": port, "NewProtocol": proto,
                })
                self.mapped.discard(entry)
            except Exception as e:  # noqa: BLE001
                self.log(f"Could not close {entry}: {e}", "warn")
        self.log("UPnP: closed forwarded ports.", "sys")
        self.set_map_text("ports closed")

    def add_firewall(self):
        b_port = self.port
        j_port = str(self.cfg.get("java_port", "25565"))
        if not IS_WIN:
            messagebox.showinfo(
                "Firewall",
                f"On Linux run:\n\nsudo ufw allow {b_port}/udp\nsudo ufw allow {b_port}/tcp\nsudo ufw allow {j_port}/tcp",
            )
            return
        for rule, port, proto in [
            ("Bedrock/Geyser Server UDP", b_port, "UDP"),
            ("Geyser NetherNet TCP", b_port, "TCP"),
            ("Java Server TCP", j_port, "TCP"),
        ]:
            r = subprocess.run(
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 f"name={rule}", "dir=in", "action=allow", f"protocol={proto}", f"localport={port}"],
                capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW
            )
            if r.returncode == 0:
                self.append(f"Windows Firewall: allowed {proto} {port} ({rule}).", "sys")
            else:
                self.append(f"Firewall rule failed for {rule}: {r.stdout.strip()}", "err")

    # -------------------------------------------------------------- connect QR
    def build_qr_tab(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Connect QR")

        top = ttk.Frame(f)
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="Target Device / Mode:").pack(side="left")
        self.qr_mode_var = tk.StringVar(value="Bedrock LAN (Mobile/Console)")
        mode_cb = ttk.Combobox(
            top,
            textvariable=self.qr_mode_var,
            values=[
                "Bedrock LAN (Mobile/Console)",
                "Java LAN (PC)",
                "All Endpoints Summary",
                "Public Address (Internet)",
            ],
            state="readonly",
            width=30,
        )
        mode_cb.pack(side="left", padx=8)
        mode_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_qr())

        ttk.Button(top, text="Copy Payload", command=self.copy_qr_payload).pack(side="left", padx=4)
        ttk.Button(top, text="Refresh QR", command=self.refresh_qr).pack(side="left", padx=4)

        body = ttk.Frame(f)
        body.pack(fill="both", expand=True)

        self.qr_canvas = tk.Canvas(
            body, width=310, height=310, bg="#ffffff",
            highlightthickness=2, highlightbackground="#334155"
        )
        self.qr_canvas.pack(side="left", padx=(0, 16), pady=4)

        info = ttk.Frame(body)
        info.pack(side="left", fill="both", expand=True, pady=4)
        ttk.Label(info, text="Scan to View or Copy Server Details", font=("TkDefaultFont", 11, "bold")).pack(anchor="w", pady=(0, 6))
        self.qr_payload_lbl = ttk.Label(info, text="", wraplength=420, justify="left", foreground="#38bdf8")
        self.qr_payload_lbl.pack(anchor="w", pady=(0, 10))
        ttk.Label(
            info,
            text=(
                "• Mobile / Bedrock (iOS, Android, Switch, Xbox, PS): enter the IP and port (default 19132) under Play → Servers → Add Server.\n"
                "• PC / Java: enter IP:Port (default 25565) in Multiplayer → Add Server.\n"
                "• NetherNet uses TCP signaling + UDP WebRTC on port 19132."
            ),
            wraplength=420,
            justify="left",
            foreground="#94a3b8",
        ).pack(anchor="w")

    def _current_qr_payload(self):
        ip = local_ip()
        b_port = str(self.port or "19132")
        j_port = str(self.cfg.get("java_port", "25565"))
        pub = self.public_ip
        mode = self.qr_mode_var.get() if hasattr(self, "qr_mode_var") else "Bedrock LAN (Mobile/Console)"
        if mode == "Java LAN (PC)":
            return f"{ip}:{j_port}"
        if mode == "All Endpoints Summary":
            part_pub = f" | Public: {pub}:{b_port}" if pub else ""
            return f"Bedrock: {ip}:{b_port} (TCP+UDP) | Java: {ip}:{j_port} (TCP){part_pub}"
        if mode == "Public Address (Internet)":
            return f"{pub}:{b_port}" if pub else f"{ip}:{b_port}"
        return f"{ip}:{b_port}"

    def refresh_qr(self):
        if not hasattr(self, "qr_canvas"):
            return
        payload = self._current_qr_payload()
        self.qr_payload_lbl.config(text=f"Encoded text:\n{payload}")
        matrix = _qr_modules_from_text(payload)
        n = len(matrix)
        quiet = 2
        total_cells = n + quiet * 2
        canvas_size = 310
        cell = canvas_size / total_cells
        self.qr_canvas.delete("all")
        self.qr_canvas.create_rectangle(0, 0, canvas_size, canvas_size, fill="#ffffff", outline="")
        for r in range(n):
            for c in range(n):
                if matrix[r][c]:
                    x0 = (c + quiet) * cell
                    y0 = (r + quiet) * cell
                    x1 = (c + quiet + 1) * cell
                    y1 = (r + quiet + 1) * cell
                    self.qr_canvas.create_rectangle(x0, y0, x1, y1, fill="#0f172a", outline="")

    def copy_qr_payload(self):
        payload = self._current_qr_payload()
        self.clipboard_clear()
        self.clipboard_append(payload)
        self.msg.config(text=f"Copied QR address: {payload}")

    # ---------------------------------------------------------------- install
    def ensure_eula(self):
        if self.cfg["eula"]:
            return True
        if not messagebox.askyesno(
            "Minecraft EULA",
            "Running Minecraft servers requires accepting the Minecraft EULA:\n"
            "https://minecraft.net/terms\n\nDo you accept?"
        ):
            return False
        self.cfg["eula"] = True
        self.save_cfg()
        return True

    def startup(self):
        threading.Thread(target=self._worker_startup_checks, daemon=True).start()

    def _worker_startup_checks(self):
        self._kill_orphan_servers_if_needed()
        self._restore_default_java_port_if_free()
        self.q.put(("call", self._finish_startup_ui))

    def _finish_startup_ui(self):
        self._auto_resolve_port_conflict()
        self.refresh_states()
        need_bedrock = self.cfg["bedrock_enabled"] and not os.path.exists(BEDROCK_EXE)
        need_java = self.cfg["java_enabled"] and not os.path.exists(JAVA_JAR)
        need_geyser = self.cfg["java_enabled"] and self.cfg["crossplay_enabled"] and not os.path.exists(GEYSER_JAR)
        if need_bedrock or need_java or need_geyser:
            if (need_bedrock or need_java) and not self.ensure_eula():
                return
            self.busy = True
            threading.Thread(
                target=self._install_missing,
                args=(need_bedrock, need_java, need_geyser, self.cfg["autostart"]),
                daemon=True
            ).start()
            return
        if self.cfg["check_updates"]:
            threading.Thread(target=self._check_update, args=(False,), daemon=True).start()
        if self.cfg["autostart"]:
            self.start_enabled_servers()
        threading.Thread(target=self._worker_initial_java_detect, daemon=True).start()

    def _worker_initial_java_detect(self):
        exe, major = self._resolve_java_executable(prefer_25_if_27=False, force_rescan=False)
        if exe and self.cfg.get("java_exe") != exe:
            self.cfg["java_exe"] = exe
            self.save_cfg()
            self.record_diag(
                f"Detected Java {major}.",
                "Cached Java runtime path for faster starts.",
                f"Using {exe}"
            )

    def _install_missing(self, do_bedrock, do_java, do_geyser, then_start):
        try:
            if do_bedrock:
                self._download_bedrock()
            if do_java:
                self._download_java()
            if do_geyser:
                self._download_geyser()
            self.q.put(("call", lambda: self.after_install(then_start)))
        finally:
            self.busy = False
            self.q.put(("progress", 0))

    def install_bedrock_clicked(self):
        if self.procs["bedrock"]:
            messagebox.showinfo("Install", "Stop the Bedrock server before updating.")
            return
        if self.busy or not self.ensure_eula():
            return
        self.busy = True
        threading.Thread(target=self._run_single_install, args=(self._download_bedrock, False), daemon=True).start()

    def install_java_clicked(self):
        if self.procs["java"]:
            messagebox.showinfo("Install", "Stop the Java server before updating.")
            return
        if self.busy or not self.ensure_eula():
            return
        self.busy = True
        threading.Thread(target=self._run_single_install, args=(self._download_java, False), daemon=True).start()

    def install_geyser_clicked(self):
        if self.busy:
            return
        self.busy = True
        threading.Thread(target=self._run_single_install, args=(self._download_geyser, False), daemon=True).start()

    def _run_single_install(self, fn, then_start):
        try:
            fn()
            self.q.put(("call", lambda: self.after_install(then_start)))
        finally:
            self.busy = False
            self.q.put(("progress", 0))

    def _download_file(self, url, dest_path, label):
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        tmp_path = dest_path + ".part"
        self.log(f"Downloading {label}...", "sys")
        with fetch(url) as r, open(tmp_path, "wb") as f:
            total, done = int(r.headers.get("Content-Length") or 0), 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    self.q.put(("progress", done * 100 / total))
        os.replace(tmp_path, dest_path)

    def _download_bedrock(self):
        url, ver = latest_bedrock_info()
        zpath = os.path.join(BASE, "bedrock_download.zip")
        self._download_file(url, zpath, f"Bedrock server {ver}")
        if not zipfile.is_zipfile(zpath):
            try:
                os.remove(zpath)
            except OSError:
                pass
            raise RuntimeError("Downloaded Bedrock archive is not a valid ZIP file.")
        self.log("Extracting Bedrock server...", "sys")
        os.makedirs(BEDROCK_DIR, exist_ok=True)
        with zipfile.ZipFile(zpath) as z:
            for m in z.infolist():
                if m.filename in BEDROCK_PRESERVE and os.path.exists(os.path.join(BEDROCK_DIR, m.filename)):
                    continue
                z.extract(m, BEDROCK_DIR)
        os.remove(zpath)
        if not IS_WIN and os.path.exists(BEDROCK_EXE):
            os.chmod(BEDROCK_EXE, 0o755)
        if IS_WIN and os.path.exists(BEDROCK_EXE) and not self._is_valid_win32_pe(BEDROCK_EXE):
            self.q.put(("call", lambda: self.record_diag(
                "bedrock_server.exe is not a valid Win32 executable.",
                "Extracted binary lacked a valid PE (MZ) header.",
                "Use Java/Paper + Floodgate + Geyser crossplay if on Windows ARM64, or re-download."
            )))
        self.cfg["version"] = ver
        self.save_cfg()
        self.log(f"Bedrock server {ver} installed.", "sys")

    def _latest_paper_info(self):
        proj = json.load(fetch(PAPER_API_VERSIONS))
        ver = proj["versions"][-1]
        builds = json.load(fetch(f"{PAPER_API_VERSIONS}/versions/{ver}/builds"))["builds"]
        build_num = builds[-1]["build"]
        jar_name = builds[-1]["downloads"]["application"]["name"]
        url = f"{PAPER_API_VERSIONS}/versions/{ver}/builds/{build_num}/downloads/{jar_name}"
        return url, f"{ver} (Paper #{build_num})"

    def _download_java(self):
        try:
            url, ver = self._latest_paper_info()
        except Exception:  # noqa: BLE001
            url, ver = latest_java_info()

        self._download_file(url, JAVA_JAR, f"Java server {ver}")
        os.makedirs(JAVA_DIR, exist_ok=True)
        os.makedirs(JAVA_PLUGINS_DIR, exist_ok=True)
        open(JAVA_EULA, "w", encoding="utf-8").write("eula=true\n")
        self._merge_props_file(JAVA_PROPS, {
            "server-port": str(self.cfg.get("java_port", "25565")),
            "level-name": str(self.cfg.get("active_world", "world")),
            "white-list": "false",
        })
        self.cfg["java_version"] = ver
        self.save_cfg()
        self.log(f"Java server {ver} installed (eula=true, white-list=false).", "sys")

        if "Paper" in ver:
            try:
                self._download_file(FLOODGATE_SPIGOT_URL, FLOODGATE_JAR, "Floodgate plugin")
                self.log("Floodgate plugin installed for Bedrock-only logins.", "sys")
            except Exception as e:  # noqa: BLE001
                self.log(f"Could not download Floodgate plugin: {e}", "warn")

    def _download_geyser(self):
        self._download_file(GEYSER_DOWNLOAD_URL, GEYSER_JAR, "Geyser Standalone bridge")
        self.cfg["geyser_installed"] = True
        self.save_cfg()
        self._configure_geyser_floodgate(log_changes=True)
        self.log("Geyser Standalone installed.", "sys")

    def after_install(self, then_start):
        self.load_props()
        self.refresh_version_label()
        self.refresh_worlds_ui()
        if then_start:
            self.start_enabled_servers()

    def check_update(self):
        threading.Thread(target=self._check_update, args=(True,), daemon=True).start()

    def _check_update(self, verbose):
        try:
            _, b_ver = latest_bedrock_info()
            if b_ver != self.cfg.get("version"):
                self.log(f"Bedrock update available: {b_ver} (installed: {self.cfg.get('version')}).", "warn")
            elif verbose:
                self.log("Bedrock server is up to date.", "sys")
        except Exception as e:  # noqa: BLE001
            if verbose:
                self.log(f"Bedrock update check failed: {e}", "err")

        try:
            _, j_ver = self._latest_paper_info()
        except Exception:  # noqa: BLE001
            try:
                _, j_ver = latest_java_info()
            except Exception as e:  # noqa: BLE001
                if verbose:
                    self.log(f"Java update check failed: {e}", "err")
                return
        if j_ver != self.cfg.get("java_version"):
            self.log(f"Java/Paper update available: {j_ver} (installed: {self.cfg.get('java_version')}).", "warn")
        elif verbose:
            self.log("Java/Paper server is up to date.", "sys")

    # --------------------------------------------------------- process control
    def refresh_states(self):
        for kind, lbl in (("bedrock", self.bedrock_status), ("java", self.java_status)):
            enabled = self.cfg[f"{kind}_enabled"]
            st = "disabled" if (not enabled and self.states[kind] == "stopped") else self.states[kind]
            lbl.config(text=f"{kind.upper()}: {st.upper()}", bg=STATE_COLORS[st])

        any_running = any(self.procs[k] is not None for k in ("bedrock", "java"))
        self.btn_start.state(["!disabled"])
        self.btn_stop.state(["!disabled"] if any_running else ["disabled"])
        self.btn_restart.state(["!disabled"] if any_running else ["disabled"])
        self.btn_kill.state(["!disabled"] if any_running else ["disabled"])

    def start_enabled_servers(self):
        threading.Thread(target=self._worker_start_enabled, daemon=True).start()

    def _worker_start_enabled(self):
        self.q.put(("call", self._auto_resolve_port_conflict))
        if self.cfg.get("java_enabled") and self.cfg.get("crossplay_enabled"):
            self._configure_geyser_floodgate(log_changes=True)
        self.q.put(("call", self._launch_enabled_procs_ui))

    def _launch_enabled_procs_ui(self):
        self.refresh_states()
        if self.cfg["bedrock_enabled"]:
            self.start_edition("bedrock")
        if self.cfg["java_enabled"]:
            self.start_edition("java")
            if self.cfg["crossplay_enabled"]:
                self.start_geyser()
        if self.cfg["auto_upnp"]:
            self.open_port()
        self.refresh_states()

    def stop_all_servers(self):
        for kind in ("bedrock", "java"):
            self.restart_after_stop[kind] = False
            if self.restart_jobs[kind]:
                self.after_cancel(self.restart_jobs[kind])
                self.restart_jobs[kind] = None
            if self.procs[kind]:
                self.stop_edition(kind)
        self.stop_geyser()

    def restart_all_servers(self):
        for kind in ("bedrock", "java"):
            if self.procs[kind]:
                self.restart_after_stop[kind] = True
                self.stop_edition(kind)
            elif self.cfg[f"{kind}_enabled"]:
                self.start_edition(kind)

    def kill_all_servers(self):
        if not any(self.procs.values()):
            return
        if not messagebox.askyesno("Kill", "Force-kill running server processes? Unsaved progress may be lost."):
            return
        self.stopping["bedrock"] = self.stopping["java"] = True
        for kind in ("bedrock", "java", "geyser"):
            p = self.procs.get(kind)
            if p and p.poll() is None:
                p.kill()

    def start_edition(self, kind):
        if self.procs[kind]:
            return
        if kind == "bedrock":
            if self.cfg.get("auto_fix", True) and self.cfg.get("java_enabled") and self.cfg.get("crossplay_enabled"):
                self._auto_resolve_port_conflict()
                self.refresh_states()
                return
            if not os.path.exists(BEDROCK_EXE):
                self._log_throttled("no_bedrock", "Bedrock executable not found; install it from Manager tab.", "warn")
                return
            cmd = [BEDROCK_EXE]
            cwd = BEDROCK_DIR
            env = dict(os.environ)
            if not IS_WIN:
                env["LD_LIBRARY_PATH"] = "."
        else:
            if not os.path.exists(JAVA_JAR):
                self._log_throttled("no_java", "Java server JAR not found; install it from Manager tab.", "warn")
                return
            java_bin = self._fast_java_bin()
            if self.cfg.get("auto_fix", True):
                self._remove_java_session_locks()
            ram = int(self.cfg.get("java_ram_mb", 1536))
            cmd = [java_bin, *self._java_jvm_args(ram), "-jar", JAVA_JAR, "nogui"]
            cwd = JAVA_DIR
            env = dict(os.environ)

        if self.restart_jobs[kind]:
            self.after_cancel(self.restart_jobs[kind])
            self.restart_jobs[kind] = None

        self._corrupt_detected[kind] = False
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                bufsize=1, **kw
            )
        except OSError as e:
            self.append(f"[{kind.upper()}] Could not start: {e}", "err")
            if kind == "bedrock" and ("193" in str(e) or "Win32" in str(e)) and self.cfg.get("auto_fix", True):
                self.cfg["bedrock_enabled"] = False
                self.bedrock_on_var.set(False)
                self.save_cfg()
                self.refresh_states()
                self.record_diag(
                    f"Bedrock failed with WinError 193 ({e}).",
                    "Bedrock Dedicated Server binary is incompatible with this OS/CPU (e.g. Windows ARM64) or corrupt.",
                    "Disabled Bedrock Server toggle automatically so Java/Paper + Geyser crossplay remains clean."
                )
            elif kind in ("java", "geyser") and "2" in str(e):
                self.record_diag(
                    f"{kind.upper()} failed to launch ([WinError 2]).",
                    "Java executable path was not found.",
                    "Cleared custom Java path and will re-scan installed Java runtimes in the background."
                )
                self.cfg["java_exe"] = None
                self._cached_runtimes = None
                self.save_cfg()
                threading.Thread(target=self._worker_initial_java_detect, daemon=True).start()
            return

        self.procs[kind] = proc
        self.stopping[kind] = False
        self.start_times[kind] = time.time()
        self.last_backup = time.time()
        self.states[kind] = "starting"
        self.refresh_states()
        self.append(f"[{kind.upper()}] Starting server...", kind)
        threading.Thread(target=self._reader, args=(kind, proc), daemon=True).start()

    def start_geyser(self):
        if self.procs["geyser"] is not None or self.busy:
            return
        if not os.path.exists(GEYSER_JAR):
            self._log_throttled(
                "no_geyser",
                "Geyser Standalone JAR not installed yet (Manager > Install / update Geyser).",
                "warn"
            )
            return
        java_bin = self._fast_java_bin()
        self._configure_geyser_floodgate(log_changes=True)
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}
        jvm_args = self._java_jvm_args(min(int(self.cfg.get("java_ram_mb", 1536)), 1024))
        try:
            proc = subprocess.Popen(
                [java_bin, *jvm_args, "-jar", GEYSER_JAR], cwd=GEYSER_DIR,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1, **kw
            )
            self.procs["geyser"] = proc
            self.append("[GEYSER] Starting Bedrock-to-Java bridge...", "sys")
            threading.Thread(target=self._reader, args=("geyser", proc), daemon=True).start()
        except OSError as e:
            self.append(f"[GEYSER] Could not start: {e}", "err")

    def stop_geyser(self):
        p = self.procs.get("geyser")
        if p and p.poll() is None:
            try:
                p.stdin.write("stop\n")
                p.stdin.flush()
            except OSError:
                p.terminate()

    def _reader(self, kind, proc):
        for line in proc.stdout:
            self.q.put(("line", kind, line.rstrip()))
        code = proc.wait()
        self.q.put(("exit", kind, proc, code))

    def stop_edition(self, kind):
        proc = self.procs.get(kind)
        if not proc:
            return
        if self.restart_jobs[kind]:
            self.after_cancel(self.restart_jobs[kind])
            self.restart_jobs[kind] = None
        self.stopping[kind] = True
        self.states[kind] = "stopping"
        self.refresh_states()
        self.send_cmd("stop", force_kind=kind)
        self.after(20000, lambda p=proc: p.kill() if p.poll() is None else None)

    def on_exit(self, kind, proc, code):
        if kind == "geyser":
            if self.procs["geyser"] is proc:
                self.procs["geyser"] = None
            self.append(f"[GEYSER] Bridge exited (code {code}).", "sys")
            return

        if proc is not self.procs[kind]:
            return
        uptime = time.time() - self.start_times[kind]
        self.procs[kind] = None
        self.states[kind] = "stopped"
        self.refresh_states()
        self.append(f"[{kind.upper()}] Server exited (code {code}).", "sys")

        if code == 3221225477 and kind == "bedrock" and self.cfg.get("auto_fix", True):
            moved = self._quarantine_corrupt_bedrock_world()
            self.record_diag(
                f"Bedrock exited with access violation (code {code} / 0xC0000005).",
                "Often caused by corrupted level/DB state on player spawn or low disk space.",
                "Quarantined active Bedrock world folder to a fresh folder before restart." if moved else "Checked world folder."
            )

        if kind == "java" and self.cfg.get("auto_fix", True):
            self._remove_java_session_locks()
            if not self.stopping["java"] and code != 0 and uptime < 20:
                if not self._java_27_fallback_tried:
                    threading.Thread(target=self._worker_switch_to_java25_and_restart, args=("java",), daemon=True).start()
                elif not self.cfg.get("low_memory_mode", False):
                    self.cfg["low_memory_mode"] = True
                    new_ram = min(int(self.cfg.get("java_ram_mb", 1536)), 768)
                    self.cfg["java_ram_mb"] = new_ram
                    self.save_cfg()
                    self.java_ram_var.set(str(new_ram))
                    self.record_diag(
                        f"Java exited quickly (code {code} in {uptime:.1f}s).",
                        "Repeated quick exit after runtime check may indicate heap/memory pressure.",
                        f"Enabled Low-Memory JVM mode (-Xmx{new_ram}M, SerialGC) automatically."
                    )
            if self.cfg.get("crossplay_enabled"):
                self._configure_geyser_floodgate(log_changes=False)

        if self.restart_after_stop[kind]:
            self.restart_after_stop[kind] = False
            if self.cfg[f"{kind}_enabled"]:
                self.restart_jobs[kind] = self.after(2000, lambda k=kind: self.start_edition(k))
        elif not self.stopping[kind] and self.cfg["auto_restart"] and self.cfg[f"{kind}_enabled"]:
            self.crashes[kind] = 0 if uptime > 120 else self.crashes[kind] + 1
            if self.crashes[kind] >= 3:
                if self.cfg.get("auto_fix", True):
                    self.record_diag(
                        f"{kind.upper()} crashed repeatedly ({self.crashes[kind]} times).",
                        "Repeated startup failure (world corruption, disk space, lock file, port conflict, or runtime issue).",
                        "Reset crash counter and scheduled a recovery restart in 8s."
                    )
                    self.crashes[kind] = 0
                    self.restart_jobs[kind] = self.after(8000, lambda k=kind: self.start_edition(k))
                else:
                    self.append(f"[{kind.upper()}] Keeps crashing; auto-restart paused.", "err")
            else:
                self.append(f"[{kind.upper()}] Crash detected, restarting in 5s...", "warn")
                self.restart_jobs[kind] = self.after(5000, lambda k=kind: self.start_edition(k))

    def on_close(self):
        for kind in ("bedrock", "java"):
            self.restart_after_stop[kind] = False
            if self.restart_jobs[kind]:
                self.after_cancel(self.restart_jobs[kind])
                self.restart_jobs[kind] = None
        if any(self.procs.values()):
            if not messagebox.askyesno("Quit", "A server process is running. Stop and quit?"):
                return
            for kind in ("bedrock", "java"):
                self.stopping[kind] = True
                if self.procs[kind]:
                    self.send_cmd("stop", force_kind=kind)
            self.stop_geyser()
            for kind in ("bedrock", "java", "geyser"):
                p = self.procs.get(kind)
                if p and p.poll() is None:
                    try:
                        p.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        p.kill()
        if self.mapped and self.cfg["auto_upnp"]:
            self._close_port()
        self.destroy()

    # ---------------------------------------------------------------- commands
    def _resolve_target(self, force_kind=None):
        if force_kind:
            return force_kind
        t = self.target_var.get() if hasattr(self, "target_var") else "auto"
        if t in ("bedrock", "java"):
            return t
        if self.procs["bedrock"] and self.procs["bedrock"].poll() is None:
            return "bedrock"
        if self.procs["java"] and self.procs["java"].poll() is None:
            return "java"
        return "bedrock"

    def send_cmd(self, cmd, echo=True, force_kind=None):
        if cmd.strip().lower() in ("door", "ports", "address"):
            b_port = self.read_props().get("server-port", "19132")
            j_port = str(self.cfg.get("java_port", "25565"))
            ip = local_ip()
            self.append(
                f"[DOOR] Bedrock/NetherNet LAN: {ip}:{b_port} (TCP+UDP) | Java LAN: {ip}:{j_port} (TCP)",
                "sys"
            )
            return True
        kind = self._resolve_target(force_kind)
        proc = self.procs.get(kind)
        if not proc or proc.poll() is not None:
            if echo:
                self.append(f"[{kind.upper()}] Server is not running.", "warn")
            return False
        try:
            proc.stdin.write(cmd + "\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            return False
        if echo:
            self.append(f"[{kind.upper()}] > {cmd}", "cmd")
        return True

    def submit_cmd(self, _=None):
        raw = self.entry.get().strip()
        if not raw:
            return
        self.entry.delete(0, "end")
        self.history.append(raw)
        self.hist_pos = len(self.history)

        cleaned = raw.lstrip("/")
        if cleaned.lower().startswith("sendworld "):
            parts = cleaned.split(None, 2)
            if len(parts) < 3:
                self.append("[WORLD] Usage: sendworld <player> <world_or_dimension>", "warn")
                return
            self.append(f"[WORLD] > {cleaned}", "cmd")
            self.send_user_to_world(parts[1], parts[2])
            return

        if cleaned.lower() in ("door", "ports", "address"):
            b_port = self.read_props().get("server-port", "19132")
            j_port = str(self.cfg.get("java_port", "25565"))
            ip = local_ip()
            self.append(
                f"[DOOR] Bedrock/NetherNet LAN: {ip}:{b_port} (TCP+UDP) | Java LAN: {ip}:{j_port} (TCP)",
                "sys"
            )
            return

        self.send_cmd(cleaned)

    def hist_move(self, d):
        if not self.history:
            return
        self.hist_pos = max(0, min(len(self.history), self.hist_pos + d))
        self.entry.delete(0, "end")
        if self.hist_pos < len(self.history):
            self.entry.insert(0, self.history[self.hist_pos])

    def on_line(self, kind, line):
        tag = kind if kind in ("java", "bedrock") else None
        if "ERROR" in line or "Exception" in line or "failed; error=" in line:
            tag = "err"
        elif "WARN" in line:
            tag = "warn"

        m = CONNECT_RE.search(line)
        if m:
            name, xuid = m.groups()
            self.players[name] = (f"Bedrock ({xuid or '-'})", datetime.now().strftime("%H:%M"))
            self.refresh_players()
            tag = "join"
        m = DISCONNECT_RE.search(line)
        if m:
            self.players.pop(m.group(1), None)
            self.refresh_players()
            tag = "leave"

        mj = JAVA_JOIN_RE.search(line)
        if mj:
            name = mj.group(1)
            self.players[name] = ("Java/Bedrock", datetime.now().strftime("%H:%M"))
            self.refresh_players()
            tag = "join"
        ml = JAVA_LEAVE_RE.search(line)
        if ml:
            self.players.pop(ml.group(1), None)
            self.refresh_players()
            tag = "leave"

        if kind == "bedrock" and "Server started." in line:
            self.states["bedrock"] = "running"
            self.refresh_states()
            self.refresh_worlds_ui()
        elif kind == "java" and ("Done (" in line or "Timings Reset" in line):
            self.states["java"] = "running"
            self.refresh_states()
            self.refresh_worlds_ui()
            if self.cfg.get("crossplay_enabled"):
                self._configure_geyser_floodgate(log_changes=True)

        if "Data saved. Files are now ready to be copied" in line or "Saved the game" in line:
            self.save_ready.set()

        prefix = f"[{kind.upper()}] " if kind != "bedrock" else ""
        self.append(prefix + line, tag)
        self.inspect_and_autofix_line(kind, line)

    # ----------------------------------------------------------------- players
    def refresh_players(self):
        self.tree.delete(*self.tree.get_children())
        for name, (ed_xuid, joined) in self.players.items():
            self.tree.insert("", "end", iid=name, text=name, values=(ed_xuid, joined))
        self.update_count()

    def update_count(self):
        self.count_lbl.config(text=f"Players: {len(self.players)}/{self.max_players}")

    def player_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    def selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Players", "Select a player first.")
            return None
        return sel[0]

    def p_cmd(self, template):
        n = self.selected()
        if n:
            self.send_cmd(template.format(quote(n)) if "{}" in template else template)

    def p_send_world(self):
        n = self.selected()
        if not n:
            return
        worlds_hint = ", ".join(self.cfg.get("worlds", ["world"]))
        dest = simpledialog.askstring(
            "Send to World",
            f"Send {n} to which world or dimension?\nWorlds: {worlds_hint}\nDimensions: overworld, nether, the_end",
            initialvalue=self.cfg.get("active_world", "world"),
            parent=self
        )
        if dest:
            self.send_user_to_world(n, dest)

    def p_kick(self):
        n = self.selected()
        if n:
            reason = simpledialog.askstring("Kick", f"Reason for kicking {n} (optional):", parent=self)
            if reason is not None:
                self.send_cmd(f"kick {quote(n)} {reason}".strip())

    def p_kick_unlist(self):
        n = self.selected()
        if n and messagebox.askyesno(
            "Kick + unlist",
            f"Remove {n} from allowlist/whitelist and kick them?"
        ):
            self.send_cmd(f"allowlist remove {quote(n)}", force_kind="bedrock")
            self.send_cmd(f"whitelist remove {quote(n)}", force_kind="java")
            self.send_cmd(f"kick {quote(n)}")

    def p_msg(self):
        n = self.selected()
        if n:
            text = simpledialog.askstring("Message", f"Message to {n}:", parent=self)
            if text:
                self.send_cmd(f"tell {quote(n)} {text}")

    def p_tp(self):
        n = self.selected()
        if n:
            others = [p for p in self.players if p != n]
            target = simpledialog.askstring(
                "Teleport", f"Teleport {n} to which player?\nOnline: {', '.join(others) or 'none'}",
                parent=self
            )
            if target:
                self.send_cmd(f"tp {quote(n)} {quote(target)}")

    def allow_add(self):
        name = self.allow_var.get().strip()
        if name:
            self.send_cmd(f"allowlist add {quote(name)}", force_kind="bedrock")
            if self.procs["java"] and self.procs["java"].poll() is None:
                self.send_cmd(f"whitelist add {quote(name)}", force_kind="java")

    def allow_remove(self):
        name = self.allow_var.get().strip()
        if name:
            self.send_cmd(f"allowlist remove {quote(name)}", force_kind="bedrock")
            if self.procs["java"] and self.procs["java"].poll() is None:
                self.send_cmd(f"whitelist remove {quote(name)}", force_kind="java")

    # ------------------------------------------------------------------ backup
    def backup(self):
        if self.busy:
            return
        self.busy = True
        self.last_backup = time.time()
        threading.Thread(target=self._backup, daemon=True).start()

    def _zip_folder_safe(self, src_dir, zip_path):
        skipped = 0
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(src_dir):
                for fname in files:
                    full_path = os.path.join(root, fname)
                    rel_path = os.path.relpath(full_path, os.path.dirname(src_dir))
                    try:
                        zf.write(full_path, rel_path)
                    except PermissionError:
                        skipped += 1
        return skipped

    def _backup(self):
        held = False
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            active_world = self.cfg.get("active_world", "world")
            backed_up_any = False
            total_skipped = 0

            if self.procs["bedrock"] and self.states["bedrock"] == "running":
                self.log("Backup: pausing Bedrock world saves...", "sys")
                self.save_ready.clear()
                self.send_cmd("save hold", echo=False, force_kind="bedrock")
                held = True
                for _ in range(30):
                    time.sleep(1)
                    self.send_cmd("save query", echo=False, force_kind="bedrock")
                    if self.save_ready.wait(1):
                        break

            b_world_dir = os.path.join(BEDROCK_DIR, "worlds", active_world)
            if os.path.isdir(b_world_dir):
                z_path = os.path.join(BACKUP_DIR, f"bedrock-{active_world}-{stamp}.zip")
                total_skipped += self._zip_folder_safe(b_world_dir, z_path)
                backed_up_any = True

            j_world_dir = os.path.join(JAVA_DIR, active_world)
            if os.path.isdir(j_world_dir):
                z_path = os.path.join(BACKUP_DIR, f"java-{active_world}-{stamp}.zip")
                total_skipped += self._zip_folder_safe(j_world_dir, z_path)
                backed_up_any = True

            if not backed_up_any:
                self.log(f"No world folder found for '{active_world}' yet.", "warn")
                return

            old = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".zip"))[:-KEEP_BACKUPS]
            for f in old:
                try:
                    os.remove(os.path.join(BACKUP_DIR, f))
                except OSError:
                    pass

            if total_skipped and self.cfg.get("auto_fix", True):
                self.record_diag(
                    f"Permission denied on {total_skipped} live world file(s) during backup.",
                    "Active server processes held write/share locks on live world files.",
                    "Skipped locked files so the backup archive still completed cleanly."
                )

            msg = f"Backup completed for world '{active_world}'."
            if total_skipped:
                msg += f" ({total_skipped} locked file(s) skipped)"
            self.log(msg, "warn" if total_skipped else "sys")
            self.q.put(("call", self.refresh_life_state))
        except Exception as e:  # noqa: BLE001
            self.log(f"Backup failed: {e}", "err")
        finally:
            if held:
                self.send_cmd("save resume", echo=False, force_kind="bedrock")
            self.busy = False


if __name__ == "__main__":
    App().mainloop()
