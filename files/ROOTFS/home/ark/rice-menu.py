#!/usr/bin/env python3
"""Joystick-driven pre-launch menu for standalone Mupen64Plus + Rice.

dialog/ncurses cannot work here: the R36 Max D-pad/buttons are a
joystick (/dev/input/js0), not a keyboard, so no tty keystrokes ever
arrive. This reads the raw joystick protocol (stdlib only) and draws
ANSI text to /dev/tty1. USB keyboards are also accepted as a fallback.

Prints one line on exit: "launch <preset> <aspect>" | "fps" |
"deletesave" | "quit". Exit 2 = no input device found (caller should
launch with saved settings instead of hanging).
"""
import os
import select
import time
import struct
import sys

JS_FMT = "<llhBB"  # timeval, value, type, number
JS_SIZE = struct.calcsize(JS_FMT)
EV_BUTTON = 0x01
# Digital D-pad / buttons only (es_input.cfg, GO-Super Gamepad).
# Axes 0-3 are analog sticks and are deliberately ignored.
BTN_UP, BTN_DOWN = 8, 9
BTN_SELECT = (0, 1)  # B, A

TTY = os.environ.get("RICE_TTY", "/dev/tty1")
JS_DEV = os.environ.get("RICE_JS_DEV") or next(
    (f"/dev/input/js{i}" for i in range(4) if os.path.exists(f"/dev/input/js{i}")),
    None,
)


def draw(lines, sel):
    out = ["\x1b[H\x1b[2J", "\x1b[?25l"]
    for i, line in enumerate(lines):
        out.append("\x1b[%d;1H%s" % (i + 1, line))
    out.append("\x1b[?25h")
    with open(TTY, "w") as tty:
        tty.write("".join(out))


def main():
    if not JS_DEV:
        return 2
    try:
        js = open(JS_DEV, "rb", buffering=0)
    except OSError:
        return 2
    try:
        tty_in = open(TTY, "rb", buffering=0)
    except OSError:
        tty_in = None

    preset = os.environ.get("RICE_PRESET", "balanced")
    aspect = os.environ.get("RICE_ASPECT", "43")
    items = [
        ("launch", "Launch game"),
        ("performance", "Performance (fastest)"),
        ("balanced", "Balanced (default)"),
        ("compatibility", "Compatibility (slowest)"),
        ("visual", "Visual (prettiest)"),
        ("aspect", "Toggle aspect (%s)" % ("4:3 fit" if aspect == "43" else "Widescreen")),
        ("fps", "Toggle FPS counter"),
        ("deletesave", "Delete this game's save"),
        ("quit", "Back to EmulationStation"),
    ]
    sel = 0

    def render():
        aspect_label = "4:3 fit" if aspect == "43" else "Widescreen (full panel)"
        lines = ["Rice N64 - %s" % os.environ.get("RICE_GAME", "no game"),
                 "Preset: %s   Aspect: %s" % (preset, aspect_label), ""]
        for i, (key, label) in enumerate(items):
            mark = "*" if key == preset else " "
            lines.append(("%s %s %s" % (">" if i == sel else " ", mark, label))[:70])
        lines.append("")
        lines.append("D-pad: move    A/B: select")
        draw(lines, sel)

    def activate():
        nonlocal sel, preset, aspect
        key = items[sel][0]
        if key in ("performance", "balanced", "compatibility", "visual"):
            preset = key
        elif key == "aspect":
            aspect = "wide" if aspect == "43" else "43"
        elif key == "fps":
            print("fps"); return 0
        elif key == "deletesave":
            # Confirm sub-screen: same navigation, two choices.
            c = 0
            while True:
                draw(["Delete save for %s?" % os.environ.get("RICE_GAME", ""),
                      "", "> Yes" if c == 0 else "  Yes", "> No" if c == 1 else "  No",
                      "", "D-pad: move    A/B: select"], c)
                ev = poll()
                if ev in ("up", "down"):
                    c ^= 1
                elif ev == "quit":
                    return 1
                elif ev is True:
                    if c == 0:
                        print("deletesave"); return 0
                    break
        elif key == "quit":
            print("quit"); return 1
        elif key == "launch":
            print("launch %s %s" % (preset, aspect)); return 0
        render()
        return None

    def poll(confirm=False):
        """Wait for one move/select; return True on select, 'up'/'down' on move."""
        while True:
            fds = [js] + ([tty_in] if tty_in else [])
            r, _, _ = select.select(fds, [], [], 0.1)
            for fd in r:
                if fd is js:
                    data = js.read(JS_SIZE)
                    if len(data) < JS_SIZE:
                        time.sleep(0.05)  # EOF/short read; never on a real js device
                        continue
                    _, _, value, ev_type, num = struct.unpack(JS_FMT, data)
                    if ev_type == EV_BUTTON and value == 1:  # edge only
                        if num == BTN_UP:
                            return "up"
                        if num == BTN_DOWN:
                            return "down"
                        if num in BTN_SELECT:
                            return True
                    # All axis events (analog sticks) ignored on purpose.
                else:  # keyboard fallback
                    data = fd.read(16)
                    if b"\x1b[A" in data or data in (b"w", b"W", b"k", b"K"):
                        return "up"
                    if b"\x1b[B" in data or data in (b"s", b"S", b"j", b"J"):
                        return "down"
                    if data in (b"\r", b"\n", b" ", b"y", b"Y"):
                        return True
                    if data in (b"q", b"Q", b"\x1b"):
                        return "quit"
            if not confirm:
                pass

    render()
    while True:
        ev = poll()
        if ev == "quit":
            print("quit"); return 1
        if ev == "up":
            sel = (sel - 1) % len(items); render()
        elif ev == "down":
            sel = (sel + 1) % len(items); render()
        elif ev is True:
            rc = activate()
            if rc is not None:
                return rc
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(1)
