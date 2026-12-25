#!/usr/bin/env python3
"""Supervisor for standalone-Rice: in-game menu via L+R combo.

Rice has no in-game menu, but the pad's FN button (jsdev 16, RA's
input_menu_toggle_btn) is not bound to any core hotkey. This watches
evdev; on FN (or the L+R fallback) it freezes the emulator (SIGSTOP),
runs rice-menu.py as an overlay, then resumes (SIGCONT) or restarts
the emulator with new settings.

Usage: rice-watch.py <game-path>
Preset/aspect changes need a restart (Rice reads them at launch);
the menu says so. SRAM is saved on graceful stop.
"""
import os
import select
import signal
import struct
import subprocess
import sys
import time

# Kernel 4.4 uses a 32-bit timeval here too: js_event is
# sec/usec (ints), value (short), type, number = 12 bytes.
# "<llhBB" (20 bytes) misaligned every event on device: axis
# values showed up as button events in rice-debug.log.
JS_FMT = "<iihBB"
JS_SIZE = struct.calcsize(JS_FMT)
EV_BUTTON = 0x01
# Shoulder jsdev indices on the GO-Super pad (confirmed in
# rice-debug.log: js num=4 on L press): L=4, R=5, L2=6, R2=7.
# The old BTN_L/BTN_R=6,7 mapped L2/R2 only, so jsdev L/R never
# matched. Normalize both interfaces to 'L'/'R' sides below.
JS_L_SIDE, JS_R_SIDE = (4, 6), (5, 7)
# evdev (linux/input.h): kernel 4.4 uses a 32-bit timeval, so
# struct input_event is 16 bytes ("<iiHHi"), NOT 24. Parsing 24
# misaligns every second event (seen in rice-debug.log).
EV_FMT = "<iiHHi"
EV_SIZE = struct.calcsize(EV_FMT)
EV_KEY = 0x01
EVDEV_L_SIDE, EVDEV_R_SIDE = (310, 314), (311, 315)  # BTN_TL/TL2, BTN_TR/TR2
# FN / guide button: the odroidgo3-joypad GPIO driver (not USB HID)
# maps the 17th button F5 to evdev 708 (BTN_TRIGGER_HAPPY5) and
# jsdev index 16. 705 is Start, 704 is Select, 706/707 are L3/R3;
# KEY_FN (464) and BTN_GUIDE (699) do not exist for this pad.
# (705 was watched for weeks by mistake: every "FN" sighting was
# actually a Start press.)
JS_FN = 16
EVDEV_FN = (708,)  # BTN_TRIGGER_HAPPY5
# Absolute path: expanduser("~") silently fails (and debug() swallows
# the error) when HOME is unset, which hid every failure so far.
DEBUG_LOG = "/home/ark/.config/mupen64plus/rice-debug.log"


def debug(msg):
    try:
        if os.path.exists(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > 65536:
            open(DEBUG_LOG, "w").close()
        with open(DEBUG_LOG, "a") as f:
            f.write("%s watch %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(os.path.expanduser("~"), ".config/mupen64plus/mupen64plus.cfg")
STATE = CFG[:-4] + "-state" if False else os.path.join(
    os.path.dirname(CFG), "rice-state")


def load_state():
    preset, aspect = "balanced", "43"
    try:
        for line in open(STATE):
            k, _, v = line.strip().partition("=")
            if k == "PRESET" and v in ("performance", "balanced", "compatibility", "visual"):
                preset = v
            if k == "ASPECT" and v in ("43", "wide"):
                aspect = v
    except OSError:
        pass
    return preset, aspect


def resolution(aspect):
    try:
        modes = open("/sys/class/graphics/fb0/modes").read()
        res = modes.split(":", 1)[1].split("p-")[0]
        xres, yres = map(int, res.split("x"))
    except Exception:
        xres, yres = 720, 720
    if aspect == "wide":
        return "%dx%d" % (xres, yres)
    if xres * 3 < yres * 4:
        return "%dx%d" % (xres, xres * 3 // 4)
    return "%dx%d" % (yres * 4 // 3, yres)


def find_mupen_pid(exclude=None):
    """Find the real emulator process, even behind a wrapper script.

    If /opt/mupen64plus/mupen64plus is a wrapper that execs/spawns the
    real binary and exits, the Popen child dies instantly while the
    game keeps running orphaned - EmulationStation then returns to its
    menu and BOTH take input and sound. Track by /proc instead.
    """
    best = None
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == exclude or int(name) == os.getpid():
            continue
        try:
            parts = open("/proc/%s/cmdline" % name, "rb").read().split(b"\0")
        except OSError:
            continue
        if parts and (parts[0].endswith(b"mupen64plus") or b"--plugindir" in parts):
            if b"rice" in b" ".join(parts).lower() or best is None:
                best = int(name)
    return best


class EmuProc:
    """Minimal Popen-like handle around a pid (adopted or direct)."""

    def __init__(self, pid, popen=None):
        self.pid, self._popen = pid, popen

    def poll(self):
        if self._popen is not None:
            return self._popen.poll()
        try:
            state = open("/proc/%d/stat" % self.pid).read().rsplit(") ", 1)[1][0]
        except OSError:
            return 0
        return 0 if state == "Z" else None

    def send_signal(self, sig):
        os.kill(self.pid, sig)

    def kill(self):
        os.kill(self.pid, signal.SIGKILL)

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while self.poll() is None:
            if deadline and time.time() > deadline:
                raise subprocess.TimeoutExpired("mupen64plus", timeout)
            time.sleep(0.05)
        if self._popen is not None:
            return self._popen.wait()
        return 0


def start_emulator(game, aspect):
    popen = subprocess.Popen([
        "/opt/mupen64plus/mupen64plus", "--fullscreen",
        "--resolution", resolution(aspect),
        "--plugindir", "/opt/mupen64plus",
        "--gfx", "mupen64plus-video-rice.so",
        "--corelib", "/opt/mupen64plus/libmupen64plus.so.2",
        "--datadir", "/opt/mupen64plus", game])
    time.sleep(0.3)
    if popen.poll() is not None:
        # Wrapper exited: adopt the real binary if one is running.
        adopted = find_mupen_pid(exclude=popen.pid)
        if adopted:
            debug("adopted emulator pid %d (wrapper exited)" % adopted)
            return EmuProc(adopted)
        debug("emulator exited immediately (rc=%s)" % popen.returncode)
    return EmuProc(popen.pid, popen)


def stop_gracefully(proc):
    if proc.poll() is not None:
        return
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def is_stopped(proc):
    """True only if the process is really in state T (stopped)."""
    try:
        return open("/proc/%d/stat" % proc.pid).read().rsplit(") ", 1)[1][0] == "T"
    except OSError:
        return False


def freeze(proc):
    """SIGSTOP and verify. Returns True if the emulator is really frozen."""
    for _ in range(5):
        if proc.poll() is not None:
            return False
        proc.send_signal(signal.SIGSTOP)
        time.sleep(0.1)
        if is_stopped(proc):
            debug("emulator %d stopped" % proc.pid)
            return True
    debug("emulator %d did NOT stop" % proc.pid)
    return False


def run_menu(game, preset, aspect):
    env = dict(os.environ, RICE_PRESET=preset, RICE_ASPECT=aspect,
               RICE_GAME=os.path.basename(game), RICE_IN_GAME="1",
               SDL_VIDEODRIVER="kmsdrm")
    r = subprocess.run([sys.executable, HERE + "/rice-menu.py"], env=env,
                       capture_output=True, text=True)
    if r.returncode == 2:  # no input device: resume, don't disturb
        return "resume", preset, aspect
    if r.returncode == 1 or not r.stdout.strip():
        return "quit", preset, aspect
    parts = r.stdout.split()
    if parts[0] == "resume":
        return "resume", preset, aspect
    if parts[0] == "launch" and len(parts) >= 3:
        return "restart", parts[1], parts[2]
    if parts[0] in ("fps", "deletesave"):
        return parts[0], preset, aspect
    return "resume", preset, aspect


def _dev_name(path):
    try:
        for line in open("/sys/class/input/%s/device/uevent" % os.path.basename(path)):
            if line.startswith("NAME="):
                return line[5:].strip().strip('"')
    except OSError:
        pass
    return "?"


def main():
    game = sys.argv[1]
    debug("watch start game=%s pid=%d HOME=%s" % (game, os.getpid(), os.environ.get("HOME")))
    # RetroArch/udev style: open ALL /dev/input/event* devices. The pad
    # is not necessarily event0 (event0 was a keyboard-like device on
    # device: no events ever arrived, FN never triggered).
    devs = []  # (fd, path, kind) kind: "ev" or "js"
    if os.environ.get("RICE_EVDEV_DEV"):
        candidates = [os.environ["RICE_EVDEV_DEV"]]
    elif os.path.isdir("/dev/input"):
        candidates = ["/dev/input/" + n for n in sorted(os.listdir("/dev/input"))
                      if n.startswith("event") and os.path.exists("/dev/input/" + n)]
    else:
        candidates = []
    for path in candidates:
        try:
            devs.append((os.open(path, os.O_RDONLY | os.O_NONBLOCK), path, "ev"))
            debug("opened evdev %s (%s)" % (path, _dev_name(path)))
        except OSError as e:
            debug("open evdev %s failed: %s" % (path, e))
    # Also watch jsdev in parallel: FN arrived on evdev only once in
    # testing (code 705); as a joystick button (index 16) it may be
    # the reliable source. Both feed the same trigger logic below.
    if not os.environ.get("RICE_EVDEV_DEV"):
        js_paths = [os.environ["RICE_JS_DEV"]] if os.environ.get("RICE_JS_DEV") else \
            [f"/dev/input/js{i}" for i in range(4) if os.path.exists(f"/dev/input/js{i}")]
        for js_path in js_paths:
            if os.path.exists(js_path):
                try:
                    devs.append((os.open(js_path, os.O_RDONLY | os.O_NONBLOCK), js_path, "js"))
                    debug("opened jsdev %s" % js_path)
                except OSError as e:
                    debug("open jsdev %s failed: %s" % (js_path, e))
    if not devs:
        debug("no input device: plain launch, no supervisor")
        proc = start_emulator(game, load_state()[1])
        return proc.wait()
    held = set()
    combo_armed = True
    last_x = 0.0  # monotonic time of previous X press (double-tap)
    preset, aspect = load_state()
    proc = start_emulator(game, aspect)
    # Triggers: Select+R3 held together (primary: both arrive
    # reliably on this board, R3 is unbound in Rice; FN 708 never
    # arrives at all, so the F5 GPIO is likely unwired), FN single
    # press (bonus only), any left + any right shoulder, or X
    # double-tap. Start+X was dropped: Start opens the game's own
    # pause menu, X is mapped in-game.
    while True:
        if proc.poll() is not None:
            adopted = find_mupen_pid()
            if adopted and adopted != proc.pid:
                debug("adopting emulator pid %d" % adopted)
                proc = EmuProc(adopted)
            else:
                break
        try:
            ready, _, _ = select.select([fd for fd, _, _ in devs], [], [], 0.1)
        except (OSError, ValueError):
            break
        if not ready:
            continue
        fn_pressed = x_double = False
        for fd in ready:
            kind = next(k for f, _, k in devs if f == fd)
            try:
                data = os.read(fd, 4096)
            except BlockingIOError:
                continue
            except OSError:
                continue
            size = EV_SIZE if kind == "ev" else JS_SIZE
            for off in range(0, len(data) - size + 1, size):
                if kind == "ev":
                    _, _, ev_type, num, value = struct.unpack(EV_FMT, data[off:off + size])
                    if ev_type != EV_KEY:
                        continue  # axes/SYN: no log, no handling
                    debug("evdev %s type=%d code=%d value=%d" % (next(p for f, p, _ in devs if f == fd), ev_type, num, value))
                    if value == 1 and num in EVDEV_FN:
                        fn_pressed = True  # FN: single press opens the menu
                    if num in EVDEV_L_SIDE:
                        name = "L"
                    elif num in EVDEV_R_SIDE:
                        name = "R"
                    elif num == 704:  # BTN_TRIGGER_HAPPY1 = Select
                        name = "select"
                    elif num == 707:  # BTN_TRIGGER_HAPPY4 = R3
                        name = "r3"
                    elif num == 307:  # BTN_X
                        name = "x"
                    else:
                        name = None
                else:
                    _, _, value, ev_type, num = struct.unpack(JS_FMT, data[off:off + size])
                    if ev_type != EV_BUTTON:
                        continue  # axes: no log, no handling
                    debug("js type=%d num=%d value=%d" % (ev_type, num, value))
                    if value == 1 and num == JS_FN:
                        fn_pressed = True  # FN: single press opens the menu
                    if num in JS_L_SIDE:
                        name = "L"
                    elif num in JS_R_SIDE:
                        name = "R"
                    elif num == 12:  # Select
                        name = "select"
                    elif num == 15:  # R3
                        name = "r3"
                    elif num == 2:  # X
                        name = "x"
                    else:
                        name = None
                if name == "x":
                    if value == 1:
                        now = time.monotonic()
                        if now - last_x <= 0.35:
                            x_double = True
                        last_x = now
                    continue
                if name is None:
                    continue  # only combo buttons matter
                if value == 1:
                    held.add(name)
                else:
                    held.discard(name)
        if fn_pressed or x_double or (({"L", "R"} <= held
                                       or {"select", "r3"} <= held)
                                      and combo_armed):
            combo_armed = False
            debug("trigger: opening menu (fn=%s x_double=%s held=%s)" % (fn_pressed, x_double, sorted(held)))
            frozen = freeze(proc)
            action, preset, aspect = run_menu(game, preset, aspect)
            debug("menu returned: action=%s preset=%s aspect=%s frozen=%s" % (action, preset, aspect, frozen))
            if action == "resume" and frozen:
                proc.send_signal(signal.SIGCONT)
            elif action == "resume":
                # Freeze failed: do not resume a half-running game under
                # a menu; restart cleanly instead.
                stop_gracefully(proc)
                proc = start_emulator(game, aspect)
            elif action == "quit":
                stop_gracefully(proc)
                break
            elif action in ("restart", "fps", "deletesave"):
                # Apply via rice-menu.sh, then relaunch.
                if action == "restart":
                    subprocess.run(["/bin/bash", HERE + "/rice-menu.sh",
                                    "--apply", preset, aspect],
                                   capture_output=True)
                elif action == "fps":
                    subprocess.run(["/bin/bash", HERE + "/rice-menu.sh",
                                    "--toggle-fps"], capture_output=True)
                elif action == "deletesave":
                    subprocess.run(["/bin/bash", HERE + "/rice-menu.sh",
                                    "--deletesave", game], capture_output=True)
                stop_gracefully(proc)
                proc = start_emulator(game, aspect)
        if not held & {"L", "R", "select", "r3"}:
            combo_armed = True
    for fd, _, _ in devs:
        try:
            os.close(fd)
        except OSError:
            pass
    return proc.wait()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(1)
