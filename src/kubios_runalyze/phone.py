"""Transport boundary between the reader and ADB.

``Phone`` is deliberately unaware of Kubios: it exposes devices, UI dumps,
input events and Android properties.  The only Kubios-specific knowledge lives
in :mod:`kubios_runalyze.reader` and :mod:`kubios_runalyze.selectors`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .errors import PhoneError
from .models import DeviceInfo


@dataclass(frozen=True)
class PhoneClockRaw:
    """Raw ``date`` output and IANA zone read from the device."""

    date_output: str
    zone: str


@dataclass(frozen=True)
class AdbDevice:
    serial: str
    state: str
    model: str = ""

    @property
    def transport(self) -> str:
        return "tcp" if ":" in self.serial else "usb"


@dataclass(frozen=True)
class MdnsService:
    name: str
    address: str
    port: int

    @property
    def serial(self) -> str:
        return f"{self.address}:{self.port}"


@dataclass(frozen=True)
class AppInfo:
    version_name: str | None = None
    version_code: str | None = None


class Phone(Protocol):
    """Operations the reader needs from a phone transport."""

    def list_devices(self) -> list[AdbDevice]:
        """Run ``adb devices -l`` and parse every listed device."""

    def mdns_services(self) -> list[MdnsService]:
        """Run ``adb mdns services`` and parse connectable services."""

    def connect(self, serial: str) -> AdbDevice | None:
        """Run ``adb connect`` and return the device if it became ``device``."""

    def set_serial(self, serial: str) -> None:
        """Select the device used by the remaining operations."""

    def dump_ui(self) -> str:
        """Dump the active window and return validated hierarchy XML."""

    def tap(self, x: int, y: int) -> None:
        """Tap absolute screen coordinates."""

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        """Swipe between absolute screen coordinates."""

    def wake(self) -> None:
        """Send ``KEYCODE_WAKEUP``."""

    def is_screen_on(self) -> bool:
        """Whether the display is currently on."""

    def is_keyguard_active(self) -> bool | None:
        """Whether a keyguard is showing; ``None`` when unknowable."""

    def read_clock(self) -> PhoneClockRaw:
        """Read the device clock and IANA zone."""

    def app_version(self, package: str) -> AppInfo:
        """Read ``versionName``/``versionCode`` from ``dumpsys package``."""

    def force_stop(self, package: str) -> None:
        """Force-stop an app."""

    def resolve_activity(self, package: str) -> str | None:
        """Return the launcher ``package/activity`` component, if any."""

    def start_app(self, component: str) -> None:
        """Start an explicit activity component."""


def _device_info(device: AdbDevice) -> DeviceInfo:
    transport = getattr(device, "transport", None)
    if transport not in ("usb", "tcp"):
        transport = "tcp" if ":" in device.serial else "usb"
    model = getattr(device, "model", "")
    return DeviceInfo(device.serial, transport, model)


def _device_listing(devices: list[AdbDevice]) -> str:
    if not devices:
        return "no devices"
    return ", ".join(
        f"{device.serial} ({device.state}"
        + (f", model {device.model}" if device.model else "")
        + ")"
        for device in devices
    )


def _list_quietly(phone: Phone) -> str:
    try:
        return _device_listing(phone.list_devices())
    except PhoneError as exc:
        return f"unavailable ({exc.message})"


def _resolve_explicit(phone: Phone, serial: str) -> DeviceInfo:
    for device in phone.list_devices():
        if device.serial != serial:
            continue
        if device.state == "device":
            return _device_info(device)
        if device.state in ("unauthorized", "offline"):
            raise PhoneError(
                f"Device {serial} is {device.state}; unlock the phone, allow USB "
                "debugging or reconnect it, then retry."
            )
        raise PhoneError(
            f"Device {serial} is in state {device.state!r}; it must be 'device'."
        )

    if ":" in serial:
        try:
            device = phone.connect(serial)
        except PhoneError as exc:
            device = None
            detail = exc.message
        else:
            detail = ""
        if device is not None and device.state == "device":
            return _device_info(device)
        suffix = f" ({detail})" if detail else ""
        raise PhoneError(
            f"Could not connect to {serial}{suffix}; check that wireless debugging "
            "is enabled and pair once with 'adb pair host:port code'. "
            f"adb devices -l: {_list_quietly(phone)}."
        )

    raise PhoneError(
        f"Device {serial} is not listed by adb devices -l: "
        f"{_list_quietly(phone)}. Connect it with USB or enable wireless "
        "debugging, then retry."
    )


def _last_serial(last_device: object | None) -> tuple[str, str]:
    if last_device is None:
        return "", ""
    serial = getattr(last_device, "serial", "")
    transport = getattr(last_device, "transport", "")
    return (serial if isinstance(serial, str) else ""), (
        transport if isinstance(transport, str) else ""
    )


def resolve_device(
    phone: Phone,
    *,
    serial: str | None = None,
    last_device: object | None = None,
) -> DeviceInfo:
    """Resolve the device to use (specification section 3.2).

    The explicit serial (``--serial`` or ``ANDROID_SERIAL``) always wins.  A
    single already-connected device needs no choice; several devices are an
    error, never an automatic preference.  Only after that are ``last_device``
    and mDNS discovery considered.
    """
    if serial:
        return _resolve_explicit(phone, serial)

    devices = phone.list_devices()
    ready = [device for device in devices if device.state == "device"]
    if len(ready) > 1:
        raise PhoneError(
            "Multiple Android devices are connected: "
            f"{_device_listing(ready)}; use --serial to choose one."
        )
    if len(ready) == 1:
        return _device_info(ready[0])

    previous_serial, previous_transport = _last_serial(last_device)
    if previous_serial and (previous_transport == "tcp" or ":" in previous_serial):
        try:
            device = phone.connect(previous_serial)
        except PhoneError:
            device = None
        if device is not None and device.state == "device":
            return _device_info(device)

    services = phone.mdns_services()
    if len(services) > 1:
        listing = ", ".join(
            f"{service.serial} ({service.name})" for service in services
        )
        raise PhoneError(
            f"Multiple wireless debugging services found: {listing}; connect one "
            "manually or pass its serial with --serial."
        )
    if len(services) == 1:
        service = services[0]
        try:
            device = phone.connect(service.serial)
        except PhoneError:
            device = None
        if device is not None and device.state == "device":
            return _device_info(device)

    try:
        current = phone.list_devices()
    except PhoneError:
        current = devices
    raise PhoneError(
        "No usable Android device found: adb devices -l reported "
        f"{_device_listing(current)}. Connect the phone via USB or enable "
        "wireless debugging (pair once with 'adb pair host:port code'); use "
        "--serial to choose a device."
    )
