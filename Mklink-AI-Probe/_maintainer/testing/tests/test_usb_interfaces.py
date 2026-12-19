from types import SimpleNamespace

import pytest

from mklink import usb_interfaces, usb_platform
from mklink.serial import _port as serial_port
from mklink.usb_interfaces import usb_interface_number


def port(device, *, location="", hwid="", vid=None, pid=None):
    return SimpleNamespace(
        device=device,
        description=f"USB Serial Device ({device})",
        manufacturer="Microsoft",
        interface=None,
        location=location,
        hwid=hwid,
        vid=vid,
        pid=pid,
    )


def test_usb_interface_number_accepts_windows_location_and_mi_metadata():
    assert usb_interface_number(port("A", location="1-2:x.4")) == 0x04
    assert usb_interface_number(port("B", hwid=r"USB\VID_0D28&PID_0202&MI_0A")) == 0x0A
    assert usb_interface_number(port("C", location="")) is None


def test_windows_short_hub_locations_do_not_need_a_second_enumeration(monkeypatch):
    monkeypatch.setattr(usb_interfaces.sys, 'platform', 'win32')
    monkeypatch.setattr(usb_platform, 'windows_usb_interfaces', lambda: pytest.fail('unexpected lookup'))
    probe = port('COM46', vid=0x0D28, pid=0x0202)
    for location, number in [(':x.4', 4), ('1:x.4', 4), (':x.2', 2), ('3:X.6', 6)]:
        probe.location = location
        assert usb_interface_number(probe) == number
    probe.hwid = r'USB\VID_0D28&PID_0202&MI_02'
    probe.location = ':x.4'
    assert usb_interface_number(probe) is None
    for hwid in ('USB VID:PID=1234:0202', r'USB\VID_0D28&PID_FFFF', 'USB&MI_04&MI_02'):
        probe.hwid = hwid
        assert usb_interface_number(probe) is None
    assert usb_interface_number(port('COM44', location=':x.4', vid=0x1234, pid=0x0202)) is None
    monkeypatch.setattr(usb_interfaces.sys, 'platform', 'linux')
    probe.hwid = ''
    assert usb_interface_number(probe) is None


@pytest.mark.parametrize('nodes', [
    [],
    [(None, 4)],
    [((0x0D28, 0x0202, 'other'), 4)],
    [((0x0D28, 0x1202, 'a'), 4)],
    [((0x1234, 0x0202, 'a'), 4)],
    [((0x0D28, 0x0202, 'a'), 4), ((0x0D28, 0x0202, 'a'), 2)],
    [((0x0D28, 0x0202, 'a'), 4), ((0x0D28, 0x0202, 'b'), 4)],
])
def test_windows_fallback_requires_unique_matching_usb_parent(monkeypatch, nodes):
    monkeypatch.setattr(usb_interfaces.sys, 'platform', 'win32')
    monkeypatch.setattr(usb_platform, 'windows_usb_interfaces', lambda: {'COM46': nodes})
    info = port('COM46', vid=0x0D28, pid=0x0202)
    info.serial_number = 'A'
    info.description = 'MKLink Python Console (COM46)'
    assert usb_interface_number(info) is None


def test_windows_pnp_failure_preserves_directly_identified_ports(monkeypatch):
    def inaccessible():
        raise OSError('CM unavailable')
    monkeypatch.setattr(usb_interfaces.sys, 'platform', 'win32')
    monkeypatch.setattr(usb_platform, 'windows_usb_interfaces', inaccessible)
    infos = [port('COM46', vid=0x0D28, pid=0x0202), port('COM47', vid=0x0D28, pid=0x0202, hwid='MI_04')]
    assert usb_interfaces.usb_interface_numbers(infos) == [None, 4]


def test_windows_pnp_uses_only_present_matching_instances(monkeypatch):
    import ctypes
    import sys
    from contextlib import nullcontext

    instance = r'USB\VID_0D28&PID_0202&MI_04\7&1234&0&0004'
    ids = '\0'.join([instance.replace('0D28', '1234'), instance, instance.replace('MI_04', 'MI_06'), '', ''])

    def size(count, enumerator, flags):
        assert (enumerator, flags) == ('USB', 0x101)
        ctypes.cast(count, ctypes.POINTER(ctypes.c_ulong)).contents.value = len(ids)
        return 0

    def get_ids(enumerator, buffer, length, flags):
        assert (enumerator, length.value, flags) == ('USB', len(ids), 0x101)
        buffer[:] = ids
        return 0

    def open_key(root, key, reserved, access):
        assert (root, access) == ('HKLM', 1)
        if 'MI_06' in key:
            raise FileNotFoundError
        assert key == rf'SYSTEM\CurrentControlSet\Enum\{instance}\Device Parameters'
        return nullcontext(key)

    cfg = SimpleNamespace(CM_Get_Device_ID_List_SizeW=size, CM_Get_Device_ID_ListW=get_ids)
    registry = SimpleNamespace(HKEY_LOCAL_MACHINE='HKLM', KEY_QUERY_VALUE=1, REG_SZ=1,
                               OpenKey=open_key, QueryValueEx=lambda key, prop: ('com81', 1))
    monkeypatch.setattr(ctypes, 'WinDLL', lambda name: cfg, raising=False)
    monkeypatch.setitem(sys.modules, 'winreg', registry)
    identity = (0x0D28, 0x0202, 'a')
    monkeypatch.setattr('mklink.probe_volumes.usb_ancestor', {instance: identity}.__getitem__)
    assert usb_platform.windows_usb_interfaces() == {'COM81': [(identity, 4)]}


def test_generic_serial_list_hides_only_mklink_command_interface(monkeypatch):
    ports = [
        port("COM54", location="1-2:x.2", vid=0x0D28, pid=0x0202),
        port("COM55", location="1-2:x.4", vid=0x0D28, pid=0x0202),
        port("COM56", location="1-2:x.6", vid=0x0D28, pid=0x0202),
        port("COM9", location="1-3:x.4", vid=0x1234, pid=0x5678),
    ]
    monkeypatch.setattr(serial_port.serial.tools.list_ports, "comports", lambda: ports)

    assert [item["device"] for item in serial_port.list_uart_ports()] == [
        "COM54",
        "COM56",
        "COM9",
    ]
    assert serial_port.is_mklink_port("COM55") is True
    assert serial_port.is_mklink_port("COM54") is False
    assert serial_port.is_mklink_port("COM56") is False
