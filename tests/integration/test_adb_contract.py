"""Contract tests for the ADB transport and device resolution.

Every test injects a fake runner or phone: the suite never executes adb and
never touches the network.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from typing import Any

import pytest

from kubios_runalyze.adb import AdbPhone
from kubios_runalyze.errors import PhoneError
from kubios_runalyze.models import DeviceInfo, DeviceRef
from kubios_runalyze.phone import (
    AdbDevice,
    AppInfo,
    MdnsService,
    PhoneClockRaw,
    resolve_device,
)

ADB = "/opt/platform-tools/adb"


def completed(
    stdout: str = "", *, code: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([ADB], code, stdout, stderr)


class FakeRunner:
    """Scripted ``subprocess.run`` replacement that records every call."""

    def __init__(
        self, *responses: subprocess.CompletedProcess[str] | BaseException
    ) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(
        self, argv: Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), dict(kwargs)))
        if not self.responses:
            raise AssertionError(f"unexpected adb call: {argv}")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def make_phone(
    *responses: subprocess.CompletedProcess[str] | BaseException,
    serial: str | None = "USB123",
    **kwargs: Any,
) -> tuple[AdbPhone, FakeRunner, list[float]]:
    runner = FakeRunner(*responses)
    sleeps: list[float] = []
    phone = AdbPhone(
        adb=ADB,
        serial=serial,
        runner=runner,
        sleep=sleeps.append,
        **kwargs,
    )
    return phone, runner, sleeps


def test_list_devices_parses_states_and_models() -> None:
    phone, runner, _ = make_phone(
        completed(
            "List of devices attached\n"
            "USB123\tdevice product:panther model:Pixel_7 device:panther "
            "transport_id:1\n"
            "192.168.1.5:5555\tunauthorized\n"
            "emulator-5554\toffline\n"
        ),
        timeouts={"devices": 4.0},
    )

    devices = phone.list_devices()

    assert devices == [
        AdbDevice("USB123", "device", "Pixel 7"),
        AdbDevice("192.168.1.5:5555", "unauthorized"),
        AdbDevice("emulator-5554", "offline"),
    ]
    argv, kwargs = runner.calls[0]
    assert argv == [ADB, "devices", "-l"]
    assert kwargs["shell"] is False
    assert kwargs["text"] is True
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["timeout"] == 4.0


def test_mdns_services_keeps_only_connect_services() -> None:
    phone, runner, _ = make_phone(
        completed(
            "List of discovered mdns services\n"
            "adb-1._adb-tls-pairing._tcp.\t192.168.1.5:41235\n"
            "adb-2._adb-tls-connect._tcp.\t192.168.1.5:37953\n"
        )
    )

    services = phone.mdns_services()

    assert services == [
        MdnsService("adb-2._adb-tls-connect._tcp.", "192.168.1.5", 37953)
    ]
    assert runner.calls[0][0] == [ADB, "mdns", "services"]


def test_connect_returns_the_device_only_when_ready() -> None:
    phone, runner, _ = make_phone(
        completed("connected to 192.168.1.5:5555\n"),
        completed(
            "List of devices attached\n"
            "192.168.1.5:5555\tdevice model:Pixel_8\n"
        ),
    )

    device = phone.connect("192.168.1.5:5555")

    assert device == AdbDevice("192.168.1.5:5555", "device", "Pixel 8")
    assert runner.calls[0][0] == [ADB, "connect", "192.168.1.5:5555"]
    assert runner.calls[1][0] == [ADB, "devices", "-l"]


def test_connect_returns_none_when_adb_reports_failure() -> None:
    phone, _, _ = make_phone(
        completed("failed to connect to 192.168.1.5:5555\n", code=1)
    )

    assert phone.connect("192.168.1.5:5555") is None


def test_connect_returns_none_for_an_unauthorized_device() -> None:
    phone, _, _ = make_phone(
        completed("connected to 192.168.1.5:5555\n"),
        completed(
            "List of devices attached\n"
            "192.168.1.5:5555\tunauthorized\n"
        ),
    )

    assert phone.connect("192.168.1.5:5555") is None


def test_serial_operations_require_a_selected_device() -> None:
    phone = AdbPhone(adb=ADB, serial=None, runner=FakeRunner(), sleep=lambda _: None)

    with pytest.raises(PhoneError, match="No ADB device selected"):
        phone.tap(1, 2)


def test_set_serial_selects_the_device_for_later_commands() -> None:
    phone, runner, _ = make_phone(completed(), serial=None)

    phone.set_serial("192.168.1.5:5555")
    phone.wake()

    assert runner.calls[0][0] == [
        ADB,
        "-s",
        "192.168.1.5:5555",
        "shell",
        "input",
        "keyevent",
        "KEYCODE_WAKEUP",
    ]


class FakePhone:
    """Minimal ``Phone`` double for device-resolution tests."""

    def __init__(
        self,
        devices: Sequence[AdbDevice] = (),
        *,
        services: Sequence[MdnsService] = (),
        connect_map: dict[str, AdbDevice] | None = None,
    ) -> None:
        self.devices = list(devices)
        self.services = list(services)
        self.connect_map = dict(connect_map or {})
        self.connect_calls: list[str] = []
        self.serial: str | None = None

    def list_devices(self) -> list[AdbDevice]:
        return list(self.devices)

    def mdns_services(self) -> list[MdnsService]:
        return list(self.services)

    def connect(self, serial: str) -> AdbDevice | None:
        self.connect_calls.append(serial)
        device = self.connect_map.get(serial)
        if device is not None:
            self.devices.append(device)
        return device

    def set_serial(self, serial: str) -> None:
        self.serial = serial


def test_resolve_device_uses_explicit_serial_already_connected() -> None:
    phone = FakePhone([AdbDevice("USB123", "device", "Pixel 7")])

    device = resolve_device(phone, serial="USB123")

    assert device == DeviceInfo("USB123", "usb", "Pixel 7")
    assert phone.connect_calls == []


def test_resolve_device_connects_explicit_tcp_serial_once() -> None:
    phone = FakePhone(
        connect_map={
            "192.168.1.5:5555": AdbDevice("192.168.1.5:5555", "device", "Pixel 8")
        }
    )

    device = resolve_device(phone, serial="192.168.1.5:5555")

    assert device == DeviceInfo("192.168.1.5:5555", "tcp", "Pixel 8")
    assert phone.connect_calls == ["192.168.1.5:5555"]


@pytest.mark.parametrize("state", ["unauthorized", "offline"])
def test_resolve_device_reports_explicit_device_state(state: str) -> None:
    phone = FakePhone([AdbDevice("USB123", state, "Pixel 7")])

    with pytest.raises(PhoneError) as excinfo:
        resolve_device(phone, serial="USB123")

    message = str(excinfo.value)
    assert state in message
    assert "USB123" in message


def test_resolve_device_reports_explicit_missing_usb_serial() -> None:
    phone = FakePhone([AdbDevice("OTHER", "device", "Pixel 7")])

    with pytest.raises(PhoneError) as excinfo:
        resolve_device(phone, serial="USB123")

    message = str(excinfo.value)
    assert "USB123" in message
    assert "adb devices -l" in message
    assert phone.connect_calls == []


def test_resolve_device_reports_failed_explicit_tcp_connection() -> None:
    phone = FakePhone()

    with pytest.raises(PhoneError) as excinfo:
        resolve_device(phone, serial="192.168.1.5:5555")

    message = str(excinfo.value)
    assert "192.168.1.5:5555" in message
    assert "adb pair" in message
    assert "adb devices -l" in message
    assert phone.connect_calls == ["192.168.1.5:5555"]


def test_resolve_device_uses_the_only_device() -> None:
    phone = FakePhone([AdbDevice("USB123", "device", "Pixel 7")])

    assert resolve_device(phone) == DeviceInfo("USB123", "usb", "Pixel 7")


def test_resolve_device_refuses_multiple_devices_without_serial() -> None:
    phone = FakePhone(
        [
            AdbDevice("USB123", "device", "Pixel 7"),
            AdbDevice("192.168.1.5:5555", "device", "Pixel 8"),
        ],
        connect_map={
            "192.168.1.5:5555": AdbDevice("192.168.1.5:5555", "device", "Pixel 8")
        },
    )
    last = DeviceRef("192.168.1.5:5555", "tcp", "2026-12-02T06:25:00Z")

    with pytest.raises(PhoneError) as excinfo:
        resolve_device(phone, last_device=last)

    message = str(excinfo.value)
    assert "USB123" in message
    assert "Pixel 7" in message
    assert "192.168.1.5:5555" in message
    assert "Pixel 8" in message
    assert "--serial" in message
    assert phone.connect_calls == []


def test_resolve_device_uses_reachable_last_tcp_device() -> None:
    phone = FakePhone(
        connect_map={
            "192.168.1.5:5555": AdbDevice("192.168.1.5:5555", "device", "Pixel 8")
        }
    )
    last = DeviceRef("192.168.1.5:5555", "tcp", "2026-12-02T06:25:00Z")

    device = resolve_device(phone, last_device=last)

    assert device == DeviceInfo("192.168.1.5:5555", "tcp", "Pixel 8")
    assert phone.connect_calls == ["192.168.1.5:5555"]


def test_resolve_device_skips_unreachable_last_device_and_uses_mdns() -> None:
    service = MdnsService(
        "adb-2._adb-tls-connect._tcp.", "192.168.1.6", 37953
    )
    phone = FakePhone(
        services=[service],
        connect_map={
            "192.168.1.6:37953": AdbDevice(
                "192.168.1.6:37953", "device", "Pixel 9"
            )
        },
    )
    last = DeviceRef("192.168.1.5:5555", "tcp", "2026-12-02T06:25:00Z")

    device = resolve_device(phone, last_device=last)

    assert device == DeviceInfo("192.168.1.6:37953", "tcp", "Pixel 9")
    assert phone.connect_calls == ["192.168.1.5:5555", "192.168.1.6:37953"]


def test_resolve_device_does_not_connect_unlisted_last_usb_device() -> None:
    service = MdnsService(
        "adb-2._adb-tls-connect._tcp.", "192.168.1.6", 37953
    )
    phone = FakePhone(
        services=[service],
        connect_map={
            "192.168.1.6:37953": AdbDevice(
                "192.168.1.6:37953", "device", "Pixel 9"
            )
        },
    )
    last = DeviceRef("USB123", "usb", "2026-12-02T06:25:00Z")

    device = resolve_device(phone, last_device=last)

    assert device == DeviceInfo("192.168.1.6:37953", "tcp", "Pixel 9")
    assert phone.connect_calls == ["192.168.1.6:37953"]


def test_resolve_device_refuses_ambiguous_mdns_discovery() -> None:
    phone = FakePhone(
        services=[
            MdnsService("adb-1._adb-tls-connect._tcp.", "192.168.1.5", 40001),
            MdnsService("adb-2._adb-tls-connect._tcp.", "192.168.1.6", 40002),
        ]
    )

    with pytest.raises(PhoneError) as excinfo:
        resolve_device(phone)

    message = str(excinfo.value)
    assert "192.168.1.5:40001" in message
    assert "192.168.1.6:40002" in message
    assert phone.connect_calls == []


def test_resolve_device_final_error_lists_devices_and_instructions() -> None:
    phone = FakePhone([AdbDevice("USB123", "unauthorized", "Pixel 7")])

    with pytest.raises(PhoneError) as excinfo:
        resolve_device(phone)

    message = str(excinfo.value)
    assert "adb devices -l" in message
    assert "USB123" in message
    assert "unauthorized" in message
    assert "--serial" in message
    assert "wireless" in message.lower()


VALID_DUMP = (
    '<hierarchy rotation="0">'
    '<node text="Readiness" bounds="[0,0][100,200]" />'
    "</hierarchy>"
)


def test_dump_ui_retries_after_an_error_marker() -> None:
    phone, runner, sleeps = make_phone(
        completed("UI hierarchy dumped to: /sdcard/window_dump.xml\n"),
        completed("ERROR: could not get idle state.\n"),
        completed("UI hierarchy dumped to: /sdcard/window_dump.xml\n"),
        completed(VALID_DUMP),
    )

    assert phone.dump_ui() == VALID_DUMP
    assert sleeps == [0.3]
    assert runner.calls[0][0] == [
        ADB,
        "-s",
        "USB123",
        "shell",
        "uiautomator",
        "dump",
        "/sdcard/window_dump.xml",
    ]
    assert runner.calls[1][0] == [
        ADB,
        "-s",
        "USB123",
        "exec-out",
        "cat",
        "/sdcard/window_dump.xml",
    ]
    assert runner.calls[0][1]["timeout"] == 30.0
    assert runner.calls[1][1]["timeout"] == 30.0


def test_dump_ui_accepts_a_payload_that_starts_with_an_xml_declaration() -> None:
    payload = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>" + VALID_DUMP
    )
    phone, runner, sleeps = make_phone(
        completed("UI hierarchy dumped\n"),
        completed(payload),
    )

    assert phone.dump_ui() == payload
    assert sleeps == []
    assert len(runner.calls) == 2


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "not xml at all",
        '<hierarchy><node /></hierarchy> ERROR: idle',
        "<hierarchy><node></hierarchy>",
    ],
)
def test_dump_ui_rejects_invalid_payloads(payload: str) -> None:
    responses: list[subprocess.CompletedProcess[str]] = []
    for _ in range(3):
        responses.append(completed("UI hierarchy dumped\n"))
        responses.append(completed(payload))
    phone, runner, sleeps = make_phone(*responses)

    with pytest.raises(PhoneError, match="3 attempts"):
        phone.dump_ui()

    assert sleeps == [0.3, 0.3]
    assert len(runner.calls) == 6


def test_input_commands_use_exact_arguments() -> None:
    phone, runner, _ = make_phone(
        completed(), completed(), completed()
    )

    phone.tap(12, 34)
    phone.swipe(1, 2, 3, 4, 500)
    phone.wake()

    assert [call[0] for call in runner.calls] == [
        [ADB, "-s", "USB123", "shell", "input", "tap", "12", "34"],
        [
            ADB,
            "-s",
            "USB123",
            "shell",
            "input",
            "swipe",
            "1",
            "2",
            "3",
            "4",
            "500",
        ],
        [ADB, "-s", "USB123", "shell", "input", "keyevent", "KEYCODE_WAKEUP"],
    ]
    assert [call[1]["timeout"] for call in runner.calls] == [10.0, 10.0, 10.0]
    assert all(call[1]["shell"] is False for call in runner.calls)


def test_read_clock_passes_date_format_as_one_shell_argument() -> None:
    phone, runner, _ = make_phone(
        completed("2026-12-02T06:30:00+0100\n"),
        completed("Europe/Rome\n"),
    )

    raw = phone.read_clock()

    assert raw == PhoneClockRaw("2026-12-02T06:30:00+0100", "Europe/Rome")
    assert runner.calls[0][0] == [
        ADB,
        "-s",
        "USB123",
        "shell",
        'date "+%Y-%m-%dT%H:%M:%S%z"',
    ]
    assert runner.calls[1][0] == [
        ADB,
        "-s",
        "USB123",
        "shell",
        "getprop",
        "persist.sys.timezone",
    ]
    assert runner.calls[0][1]["timeout"] == 15.0
    assert runner.calls[1][1]["timeout"] == 15.0


def test_app_version_parses_dumpsys_package() -> None:
    phone, runner, _ = make_phone(
        completed(
            "Packages:\n"
            "  Package [com.kubioshrvapp] (abc):\n"
            "    versionCode=1814 minSdk=26 targetSdk=34\n"
            "    versionName=1.8.14\n"
        )
    )

    app = phone.app_version("com.kubioshrvapp")

    assert app == AppInfo("1.8.14", "1814")
    assert runner.calls[0][0] == [
        ADB,
        "-s",
        "USB123",
        "shell",
        "dumpsys",
        "package",
        "com.kubioshrvapp",
    ]
    assert runner.calls[0][1]["timeout"] == 15.0


def test_app_version_keeps_missing_fields_none() -> None:
    phone, _, _ = make_phone(completed("Unable to find package: com.kubioshrvapp\n"))

    assert phone.app_version("com.kubioshrvapp") == AppInfo(None, None)


def test_app_lifecycle_commands_use_exact_arguments() -> None:
    phone, runner, _ = make_phone(
        completed(),
        completed(
            "priority=0 preferredOrder=0 match=0x108000 isDefault=true\n"
            "com.kubioshrvapp/.MainActivity\n"
        ),
        completed("Starting: Intent { cmp=com.kubioshrvapp/.MainActivity }\n"),
    )

    phone.force_stop("com.kubioshrvapp")
    component = phone.resolve_activity("com.kubioshrvapp")
    assert component == "com.kubioshrvapp/.MainActivity"
    phone.start_app(component)

    assert [call[0] for call in runner.calls] == [
        [
            ADB,
            "-s",
            "USB123",
            "shell",
            "am",
            "force-stop",
            "com.kubioshrvapp",
        ],
        [
            ADB,
            "-s",
            "USB123",
            "shell",
            "cmd",
            "package",
            "resolve-activity",
            "--brief",
            "-c",
            "android.intent.category.LAUNCHER",
            "com.kubioshrvapp",
        ],
        [
            ADB,
            "-s",
            "USB123",
            "shell",
            "am",
            "start",
            "-n",
            "com.kubioshrvapp/.MainActivity",
        ],
    ]
    assert [call[1]["timeout"] for call in runner.calls] == [10.0, 15.0, 30.0]


def test_resolve_activity_returns_none_when_nothing_matches() -> None:
    phone, _, _ = make_phone(completed("No activity found\n"))

    assert phone.resolve_activity("com.kubioshrvapp") is None


def test_screen_and_keyguard_parse_dumpsys_output() -> None:
    phone, runner, _ = make_phone(
        completed("Display Power: state=ON\n"),
        completed(
            "WINDOW MANAGER POLICY STATE\n"
            "KeyguardServiceDelegate\n"
            "  showing=true\n"
            "  showingAndNotOccluded=true\n"
        ),
        completed("mWakefulness=Asleep\n"),
        completed("  showing=false\n"),
    )

    assert phone.is_screen_on() is True
    assert phone.is_keyguard_active() is True
    assert phone.is_screen_on() is False
    assert phone.is_keyguard_active() is False
    assert runner.calls[0][0] == [
        ADB,
        "-s",
        "USB123",
        "shell",
        "dumpsys",
        "power",
    ]
    assert runner.calls[1][0] == [
        ADB,
        "-s",
        "USB123",
        "shell",
        "dumpsys",
        "window",
        "policy",
    ]
    assert runner.calls[0][1]["timeout"] == 15.0
    assert runner.calls[1][1]["timeout"] == 15.0


def test_keyguard_is_unknown_when_dumpsys_has_no_signal() -> None:
    phone, _, _ = make_phone(completed("Window policy without keyguard fields\n"))

    assert phone.is_keyguard_active() is None


def test_timeout_becomes_phone_error() -> None:
    phone, _, _ = make_phone(subprocess.TimeoutExpired([ADB], 10.0))

    with pytest.raises(PhoneError, match="timed out after 10s"):
        phone.tap(1, 2)


def test_failed_adb_command_becomes_phone_error() -> None:
    phone, _, _ = make_phone(
        completed("", code=1, stderr="error: device 'USB123' not found\n")
    )

    with pytest.raises(PhoneError) as excinfo:
        phone.force_stop("com.kubioshrvapp")

    message = str(excinfo.value)
    assert "exit code 1" in message
    assert "device 'USB123' not found" in message


def test_missing_adb_binary_becomes_phone_error() -> None:
    phone, _, _ = make_phone(FileNotFoundError("adb"))

    with pytest.raises(PhoneError, match="Platform-Tools"):
        phone.tap(1, 2)
