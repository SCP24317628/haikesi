"""Small local F6 diagnostic. Do not accept strings from chat or the OS."""
from collections import deque
from datetime import datetime

from .data import atomic_json


_EVENTS = frozenset({
    "draft_key", "draft_button", "draft_ready", "retained", "missing", "unconfirmed",
    "draft_wait_seats", "draft_wait_room", "draft_spectating", "draft_id_conflict",
    "draft_queue_conflict", "draft_current", "draft_expired", "draft_changed",
    "rates_visible", "rates_hidden", "rates_empty", "keys_released",
    "uncertain", "rejected", "draft_stopped", "hotkey_conflict", "manual", "automatic",
    "restore_pending", "cooldown", "roster_unavailable", "chat_open", "window_unverified",
    "busy", "query", "query_failed", "live_mismatch", "no_history", "prepared", "warning",
    "expired", "foreground_lost", "roster_changed", "disabled", "cancelled", "input_blocked",
    "invalid_format", "input_error", "open", "body", "send", "paste_attempted", "keyboard_attempted",
    "open_incomplete", "body_incomplete", "send_incomplete", "clipboard_changed",
    "open_cancelled", "body_cancelled", "send_cancelled", "restored_or_replaced",
})


class ReportStatus:
    def __init__(self, directory):
        self.path = directory / "report-status.json"
        self.entries = deque(maxlen=48)

    def record(self, event, *, seats=None, valid=None, flush=True):
        if type(event) is not str or event not in _EVENTS:
            return
        item = {"time": datetime.now().astimezone().isoformat(timespec="milliseconds"), "event": event}
        for key, count in (("seats", seats), ("valid", valid)):
            if type(count) is int and 0 <= count <= 5:
                item[key] = count
        self.entries.append(item)
        if flush:
            try:
                atomic_json(self.path, {"events": list(self.entries)})
            except OSError:
                pass  # Diagnostics must never prevent sending or releasing a key.
