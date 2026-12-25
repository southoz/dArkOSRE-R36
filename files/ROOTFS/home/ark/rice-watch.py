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
import signal
import struct
import subprocess
import sys
import time

JS_FMT = "<llhBB"
JS_SIZE = struct.calcsize(JS_FMT)
EV_BUTTON = 0x01
BTN_L, BTN_R = 6, 7  # jsdev indices (fallback)
# evdev (linux/input.h): same udev-style input RetroArch uses.
EV_FMT = "<llHHi"
EV_SIZE = struct.calcsize(EV_FMT)
EV_KEY = 0x01
EVDEV_L, EVDEV_R = 310, 311  # BTN_TL, BTN_TR
# FN / guide button: jsdev index 16 (input_menu_toggle_btn in RA's
# autoconfig, "guide" in Kodi's). Its evdev code is board-dependent:
# accept KEY_FN (464) and BTN_GUIDE (699), log everything to the
# debug file so the real code can be confirmed on device.
JS_FN = 16
EVDEV_FN = (464, 699)  # KEY_FN, BTN_GUIDE
# Absolute path: expanduser("~") silently fails (and debug() swallows
# the error) when HOME is unset, which hid every failure so far.
DEBUG_LOG = "/home/ark/.config/mupen64plus/rice-debug.log"


def debug(msg):
    try:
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
               RICE_GAME=os.path.basename(game), RICE_IN_GAME="1")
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


def main():
    game = sys.argv[1]
    debug("watch start game=%s pid=%d HOME=%s" % (game, os.getpid(), os.environ.get("HOME")))
    # evdev first (RetroArch/udev style), jsdev as fallback.
    ev_dev = os.environ.get("RICE_EVDEV_DEV")
    if not ev_dev and os.path.isdir("/dev/input"):
        ev_dev = next(("/dev/input/" + n for n in sorted(os.listdir("/dev/input"))
                       if n.startswith("event") and os.path.exists("/dev/input/" + n)), None)
    use_evdev = bool(ev_dev)
    if not use_evdev:
        js_dev = os.environ.get("RICE_JS_DEV") or next(
            (f"/dev/input/js{i}" for i in range(4) if os.path.exists(f"/dev/input/js{i}")),
            None)
        if not js_dev:
            # No input device to watch: plain launch, no supervisor.
            proc = start_emulator(game, load_state()[1])
            return proc.wait()
        dev = open(js_dev, "rb", buffering=0)
    else:
        try:
            dev = open(ev_dev, "rb", buffering=0)
            debug("opened evdev %s" % ev_dev)
        except OSError as e:
            debug("open evdev %s failed: %s - plain launch, no supervisor" % (ev_dev, e))
            return start_emulator(game, load_state()[1]).wait()
    held = set()
    combo_armed = True
    preset, aspect = load_state()
    proc = start_emulator(game, aspect)
    while True:
        if proc.poll() is not None:
            adopted = find_mupen_pid()
            if adopted and adopted != proc.pid:
                debug("adopting emulator pid %d" % adopted)
                proc = EmuProc(adopted)
            else:
                break
        fn_pressed = False
        if use_evdev:
            data = dev.read(EV_SIZE)
            if len(data) < EV_SIZE:
                time.sleep(0.02)
                continue
            _, _, ev_type, num, value = struct.unpack(EV_FMT, data)
            debug("evdev type=%d code=%d value=%d" % (ev_type, num, value))
            if ev_type != EV_KEY:
                continue
            if value == 1 and num in EVDEV_FN:
                fn_pressed = True  # FN: single press opens the menu
            if value == 1:
                held.add(num)
            else:
                held.discard(num)
        else:
            data = dev.read(JS_SIZE)
            if len(data) < JS_SIZE:
                time.sleep(0.02)
                continue
            _, _, value, ev_type, num = struct.unpack(JS_FMT, data)
            debug("js type=%d num=%d value=%d" % (ev_type, num, value))
            if ev_type != EV_BUTTON:
                continue
            if value == 1 and num == JS_FN:
                fn_pressed = True
            if value == 1:
                held.add(num)
            else:
                held.discard(num)
        shoulders = (EVDEV_L, EVDEV_R) if use_evdev else (BTN_L, BTN_R)
        held = held & set(shoulders)  # only L/R matter
        if (fn_pressed or (held >= set(shoulders) and combo_armed)):
            combo_armed = False
            frozen = freeze(proc)
            action, preset, aspect = run_menu(game, preset, aspect)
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
        if not held & set(shoulders):
            combo_armed = True
    return proc.wait()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(1)
