"""Primary ``Phone`` implementation backed by the Android Debug Bridge.

The module only knows how to run ``adb`` and parse its output; Kubios-specific
navigation lives in :mod:`kubios_runalyze.reader`.  Commands are always passed
as an argument list, with UTF-8 output and an explicit timeout, and are never
run through a shell.
"""

from __future__ import annotations

import re
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence

from .errors import PhoneError
from .phone import AdbDevice, AppInfo, MdnsService, PhoneClockRaw

DEFAULT_TIMEOUTS: dict[str, float] = {
    "devices": 15.0,
    "mdns": 15.0,
    "connect": 10.0,
    "dump": 30.0,
    "cat": 30.0,
    "tap": 10.0,
    "swipe": 10.0,
    "wake": 10.0,
    "clock": 15.0,
    "getprop": 15.0,
    "package": 15.0,
    "force_stop": 10.0,
    "resolve_activity": 15.0,
    "start_app": 30.0,
    "dumpsys": 15.0,
}

DUMP_PATH = "/sdcard/window_dump.xml"
DATE_COMMAND = 'date "+%Y-%m-%dT%H:%M:%S%z"'
CONNECT_SERVICE = "_adb-tls-connect._tcp"


def _one_line(value: str, limit: int = 200) -> str:
    text = " ".join(value.split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


class AdbPhone:
    """Concrete :class:`kubios_runalyze.phone.Phone` using ``subprocess.run``."""

    def __init__(
        self,
        *,
        adb: str = "adb",
        serial: str | None = None,
        runner=subprocess.run,
        sleep=time.sleep,
        timeouts: Mapping[str, float] | None = None,
    ) -> None:
        self.adb = adb
        self.serial = serial
        self._runner = runner
        self._sleep = sleep
        self._timeouts = dict(DEFAULT_TIMEOUTS)
        if timeouts is not None:
            self._timeouts.update(timeouts)

    # -- process helpers ---------------------------------------------------

    def _timeout(self, operation: str) -> float:
        return self._timeouts[operation]

    def _invoke(
        self,
        args: Sequence[str],
        *,
        operation: str,
        serial: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        argv = [self.adb]
        if serial:
            if not self.serial:
                raise PhoneError(
                    "No ADB device selected; resolve a device or call "
                    "set_serial() first."
                )
            argv.extend(["-s", self.serial])
        argv.extend(args)
        timeout = self._timeout(operation)
        try:
            return self._runner(
                argv,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise PhoneError(
                f"adb command timed out after {timeout:g}s: {' '.join(argv[1:])}"
            ) from exc
        except FileNotFoundError as exc:
            raise PhoneError(
                f"adb executable not found: {self.adb!r}; install Android "
                "Platform-Tools."
            ) from exc
        except OSError as exc:
            raise PhoneError(f"Could not run adb ({self.adb!r}): {exc}") from exc

    @staticmethod
    def _require_success(
        result: subprocess.CompletedProcess[str], operation: str
    ) -> None:
        if result.returncode == 0:
            return
        detail = _one_line(result.stderr or result.stdout)
        suffix = f": {detail}" if detail else ""
        raise PhoneError(
            f"{operation} failed with exit code {result.returncode}{suffix}"
        )

    # -- device discovery --------------------------------------------------

    def list_devices(self) -> list[AdbDevice]:
        result = self._invoke(["devices", "-l"], operation="devices", serial=False)
        self._require_success(result, "adb devices -l")
        devices: list[AdbDevice] = []
        for raw_line in result.stdout.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            fields = line.split()
            if len(fields) < 2:
                continue
            serial, state = fields[0], fields[1]
            model = ""
            for field in fields[2:]:
                if field.startswith("model:"):
                    model = field[len("model:") :].replace("_", " ")
                    break
            devices.append(AdbDevice(serial=serial, state=state, model=model))
        return devices

    def mdns_services(self) -> list[MdnsService]:
        result = self._invoke(["mdns", "services"], operation="mdns", serial=False)
        self._require_success(result, "adb mdns services")
        services: list[MdnsService] = []
        for raw_line in result.stdout.splitlines():
            fields = raw_line.split()
            if len(fields) < 2 or CONNECT_SERVICE not in fields[0]:
                continue
            address, port = self._split_host_port(fields[1])
            if address is None or port is None:
                continue
            services.append(MdnsService(fields[0], address, port))
        return services

    @staticmethod
    def _split_host_port(value: str) -> tuple[str | None, int | None]:
        if value.startswith("["):
            host, separator, port = value[1:].rpartition("]:")
        else:
            host, separator, port = value.rpartition(":")
        if not separator or not host or not port.isdigit():
            return None, None
        return host, int(port)

    def connect(self, serial: str) -> AdbDevice | None:
        result = self._invoke(["connect", serial], operation="connect", serial=False)
        if result.returncode != 0:
            return None
        for device in self.list_devices():
            if device.serial == serial and device.state == "device":
                return device
        return None

    def set_serial(self, serial: str) -> None:
        self.serial = serial

    # -- UI, input and device state ---------------------------------------

    def dump_ui(self) -> str:
        on_disk = DUMP_PATH
        last_problem = "unknown failure"
        for attempt in range(3):
            try:
                dumped = self._invoke(
                    [
                        "shell",
                        "uiautomator",
                        "dump",
                        on_disk,
                    ],
                    operation="dump",
                )
                self._require_success(dumped, "uiautomator dump")
                result = self._invoke(
                    ["exec-out", "cat", on_disk],
                    operation="cat",
                )
                self._require_success(result, "reading the UI dump")
                text = result.stdout
                problem = _dump_problem(text)
                if problem is None:
                    return text
                last_problem = problem
            except PhoneError as exc:
                last_problem = exc.message
            if attempt < 2:
                self._sleep(0.3)
        raise PhoneError(
            f"Could not obtain a valid UI dump after 3 attempts: {last_problem}"
        )

    def tap(self, x: int, y: int) -> None:
        result = self._invoke(
            ["shell", "input", "tap", str(x), str(y)],
            operation="tap",
        )
        self._require_success(result, "adb input tap")

    def swipe(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: int
    ) -> None:
        result = self._invoke(
            [
                "shell",
                "input",
                "swipe",
                str(x1),
                str(y1),
                str(x2),
                str(y2),
                str(duration_ms),
            ],
            operation="swipe",
        )
        self._require_success(result, "adb input swipe")

    def wake(self) -> None:
        result = self._invoke(
            ["shell", "input", "keyevent", "KEYCODE_WAKEUP"],
            operation="wake",
        )
        self._require_success(result, "adb input keyevent KEYCODE_WAKEUP")

    def _dumpsys(self, *args: str) -> str:
        result = self._invoke(
            ["shell", "dumpsys", *args],
            operation="dumpsys",
        )
        self._require_success(result, f"adb shell dumpsys {' '.join(args)}")
        return result.stdout

    def is_screen_on(self) -> bool:
        text = self._dumpsys("power")
        patterns = (
            (r"Display Power:\s*state=(ON|OFF)", {"ON"}),
            (r"mWakefulness=(Awake|Asleep|Dozing)", {"Awake"}),
            (r"mScreenOn=(true|false)", {"true"}),
            (
                r"screenState=(SCREEN_STATE_ON|SCREEN_STATE_OFF)",
                {"SCREEN_STATE_ON"},
            ),
        )
        for pattern, on_values in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1) in on_values
        return False

    def is_keyguard_active(self) -> bool | None:
        text = self._dumpsys("window", "policy")
        if re.search(r"mKeyguardOccluded=true", text):
            return False
        patterns = (
            r"showingAndNotOccluded=(true|false)",
            r"mKeyguardShowing=(true|false)",
            r"isStatusBarKeyguard=(true|false)",
            r"mShowingLockscreen=(true|false)",
            r"(?m)^\s*showing=(true|false)",
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1) == "true"
        return None

    def read_clock(self) -> PhoneClockRaw:
        date_result = self._invoke(
            ["shell", DATE_COMMAND],
            operation="clock",
        )
        self._require_success(date_result, "adb shell date")
        zone_result = self._invoke(
            ["shell", "getprop", "persist.sys.timezone"],
            operation="getprop",
        )
        self._require_success(zone_result, "adb shell getprop persist.sys.timezone")
        return PhoneClockRaw(date_result.stdout.strip(), zone_result.stdout.strip())

    def app_version(self, package: str) -> AppInfo:
        result = self._invoke(
            ["shell", "dumpsys", "package", package],
            operation="package",
        )
        self._require_success(result, f"adb shell dumpsys package {package}")
        version_name = _match_group(r"versionName=([^\s]+)", result.stdout)
        version_code = _match_group(r"versionCode=(\d+)", result.stdout)
        if version_name is not None:
            version_name = version_name.strip("'\"")
        return AppInfo(version_name, version_code)

    def force_stop(self, package: str) -> None:
        result = self._invoke(
            ["shell", "am", "force-stop", package],
            operation="force_stop",
        )
        self._require_success(result, f"adb shell am force-stop {package}")

    def resolve_activity(self, package: str) -> str | None:
        result = self._invoke(
            [
                "shell",
                "cmd",
                "package",
                "resolve-activity",
                "--brief",
                "-c",
                "android.intent.category.LAUNCHER",
                package,
            ],
            operation="resolve_activity",
        )
        if result.returncode != 0:
            if "no activity found" in _combined_output(result).lower():
                return None
            self._require_success(
                result, f"resolving the launcher activity for {package}"
            )
        for raw_line in reversed(result.stdout.splitlines()):
            line = raw_line.strip()
            if line.startswith(f"{package}/") and len(line.split()) == 1:
                return line
        return None

    def start_app(self, component: str) -> None:
        result = self._invoke(
            ["shell", "am", "start", "-n", component],
            operation="start_app",
        )
        self._require_success(result, f"adb shell am start -n {component}")


def _dump_problem(text: str) -> str | None:
    if not text or not text.strip():
        return "the dump is empty"
    starts_at = text.lstrip("\ufeff \t\r\n")
    # Real `uiautomator dump` output starts with an XML declaration; the
    # normative rule is about the root element, not the declaration.
    if starts_at.startswith("<?xml"):
        end = starts_at.find("?>")
        if end < 0:
            return "the dump has an unterminated XML declaration"
        starts_at = starts_at[end + 2 :].lstrip("\ufeff \t\r\n")
    if not starts_at.startswith("<hierarchy"):
        return "the dump does not start with <hierarchy"
    if "ERROR:" in text:
        return "the dump contains ERROR:"
    try:
        ET.fromstring(text)
    except ET.ParseError as exc:
        return f"the dump is not valid XML: {exc}"
    return None


def _match_group(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1) if match else None


def _combined_output(result: subprocess.CompletedProcess[str]) -> str:
    return f"{result.stdout}\n{result.stderr}"
