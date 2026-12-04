"""Desktop notifications over the session bus.

The text of a notification (repository names, issue and pull request titles)
goes straight to org.freedesktop.Notifications as D-Bus parameters. It never
reaches a command line, where other local users could read it from /proc.
This is the call omarchy-notification-send makes, including Omarchy's own
hints for the glyph and the card's actions, minus the busctl process.

PyGObject (python-gobject) is part of Omarchy's base install. It is imported
on first use so the rest of the backend runs, and its tests pass, without it.
"""

from __future__ import annotations

import json
import threading

URGENCY = {"low": 0, "normal": 1, "critical": 2}
TIMEOUT_MS = 5000
BUS_NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
IFACE = "org.freedesktop.Notifications"
# What a withdrawn card is replaced with: nothing about any account, in no
# language (the shell words everything else).
NEUTRAL = "Pingarchy"
# How long a card about an account stays up. Always a set time, never
# "until dismissed" (critical): while Omarchy is quiet (Do Not Disturb, a
# fullscreen window) it keeps a card already on screen as it is, deaf to its
# sender's updates and close, so after an account switch only its own expiry
# takes it away. 30 s is the longest Omarchy grants.
EXPIRE_MS = 8000
URGENT_EXPIRE_MS = 30000


class Unavailable(Exception):
    """The session bus or the notification service cannot be reached."""


def _gi():
    try:
        import gi  # noqa: PLC0415
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib  # noqa: PLC0415
    except (ImportError, ValueError) as e:
        raise Unavailable("python-gobject is not installed") from e
    return Gio, GLib


def _bus(Gio, GLib):
    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error as e:
        raise Unavailable(e.message or "session bus unavailable") from e


def _notify_call(bus, Gio, GLib, params: tuple, hints: dict, expire_ms: int = -1) -> int:
    variants = {key: GLib.Variant(sig, value) for key, (sig, value) in hints.items()}
    app_name, replaces_id, summary, body = params
    reply = bus.call_sync(
        BUS_NAME, PATH, IFACE, "Notify",
        GLib.Variant("(susssasa{sv}i)", (app_name, replaces_id, "", summary, body, [], variants, expire_ms)),
        GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
    return int(reply.unpack()[0])


def _gio_call(params: tuple, hints: dict, expire_ms: int = -1) -> int:
    Gio, GLib = _gi()
    bus = _bus(Gio, GLib)
    try:
        return _notify_call(bus, Gio, GLib, params, hints, expire_ms)
    except GLib.Error as e:
        raise Unavailable(e.message or "notification service unavailable") from e


def withdraw_hints() -> dict:
    return {"urgency": ("y", URGENCY["low"]), "transient": ("b", True)}


def _gio_withdraw(ids: list) -> None:
    Gio, GLib = _gi()
    bus = _bus(Gio, GLib)
    for nid in ids:
        try:
            # First overwrite the card in place: a card already on screen
            # outlives its sender's close in Omarchy, so it must stop showing
            # the text first. Transient, so the server also drops the stored
            # copy. Then close it, so one not yet shown never appears.
            shown = _notify_call(bus, Gio, GLib, ("Pingarchy", nid, NEUTRAL, ""), withdraw_hints(), 1000)
            bus.call_sync(BUS_NAME, PATH, IFACE, "CloseNotification", GLib.Variant("(u)", (shown,)),
                          None, Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
        except GLib.Error:
            pass  # the service went away: nothing left to show it


def build(n: dict) -> tuple[tuple, dict, int]:
    """Notify parameters, Omarchy hints and expiry (ms, -1 = the server's
    default) for a validated notify command."""
    urgency, expire_ms = n["urgency"], -1
    if n.get("account"):
        # About a GitHub account (titles, repositories): the server must not
        # keep it in its history or restore it after a restart. The panel
        # holds everything; the card is only the alert. And it always times
        # out on its own (see EXPIRE_MS): an urgent one stays longer, but is
        # not critical, which would wait until dismissed.
        hints_extra = {"transient": ("b", True)}
        if urgency == "critical":
            urgency, expire_ms = "normal", URGENT_EXPIRE_MS
        else:
            expire_ms = EXPIRE_MS
    else:
        hints_extra = {}
    hints: dict = {"urgency": ("y", URGENCY[urgency])}
    hints.update(hints_extra)
    if n["glyph"]:
        hints["omarchy-glyph"] = ("s", n["glyph"])
    actions = n["actions"]
    if actions:
        hints["omarchy-actions"] = ("s", json.dumps(actions, ensure_ascii=False, separators=(",", ":")))
        # Clicking the card runs the first action, as in omarchy-notification-send.
        hints["omarchy-exec-argv"] = ("s", json.dumps(actions[0]["argv"], ensure_ascii=False, separators=(",", ":")))
    return ("Pingarchy", n["replacesId"], n["headline"], n["body"]), hints, expire_ms


def send(n: dict, call=_gio_call) -> int:
    params, hints, expire_ms = build(n)
    return call(params, hints, expire_ms)


def withdraw(ids, call=_gio_withdraw) -> None:
    """Take these cards (ids from send, still open) off the screen without
    leaving their text anywhere: each is replaced in place by a neutral,
    transient card, which is then closed. While Omarchy is quiet it keeps a
    card already on screen as it is; that one still leaves on its own
    within its expiry (EXPIRE_MS). Only ever our own: ids Notify
    returned for Pingarchy's cards, and the watcher has not seen closed."""
    ids = [int(i) for i in ids if 0 < int(i) <= 0xFFFFFFFF]
    if ids:
        call(ids)


class ClosedWatcher:
    """Reports each NotificationClosed from the notification service, so the
    backend knows which of its cards are still open, and a withdrawal never
    replaces one that is already gone (that would show a new card)."""

    def __init__(self, on_closed):
        self.on_closed = on_closed

    def start(self) -> bool:
        try:
            Gio, GLib = _gi()
        except Unavailable:
            return False
        ready, ok = threading.Event(), []

        def signal(_conn, _sender, _path, _iface, _name, params, *_):
            try:
                self.on_closed(int(params.unpack()[0]))
            except Exception:
                pass  # never let a bad signal end the loop

        def run():
            ctx = GLib.MainContext.new()
            ctx.push_thread_default()
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.signal_subscribe(BUS_NAME, IFACE, "NotificationClosed", PATH, None,
                                     Gio.DBusSignalFlags.NONE, signal)
                ok.append(True)
            except GLib.Error:
                return
            finally:
                ready.set()
            GLib.MainLoop.new(ctx, False).run()

        threading.Thread(target=run, name="notify-watch", daemon=True).start()
        ready.wait(TIMEOUT_MS / 1000)
        return bool(ok)
