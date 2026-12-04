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

URGENCY = {"low": 0, "normal": 1, "critical": 2}
TIMEOUT_MS = 5000


class Unavailable(Exception):
    """The session bus or the notification service cannot be reached."""


def _gio_call(params: tuple, hints: dict) -> int:
    try:
        import gi  # noqa: PLC0415
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib  # noqa: PLC0415
    except (ImportError, ValueError) as e:
        raise Unavailable("python-gobject is not installed") from e
    variants = {}
    for key, (sig, value) in hints.items():
        variants[key] = GLib.Variant(sig, value)
    app_name, replaces_id, summary, body = params
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications", "Notify",
            GLib.Variant("(susssasa{sv}i)", (app_name, replaces_id, "", summary, body, [], variants, -1)),
            GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
    except GLib.Error as e:
        raise Unavailable(e.message or "notification service unavailable") from e
    return int(reply.unpack()[0])


def _gio_close(ids: list) -> None:
    try:
        import gi  # noqa: PLC0415
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib  # noqa: PLC0415
    except (ImportError, ValueError) as e:
        raise Unavailable("python-gobject is not installed") from e
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error as e:
        raise Unavailable(e.message or "session bus unavailable") from e
    for nid in ids:
        try:
            bus.call_sync(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications", "CloseNotification",
                GLib.Variant("(u)", (nid,)), None, Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
        except GLib.Error:
            pass  # already closed by the user, or expired: nothing to do


def build(n: dict) -> tuple[tuple, dict]:
    """Notify parameters and Omarchy hints for a validated notify command."""
    hints: dict = {"urgency": ("y", URGENCY[n["urgency"]])}
    if n["glyph"]:
        hints["omarchy-glyph"] = ("s", n["glyph"])
    actions = n["actions"]
    if actions:
        hints["omarchy-actions"] = ("s", json.dumps(actions, ensure_ascii=False, separators=(",", ":")))
        # Clicking the card runs the first action, as in omarchy-notification-send.
        hints["omarchy-exec-argv"] = ("s", json.dumps(actions[0]["argv"], ensure_ascii=False, separators=(",", ":")))
    return ("Pingarchy", n["replacesId"], n["headline"], n["body"]), hints


def send(n: dict, call=_gio_call) -> int:
    params, hints = build(n)
    return call(params, hints)


def close(ids, call=_gio_close) -> None:
    """Close these cards (ids from send) if they are still open. Only ever
    our own: the ids Notify returned for Pingarchy's cards."""
    ids = [int(i) for i in ids if 0 < int(i) <= 0xFFFFFFFF]
    if ids:
        call(ids)
