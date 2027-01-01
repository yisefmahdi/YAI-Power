r"""
Laptop Power & Electricity Cost Monitor (Arabic RTL Web App)
Measures real-time laptop power using Windows native APIs:
  - powrprof.dll CallNtPowerInformation(SystemBatteryState): AC status & charge/discharge mW
  - pdh.dll \Energy Meter(rapl_package0_pkg)\Power: Intel RAPL CPU package power (mW)
  - nvidia-smi: discrete NVIDIA GPU power draw (W)
  - psutil: CPU/RAM utilization fallback & telemetry
Calculates accurate wall (AC) watts and live electricity cost in user's currency.
"""

from __future__ import annotations

import collections
import csv
import ctypes
import io
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psutil
from flask import Flask, Response, jsonify, render_template, request

def _resolve_paths() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        resource_dir = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        exe_dir = Path(sys.executable).resolve().parent
        # Prefer folder next to exe if writable, otherwise %LOCALAPPDATA%\LaptopPowerMonitor
        data_dir = exe_dir
        try:
            probe = exe_dir / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except Exception:
            data_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LaptopPowerMonitor"
            data_dir.mkdir(parents=True, exist_ok=True)
        return resource_dir, data_dir / "data.json"
    base = Path(__file__).resolve().parent
    return base, base / "data.json"


BASE_DIR, DATA_FILE = _resolve_paths()
HOST = "127.0.0.1"
PORT = 5055
SAMPLE_INTERVAL = 1.0  # seconds
HISTORY_LIMIT = 180    # 3 minutes at 1 Hz
BATTERY_UNKNOWN_RATE = -2147483648  # 0x80000000

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---------------------------------------------------------------------------
# Windows native battery & RAPL sensor readers
# ---------------------------------------------------------------------------


class SYSTEM_BATTERY_STATE(ctypes.Structure):
    _fields_ = [
        ("AcOnLine", wintypes.BOOLEAN),
        ("BatteryPresent", wintypes.BOOLEAN),
        ("Charging", wintypes.BOOLEAN),
        ("Discharging", wintypes.BOOLEAN),
        ("Spare1", wintypes.BOOLEAN * 3),
        ("Tag", ctypes.c_ubyte),
        ("MaxCapacity", wintypes.DWORD),
        ("RemainingCapacity", wintypes.DWORD),
        ("Rate", wintypes.LONG),
        ("EstimatedTime", wintypes.DWORD),
        ("DefaultAlert1", wintypes.DWORD),
        ("DefaultAlert2", wintypes.DWORD),
    ]


class PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("doubleValue", ctypes.c_double),
    ]


def read_battery_state() -> dict[str, Any]:
    s = SYSTEM_BATTERY_STATE()
    try:
        ret = ctypes.windll.powrprof.CallNtPowerInformation(
            5, None, 0, ctypes.byref(s), ctypes.sizeof(s)
        )
        if ret != 0:
            raise OSError(f"CallNtPowerInformation returned {ret}")
    except Exception:
        return {
            "available": False,
            "ac_online": False,
            "battery_present": False,
            "charging": False,
            "discharging": False,
            "percent": None,
            "remaining_wh": 0.0,
            "max_wh": 0.0,
            "rate_w": 0.0,
            "charge_w": 0.0,
            "discharge_w": 0.0,
        }

    raw_rate = int(s.Rate)
    if raw_rate == BATTERY_UNKNOWN_RATE:
        rate_w = 0.0
    else:
        rate_w = raw_rate / 1000.0

    # Clamp absurd spikes caused by firmware glitches
    if abs(rate_w) > 300.0:
        rate_w = 0.0

    ac_online = bool(s.AcOnLine)
    charging = bool(s.Charging)
    discharging = bool(s.Discharging)

    charge_w = max(0.0, rate_w) if (charging or (ac_online and rate_w > 0)) else 0.0
    discharge_w = abs(rate_w) if (discharging or (not ac_online and rate_w < 0)) else 0.0

    max_wh = s.MaxCapacity / 1000.0 if s.MaxCapacity else 0.0
    rem_wh = s.RemainingCapacity / 1000.0 if s.RemainingCapacity else 0.0
    percent = round(min(100.0, max(0.0, (rem_wh / max_wh) * 100.0)), 1) if max_wh > 0 else None

    return {
        "available": True,
        "ac_online": ac_online,
        "battery_present": bool(s.BatteryPresent),
        "charging": charging,
        "discharging": discharging,
        "percent": percent,
        "remaining_wh": round(rem_wh, 2),
        "max_wh": round(max_wh, 2),
        "rate_w": round(rate_w, 2),
        "charge_w": round(charge_w, 2),
        "discharge_w": round(discharge_w, 2),
    }


class RaplReader:
    """Reads Intel RAPL package & core power via Windows pdh.dll."""

    def __init__(self) -> None:
        self.available = False
        self.pdh = None
        self.query = None
        self.c_pkg = None
        self.c_pp0 = None
        self.c_pp1 = None
        self._init()

    def _init(self) -> None:
        try:
            pdh = ctypes.WinDLL("pdh")
            query = wintypes.HANDLE()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
                return

            c_pkg = wintypes.HANDLE()
            c_pp0 = wintypes.HANDLE()
            c_pp1 = wintypes.HANDLE()

            ok_pkg = pdh.PdhAddEnglishCounterW(
                query, r"\Energy Meter(rapl_package0_pkg)\Power", 0, ctypes.byref(c_pkg)
            ) == 0
            ok_pp0 = pdh.PdhAddEnglishCounterW(
                query, r"\Energy Meter(rapl_package0_pp0)\Power", 0, ctypes.byref(c_pp0)
            ) == 0
            ok_pp1 = pdh.PdhAddEnglishCounterW(
                query, r"\Energy Meter(rapl_package0_pp1)\Power", 0, ctypes.byref(c_pp1)
            ) == 0

            if not ok_pkg:
                pdh.PdhCloseQuery(query)
                return

            pdh.PdhCollectQueryData(query)
            self.pdh = pdh
            self.query = query
            self.c_pkg = c_pkg
            self.c_pp0 = c_pp0 if ok_pp0 else None
            self.c_pp1 = c_pp1 if ok_pp1 else None
            self.available = True
        except Exception:
            self.available = False

    def _read_handle_w(self, handle: Any) -> float | None:
        if handle is None:
            return None
        val = PDH_FMT_COUNTERVALUE()
        rc = self.pdh.PdhGetFormattedCounterValue(
            handle, 0x00000200, None, ctypes.byref(val)
        )
        if rc == 0 and val.CStatus == 0:
            w = val.doubleValue / 1000.0
            if 0.0 <= w <= 250.0:
                return w
        return None

    def read(self) -> dict[str, Any]:
        if not self.available:
            return {"available": False, "pkg_w": None, "cores_w": None, "igpu_w": None}
        try:
            if self.pdh.PdhCollectQueryData(self.query) != 0:
                return {"available": False, "pkg_w": None, "cores_w": None, "igpu_w": None}
            pkg_w = self._read_handle_w(self.c_pkg)
            if pkg_w is None:
                return {"available": False, "pkg_w": None, "cores_w": None, "igpu_w": None}
            return {
                "available": True,
                "pkg_w": round(pkg_w, 2),
                "cores_w": round(self._read_handle_w(self.c_pp0) or 0.0, 2),
                "igpu_w": round(self._read_handle_w(self.c_pp1) or 0.0, 2),
            }
        except Exception:
            return {"available": False, "pkg_w": None, "cores_w": None, "igpu_w": None}

    def close(self) -> None:
        if self.pdh and self.query:
            try:
                self.pdh.PdhCloseQuery(self.query)
            except Exception:
                pass
            self.query = None


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", wintypes.ULONG)]


_DEVPKEY_POWER_DATA = _DEVPROPKEY(
    (ctypes.c_byte * 16)(0x4E, 0x25, 0x5C, 0xA4, 0x1C, 0xDF, 0xFD, 0x4E, 0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0),
    32,
)
_DISPLAY_CLASS_GUID = "{4d36e968-e325-11ce-bfc1-08002be10318}"


class NvidiaGpuReader:
    """
    Zero-wake discrete NVIDIA GPU power monitor.
    Uses Windows CfgMgr32 DEVPKEY_Device_PowerData (read-only kernel query, <0.1 ms)
    to check whether the GPU is in D0 (awake) or D3 (sleeping).
    NEVER invokes nvidia-smi while the GPU is asleep (D3), preventing the classic
    Optimus 15W battery drain caused by polling nvidia-smi!
    """

    def __init__(self) -> None:
        self.available = False
        self.name: str | None = None
        self._cfgmgr = None
        self._devinst = None
        self._last_read = 0.0
        self._idle_backoff_until = 0.0
        self._cached = {
            "available": False,
            "sleeping": False,
            "name": None,
            "power_w": 0.0,
            "util_pct": 0.0,
        }
        self._probe_registry()

    def _probe_registry(self) -> None:
        """Discovers NVIDIA display adapter via Registry + CfgMgr32 without waking the GPU."""
        try:
            import winreg
            cfgmgr = ctypes.WinDLL("cfgmgr32")
            base = r"SYSTEM\CurrentControlSet\Enum\PCI"
            found_id = None
            found_name = None
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
                i = 0
                while found_id is None:
                    try:
                        sub = winreg.EnumKey(root, i)
                        i += 1
                    except OSError:
                        break
                    if not sub.upper().startswith("VEN_10DE"):
                        continue
                    with winreg.OpenKey(root, sub) as dev:
                        j = 0
                        while True:
                            try:
                                inst = winreg.EnumKey(dev, j)
                                j += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(dev, inst) as ik:
                                    cguid, _ = winreg.QueryValueEx(ik, "ClassGUID")
                                    if str(cguid).lower() == _DISPLAY_CLASS_GUID:
                                        found_id = f"PCI\\{sub}\\{inst}"
                                        desc, _ = winreg.QueryValueEx(ik, "DeviceDesc")
                                        found_name = str(desc).split(";")[-1].strip() or "NVIDIA GPU"
                                        break
                            except OSError:
                                continue

            if not found_id:
                self.available = False
                return

            devinst = wintypes.DWORD()
            if cfgmgr.CM_Locate_DevNodeW(ctypes.byref(devinst), found_id, 0) != 0:
                self.available = False
                return

            self._cfgmgr = cfgmgr
            self._devinst = devinst
            self.name = found_name
            self.available = True
            self._cached = {
                "available": True,
                "sleeping": True,
                "name": self.name,
                "power_w": 0.0,
                "util_pct": 0.0,
            }
        except Exception:
            self.available = False

    def _get_d_state(self) -> int:
        """Returns Windows PowerDeviceState: 1=D0 (awake), 4=D3 (asleep), -1=unknown."""
        if not self._cfgmgr or self._devinst is None:
            return -1
        try:
            prop_type = wintypes.ULONG()
            buf = (ctypes.c_ubyte * 128)()
            buf_size = wintypes.ULONG(ctypes.sizeof(buf))
            rc = self._cfgmgr.CM_Get_DevNode_PropertyW(
                self._devinst,
                ctypes.byref(_DEVPKEY_POWER_DATA),
                ctypes.byref(prop_type),
                buf,
                ctypes.byref(buf_size),
                0,
            )
            if rc == 0 and buf_size.value >= 8:
                return int.from_bytes(bytes(buf[4:8]), "little")
        except Exception:
            pass
        return -1

    def read(self) -> dict[str, Any]:
        if not self.available:
            return {"available": False, "sleeping": False, "name": None, "power_w": 0.0, "util_pct": 0.0}

        # Step 1: Read-only zero-wake kernel D-state check
        dstate = self._get_d_state()
        if dstate != 1:
            # GPU is asleep (D3cold/D3hot/D2/D1) -> NEVER invoke nvidia-smi!
            self._idle_backoff_until = 0.0
            self._cached = {
                "available": True,
                "sleeping": True,
                "name": self.name,
                "power_w": 0.0,
                "util_pct": 0.0,
            }
            return dict(self._cached)

        now = time.monotonic()
        # Step 2: If previously idle at 0% & 0 MiB, back off so GPU can return to D3 sleep
        if now < self._idle_backoff_until:
            return dict(self._cached)

        if now - self._last_read < 2.0:
            return dict(self._cached)
        self._last_read = now

        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=power.draw,utilization.gpu,memory.used",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout.strip():
                line = res.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in line.split(",")]
                power_w = float(parts[0]) if parts[0] not in ("", "N/A", "[N/A]", "[Not Supported]") else 0.0
                util_pct = float(parts[1]) if len(parts) > 1 and parts[1] not in ("", "N/A", "[N/A]", "[Not Supported]") else 0.0
                mem_used = float(parts[2]) if len(parts) > 2 and parts[2] not in ("", "N/A", "[N/A]", "[Not Supported]") else 0.0
                # If GPU is awake but completely idle (0% & <10 MiB VRAM), back off 20s so Optimus puts it to sleep
                if util_pct == 0.0 and mem_used < 10.0:
                    self._idle_backoff_until = now + 20.0
                    self._cached = {
                        "available": True,
                        "sleeping": True,
                        "name": self.name,
                        "power_w": 0.0,
                        "util_pct": 0.0,
                    }
                else:
                    self._idle_backoff_until = 0.0
                    self._cached = {
                        "available": True,
                        "sleeping": False,
                        "name": self.name,
                        "power_w": round(max(0.0, min(250.0, power_w)), 2),
                        "util_pct": round(max(0.0, min(100.0, util_pct)), 1),
                    }
        except Exception:
            pass
        return dict(self._cached)


def get_system_specs() -> dict[str, Any]:
    """Reads CPU name instantaneously from Windows Registry (zero PowerShell overhead)."""
    cpu_name = "Windows Processor"
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            if isinstance(val, str) and val.strip():
                cpu_name = " ".join(val.split())
    except Exception:
        pass
    return {
        "cpu_name": cpu_name,
        "cpu_threads": psutil.cpu_count(logical=True) or 1,
        "ram_gb": round(psutil.virtual_memory().total / (1024 ** 3), 1),
    }


# ---------------------------------------------------------------------------
# Background App Watcher & Smart Auto-Kill (closes lingering processes when
# a checked app's visible/minimized window is closed)
# ---------------------------------------------------------------------------

PROTECTED_EXES = frozenset({
    "system", "system idle process", "registry", "memory compression", "memcompression",
    "smss.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe",
    "lsaiso.exe", "winlogon.exe", "fontdrvhost.exe", "dwm.exe",
    "svchost.exe", "explorer.exe", "taskhostw.exe", "sihost.exe",
    "runtimebroker.exe", "applicationframehost.exe", "shellexperiencehost.exe",
    "startmenuexperiencehost.exe", "searchhost.exe", "searchapp.exe",
    "searchindexer.exe", "textinputhost.exe", "ctfmon.exe", "conhost.exe",
    "dllhost.exe", "spoolsv.exe", "audiodg.exe", "wudfhost.exe",
    "dashost.exe", "taskmgr.exe", "mmc.exe", "regedit.exe",
    "msmpeng.exe", "nissrv.exe", "securityhealthservice.exe",
    "securityhealthsystray.exe", "smartscreen.exe", "sgrmbroker.exe",
    "windowsinternal.composableshell.experiences.textinput.inputapp.exe",
    "lockapp.exe", "logonui.exe", "nvcontainer.exe", "nvdisplay.container.exe",
    "nvidia share.exe", "nvidia overlay.exe", "nvcplui.exe", "nvtelemetrycontainer.exe",
    "igfxem.exe", "igfxhk.exe", "igfxtray.exe", "rtkauduservice64.exe",
    "shellhost.exe", "edgegameassist.exe", "warp-svc.exe", "cloudflare-warp.exe",
    "laptoppowermonitor.exe", "python.exe", "pythonw.exe", "wscript.exe",
    "cscript.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
    "systemsettings.exe", "useroobebroker.exe", "compattelrunner.exe",
    "tiworker.exe", "trustedinstaller.exe", "wuauclt.exe", "musnotification.exe",
    "crashpad_handler.exe", "werfault.exe", "wmiprvse.exe", "unsecapp.exe",
    "antigravity.exe", "openconsole.exe", "windowsterminal.exe",
    "language_server.exe", "language_server_windows_x64.exe",
    "sidecar-web-server.exe", "android-cli.exe",
    "msedgewebview2.exe", "sppsvc.exe", "vmmem", "vmmemwsl", "wslservice.exe",
    "gameinputsvc.exe", "xboxsvc.exe", "widgets.exe", "widgetservice.exe",
    "phoneexperiencehost.exe", "crossdeviceservice.exe", "aggregatorhost.exe",
    "crossdeviceresume.exe", "dataexchangehost.exe", "useroobe.exe",
    "backgroundtaskhost.exe", "smartscreen.exe", "wlanext.exe",
    # Windows Update, Defender, WMI, Hyper-V, Drivers & OEM Services
    "mousocoreworker.exe", "defenderaiplatformhost.exe", "defendersessionhelper.exe",
    "vmcompute.exe", "vmms.exe", "wmiapsrv.exe", "wmiregistrationservice.exe",
    "locator.exe", "jhi_service.exe", "igfxcuiservicen.exe", "igfxcuiservice.exe",
    "nahimicservice.exe", "nhnotifsys.exe", "lenovovantageservice.exe",
    "udclientservice.exe", "tbtp2pshortcutservice.exe", "cowork-svc.exe",
    "gamingservices.exe", "gamingservicesnet.exe", "gameinputrawinputproxy.exe",
    "microsoftstartfeedprovider.exe", "cua-driver.exe",
    "nvidia-smi.exe", "ngciso.exe", "searchprotocolhost.exe", "sqlwriter.exe",
    "mdnsresponder.exe", "lms.exe", "esif_uf.exe", "presentationfontcache.exe",
    "widgetboard.exe", "appprovisioningplugin.exe", "prevhost.exe",
    "softlandingtask.exe", "messagingplugin.exe", "coretelemetryplugin.exe",
    "geminicrashpadhandler.exe", "fnhotkeyutility.exe", "fnhotkeycapslknumlk.exe",
})

# Important Windows/system items we show clearly as RED ("نظام محمي") at the bottom
DISPLAY_PROTECTED_EXES = frozenset({
    "explorer.exe", "dwm.exe", "svchost.exe", "shellhost.exe", "msmpeng.exe",
    "securityhealthsystray.exe", "taskmgr.exe", "runtimebroker.exe",
    "startmenuexperiencehost.exe", "searchhost.exe", "textinputhost.exe",
    "msedgewebview2.exe", "nvdisplay.container.exe", "nvcontainer.exe",
    "rtkauduservice64.exe", "laptoppowermonitor.exe", "antigravity.exe",
    "language_server.exe", "sidecar-web-server.exe", "warp-svc.exe",
    "edgegameassist.exe", "mousocoreworker.exe", "defenderaiplatformhost.exe",
    "defendersessionhelper.exe", "vmcompute.exe", "wmiapsrv.exe",
    "igfxcuiservicen.exe", "nahimicservice.exe", "lenovovantageservice.exe",
    "gamingservices.exe", "jhi_service.exe", "memcompression", "system",
    "windowsinternal.composableshell.experiences.textinput.inputapp.exe",
})

_MY_PID = os.getpid()
_USER32 = ctypes.windll.user32
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

# Explicit 64-bit-safe ctypes signatures to prevent OverflowError on large HWNDs
try:
    _USER32.IsWindowVisible.argtypes = [wintypes.HWND]
    _USER32.IsWindowVisible.restype = wintypes.BOOL
    _USER32.IsHungAppWindow.argtypes = [wintypes.HWND]
    _USER32.IsHungAppWindow.restype = wintypes.BOOL
    _USER32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _USER32.GetWindowTextLengthW.restype = ctypes.c_int
    _USER32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _USER32.GetWindowLongW.restype = wintypes.LONG
    _USER32.IsIconic.argtypes = [wintypes.HWND]
    _USER32.IsIconic.restype = wintypes.BOOL
    _USER32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _USER32.GetWindowRect.restype = wintypes.BOOL
    _USER32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
except Exception:
    pass


def get_visible_window_pids() -> set[int]:
    """Returns PIDs that currently own at least one real visible or minimized top-level window."""
    visible_pids: set[int] = set()

    def _cb(hwnd: int, _lparam: int) -> bool:
        try:
            if _USER32.IsWindowVisible(hwnd) and not _USER32.IsHungAppWindow(hwnd):
                if _USER32.GetWindowTextLengthW(hwnd) > 0:
                    exstyle = _USER32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
                    if not (exstyle & _WS_EX_TOOLWINDOW):
                        if _USER32.IsIconic(hwnd):
                            pid = wintypes.DWORD()
                            _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                            if pid.value:
                                visible_pids.add(int(pid.value))
                        else:
                            rect = wintypes.RECT()
                            _USER32.GetWindowRect(hwnd, ctypes.byref(rect))
                            if (rect.right - rect.left) >= 80 and (rect.bottom - rect.top) >= 50:
                                pid = wintypes.DWORD()
                                _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                                if pid.value:
                                    visible_pids.add(int(pid.value))
        except Exception:
            pass
        return True

    try:
        _USER32.EnumWindows(_WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return visible_pids


def _is_protected_exe(exe_lower: str) -> bool:
    if not exe_lower or exe_lower in PROTECTED_EXES:
        return True
    if not exe_lower.endswith(".exe"):
        return True
    if exe_lower.startswith(("windows", "defender", "igfx", "intel", "nvdisplay", "wmi", "lenovovantage", "fnhotkey")):
        return True
    if exe_lower.endswith(("service.exe", "-svc.exe", "_svc.exe", "svc.exe")):
        return True
    return False


def _display_app_name(exe_name: str) -> str:
    stem = exe_name[:-4] if exe_name.lower().endswith(".exe") else exe_name
    return stem.replace("_", " ").strip() or exe_name


def scan_user_apps(managed_set: set[str], window_pids: set[int] | None = None) -> list[dict[str, Any]]:
    """Groups running user apps + key protected Windows system processes (marked protected=True)."""
    if window_pids is None:
        window_pids = get_visible_window_pids()

    grouped: dict[str, dict[str, Any]] = {}
    # Fast pass: only fetch pid & name first (79ms vs 3300ms for all 390 procs)
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(proc.info["pid"])
            if pid <= 0:
                continue
            name = (proc.info.get("name") or "").strip()
            exe_lower = name.lower()
            is_protected = _is_protected_exe(exe_lower) or (pid == _MY_PID)
            # Hide noisy low-level kernel/system entries, show only recognizable protected ones
            if is_protected and exe_lower not in DISPLAY_PROTECTED_EXES:
                continue
            if is_protected:
                ram_mb = 0.0
                cpu_p = 0.0
            else:
                try:
                    mem = proc.memory_info()
                    ram_mb = (mem.rss / (1024 * 1024)) if mem else 0.0
                except Exception:
                    ram_mb = 0.0
                try:
                    cpu_p = float(proc.cpu_percent(interval=None) or 0.0)
                except Exception:
                    cpu_p = 0.0

            entry = grouped.get(exe_lower)
            if entry is None:
                entry = {
                    "exe": exe_lower,
                    "label": _display_app_name(name),
                    "pids": [],
                    "count": 0,
                    "ram_mb": 0.0,
                    "cpu_pct": 0.0,
                    "has_window": False,
                    "protected": is_protected,
                    "managed": (not is_protected) and (exe_lower in managed_set),
                }
                grouped[exe_lower] = entry
            entry["pids"].append(pid)
            entry["count"] += 1
            entry["ram_mb"] += ram_mb
            entry["cpu_pct"] += cpu_p
            if pid in window_pids:
                entry["has_window"] = True
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    apps = []
    for entry in grouped.values():
        entry["ram_mb"] = round(entry["ram_mb"], 1)
        entry["cpu_pct"] = round(min(100.0, entry["cpu_pct"]), 1)
        apps.append(entry)

    # Sort: checked first -> open green -> background yellow -> protected red system at bottom
    apps.sort(key=lambda a: (
        a["protected"],
        not a["managed"],
        not a["has_window"],
        -a["ram_mb"],
    ))
    return apps


def kill_app_by_exe(exe_lower: str) -> dict[str, Any]:
    """Terminates all running processes (and safe children) matching exe_lower."""
    target = exe_lower.strip().lower()
    if _is_protected_exe(target):
        return {"exe": target, "killed": 0, "freed_mb": 0.0, "blocked": True}

    to_kill: dict[int, psutil.Process] = {}
    freed_bytes = 0
    access_denied = 0
    # Fast pass: only fetch pid & name (79ms vs 3300ms for all 390 procs)
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(proc.info["pid"])
            if pid == _MY_PID or pid <= 4:
                continue
            name = (proc.info.get("name") or "").strip().lower()
            if name != target:
                continue
            try:
                mem = proc.memory_info()
                freed_bytes += mem.rss if mem else 0
            except Exception:
                pass
            to_kill[pid] = proc
            try:
                for child in proc.children(recursive=True):
                    try:
                        c_name = (child.name() or "").strip().lower()
                        if child.pid != _MY_PID and not _is_protected_exe(c_name):
                            if child.pid not in to_kill:
                                try:
                                    cmem = child.memory_info()
                                    freed_bytes += cmem.rss if cmem else 0
                                except Exception:
                                    pass
                                to_kill[child.pid] = child
                    except Exception:
                        pass
            except Exception:
                pass
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    procs = list(to_kill.values())
    killed_procs = []
    for p in procs:
        try:
            p.terminate()
            killed_procs.append(p)
        except psutil.AccessDenied:
            access_denied += 1
        except Exception:
            pass

    if killed_procs:
        _, alive = psutil.wait_procs(killed_procs, timeout=1.0)
        for p in alive:
            try:
                p.kill()
            except psutil.AccessDenied:
                access_denied += 1
            except Exception:
                pass

    return {
        "exe": target,
        "label": _display_app_name(target),
        "killed": len(killed_procs),
        "denied": access_denied,
        "freed_mb": round(freed_bytes / (1024 * 1024), 1),
        "blocked": False,
    }


# ---------------------------------------------------------------------------
# Persistent data helpers
# ---------------------------------------------------------------------------

DEFAULT_DATA: dict[str, Any] = {
    "settings": {
        "price_per_kwh": 0.65,
        "currency": "₪",
        "currency_name": "شيكل",
        "charger_efficiency": 0.88,      # 0.70 .. 0.96 (original laptop adapters ~86-90%)
        "auto_calibrate": True,
        "manual_base_w": 10.5,           # used when auto_calibrate is False or no samples
        "count_only_ac": True,           # wall electricity is consumed only on AC
        "auto_open_on_charge": True,     # auto-open dashboard when charger is plugged in
        "auto_kill_enabled": True,       # auto-kill checked apps after their window closes
        "auto_kill_grace_sec": 5,        # seconds to wait after last window disappears
    },
    "managed_apps": [],                  # lowercase exe names checked for auto-cleanup
    "cleanup_log": [],                   # recent auto/manual cleanup events
    "calibration": {
        "learned_base_w": 10.5,
        "sample_count": 0,
        "recent_samples": [],            # rolling window of up to 120 baseline W samples
        "last_updated": None,
    },
    "totals": {
        "total_ac_wh": 0.0,
        "total_charge_wh": 0.0,
        "total_ac_seconds": 0.0,
        "total_charging_seconds": 0.0,
        "daily": {},                     # "YYYY-MM-DD": {"wh", "charge_wh", "seconds", "charging_seconds"}
    },
    "active_session": {
        "started_at": None,
        "total_seconds": 0.0,
        "ac_seconds": 0.0,
        "charging_seconds": 0.0,
        "ac_full_seconds": 0.0,
        "ac_wh": 0.0,
        "dc_wh": 0.0,
        "charge_wh": 0.0,
        "peak_ac_w": 0.0,
        "ac_samples": 0,
        "ac_w_sum": 0.0,
    },
    "analytics": {
        "hourly": {},                    # "YYYY-MM-DD HH": energy & power breakdown
        "daily_extra": {},               # "YYYY-MM-DD": dc_wh, cpu/gpu/rest sums, samples, peak_w
        "app_usage": {},                 # "YYYY-MM-DD": {exe: {label, open_sec, bg_sec, peak_mb}}
        "app_events": [],                # before/after cleanup impact log (newest first, up to 150)
    },
    "sessions": [],                      # newest first
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_data() -> dict[str, Any]:
    if not DATA_FILE.exists():
        return json.loads(json.dumps(DEFAULT_DATA))
    try:
        raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return json.loads(json.dumps(DEFAULT_DATA))
        return deep_merge(json.loads(json.dumps(DEFAULT_DATA)), raw)
    except Exception:
        return json.loads(json.dumps(DEFAULT_DATA))


_FILE_LOCK = threading.Lock()


def save_data(data: dict[str, Any]) -> None:
    """Thread-safe atomic JSON write with brief retry for Windows Defender/AV file locks."""
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    with _FILE_LOCK:
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DATA_FILE.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
        try:
            tmp.write_text(payload, encoding="utf-8")
            for attempt in range(4):
                try:
                    tmp.replace(DATA_FILE)
                    return
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.08 * (attempt + 1))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Background Telemetry & Session Engine
# ---------------------------------------------------------------------------


class PowerMonitor:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data = load_data()
        self.specs = get_system_specs()
        self.rapl = RaplReader()
        self.gpu = NvidiaGpuReader()
        self.history: collections.deque[dict[str, Any]] = collections.deque(maxlen=HISTORY_LIMIT)

        # Prime psutil CPU%
        psutil.cpu_percent(interval=None)

        # Active tracking session (restored from data.json so progress is never lost)
        self.tracking_paused = False
        act = self.data.get("active_session") or {}
        self.session_started_at = act.get("started_at") or datetime.now().isoformat(timespec="seconds")
        self.session_ac_wh = float(act.get("ac_wh", 0.0))
        self.session_dc_wh = float(act.get("dc_wh", 0.0))
        self.session_charge_wh = float(act.get("charge_wh", 0.0))
        self.session_ac_seconds = float(act.get("ac_seconds", 0.0))
        self.session_charging_seconds = float(act.get("charging_seconds", 0.0))
        self.session_ac_full_seconds = float(act.get("ac_full_seconds", 0.0))
        self.session_total_seconds = float(act.get("total_seconds", 0.0))
        self.session_peak_ac_w = float(act.get("peak_ac_w", 0.0))
        self.session_ac_samples = int(act.get("ac_samples", 0))
        self.session_ac_w_sum = float(act.get("ac_w_sum", 0.0))

        self.latest: dict[str, Any] = {}
        self._stop_event = threading.Event()
        self._last_save = time.monotonic()
        self._last_tick = time.monotonic()
        self._prev_ac_online: bool | None = None
        self._last_auto_open = 0.0
        # Window-closed watcher state: exe_lower -> {"saw_window": bool, "closed_at": float|None, "cooldown_until": float}
        self._app_watch_state: dict[str, dict[str, Any]] = {}
        self._apps_scan_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._apps_scan_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._watcher_thread = threading.Thread(target=self._run_watcher_loop, daemon=True)

    def _sync_active_session_to_data(self) -> None:
        self.data["active_session"] = {
            "started_at": self.session_started_at,
            "total_seconds": round(self.session_total_seconds, 2),
            "ac_seconds": round(self.session_ac_seconds, 2),
            "charging_seconds": round(self.session_charging_seconds, 2),
            "ac_full_seconds": round(self.session_ac_full_seconds, 2),
            "ac_wh": round(self.session_ac_wh, 5),
            "dc_wh": round(self.session_dc_wh, 5),
            "charge_wh": round(self.session_charge_wh, 5),
            "peak_ac_w": round(self.session_peak_ac_w, 2),
            "ac_samples": int(self.session_ac_samples),
            "ac_w_sum": round(self.session_ac_w_sum, 3),
        }

    def start(self) -> None:
        self._thread.start()
        self._watcher_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=2.0)
        self._watcher_thread.join(timeout=2.0)
        with self.lock:
            self._sync_active_session_to_data()
            save_data(self.data)
        self.rapl.close()

    def _run_watcher_loop(self) -> None:
        """Runs the smart window-closed watcher & app runtime tracker independently."""
        last_t = time.monotonic()
        while not self._stop_event.is_set():
            now_m = time.monotonic()
            dt = max(0.5, min(10.0, now_m - last_t))
            last_t = now_m
            try:
                self._watch_managed_apps(now_m)
                self._record_app_runtime(dt)
            except Exception as exc:
                print(f"[Watcher error] {exc}")
            self._stop_event.wait(2.0)

    def _effective_base_w(self) -> tuple[float, str]:
        settings = self.data["settings"]
        cal = self.data["calibration"]
        if settings.get("auto_calibrate", True) and cal.get("sample_count", 0) >= 3:
            return float(cal["learned_base_w"]), "معاير تلقائياً من البطارية"
        if settings.get("auto_calibrate", True):
            return float(settings.get("manual_base_w", 10.5)), "افتراضي (افصل الشاحن لدقيقة للمعايرة التلقائية)"
        return float(settings.get("manual_base_w", 10.5)), "قيمة يدوية"

    def _update_calibration(self, batt_discharge_w: float, cpu_w: float, gpu_w: float) -> None:
        if not self.data["settings"].get("auto_calibrate", True):
            return
        # Only learn when battery is genuinely discharging with plausible readings
        if batt_discharge_w < 5.0 or batt_discharge_w > 120.0:
            return
        rest_w = batt_discharge_w - cpu_w - gpu_w
        if not (3.0 <= rest_w <= 35.0):
            return
        cal = self.data["calibration"]
        samples = cal.get("recent_samples", [])
        samples.append(round(rest_w, 2))
        if len(samples) > 120:
            samples = samples[-120:]
        cal["recent_samples"] = samples
        cal["sample_count"] = len(samples)
        cal["learned_base_w"] = round(float(statistics.median(samples)), 2)
        cal["last_updated"] = datetime.now().isoformat(timespec="seconds")

    def _tick(self) -> None:
        now_mono = time.monotonic()
        dt = max(0.2, min(5.0, now_mono - self._last_tick))
        self._last_tick = now_mono

        batt = read_battery_state()
        rapl = self.rapl.read()
        gpu = self.gpu.read()
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        ram_pct = round(psutil.virtual_memory().percent, 1)

        # CPU power (RAPL measured vs fallback estimate from CPU%)
        if rapl["available"] and rapl["pkg_w"] is not None:
            cpu_w = float(rapl["pkg_w"])
            cpu_source = "RAPL"
        else:
            # Conservative laptop CPU estimate: idle ~3.5W, load up to ~35W
            cpu_w = round(3.5 + (cpu_pct / 100.0) * 32.0, 2)
            cpu_source = "estimated"

        gpu_w = float(gpu["power_w"]) if gpu["available"] else 0.0
        gpu_sleeping = bool(gpu.get("sleeping", False))
        gpu_source = "sleeping" if (gpu["available"] and gpu_sleeping) else ("nvidia-smi" if gpu["available"] else "none")

        with self.lock:
            settings = self.data["settings"]
            eff = max(0.65, min(0.98, float(settings.get("charger_efficiency", 0.86))))
            price = max(0.0, float(settings.get("price_per_kwh", 0.65)))
            currency = str(settings.get("currency", "₪"))

            ac_online = bool(batt["ac_online"])
            should_open_browser = False
            if self._prev_ac_online is False and ac_online:
                if settings.get("auto_open_on_charge", True) and (now_mono - self._last_auto_open) > 60.0:
                    self._last_auto_open = now_mono
                    should_open_browser = True
            self._prev_ac_online = ac_online

            charge_w = float(batt["charge_w"]) if ac_online else 0.0
            discharge_w = float(batt["discharge_w"]) if not ac_online else 0.0

            # Auto-calibrate baseline rest-of-system power when running on battery
            if (not ac_online) and batt["discharging"] and cpu_source == "RAPL":
                self._update_calibration(discharge_w, cpu_w, gpu_w)

            base_w, base_source = self._effective_base_w()

            # Compute DC system draw & Wall AC draw
            if not ac_online and batt["discharging"] and discharge_w > 1.0:
                # Exact battery DC draw!
                system_dc_w = discharge_w
                rest_display_w = max(0.0, system_dc_w - cpu_w - gpu_w)
                total_dc_w = system_dc_w
                wall_ac_w = 0.0
                adapter_loss_w = 0.0
                power_mode = "battery"
            elif ac_online:
                # On charger: CPU (measured) + dGPU (measured) + base/screen (calibrated) + battery charge (measured)
                rest_display_w = base_w
                system_dc_w = cpu_w + gpu_w + base_w
                total_dc_w = system_dc_w + charge_w
                wall_ac_w = total_dc_w / eff
                adapter_loss_w = wall_ac_w - total_dc_w
                power_mode = "charging" if charge_w > 0.5 else "ac_full"
            else:
                # Battery telemetry unavailable fallback
                rest_display_w = base_w
                system_dc_w = cpu_w + gpu_w + base_w
                total_dc_w = system_dc_w
                wall_ac_w = total_dc_w / eff
                adapter_loss_w = wall_ac_w - total_dc_w
                power_mode = "unknown"

            # Accumulate session & persistent totals
            dt_hours = dt / 3600.0
            count_ac = bool(settings.get("count_only_ac", True))
            billable_w = wall_ac_w if ac_online else (0.0 if count_ac else (total_dc_w / eff))
            delta_ac_wh = billable_w * dt_hours
            delta_dc_wh = system_dc_w * dt_hours
            delta_charge_wh = charge_w * dt_hours if ac_online else 0.0

            if not self.tracking_paused:
                self.session_total_seconds += dt
                self.session_dc_wh += delta_dc_wh
                if ac_online:
                    if charge_w > 0.5:
                        self.session_charging_seconds += dt
                        self.session_charge_wh += delta_charge_wh
                    else:
                        self.session_ac_full_seconds += dt
                if billable_w > 0.0:
                    self.session_ac_seconds += dt
                    self.session_ac_wh += delta_ac_wh
                    self.session_ac_samples += 1
                    self.session_ac_w_sum += billable_w
                    if billable_w > self.session_peak_ac_w:
                        self.session_peak_ac_w = billable_w

                    # Update persistent daily & all-time totals
                    today = datetime.now().strftime("%Y-%m-%d")
                    totals = self.data["totals"]
                    totals["total_ac_wh"] = round(float(totals.get("total_ac_wh", 0.0)) + delta_ac_wh, 5)
                    totals["total_charge_wh"] = round(float(totals.get("total_charge_wh", 0.0)) + delta_charge_wh, 5)
                    totals["total_ac_seconds"] = round(float(totals.get("total_ac_seconds", 0.0)) + dt, 2)
                    if ac_online and charge_w > 0.5:
                        totals["total_charging_seconds"] = round(float(totals.get("total_charging_seconds", 0.0)) + dt, 2)
                    daily = totals.setdefault("daily", {})
                    day_entry = daily.setdefault(today, {"wh": 0.0, "charge_wh": 0.0, "seconds": 0.0, "charging_seconds": 0.0})
                    day_entry["wh"] = round(float(day_entry.get("wh", 0.0)) + delta_ac_wh, 5)
                    day_entry["charge_wh"] = round(float(day_entry.get("charge_wh", 0.0)) + delta_charge_wh, 5)
                    day_entry["seconds"] = round(float(day_entry.get("seconds", 0.0)) + dt, 2)
                    if ac_online and charge_w > 0.5:
                        day_entry["charging_seconds"] = round(float(day_entry.get("charging_seconds", 0.0)) + dt, 2)
                    day_entry["cost"] = round((float(day_entry["wh"]) / 1000.0) * price, 6)

            # Record real hourly & daily analytics buckets (both AC and Battery DC!)
            if not self.tracking_paused:
                now_dt = datetime.now()
                hour_key = now_dt.strftime("%Y-%m-%d %H")
                day_key = now_dt.strftime("%Y-%m-%d")
                analytics = self.data.setdefault("analytics", {})
                hourly_map = analytics.setdefault("hourly", {})
                hb = hourly_map.setdefault(hour_key, {
                    "ac_wh": 0.0, "dc_wh": 0.0, "charge_wh": 0.0,
                    "wall_w_sum": 0.0, "dc_w_sum": 0.0,
                    "cpu_w_sum": 0.0, "gpu_w_sum": 0.0, "rest_w_sum": 0.0,
                    "samples": 0, "ac_seconds": 0.0, "charging_seconds": 0.0,
                    "peak_w": 0.0,
                })
                hb["ac_wh"] = round(float(hb.get("ac_wh", 0.0)) + delta_ac_wh, 5)
                hb["dc_wh"] = round(float(hb.get("dc_wh", 0.0)) + delta_dc_wh, 5)
                hb["charge_wh"] = round(float(hb.get("charge_wh", 0.0)) + delta_charge_wh, 5)
                hb["wall_w_sum"] = round(float(hb.get("wall_w_sum", 0.0)) + wall_ac_w, 3)
                hb["dc_w_sum"] = round(float(hb.get("dc_w_sum", 0.0)) + system_dc_w, 3)
                hb["cpu_w_sum"] = round(float(hb.get("cpu_w_sum", 0.0)) + cpu_w, 3)
                hb["gpu_w_sum"] = round(float(hb.get("gpu_w_sum", 0.0)) + gpu_w, 3)
                hb["rest_w_sum"] = round(float(hb.get("rest_w_sum", 0.0)) + rest_display_w, 3)
                hb["samples"] = int(hb.get("samples", 0)) + 1
                if ac_online:
                    hb["ac_seconds"] = round(float(hb.get("ac_seconds", 0.0)) + dt, 2)
                    if charge_w > 0.5:
                        hb["charging_seconds"] = round(float(hb.get("charging_seconds", 0.0)) + dt, 2)
                sample_peak = max(wall_ac_w, system_dc_w)
                if sample_peak > float(hb.get("peak_w", 0.0)):
                    hb["peak_w"] = round(sample_peak, 2)

                # Prune hourly buckets older than 40 days
                if len(hourly_map) > 960:
                    cutoff = (now_dt - timedelta(days=40)).strftime("%Y-%m-%d %H")
                    for old_k in [k for k in list(hourly_map.keys()) if k < cutoff]:
                        hourly_map.pop(old_k, None)

                daily_extra = analytics.setdefault("daily_extra", {})
                de = daily_extra.setdefault(day_key, {
                    "dc_wh": 0.0, "cpu_w_sum": 0.0, "gpu_w_sum": 0.0,
                    "rest_w_sum": 0.0, "dc_w_sum": 0.0, "wall_w_sum": 0.0,
                    "samples": 0, "peak_w": 0.0,
                })
                de["dc_wh"] = round(float(de.get("dc_wh", 0.0)) + delta_dc_wh, 5)
                de["cpu_w_sum"] = round(float(de.get("cpu_w_sum", 0.0)) + cpu_w, 3)
                de["gpu_w_sum"] = round(float(de.get("gpu_w_sum", 0.0)) + gpu_w, 3)
                de["rest_w_sum"] = round(float(de.get("rest_w_sum", 0.0)) + rest_display_w, 3)
                de["dc_w_sum"] = round(float(de.get("dc_w_sum", 0.0)) + system_dc_w, 3)
                de["wall_w_sum"] = round(float(de.get("wall_w_sum", 0.0)) + wall_ac_w, 3)
                de["samples"] = int(de.get("samples", 0)) + 1
                if sample_peak > float(de.get("peak_w", 0.0)):
                    de["peak_w"] = round(sample_peak, 2)

            avg_session_w = (
                self.session_ac_w_sum / self.session_ac_samples
                if self.session_ac_samples > 0
                else (wall_ac_w if ac_online else system_dc_w / eff)
            )
            hourly_cost_now = (wall_ac_w / 1000.0) * price if ac_online else 0.0
            hourly_cost_est = (avg_session_w / 1000.0) * price

            # Always compute live costs directly from Wh * current saved price_per_kwh
            session_cost = (self.session_ac_wh / 1000.0) * price
            today_key = datetime.now().strftime("%Y-%m-%d")
            today_entry = self.data["totals"].get("daily", {}).get(
                today_key, {"wh": 0.0, "charge_wh": 0.0, "seconds": 0.0, "charging_seconds": 0.0}
            )
            today_wh = float(today_entry.get("wh", 0.0))
            today_cost = (today_wh / 1000.0) * price
            all_time_wh = float(self.data["totals"].get("total_ac_wh", 0.0))
            all_time_cost = (all_time_wh / 1000.0) * price

            now_ts = datetime.now().strftime("%H:%M:%S")
            sample_point = {
                "t": now_ts,
                "wall_w": round(wall_ac_w, 2),
                "dc_w": round(system_dc_w, 2),
                "charge_w": round(charge_w, 2),
                "cpu_w": round(cpu_w, 2),
                "gpu_w": round(gpu_w, 2),
            }
            self.history.append(sample_point)

            self.latest = {
                "timestamp": now_ts,
                "power_mode": power_mode,
                "ac_online": ac_online,
                "tracking_paused": self.tracking_paused,
                "power": {
                    "wall_ac_w": round(wall_ac_w, 2),
                    "total_dc_w": round(total_dc_w, 2),
                    "system_dc_w": round(system_dc_w, 2),
                    "cpu_w": round(cpu_w, 2),
                    "cpu_cores_w": rapl.get("cores_w"),
                    "cpu_igpu_w": rapl.get("igpu_w"),
                    "cpu_source": cpu_source,
                    "gpu_w": round(gpu_w, 2),
                    "gpu_util_pct": gpu.get("util_pct", 0.0),
                    "gpu_source": gpu_source,
                    "gpu_name": gpu.get("name"),
                    "charge_w": round(charge_w, 2),
                    "discharge_w": round(discharge_w, 2),
                    "rest_w": round(rest_display_w, 2),
                    "base_source": base_source,
                    "adapter_loss_w": round(adapter_loss_w, 2),
                    "efficiency_pct": round(eff * 100.0, 1),
                },
                "system": {
                    "cpu_pct": cpu_pct,
                    "ram_pct": ram_pct,
                    "battery": batt,
                    "specs": self.specs,
                },
                "cost": {
                    "currency": currency,
                    "currency_name": settings.get("currency_name", "شيكل"),
                    "price_per_kwh": price,
                    "hourly_now": round(hourly_cost_now, 4),
                    "hourly_avg": round(hourly_cost_est, 4),
                    "daily_8h_est": round(hourly_cost_est * 8, 3),
                    "monthly_8h_est": round(hourly_cost_est * 8 * 30, 2),
                },
                "session": {
                    "started_at": self.session_started_at,
                    "total_seconds": round(self.session_total_seconds, 1),
                    "ac_seconds": round(self.session_ac_seconds, 1),
                    "charging_seconds": round(self.session_charging_seconds, 1),
                    "ac_full_seconds": round(self.session_ac_full_seconds, 1),
                    "ac_wh": round(self.session_ac_wh, 4),
                    "ac_kwh": round(self.session_ac_wh / 1000.0, 6),
                    "charge_wh": round(self.session_charge_wh, 4),
                    "dc_wh": round(self.session_dc_wh, 4),
                    "avg_ac_w": round(avg_session_w if self.session_ac_samples > 0 else 0.0, 2),
                    "peak_ac_w": round(self.session_peak_ac_w, 2),
                    "cost": round(session_cost, 5),
                },
                "totals": {
                    "today_wh": round(today_wh, 4),
                    "today_kwh": round(today_wh / 1000.0, 6),
                    "today_charge_wh": round(float(today_entry.get("charge_wh", 0.0)), 4),
                    "today_seconds": round(float(today_entry.get("seconds", 0.0)), 1),
                    "today_charging_seconds": round(float(today_entry.get("charging_seconds", 0.0)), 1),
                    "today_cost": round(today_cost, 5),
                    "all_time_wh": round(all_time_wh, 4),
                    "all_time_kwh": round(all_time_wh / 1000.0, 6),
                    "all_time_charge_wh": round(float(self.data["totals"].get("total_charge_wh", 0.0)), 4),
                    "all_time_seconds": round(float(self.data["totals"].get("total_ac_seconds", 0.0)), 1),
                    "all_time_charging_seconds": round(float(self.data["totals"].get("total_charging_seconds", 0.0)), 1),
                    "all_time_cost": round(all_time_cost, 4),
                },
                "calibration": {
                    "auto_calibrate": bool(settings.get("auto_calibrate", True)),
                    "manual_base_w": float(settings.get("manual_base_w", 10.5)),
                    "learned_base_w": float(self.data["calibration"].get("learned_base_w", 10.5)),
                    "sample_count": int(self.data["calibration"].get("sample_count", 0)),
                    "last_updated": self.data["calibration"].get("last_updated"),
                },
                "settings": dict(settings),
            }

            if now_mono - self._last_save >= 10.0:
                self._sync_active_session_to_data()
                save_data(self.data)
                self._last_save = now_mono

        if should_open_browser:
            threading.Thread(target=_open_browser_later, args=(f"http://{HOST}:{PORT}",), daemon=True).start()

    def _record_cleanup(self, result: dict[str, Any], reason: str, before_snap: dict[str, Any] | None = None) -> None:
        if result.get("killed", 0) <= 0:
            return
        now_dt = datetime.now()
        event_id = int(time.time() * 1000)
        b_power = float(before_snap.get("dc_w", 0.0)) if before_snap else 0.0
        b_ram = float(before_snap.get("ram_pct", 0.0)) if before_snap else 0.0
        b_cpu = float(before_snap.get("cpu_pct", 0.0)) if before_snap else 0.0
        if before_snap is None:
            with self.lock:
                b_power = float(self.latest.get("power", {}).get("system_dc_w", 0.0))
                b_ram = float(self.latest.get("system", {}).get("ram_pct", 0.0))
                b_cpu = float(self.latest.get("system", {}).get("cpu_pct", 0.0))

        entry = {
            "id": event_id,
            "time": now_dt.strftime("%H:%M:%S"),
            "date": now_dt.strftime("%Y-%m-%d"),
            "hour": now_dt.strftime("%Y-%m-%d %H"),
            "exe": result["exe"],
            "label": result.get("label", result["exe"]),
            "killed": int(result["killed"]),
            "freed_mb": float(result["freed_mb"]),
            "reason": reason,
            "power_before_w": round(b_power, 2),
            "power_after_w": None,
            "saved_w": None,
            "ram_before_pct": round(b_ram, 1),
            "ram_after_pct": None,
            "cpu_before_pct": round(b_cpu, 1),
            "cpu_after_pct": None,
        }
        with self.lock:
            log = self.data.setdefault("cleanup_log", [])
            log.insert(0, entry)
            self.data["cleanup_log"] = log[:25]
            events = self.data.setdefault("analytics", {}).setdefault("app_events", [])
            events.insert(0, dict(entry))
            self.data["analytics"]["app_events"] = events[:150]
            save_data(self.data)

        # Measure real AFTER snapshot 3 seconds later so we capture exact saved W / RAM / CPU!
        def _measure_after() -> None:
            time.sleep(3.2)
            with self.lock:
                a_power = float(self.latest.get("power", {}).get("system_dc_w", 0.0))
                a_ram = float(self.latest.get("system", {}).get("ram_pct", 0.0))
                a_cpu = float(self.latest.get("system", {}).get("cpu_pct", 0.0))
                for ev in self.data.get("analytics", {}).get("app_events", []):
                    if ev.get("id") == event_id:
                        ev["power_after_w"] = round(a_power, 2)
                        ev["saved_w"] = round(b_power - a_power, 2)
                        ev["ram_after_pct"] = round(a_ram, 1)
                        ev["cpu_after_pct"] = round(a_cpu, 1)
                        break
                save_data(self.data)

        threading.Thread(target=_measure_after, daemon=True).start()

    def _record_app_runtime(self, dt: float) -> None:
        """Tracks real open vs background seconds for user apps (runs every ~2s in watcher)."""
        try:
            with self.lock:
                managed_set = set(str(x).lower() for x in self.data.get("managed_apps", []))
            with self._apps_scan_lock:
                cached_t, cached_list = self._apps_scan_cache
                now_m = time.monotonic()
                if (now_m - cached_t) >= 4.0 or not cached_list:
                    cached_list = scan_user_apps(managed_set)
                    self._apps_scan_cache = (now_m, cached_list)
                snap = [dict(a) for a in cached_list if not a.get("protected")]

            today = datetime.now().strftime("%Y-%m-%d")
            with self.lock:
                usage_root = self.data.setdefault("analytics", {}).setdefault("app_usage", {})
                day_map = usage_root.setdefault(today, {})
                for a in snap:
                    exe = a["exe"]
                    rec = day_map.setdefault(exe, {
                        "label": a.get("label", exe),
                        "open_sec": 0.0,
                        "bg_sec": 0.0,
                        "peak_mb": 0.0,
                    })
                    if a.get("has_window"):
                        rec["open_sec"] = round(float(rec.get("open_sec", 0.0)) + dt, 1)
                    else:
                        rec["bg_sec"] = round(float(rec.get("bg_sec", 0.0)) + dt, 1)
                    rm = float(a.get("ram_mb", 0.0))
                    if rm > float(rec.get("peak_mb", 0.0)):
                        rec["peak_mb"] = round(rm, 1)
                # Keep last 35 days only
                if len(usage_root) > 35:
                    cutoff = (datetime.now() - timedelta(days=35)).strftime("%Y-%m-%d")
                    for old_d in [k for k in list(usage_root.keys()) if k < cutoff]:
                        usage_root.pop(old_d, None)
        except Exception:
            pass

    def get_analytics(self, range_name: str = "daily") -> dict[str, Any]:
        rng = range_name if range_name in ("daily", "weekly", "monthly") else "daily"
        now_dt = datetime.now()
        today_str = now_dt.strftime("%Y-%m-%d")

        with self.lock:
            settings = dict(self.data.get("settings", {}))
            price = float(settings.get("price_per_kwh", 0.65))
            currency = str(settings.get("currency", "₪"))
            daily_totals = self.data.get("totals", {}).get("daily", {})
            analytics = self.data.get("analytics", {})
            hourly_map = analytics.get("hourly", {})
            daily_extra = analytics.get("daily_extra", {})
            app_usage = analytics.get("app_usage", {})
            app_events = list(analytics.get("app_events", []))
            legacy_log = list(self.data.get("cleanup_log", []))

        # Merge legacy cleanup_log entries that predate app_events so nothing disappears!
        if legacy_log:
            seen_keys = {(e.get("date"), e.get("time"), e.get("exe")) for e in app_events}
            for item in legacy_log:
                tm = str(item.get("time", "00:00:00"))
                dt_str = str(item.get("date", today_str))
                exe_k = str(item.get("exe", ""))
                if (dt_str, tm, exe_k) in seen_keys:
                    continue
                seen_keys.add((dt_str, tm, exe_k))
                hr = f"{dt_str} {tm[:2]}"
                app_events.append({
                    "id": 0,
                    "time": tm,
                    "date": dt_str,
                    "hour": hr,
                    "exe": exe_k,
                    "label": item.get("label", exe_k),
                    "killed": int(item.get("killed", 0)),
                    "freed_mb": float(item.get("freed_mb", 0.0)),
                    "reason": item.get("reason", ""),
                    "power_before_w": item.get("power_before_w"),
                    "power_after_w": item.get("power_after_w"),
                    "saved_w": item.get("saved_w"),
                    "ram_before_pct": item.get("ram_before_pct"),
                    "ram_after_pct": item.get("ram_after_pct"),
                    "cpu_before_pct": item.get("cpu_before_pct"),
                    "cpu_after_pct": item.get("cpu_after_pct"),
                })
            app_events.sort(key=lambda e: (e.get("date", ""), e.get("time", "")), reverse=True)

        # Build time buckets
        energy_series: list[dict[str, Any]] = []
        app_series: list[dict[str, Any]] = []
        valid_dates: set[str] = set()

        if rng == "daily":
            keys = [f"{today_str} {h:02d}" for h in range(24)]
            valid_dates.add(today_str)
            for k in keys:
                h_lbl = f"{k[-2:]}:00"
                hb = hourly_map.get(k, {})
                samples = int(hb.get("samples", 0))
                ac_wh = float(hb.get("ac_wh", 0.0))
                dc_wh = float(hb.get("dc_wh", 0.0))
                chg_wh = float(hb.get("charge_wh", 0.0))
                avg_dc = (float(hb.get("dc_w_sum", 0.0)) / samples) if samples else 0.0
                avg_wall = (float(hb.get("wall_w_sum", 0.0)) / samples) if samples else 0.0
                avg_cpu = (float(hb.get("cpu_w_sum", 0.0)) / samples) if samples else 0.0
                avg_gpu = (float(hb.get("gpu_w_sum", 0.0)) / samples) if samples else 0.0
                avg_rest = (float(hb.get("rest_w_sum", 0.0)) / samples) if samples else 0.0
                energy_series.append({
                    "key": k,
                    "label": h_lbl,
                    "ac_wh": round(ac_wh, 3),
                    "dc_wh": round(dc_wh, 3),
                    "charge_wh": round(chg_wh, 3),
                    "avg_wall_w": round(avg_wall, 1),
                    "avg_dc_w": round(avg_dc, 1),
                    "avg_cpu_w": round(avg_cpu, 1),
                    "avg_gpu_w": round(avg_gpu, 1),
                    "avg_rest_w": round(avg_rest, 1),
                    "peak_w": round(float(hb.get("peak_w", 0.0)), 1),
                    "ac_minutes": round(float(hb.get("ac_seconds", 0.0)) / 60.0, 1),
                    "charging_minutes": round(float(hb.get("charging_seconds", 0.0)) / 60.0, 1),
                    "cost": round((ac_wh / 1000.0) * price, 4),
                    "has_data": samples > 0 or ac_wh > 0 or dc_wh > 0,
                })
                evs = [e for e in app_events if e.get("hour") == k]
                saved_vals = [float(e["saved_w"]) for e in evs if e.get("saved_w") is not None]
                app_series.append({
                    "key": k,
                    "label": h_lbl,
                    "cleanups": len(evs),
                    "procs_killed": sum(int(e.get("killed", 0)) for e in evs),
                    "freed_mb": round(sum(float(e.get("freed_mb", 0.0)) for e in evs), 1),
                    "saved_w": round(sum(saved_vals), 1) if saved_vals else 0.0,
                })
        else:
            days_back = 7 if rng == "weekly" else 30
            day_keys = [(now_dt - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days_back - 1, -1, -1)]
            valid_dates.update(day_keys)
            for dk in day_keys:
                short_lbl = dk[5:]  # MM-DD
                dt_info = daily_totals.get(dk, {})
                de = daily_extra.get(dk, {})
                samples = int(de.get("samples", 0))
                ac_wh = float(dt_info.get("wh", 0.0))
                chg_wh = float(dt_info.get("charge_wh", 0.0))
                dc_wh = float(de.get("dc_wh", 0.0))
                avg_dc = (float(de.get("dc_w_sum", 0.0)) / samples) if samples else 0.0
                avg_wall = (float(de.get("wall_w_sum", 0.0)) / samples) if samples else (
                    (ac_wh / (float(dt_info.get("seconds", 0.0)) / 3600.0)) if float(dt_info.get("seconds", 0.0)) > 60 else 0.0
                )
                avg_cpu = (float(de.get("cpu_w_sum", 0.0)) / samples) if samples else 0.0
                avg_gpu = (float(de.get("gpu_w_sum", 0.0)) / samples) if samples else 0.0
                avg_rest = (float(de.get("rest_w_sum", 0.0)) / samples) if samples else 0.0
                energy_series.append({
                    "key": dk,
                    "label": short_lbl,
                    "ac_wh": round(ac_wh, 3),
                    "dc_wh": round(dc_wh, 3),
                    "charge_wh": round(chg_wh, 3),
                    "avg_wall_w": round(avg_wall, 1),
                    "avg_dc_w": round(avg_dc, 1),
                    "avg_cpu_w": round(avg_cpu, 1),
                    "avg_gpu_w": round(avg_gpu, 1),
                    "avg_rest_w": round(avg_rest, 1),
                    "peak_w": round(float(de.get("peak_w", 0.0)), 1),
                    "ac_minutes": round(float(dt_info.get("seconds", 0.0)) / 60.0, 1),
                    "charging_minutes": round(float(dt_info.get("charging_seconds", 0.0)) / 60.0, 1),
                    "cost": round((ac_wh / 1000.0) * price, 4),
                    "has_data": samples > 0 or ac_wh > 0 or dc_wh > 0,
                })
                evs = [e for e in app_events if e.get("date") == dk]
                saved_vals = [float(e["saved_w"]) for e in evs if e.get("saved_w") is not None]
                app_series.append({
                    "key": dk,
                    "label": short_lbl,
                    "cleanups": len(evs),
                    "procs_killed": sum(int(e.get("killed", 0)) for e in evs),
                    "freed_mb": round(sum(float(e.get("freed_mb", 0.0)) for e in evs), 1),
                    "saved_w": round(sum(saved_vals), 1) if saved_vals else 0.0,
                })

        # Energy summary
        tot_ac_wh = sum(b["ac_wh"] for b in energy_series)
        tot_dc_wh = sum(b["dc_wh"] for b in energy_series)
        tot_chg_wh = sum(b["charge_wh"] for b in energy_series)
        tot_ac_min = sum(b["ac_minutes"] for b in energy_series)
        tot_chg_min = sum(b["charging_minutes"] for b in energy_series)

        # In daily view, reconcile with totals.daily[today] so earlier usage from today
        # (recorded before hourly bucketing started) is never shown as 0.00!
        if rng == "daily":
            td = daily_totals.get(today_str, {})
            td_ac_wh = float(td.get("wh", 0.0))
            td_chg_wh = float(td.get("charge_wh", 0.0))
            td_ac_min = float(td.get("seconds", 0.0)) / 60.0
            td_chg_min = float(td.get("charging_seconds", 0.0)) / 60.0
            if td_ac_wh > tot_ac_wh:
                tot_ac_wh = td_ac_wh
            if td_chg_wh > tot_chg_wh:
                tot_chg_wh = td_chg_wh
            if td_ac_min > tot_ac_min:
                tot_ac_min = td_ac_min
            if td_chg_min > tot_chg_min:
                tot_chg_min = td_chg_min
        active_buckets = [b for b in energy_series if b["has_data"]]
        avg_w_all = (
            sum(max(b["avg_wall_w"], b["avg_dc_w"]) for b in active_buckets) / len(active_buckets)
            if active_buckets else 0.0
        )
        peak_w_all = max((b["peak_w"] for b in energy_series), default=0.0)

        cpu_sum = sum(b["avg_cpu_w"] for b in active_buckets)
        gpu_sum = sum(b["avg_gpu_w"] for b in active_buckets)
        rest_sum = sum(b["avg_rest_w"] for b in active_buckets)
        comp_tot = cpu_sum + gpu_sum + rest_sum
        cpu_pct = round((cpu_sum / comp_tot) * 100.0, 1) if comp_tot > 0 else 0.0
        gpu_pct = round((gpu_sum / comp_tot) * 100.0, 1) if comp_tot > 0 else 0.0
        rest_pct = round(max(0.0, 100.0 - cpu_pct - gpu_pct), 1) if comp_tot > 0 else 0.0

        # Apps summary & rankings
        range_events = [e for e in app_events if e.get("date") in valid_dates]
        by_app: dict[str, dict[str, Any]] = {}
        for ev in range_events:
            exe = ev.get("exe", "unknown")
            rec = by_app.setdefault(exe, {
                "exe": exe,
                "label": ev.get("label", exe),
                "cleanups": 0,
                "procs_killed": 0,
                "freed_mb": 0.0,
                "saved_w_vals": [],
            })
            rec["cleanups"] += 1
            rec["procs_killed"] += int(ev.get("killed", 0))
            rec["freed_mb"] += float(ev.get("freed_mb", 0.0))
            if ev.get("saved_w") is not None:
                rec["saved_w_vals"].append(float(ev["saved_w"]))

        top_cleaned = []
        for rec in by_app.values():
            sv = rec["saved_w_vals"]
            top_cleaned.append({
                "exe": rec["exe"],
                "label": rec["label"],
                "cleanups": rec["cleanups"],
                "procs_killed": rec["procs_killed"],
                "freed_mb": round(rec["freed_mb"], 1),
                "avg_saved_w": round(sum(sv) / len(sv), 2) if sv else None,
            })
        top_cleaned.sort(key=lambda x: -x["freed_mb"])

        # Runtime breakdown (open vs background)
        runtime_agg: dict[str, dict[str, Any]] = {}
        for dk in valid_dates:
            day_map = app_usage.get(dk, {})
            for exe, info in day_map.items():
                r = runtime_agg.setdefault(exe, {
                    "exe": exe,
                    "label": info.get("label", exe),
                    "open_sec": 0.0,
                    "bg_sec": 0.0,
                    "peak_mb": 0.0,
                })
                r["open_sec"] += float(info.get("open_sec", 0.0))
                r["bg_sec"] += float(info.get("bg_sec", 0.0))
                r["peak_mb"] = max(r["peak_mb"], float(info.get("peak_mb", 0.0)))

        runtime_list = []
        for r in runtime_agg.values():
            tot_s = r["open_sec"] + r["bg_sec"]
            if tot_s <= 0:
                continue
            runtime_list.append({
                "exe": r["exe"],
                "label": r["label"],
                "open_min": round(r["open_sec"] / 60.0, 1),
                "bg_min": round(r["bg_sec"] / 60.0, 1),
                "total_min": round(tot_s / 60.0, 1),
                "bg_share_pct": round((r["bg_sec"] / tot_s) * 100.0, 1),
                "peak_mb": round(r["peak_mb"], 1),
            })
        runtime_list.sort(key=lambda x: (-x["total_min"], -x["peak_mb"]))

        measured_saved = [float(e["saved_w"]) for e in range_events if e.get("saved_w") is not None]
        avg_saved_w = round(sum(measured_saved) / len(measured_saved), 2) if measured_saved else None

        return {
            "range": rng,
            "currency": currency,
            "price_per_kwh": price,
            "energy": {
                "series": energy_series,
                "summary": {
                    "total_ac_wh": round(tot_ac_wh, 2),
                    "total_ac_kwh": round(tot_ac_wh / 1000.0, 5),
                    "total_dc_wh": round(tot_dc_wh, 2),
                    "total_charge_wh": round(tot_chg_wh, 2),
                    "total_cost": round((tot_ac_wh / 1000.0) * price, 3),
                    "avg_w": round(avg_w_all, 1),
                    "peak_w": round(peak_w_all, 1),
                    "ac_minutes": round(tot_ac_min, 1),
                    "charging_minutes": round(tot_chg_min, 1),
                    "cpu_share_pct": cpu_pct,
                    "gpu_share_pct": gpu_pct,
                    "rest_share_pct": rest_pct,
                    "avg_cpu_w": round(cpu_sum / len(active_buckets), 1) if active_buckets else 0.0,
                    "avg_gpu_w": round(gpu_sum / len(active_buckets), 1) if active_buckets else 0.0,
                    "avg_rest_w": round(rest_sum / len(active_buckets), 1) if active_buckets else 0.0,
                },
            },
            "apps": {
                "series": app_series,
                "summary": {
                    "total_cleanups": len(range_events),
                    "total_procs_killed": sum(int(e.get("killed", 0)) for e in range_events),
                    "total_freed_mb": round(sum(float(e.get("freed_mb", 0.0)) for e in range_events), 1),
                    "avg_saved_w": avg_saved_w,
                    "top_app_label": top_cleaned[0]["label"] if top_cleaned else "—",
                    "top_app_mb": top_cleaned[0]["freed_mb"] if top_cleaned else 0.0,
                },
                "top_cleaned": top_cleaned[:12],
                "runtime_breakdown": runtime_list[:15],
                "impact_events": range_events[:30],
            },
        }

    def _watch_managed_apps(self, now_mono: float) -> None:
        with self.lock:
            settings = self.data["settings"]
            enabled = bool(settings.get("auto_kill_enabled", True))
            grace = max(2.0, min(60.0, float(settings.get("auto_kill_grace_sec", 5))))
            managed = [str(x).lower() for x in self.data.get("managed_apps", []) if not _is_protected_exe(str(x).lower())]

        if not enabled or not managed:
            self._app_watch_state.clear()
            return

        # Prune removed apps from watch state
        managed_set = set(managed)
        for stale in list(self._app_watch_state.keys()):
            if stale not in managed_set:
                self._app_watch_state.pop(stale, None)

        win_pids = get_visible_window_pids()
        # Map running PIDs for managed apps only
        running_by_exe: dict[str, dict[str, Any]] = {}
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pid = int(proc.info["pid"])
                name = (proc.info.get("name") or "").strip().lower()
                if name in managed_set:
                    info = running_by_exe.setdefault(name, {"count": 0, "has_window": False})
                    info["count"] += 1
                    if pid in win_pids:
                        info["has_window"] = True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        for exe in managed:
            live = running_by_exe.get(exe)
            st = self._app_watch_state.setdefault(exe, {"saw_window": False, "closed_at": None, "cooldown_until": 0.0})
            if not live:
                # App is completely closed already; reset state for next launch
                st["saw_window"] = False
                st["closed_at"] = None
                st["cooldown_until"] = 0.0
                continue

            if live["has_window"]:
                # Active visible or minimized window -> user is still using it
                st["saw_window"] = True
                st["closed_at"] = None
                st["cooldown_until"] = 0.0
            else:
                if now_mono < float(st.get("cooldown_until", 0.0)):
                    continue
                # No visible window (either just closed OR already sitting idle in background!)
                wait_sec = grace if st.get("saw_window") else max(grace, 5.0)
                if st["closed_at"] is None:
                    st["closed_at"] = now_mono
                elif (now_mono - st["closed_at"]) >= wait_sec:
                    res = kill_app_by_exe(exe)
                    if res.get("killed", 0) > 0:
                        self._record_cleanup(res, "تلقائي (في الخلفية بدون نافذة)")
                        st["saw_window"] = False
                        st["closed_at"] = None
                        self._apps_scan_cache = (0.0, [])
                    elif res.get("denied", 0) > 0:
                        # Avoid hammering protected/admin-owned processes every second
                        st["cooldown_until"] = now_mono + 60.0
                        st["closed_at"] = None

    def get_apps_snapshot(self) -> dict[str, Any]:
        with self.lock:
            managed_list = [str(x).lower() for x in self.data.get("managed_apps", []) if not _is_protected_exe(str(x).lower())]
            managed_set = set(managed_list)
            auto_kill_enabled = bool(self.data["settings"].get("auto_kill_enabled", True))
            grace = max(2.0, min(60.0, float(self.data["settings"].get("auto_kill_grace_sec", 5))))
            cleanup_log = list(self.data.get("cleanup_log", [])[:10])
            watch_copy = {k: dict(v) for k, v in self._app_watch_state.items()}

        now_mono = time.monotonic()
        with self._apps_scan_lock:
            cached_t, cached_list = self._apps_scan_cache
            if (now_mono - cached_t) >= 2.0 or not cached_list:
                cached_list = scan_user_apps(managed_set)
                self._apps_scan_cache = (now_mono, cached_list)
            else:
                # Re-sync managed flag instantly even on cached reads
                for item in cached_list:
                    item["managed"] = item["exe"] in managed_set
            apps = [dict(a) for a in cached_list]
        running_exes = set()
        for a in apps:
            exe = a["exe"]
            running_exes.add(exe)
            st = watch_copy.get(exe, {})
            if a.get("protected"):
                a["status"] = "system"
                a["countdown_sec"] = None
            elif a["managed"] and auto_kill_enabled and (not a["has_window"]) and st.get("closed_at") is not None:
                wait_sec = grace if st.get("saw_window") else max(grace, 5.0)
                rem = max(0, int(round(wait_sec - (now_mono - st["closed_at"]))))
                a["status"] = "closing"
                a["countdown_sec"] = rem
            elif a["has_window"]:
                a["status"] = "open"
                a["countdown_sec"] = None
            else:
                a["status"] = "background"
                a["countdown_sec"] = None

        # Also include checked apps that are currently not running so user can uncheck them anytime
        for exe in sorted(managed_set):
            if exe not in running_exes:
                apps.append({
                    "exe": exe,
                    "label": _display_app_name(exe),
                    "pids": [],
                    "count": 0,
                    "ram_mb": 0.0,
                    "cpu_pct": 0.0,
                    "has_window": False,
                    "managed": True,
                    "status": "stopped",
                    "countdown_sec": None,
                })

        return {
            "apps": apps,
            "managed_apps": managed_list,
            "auto_kill_enabled": auto_kill_enabled,
            "auto_kill_grace_sec": int(grace),
            "cleanup_log": cleanup_log,
        }

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                self._tick()
            except Exception as exc:
                # Never crash background thread
                print(f"[Telemetry error] {exc}")
            elapsed = time.monotonic() - t0
            wait_s = max(0.15, SAMPLE_INTERVAL - elapsed)
            self._stop_event.wait(wait_s)

    def get_snapshot(self, include_history: bool = False) -> dict[str, Any]:
        with self.lock:
            snap = dict(self.latest)
            if include_history:
                snap["history"] = list(self.history)
            return snap

    def save_and_reset_session(self, save_current: bool = True, note: str = "") -> dict[str, Any] | None:
        with self.lock:
            saved = None
            if save_current and self.session_ac_wh >= 0.005:
                settings = self.data["settings"]
                avg_w = (
                    self.session_ac_w_sum / self.session_ac_samples
                    if self.session_ac_samples > 0
                    else 0.0
                )
                price = float(settings.get("price_per_kwh", 0.65))
                saved = {
                    "id": int(time.time() * 1000),
                    "started_at": self.session_started_at,
                    "ended_at": datetime.now().isoformat(timespec="seconds"),
                    "ac_seconds": round(self.session_ac_seconds, 1),
                    "charging_seconds": round(self.session_charging_seconds, 1),
                    "ac_wh": round(self.session_ac_wh, 4),
                    "ac_kwh": round(self.session_ac_wh / 1000.0, 6),
                    "charge_wh": round(self.session_charge_wh, 4),
                    "avg_ac_w": round(avg_w, 2),
                    "peak_ac_w": round(self.session_peak_ac_w, 2),
                    "price_per_kwh": price,
                    "currency": settings.get("currency", "₪"),
                    "cost": round((self.session_ac_wh / 1000.0) * price, 5),
                    "note": (note or "").strip()[:80],
                }
                self.data["sessions"].insert(0, saved)
                self.data["sessions"] = self.data["sessions"][:200]

            self.session_started_at = datetime.now().isoformat(timespec="seconds")
            self.session_ac_wh = 0.0
            self.session_dc_wh = 0.0
            self.session_charge_wh = 0.0
            self.session_ac_seconds = 0.0
            self.session_charging_seconds = 0.0
            self.session_ac_full_seconds = 0.0
            self.session_total_seconds = 0.0
            self.session_peak_ac_w = 0.0
            self.session_ac_samples = 0
            self.session_ac_w_sum = 0.0
            self._sync_active_session_to_data()
            save_data(self.data)
            return saved

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            s = self.data["settings"]
            if "price_per_kwh" in payload:
                val = float(payload["price_per_kwh"])
                s["price_per_kwh"] = max(0.0, min(1000.0, round(val, 4)))
            if "currency" in payload and str(payload["currency"]).strip():
                s["currency"] = str(payload["currency"]).strip()[:8]
            if "currency_name" in payload:
                s["currency_name"] = str(payload["currency_name"]).strip()[:20]
            if "charger_efficiency" in payload:
                eff = float(payload["charger_efficiency"])
                if eff > 1.0:
                    eff = eff / 100.0
                s["charger_efficiency"] = max(0.65, min(0.98, round(eff, 3)))
            if "manual_base_w" in payload:
                bw = float(payload["manual_base_w"])
                s["manual_base_w"] = max(2.0, min(50.0, round(bw, 2)))
            if "auto_calibrate" in payload:
                s["auto_calibrate"] = bool(payload["auto_calibrate"])
            if "count_only_ac" in payload:
                s["count_only_ac"] = bool(payload["count_only_ac"])
            if "auto_open_on_charge" in payload:
                s["auto_open_on_charge"] = bool(payload["auto_open_on_charge"])
            if "auto_kill_enabled" in payload:
                s["auto_kill_enabled"] = bool(payload["auto_kill_enabled"])
            if "auto_kill_grace_sec" in payload:
                s["auto_kill_grace_sec"] = max(2, min(60, int(float(payload["auto_kill_grace_sec"]))))
            # Recalculate today's stored cost and live snapshot immediately when price/currency changes
            new_price = float(s.get("price_per_kwh", 0.65))
            new_cur = str(s.get("currency", "₪"))
            today_key = datetime.now().strftime("%Y-%m-%d")
            day_entry = self.data["totals"].get("daily", {}).get(today_key)
            if isinstance(day_entry, dict):
                day_entry["cost"] = round((float(day_entry.get("wh", 0.0)) / 1000.0) * new_price, 6)

            if self.latest:
                sess = self.latest.get("session", {})
                tot = self.latest.get("totals", {})
                cost_obj = self.latest.get("cost", {})
                avg_w = float(sess.get("avg_ac_w", 0.0)) or float(self.latest.get("power", {}).get("wall_ac_w", 0.0))
                wall_w = float(self.latest.get("power", {}).get("wall_ac_w", 0.0))
                ac_on = bool(self.latest.get("ac_online", False))
                sess["cost"] = round((self.session_ac_wh / 1000.0) * new_price, 5)
                tot["today_cost"] = round((float(tot.get("today_wh", 0.0)) / 1000.0) * new_price, 5)
                tot["all_time_cost"] = round((float(self.data["totals"].get("total_ac_wh", 0.0)) / 1000.0) * new_price, 4)
                cost_obj["price_per_kwh"] = new_price
                cost_obj["currency"] = new_cur
                cost_obj["currency_name"] = s.get("currency_name", "شيكل")
                cost_obj["hourly_now"] = round((wall_w / 1000.0) * new_price if ac_on else 0.0, 4)
                cost_obj["hourly_avg"] = round((avg_w / 1000.0) * new_price, 4)
                cost_obj["daily_8h_est"] = round(cost_obj["hourly_avg"] * 8, 3)
                cost_obj["monthly_8h_est"] = round(cost_obj["hourly_avg"] * 8 * 30, 2)
                self.latest["settings"] = dict(s)

            save_data(self.data)
            return dict(s)


# ---------------------------------------------------------------------------
# Flask App
# ---------------------------------------------------------------------------

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
monitor = PowerMonitor()


@app.route("/")
def index() -> str:
    return render_template("index.html")


@app.route("/apps")
def apps_page() -> str:
    return render_template("apps.html")


@app.route("/analytics")
def analytics_page() -> str:
    return render_template("analytics.html")


@app.route("/api/analytics", methods=["GET"])
def api_analytics() -> Response:
    rng = request.args.get("range", "daily").strip().lower()
    return jsonify(monitor.get_analytics(rng))


@app.route("/api/live")
def api_live() -> Response:
    include_history = request.args.get("history", "0") == "1"
    return jsonify(monitor.get_snapshot(include_history=include_history))


@app.route("/api/history")
def api_history() -> Response:
    with monitor.lock:
        return jsonify({"points": list(monitor.history)})


@app.route("/api/sessions", methods=["GET"])
def api_sessions_get() -> Response:
    with monitor.lock:
        return jsonify({"sessions": list(monitor.data.get("sessions", []))})


@app.route("/api/daily", methods=["GET"])
def api_daily_get() -> Response:
    with monitor.lock:
        settings = monitor.data.get("settings", {})
        price = float(settings.get("price_per_kwh", 0.65))
        currency = str(settings.get("currency", "₪"))
        daily = monitor.data.get("totals", {}).get("daily", {})
        rows = []
        for day, info in sorted(daily.items(), reverse=True):
            wh = float(info.get("wh", 0.0))
            kwh = wh / 1000.0
            rows.append({
                "date": day,
                "wh": round(wh, 3),
                "kwh": round(kwh, 6),
                "charge_wh": round(float(info.get("charge_wh", 0.0)), 3),
                "seconds": round(float(info.get("seconds", 0.0)), 1),
                "charging_seconds": round(float(info.get("charging_seconds", 0.0)), 1),
                "cost": round(kwh * price, 4),
                "currency": currency,
            })
        return jsonify({"days": rows, "currency": currency, "price_per_kwh": price})


@app.route("/api/sessions/save", methods=["POST"])
def api_sessions_save() -> Response:
    body = request.get_json(silent=True) or {}
    saved = monitor.save_and_reset_session(
        save_current=bool(body.get("save", True)),
        note=str(body.get("note", "")),
    )
    return jsonify({"ok": True, "saved": saved})


@app.route("/api/sessions/<int:session_id>", methods=["DELETE"])
def api_sessions_delete(session_id: int) -> Response:
    with monitor.lock:
        before = len(monitor.data.get("sessions", []))
        monitor.data["sessions"] = [
            s for s in monitor.data.get("sessions", []) if int(s.get("id", -1)) != session_id
        ]
        after = len(monitor.data["sessions"])
        save_data(monitor.data)
    return jsonify({"ok": True, "deleted": before - after})


@app.route("/api/tracking/toggle", methods=["POST"])
def api_tracking_toggle() -> Response:
    body = request.get_json(silent=True) or {}
    with monitor.lock:
        if "paused" in body:
            monitor.tracking_paused = bool(body["paused"])
        else:
            monitor.tracking_paused = not monitor.tracking_paused
        paused = monitor.tracking_paused
    return jsonify({"ok": True, "paused": paused})


@app.route("/api/settings", methods=["POST"])
def api_settings() -> Response:
    body = request.get_json(silent=True) or {}
    try:
        updated = monitor.update_settings(body)
        return jsonify({"ok": True, "settings": updated})
    except (TypeError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/calibration/reset", methods=["POST"])
def api_calibration_reset() -> Response:
    with monitor.lock:
        monitor.data["calibration"] = {
            "learned_base_w": float(monitor.data["settings"].get("manual_base_w", 10.5)),
            "sample_count": 0,
            "recent_samples": [],
            "last_updated": None,
        }
        save_data(monitor.data)
    return jsonify({"ok": True})


@app.route("/api/apps", methods=["GET"])
def api_apps_get() -> Response:
    return jsonify(monitor.get_apps_snapshot())


@app.route("/api/apps/manage", methods=["POST"])
def api_apps_manage() -> Response:
    body = request.get_json(silent=True) or {}
    exe = str(body.get("exe", "")).strip().lower()
    managed = bool(body.get("managed", False))
    if not exe or _is_protected_exe(exe):
        return jsonify({"ok": False, "error": "تطبيق غير صالح أو محمي من النظام"}), 400
    with monitor.lock:
        current = [str(x).lower() for x in monitor.data.get("managed_apps", [])]
        if managed and exe not in current:
            current.append(exe)
        elif not managed and exe in current:
            current.remove(exe)
        monitor.data["managed_apps"] = sorted(set(current))
        save_data(monitor.data)
    # Seed initial watch state cleanly if user just checked an already-open app
    if managed:
        win_pids = get_visible_window_pids()
        has_win = False
        for p in psutil.process_iter(["pid", "name"]):
            try:
                if (p.info.get("name") or "").strip().lower() == exe and int(p.info["pid"]) in win_pids:
                    has_win = True
                    break
            except Exception:
                continue
        monitor._app_watch_state[exe] = {
            "saw_window": has_win,
            "closed_at": None if has_win else time.monotonic(),
        }
    else:
        monitor._app_watch_state.pop(exe, None)
    monitor._apps_scan_cache = (0.0, [])
    return jsonify({"ok": True, "managed_apps": monitor.data["managed_apps"]})


@app.route("/api/apps/settings", methods=["POST"])
def api_apps_settings() -> Response:
    body = request.get_json(silent=True) or {}
    with monitor.lock:
        s = monitor.data["settings"]
        if "auto_kill_enabled" in body:
            s["auto_kill_enabled"] = bool(body["auto_kill_enabled"])
        if "auto_kill_grace_sec" in body:
            try:
                s["auto_kill_grace_sec"] = max(2, min(60, int(float(body["auto_kill_grace_sec"]))))
            except (TypeError, ValueError):
                pass
        save_data(monitor.data)
    return jsonify({"ok": True, "auto_kill_enabled": s["auto_kill_enabled"], "auto_kill_grace_sec": s["auto_kill_grace_sec"]})


@app.route("/api/apps/kill", methods=["POST"])
def api_apps_kill() -> Response:
    body = request.get_json(silent=True) or {}
    exes = body.get("exes")
    if isinstance(exes, list):
        targets = [str(x).strip().lower() for x in exes]
    elif body.get("exe"):
        targets = [str(body["exe"]).strip().lower()]
    else:
        with monitor.lock:
            targets = [str(x).lower() for x in monitor.data.get("managed_apps", [])]

    results = []
    total_killed = 0
    total_mb = 0.0
    for exe in targets:
        if not exe or _is_protected_exe(exe):
            continue
        res = kill_app_by_exe(exe)
        if res["killed"] > 0:
            monitor._record_cleanup(res, "إغلاق يدوي كامل")
            monitor._app_watch_state.pop(exe, None)
            total_killed += res["killed"]
            total_mb += res["freed_mb"]
        results.append(res)
    monitor._apps_scan_cache = (0.0, [])
    return jsonify({
        "ok": True,
        "total_killed": total_killed,
        "total_freed_mb": round(total_mb, 1),
        "results": results,
    })


@app.route("/api/sessions/export.csv")
def api_export_csv() -> Response:
    output = io.StringIO()
    # UTF-8 BOM for proper Arabic rendering in Microsoft Excel
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow([
        "تاريخ البداية",
        "تاريخ النهاية",
        "المدة على الشاحن (دقيقة)",
        "متوسط الواط (W)",
        "أعلى واط (W)",
        "الاستهلاك (Wh)",
        "الاستهلاك (kWh)",
        "سعر الكيلوواط",
        "العملة",
        "التكلفة",
        "ملاحظة",
    ])
    with monitor.lock:
        sessions = list(monitor.data.get("sessions", []))
    for s in sessions:
        writer.writerow([
            s.get("started_at", ""),
            s.get("ended_at", ""),
            round(float(s.get("ac_seconds", 0)) / 60.0, 2),
            s.get("avg_ac_w", 0),
            s.get("peak_ac_w", 0),
            s.get("ac_wh", 0),
            s.get("ac_kwh", 0),
            s.get("price_per_kwh", 0),
            s.get("currency", ""),
            s.get("cost", 0),
            s.get("note", ""),
        ])
    return Response(
        output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=laptop-power-sessions.csv"},
    )


def _open_browser_later(url: str) -> None:
    time.sleep(1.2)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _is_port_in_use(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def _ensure_safe_stdio() -> None:
    """pythonw.exe sets stdout/stderr to None; redirect safely so Flask never crashes."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> None:
    _ensure_safe_stdio()
    silent = ("--silent" in sys.argv) or (os.environ.get("NO_BROWSER", "0") == "1")
    url = f"http://{HOST}:{PORT}"

    # Single-instance guard: avoid duplicate background monitors
    if _is_port_in_use(HOST, PORT):
        if not silent:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return

    monitor.start()
    # Wait briefly for first valid sensor tick
    for _ in range(25):
        if monitor.latest:
            break
        time.sleep(0.1)

    print("=" * 56)
    print("  حاسبة استهلاك اللابتوب والكهرباء (Live Monitor)")
    print(f"  افتح الرابط في المتصفح: {url}")
    print("  لإيقاف البرنامج اضغط Ctrl+C")
    print("=" * 56)

    if not silent:
        threading.Thread(target=_open_browser_later, args=(url,), daemon=True).start()

    try:
        app.run(host=HOST, port=PORT, debug=False, use_reloader=False, threaded=True)
    finally:
        monitor.stop()


if __name__ == "__main__":
    main()
