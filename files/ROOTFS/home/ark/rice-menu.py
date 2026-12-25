#!/usr/bin/env python3
"""Joystick-driven pre-launch menu for standalone Mupen64Plus + Rice.

dialog/ncurses cannot work here: the pad is not a keyboard, so no
tty keystrokes ever arrive. Input follows RetroArch instead: RA uses
input_joypad_driver = "udev", i.e. it reads /dev/input/event* (evdev),
where the D-pad is always BTN_DPAD_UP/DOWN (544/545) no matter how
the hardware presents it in the jsdev protocol. We poll evdev the
same way, stdlib only, and draw to /dev/fb0 (ANSI tty as fallback).
The old /dev/input/js* polling is kept only as a test fallback.

Prints one line on exit: "launch <preset> <aspect>" | "fps" |
"deletesave" | "quit". Exit 2 = no input device found (caller should
launch with saved settings instead of hanging).
"""
import atexit
import fcntl
import os
import select
import time
import struct
import sys

# EVIOCGRAB / EVIOCG...: exclusive input like RetroArch/ES do. Without
# this, the kernel delivers every pad event to *all* readers (menu,
# EmulationStation, SDL/Rice) at the same time.
EVIOCGRAB, EVIOCUNGRAB = 0x4601, 0x4600
_GRABBED = []


def grab(dev):
    try:
        fcntl.ioctl(dev.fileno(), EVIOCGRAB, 1)
        _GRABBED.append(dev)
    except OSError:
        pass  # e.g. test FIFOs: grab is best-effort, never fatal


def _release_all():
    for dev in _GRABBED:
        try:
            fcntl.ioctl(dev.fileno(), EVIOCUNGRAB, 1)
        except OSError:
            pass
    _GRABBED.clear()


atexit.register(_release_all)

# Kernel 4.4 32-bit timeval: sec/usec (ints), value, type, number
# = 12 bytes. "<llhBB" (20 bytes) misaligned every js event.
JS_FMT = "<iihBB"  # timeval, value, type, number
JS_SIZE = struct.calcsize(JS_FMT)
EV_BUTTON, EV_AXIS = 0x01, 0x02
# Digital input only. The pad's D-pad may be either buttons (8/9 in
# es_input.cfg) or a digital hat on axes 4 (X) / 5 (Y) — many of these
# boards use the hat form, which is why button-only handling failed.
# Analog stick axes 0-3 are deliberately ignored: they move gradually,
# while hat axes snap straight to -32767 / 0 / 32767.
BTN_UP, BTN_DOWN = 8, 9
BTN_SELECT = (0, 1, 2, 3)  # B, A, Y, X
HAT_X, HAT_Y = 4, 5
DEBUG_LOG = os.path.join(os.path.expanduser("~"),
                         ".config/mupen64plus/rice-debug.log")

TTY = os.environ.get("RICE_TTY", "/dev/tty1")
JS_DEVS = [os.environ["RICE_JS_DEV"]] if os.environ.get("RICE_JS_DEV") else [
    f"/dev/input/js{i}" for i in range(4) if os.path.exists(f"/dev/input/js{i}")]
# evdev (linux/input.h): kernel 4.4 uses a 32-bit timeval, so
# struct input_event is 16 bytes ("<iiHHi"), NOT 24. Parsing 24
# misaligns every second event (seen in rice-debug.log).
EV_FMT = "<iiHHi"
EV_SIZE = struct.calcsize(EV_FMT)
EV_KEY = 0x01
BTN_DPAD_UP, BTN_DPAD_DOWN = 544, 545
BTN_A, BTN_B, BTN_X, BTN_Y = 304, 305, 307, 308
EVDEV_KEYS = {BTN_DPAD_UP: "up", BTN_DPAD_DOWN: "down",
              BTN_A: "select", BTN_X: "select", BTN_B: "select", BTN_Y: "select"}
EV_DEVS = [os.environ["RICE_EVDEV_DEV"]] if os.environ.get("RICE_EVDEV_DEV") else [
    "/dev/input/" + n for n in sorted(os.listdir("/dev/input"))
    if n.startswith("event") and os.path.exists("/dev/input/" + n)] \
    if os.path.isdir("/dev/input") else []


def debug(msg):
    try:
        if os.path.exists(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > 65536:
            open(DEBUG_LOG, "w").close()
        with open(DEBUG_LOG, "a") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


DESCRIPTIONS = {
    "launch": ("Launch game", "Starts Mupen64Plus + Rice with the preset\nand aspect selected on the left."),
    "performance": ("Performance", "Native-resolution framebuffer, nearest\nmipmaps, fast texture loading.\nCheapest path for weak GPUs."),
    "balanced": ("Balanced", "Validated defaults on the R36 Max:\nbilinear mips, full-resolution\nframebuffer."),
    "compatibility": ("Compatibility", "No mipmaps, full TMEM emulation,\naccurate texture mapping.\nSlowest, most faithful."),
    "visual": ("Visual", "Trilinear mipmaps and 32-bit textures.\nPrettiest, if the GPU keeps up."),
    "aspect": ("Toggle aspect", "4:3 fit leaves bars top/bottom on the\nsquare panel. Widescreen fills the\npanel and stretches the image."),
    "fps": ("Toggle FPS counter", "Shows the frame rate in-game.\nUseful when a game stutters."),
    "deletesave": ("Delete this game's save", "Deletes only this ROM's save file\n(matched by ROM MD5)."),
    "quit": ("Back to EmulationStation", "Exits without launching the game."),
}

FB_DEV = os.environ.get("RICE_FB_DEV", "/dev/fb0")


def _sysint(name, default=None):
    override = os.environ.get("RICE_FB_" + name.upper())
    if override:
        try:
            return int(override)
        except ValueError:
            pass
    try:
        return int(open("/sys/class/graphics/fb0/" + name).read().strip())
    except (OSError, ValueError):
        return default


class FB:
    """Minimal direct framebuffer renderer (no SDL needed)."""

    def __init__(self):
        self.w = _sysint("xres"); self.h = _sysint("yres")
        self.bpp = _sysint("bits_per_pixel")
        if not self.w or not self.h or self.bpp not in (16, 24, 32):
            raise OSError("no usable framebuffer")
        self.bytespp = self.bpp // 8
        self.rl, self.ro = _sysint("red_length", 8), _sysint("red_offset", 16)
        self.gl, self.go = _sysint("green_length", 8), _sysint("green_offset", 8)
        self.bl, self.bo = _sysint("blue_length", 8), _sysint("blue_offset", 0)
        # ARGB framebuffers: alpha must be opaque or every pixel renders
        # transparent and the menu shows through the game (and vice versa).
        self.al, self.ao = _sysint("alpha_length", 0), _sysint("alpha_offset", 0)
        self.fd = os.open(FB_DEV, os.O_RDWR)
        debug("fb %dx%d bpp=%d alpha len=%s off=%s dev=%s" % (
            self.w, self.h, self.bpp, self.al, self.ao, FB_DEV))
        self.buf = bytearray(self.w * self.h * self.bytespp)
        here = os.path.dirname(os.path.abspath(__file__))
        import importlib.util
        spec = importlib.util.spec_from_file_location("rice_font", here + "/rice-font.py")
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        self.font = mod.FONT

    def pack(self, rgb):
        r, g, b = rgb
        pix = (((r * ((1 << self.rl) - 1) // 255) << self.ro)
               | ((g * ((1 << self.gl) - 1) // 255) << self.go)
               | ((b * ((1 << self.bl) - 1) // 255) << self.bo))
        if self.al:
            pix |= ((1 << self.al) - 1) << self.ao  # opaque alpha
        return pix

    def rect(self, x, y, w, h, rgb):
        x0, x1 = max(0, x), min(self.w, x + w)
        if x1 <= x0:
            return
        pix = self.pack(rgb).to_bytes(self.bytespp, "little")
        row = pix * (x1 - x0)
        for yy in range(max(0, y), min(self.h, y + h)):
            i = (yy * self.w + x0) * self.bytespp
            self.buf[i:i + len(row)] = row

    def text(self, x, y, s, scale=2, rgb=(207, 207, 207)):
        for ch in s.upper() if False else s:
            rows = self.font.get(ch)
            if rows:
                for ry in range(12):
                    byte = int(rows[ry * 2:ry * 2 + 2], 16)
                    for rx in range(8):
                        if byte & (1 << (7 - rx)):
                            self.rect(x + rx * scale, y + ry * scale, scale, scale, rgb)
            x += 9 * scale

    def flush(self):
        os.pwrite(self.fd, bytes(self.buf), 0)

    def probe(self):
        """Prove the framebuffer is readable/writable memory we can see.

        If writes cannot be read back, the menu would be invisible while
        still consuming input and acting (presets, deletesave, launch).
        Refuse to run in that case: raise, caller exits without grabbing
        input and without any side effects.
        """
        test = self.pack((255, 0, 0)).to_bytes(self.bytespp, "little")
        os.pwrite(self.fd, test, 0)
        got = os.pread(self.fd, self.bytespp, 0)
        if got != test:
            raise OSError("framebuffer write not readable back")
        debug("fb probe OK (readback matches)")
        self.clear()

    def clear(self):
        """Blacken the framebuffer so no menu frame survives into the game."""
        self.buf[:] = self.pack((0, 0, 0)).to_bytes(self.bytespp, "little") * (self.w * self.h)
        self.flush()

    def render_menu(self, items, sel, preset, aspect, game):
        BG, PANEL, HDR = (24, 24, 24), (34, 34, 36), (20, 20, 22)
        SEL, WHITE, DIM, ACC = (47, 111, 189), (255, 255, 255), (140, 140, 140), (125, 179, 232)
        self.rect(0, 0, self.w, self.h, BG)
        self.rect(0, 0, self.w, 52, HDR)
        self.text(16, 14, "Rice N64  -  %s" % game, 2, WHITE)
        left_w = 380 if self.w >= 640 else self.w - 32
        self.rect(16, 64, left_w, self.h - 96, PANEL)
        for i, (key, label) in enumerate(items):
            if key == "aspect":
                label = "Toggle aspect (%s)" % ("4:3 fit" if aspect == "43" else "Widescreen")
            y = 72 + i * 34
            if i == sel:
                self.rect(16, y - 4, left_w, 30, SEL)
                self.text(28, y, ("* " if key == preset else "  ") + label, 2, WHITE)
            else:
                self.text(28, y, ("* " if key == preset else "  ") + label, 2, (207, 207, 207))
        if self.w >= 640:
            self.rect(412, 64, self.w - 428, self.h - 96, PANEL)
            title, body = DESCRIPTIONS.get(items[sel][0], ("", ""))
            self.text(428, 80, title, 2, ACC)
            yy = 128
            for line in body.split("\n"):
                self.text(428, yy, line, 2, (207, 207, 207)); yy += 28
            yy += 20
            self.text(428, yy, "Preset: %s" % preset, 2, DIM); yy += 28
            self.text(428, yy, "Aspect: %s" % ("4:3 fit" if aspect == "43" else "Widescreen"), 2, DIM)
        self.text(16, self.h - 28, "D-pad: move    A/B: select", 2, DIM)
        self.flush()

    def render_confirm(self, c, game):
        self.rect(0, 0, self.w, self.h, (24, 24, 24))
        self.rect(60, 240, self.w - 120, 180, (34, 34, 36))
        self.text(80, 264, "Delete save for %s?" % game, 2, (255, 255, 255))
        self.text(80, 320, "> Yes" if c == 0 else "  Yes", 2, (255, 111, 111) if c == 0 else (207, 207, 207))
        self.text(80, 356, "> No" if c == 1 else "  No", 2, (255, 255, 255) if c == 1 else (207, 207, 207))
        self.flush()


def main():
    # RetroArch-style input first: evdev. Only if no event device opens
    # do we fall back to the jsdev protocol (used by host-side tests).
    ev_devs, js_devs = [], []
    for dev in EV_DEVS:
        try:
            ev_devs.append((dev, open(dev, "rb", buffering=0)))
            debug("opened evdev %s" % dev)  # NOT grabbed yet: see below
        except OSError as e:
            debug("open evdev %s failed: %s" % (dev, e))
    if not ev_devs:
        for dev in JS_DEVS:
            try:
                js_devs.append((dev, open(dev, "rb", buffering=0)))
                debug("opened %s" % dev)
            except OSError as e:
                debug("open %s failed: %s" % (dev, e))
    if not ev_devs and not js_devs:
        return 2
    try:
        tty_in = open(TTY, "rb", buffering=0)
    except OSError:
        tty_in = None
    # Fail-safe: prove the framebuffer is visible memory BEFORE taking
    # any input. If rendering is unusable, exit 2 with no grab, no
    # side effects: the caller launches/resumes with saved settings.
    try:
        fb = FB()
        fb.probe()
        atexit.register(fb.clear)  # never leave menu pixels behind
    except Exception as e:
        debug("framebuffer unusable: %s" % e)
        return 2

    preset = os.environ.get("RICE_PRESET", "balanced")
    aspect = os.environ.get("RICE_ASPECT", "43")
    in_game = bool(os.environ.get("RICE_IN_GAME"))
    items = [
        ("launch", "Restart with new settings" if in_game else "Launch game"),
    ] + ([("resume", "Resume game")] if in_game else []) + [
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
        # Framebuffer is proven usable (probe above); no tty fallback:
        # an invisible menu must never take input or act.
        fb.render_menu(items, sel, preset, aspect, os.environ.get("RICE_GAME", "no game"))
        debug("menu rendered (sel=%d preset=%s aspect=%s)" % (sel, preset, aspect))

    def activate():
        nonlocal sel, preset, aspect
        key = items[sel][0]
        if key == "resume":
            print("resume"); return 0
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
                fb.render_confirm(c, os.environ.get("RICE_GAME", ""))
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

    hat_locked = False  # hat must return to centre before next move

    def poll(confirm=False):
        """Wait for one move/select; return True on select, 'up'/'down' on move."""
        nonlocal hat_locked
        while True:
            fds = [f for _, f in ev_devs] + [f for _, f in js_devs] + \
                  ([tty_in] if tty_in else [])
            r, _, _ = select.select(fds, [], [], 0.1)
            for fd in r:
                if fd in (f for _, f in ev_devs):
                    # udev-style: key events only; axes/analog ignored.
                    data = fd.read(EV_SIZE)
                    if len(data) < EV_SIZE:
                        time.sleep(0.05)
                        continue
                    _, _, ev_type, code, value = struct.unpack(EV_FMT, data)
                    debug("evdev type=%d code=%d value=%d" % (ev_type, code, value))
                    if ev_type == EV_KEY and value == 1:  # edge only
                        action = EVDEV_KEYS.get(code)
                        if action == "select":
                            return True
                        if action:
                            return action
                elif fd in (f for _, f in js_devs):
                    data = fd.read(JS_SIZE)
                    if len(data) < JS_SIZE:
                        time.sleep(0.05)  # EOF/short read; never on a real js device
                        continue
                    _, _, value, ev_type, num = struct.unpack(JS_FMT, data)
                    debug("js type=%d num=%d value=%d" % (ev_type, num, value))
                    if ev_type == EV_BUTTON and value == 1:  # edge only
                        if num == BTN_UP:
                            return "up"
                        if num == BTN_DOWN:
                            return "down"
                        if num in BTN_SELECT:
                            return True
                    elif ev_type == EV_AXIS and num == HAT_Y:
                        # Digital hat: snaps to extremes, needs re-centring.
                        if abs(value) > 10000 and not hat_locked:
                            hat_locked = True
                            return "down" if value > 0 else "up"
                        if abs(value) < 10000:
                            hat_locked = False
                    # Analog stick axes (0-3) and hat X (4) ignored on purpose.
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

    render()
    # Menu is visibly on screen now: only now take exclusive input.
    for _, handle in ev_devs:
        grab(handle)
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
