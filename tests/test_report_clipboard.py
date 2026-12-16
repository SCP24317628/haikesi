"""Only an in-memory clipboard model. Never open the desktop clipboard or send input."""
import ctypes
import os
from types import SimpleNamespace

import pytest

from haikesi import report_clipboard as clip


OWNER = 0x100FF
TEXT = 13
COMMAND = "/team 海克斯匹配近50场 胜率/KDA 吉格斯 55%/3.25"
SECRET = "本地测试\r\n符号 🐈 和汉字"


def wide(text):
    return text.encode("utf-16-le") + b"\0\0"


class FakeWindows:
    """Mirror the lock and ownership rules with fake handles wider than a DWORD."""
    exclude = 0xC081

    def __init__(self):
        self.user = self.mem = self
        self.opened = self.busy = self.enum_error = self.empty_error = False
        self.owner, self.pid, self.sequence = 1234, os.getpid(), 14
        self.blocks, self.formats = {}, {}
        self.locked = set()
        self.writes, self.freed, self.reads = [], [], []
        self.fail_set = self.fail_alloc = self.fail_lock = None
        self.allocations = self.empties = self.opens = 0

    def _allocate(self, data):
        handle = 0x100000000 + self.allocations
        self.allocations += 1
        self.blocks[handle] = ctypes.create_string_buffer(data, len(data))
        return handle

    def replace(self, data, owner=1234):
        assert not self.opened
        for handle in self.formats.values():
            del self.blocks[handle]
        self.formats = {fmt: self._allocate(blob) for fmt, blob in data.items()}
        self.owner = owner
        self.sequence += 1

    def content(self, fmt=TEXT):
        return self.blocks[self.formats[fmt]].raw

    def GetWindowThreadProcessId(self, hwnd, pid):
        assert hwnd == OWNER
        pid._obj.value = self.pid
        return 1

    def OpenClipboard(self, hwnd):
        assert hwnd == OWNER and not self.opened
        self.opens += 1
        self.opened = not self.busy
        return self.opened

    def CloseClipboard(self):
        assert self.opened and not self.locked
        self.opened = False
        return True

    def EnumClipboardFormats(self, fmt):
        assert self.opened
        if self.enum_error:
            ctypes.set_last_error(5)
            return 0
        entries = list(self.formats)
        i = entries.index(fmt) + 1 if fmt else 0
        return entries[i] if i < len(entries) else 0

    def GetClipboardOwner(self):
        assert self.opened
        return self.owner

    def GetClipboardSequenceNumber(self):
        assert self.opened
        return self.sequence

    def GetClipboardData(self, fmt):
        assert self.opened
        self.reads.append(fmt)
        return self.formats.get(fmt, 0)

    def EmptyClipboard(self):
        assert self.opened and not self.locked
        if self.empty_error:
            return False
        self.empties += 1
        for handle in self.formats.values():
            del self.blocks[handle]
        self.formats.clear()
        self.owner = OWNER
        self.sequence += 1
        return True

    def SetClipboardData(self, fmt, handle):
        assert self.opened and self.owner == OWNER and handle in self.blocks
        assert handle not in self.locked
        if self.fail_set == fmt:
            self.fail_set = None
            return 0
        self.writes.append(fmt)
        self.formats[fmt] = handle
        self.sequence += 1
        return handle

    def GlobalAlloc(self, flags, size):
        assert self.opened and flags == 0x42 and not self.empties
        if self.fail_alloc == self.allocations:
            return 0
        return self._allocate(bytes(size))

    def GlobalSize(self, handle):
        return len(self.blocks[handle])

    def GlobalLock(self, handle):
        if self.fail_lock == handle:
            return 0
        assert handle not in self.locked
        self.locked.add(handle)
        return ctypes.addressof(self.blocks[handle])

    def GlobalUnlock(self, handle):
        self.locked.remove(handle)

    def GlobalFree(self, handle):
        assert handle not in self.formats.values() and handle not in self.locked
        self.freed.append(self.blocks.pop(handle).raw)


@pytest.fixture
def sim(monkeypatch):
    fake = FakeWindows()
    # Construct only the Python adapter around fake functions, even on Windows.
    api = object.__new__(clip._Win32)
    api.user = api.mem = fake
    api.exclude = fake.exclude
    monkeypatch.setattr(clip, "_Win32", lambda: api)
    monkeypatch.setattr(clip, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "set_last_error", lambda code: setattr(fake, "error", code), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: fake.error, raising=False)
    yield fake
    assert not fake.opened and not fake.locked


@pytest.mark.parametrize("original", [None, "", SECRET])
def test_roundtrip_empty_and_unicode_without_exposing_contents(sim, original, capsys):
    if original is not None:
        sim.replace({TEXT: wide(original)})
    lease = clip.open_report(OWNER, COMMAND)
    assert lease.current() and sim.content() == wide(COMMAND)
    assert sim.writes == [sim.exclude, TEXT]
    assert SECRET not in repr(lease) and COMMAND not in repr(lease)
    assert lease.restore() and lease.restore() and not lease.current()
    if original is None:
        assert not sim.formats
    else:
        assert sim.content() == wide(original)
        assert sim.writes == [sim.exclude, TEXT, sim.exclude, TEXT]
    assert sim.empties == 2 and set(sim.blocks) == set(sim.formats.values())
    assert capsys.readouterr() == ("", "")


def test_our_own_restoration_marker_does_not_block_the_next_report(sim):
    sim.replace({TEXT: wide(SECRET), 1: b"text\0", 7: b"text\0", 16: bytes(4)})
    first = clip.open_report(OWNER, COMMAND)
    assert clip.open_report(OWNER, COMMAND) is None
    assert first.current() and first.restore()
    sim.empties = 0
    second = clip.open_report(OWNER, COMMAND)
    assert second.current() and second.restore() and sim.content() == wide(SECRET)


@pytest.mark.parametrize("opaque", [2, 8, 15, 17, 0xC002, 0xC003, 0xC081])
def test_rich_file_image_and_private_content_never_touched(sim, opaque):
    sim.replace({TEXT: wide(SECRET), opaque: b"opaque"})
    assert clip.open_report(OWNER, COMMAND) is None
    assert sim.content() == wide(SECRET) and sim.content(opaque) == b"opaque"
    assert sim.reads == [] and sim.empties == 0


@pytest.mark.parametrize("problem", ["busy", "owner", "enum", "empty", "locked", "oversize", "unterminated"])
def test_unavailable_clipboard_and_malformed_data_preserved(sim, problem):
    blob = wide(SECRET)
    if problem == "oversize":
        blob = bytes(clip._MAX_BYTES + 2)
    if problem == "unterminated":
        blob = blob[:-2]
    sim.replace({TEXT: blob})
    sim.busy = problem == "busy"
    sim.enum_error = problem == "enum"
    sim.empty_error = problem == "empty"
    if problem == "owner":
        sim.pid += 1
    if problem == "locked":
        sim.fail_lock = sim.formats[TEXT]
    assert clip.open_report(OWNER, COMMAND) is None
    assert sim.content() == blob and not sim.empties


@pytest.mark.parametrize("offset", range(4))
def test_all_allocations_precede_any_mutation(sim, offset):
    sim.replace({TEXT: wide(SECRET)})
    sim.fail_alloc = sim.allocations + offset
    assert clip.open_report(OWNER, COMMAND) is None
    assert sim.content() == wide(SECRET) and sim.empties == 0


@pytest.mark.parametrize("fmt", [TEXT, FakeWindows.exclude])
def test_publish_failure_rolls_back_inside_the_lock(sim, fmt):
    sim.replace({TEXT: wide(SECRET)})
    sim.fail_set = fmt
    assert clip.open_report(OWNER, COMMAND) is None
    assert sim.content() == wide(SECRET) and sim.opens == 1


@pytest.mark.parametrize("changed", ["owner", "sequence", "body", "marker", "new-copy"])
def test_changed_clipboard_is_never_overwritten(sim, changed):
    sim.replace({TEXT: wide(SECRET)})
    lease = clip.open_report(OWNER, COMMAND)
    if changed == "owner":
        sim.owner += 1
    elif changed == "sequence":
        sim.sequence += 1
    elif changed == "body":
        sim.blocks[sim.formats[TEXT]][12] = b"X"
    elif changed == "marker":
        sim.blocks[sim.formats[sim.exclude]][0] = bytes([sim.content(sim.exclude)[0] ^ 1])
    else:
        sim.replace({TEXT: wide("new copy")})
    after = dict(sim.formats)
    assert not lease.current() and lease.restore()
    assert after == sim.formats and sim.empties == 1
    assert sim.freed and all(not any(raw) for raw in sim.freed)


@pytest.mark.parametrize("problem", ["busy", "empty", "set", "lock", "privacy"])
@pytest.mark.parametrize("new_copy", [False, True])
def test_restore_retries_without_clobbering_user_copy(sim, problem, new_copy):
    sim.replace({TEXT: wide(SECRET)})
    lease = clip.open_report(OWNER, COMMAND)
    sim.busy = problem == "busy"
    sim.empty_error = problem == "empty"
    if problem == "lock":
        sim.fail_lock = sim.formats[TEXT]
    if problem == "set":
        sim.fail_set = TEXT
    if problem == "privacy":
        sim.fail_set = sim.exclude
    if problem in ("busy", "lock"):
        assert not lease.current()
    assert not lease.restore()
    sim.busy = sim.empty_error = False
    sim.fail_lock = None
    if new_copy:
        sim.replace({TEXT: wide("changed")})
    assert lease.restore() and not lease.current()
    assert sim.content() == wide("changed" if new_copy else SECRET)
    if not new_copy:
        assert sim.writes[-2:] == [sim.exclude, TEXT]


def test_delayed_rendering_change_aborts_before_emptying_clipboard(sim, monkeypatch):
    sim.replace({TEXT: wide(SECRET)})
    original = sim.GetClipboardData

    def delayed(fmt):
        sim.sequence += 1
        return original(fmt)

    monkeypatch.setattr(sim, "GetClipboardData", delayed)
    assert clip.open_report(OWNER, COMMAND) is None
    assert not sim.empties and sim.content() == wide(SECRET)


@pytest.mark.parametrize("new_copy", [False, True])
def test_if_publish_and_rollback_both_fail_lease_only_allows_recovery(sim, monkeypatch, new_copy):
    sim.replace({TEXT: wide(SECRET)})
    original = sim.SetClipboardData
    monkeypatch.setattr(sim, "SetClipboardData", lambda fmt, handle: 0)
    lease = clip.open_report(OWNER, COMMAND)
    assert not lease.current() and not lease.restore()
    monkeypatch.setattr(sim, "SetClipboardData", original)
    if new_copy:
        sim.replace({TEXT: wide("more recent")})
    assert lease.restore() and not lease.current()
    assert sim.content() == wide("more recent" if new_copy else SECRET)


@pytest.mark.parametrize("command", ["", "/all 1", "/team /all 2", "/team \n", "/team x\0x", "/team " + "x"*121])
def test_commands_are_single_line_and_team_only(sim, command):
    assert clip.open_report(OWNER, command) is None
    assert clip.open_report(0, COMMAND) is None
    assert not sim.opens
