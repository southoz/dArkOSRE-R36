#!/usr/bin/env python3
"""Rice N64 menu (pre-launch and in-game overlay).

Rendering/input: SDL2 via ctypes, SDL_VIDEODRIVER=kmsdrm. The R36 Max
has no fbdev (pure DRM/KMS), so raw /dev/fb0 writes are never scanned
out while SDL holds the DRM master; a console/tty menu is a fallback
only. An SDL2 window takes DRM master like EmulationStation and Rice
do. The caller must ensure no other SDL process holds the display:
pre-launch this is the gap between ES and Rice; in-game rice-watch.py
terminates the emulator first (SIGSTOP does not release DRM master).

Prints one line on exit: "launch <preset> <aspect>" | "resume" |
"fps" | "deletesave" | "quit". Exit 0 = action taken, 1 = quit to
EmulationStation, 2 = SDL/joystick unavailable (launch with saved
settings, no side effects).
"""

import ctypes
import importlib.util
import os
import sys
import time

DEBUG_LOG = os.path.join(os.path.expanduser("~"),
                         ".config/mupen64plus/rice-debug.log")


def debug(msg):
    try:
        if os.path.exists(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > 65536:
            open(DEBUG_LOG, "w").close()
        with open(DEBUG_LOG, "a") as f:
            f.write("%s menu %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


DESCRIPTIONS = {
    "launch": ("Launch game", "Starts Mupen64Plus + Rice with the preset\nand aspect selected on the left."),
    "performance": ("Performance", "Native-resolution framebuffer, nearest\nmipmaps, fast texture loading.\nCheapest path for weak GPUs."),
    "balanced": ("Balanced", "Validated defaults on the R36 Max:\nbilinear mips, full-resolution\nframebuffer."),
    "compatibility": ("Compatibility", "No mips, full TMEM emulation,\naccurate texture mapping.\nSlowest, most faithful."),
    "visual": ("Visual", "Trilinear mips and 32-bit textures.\nPrettiest, if the GPU keeps up."),
    "aspect": ("Toggle aspect", "4:3 fit leaves bars top/bottom on the\nsquare panel. Widescreen fills the\npanel and stretches the image."),
    "fps": ("Toggle FPS counter", "Shows the frame rate in-game.\nUseful when a game stutters."),
    "deletesave": ("Delete this game's save", "Deletes only this ROM's save file\n(matched by ROM MD5)."),
    "quit": ("Back to EmulationStation", "Exits without launching the game."),
}

# Digital input only: D-pad buttons 8/9, face buttons 0-3 (B/A/Y/X),
# hat on axes 4/5 as fallback. Analog stick axes 0-3 are ignored.
BTN_UP, BTN_DOWN = 8, 9
BTN_SELECT = (0, 1, 2, 3)
HAT_Y = 5

SDL_INIT_VIDEO = 0x20
SDL_INIT_JOYSTICK = 0x200
SDL_WINDOW_FULLSCREEN_DESKTOP = 0x1000
SDL_RENDERER_SOFTWARE = 0x1
SDL_BLENDMODE_BLEND = 1
SDL_PIXELFORMAT_ARGB8888 = 0x21020205

EV_KEYDOWN = 0x300
EV_JOYAXISMOTION = 0x600
EV_JOYHATMOTION = 0x602
EV_JOYBUTTONDOWN = 0x603

SDLK_UP, SDLK_DOWN = 1073742041, 1073742044
SDLK_RETURN, SDLK_ESCAPE, SDLK_Q = 13, 27, 113


class SDL_Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int),
                ("w", ctypes.c_int), ("h", ctypes.c_int)]


class SDL_Surface(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint), ("format", ctypes.c_void_p),
                ("w", ctypes.c_int), ("h", ctypes.c_int),
                ("pitch", ctypes.c_int), ("pixels", ctypes.c_void_p)]


def _load_sdl():
    lib = ctypes.CDLL("libSDL2-2.0.so.0")
    lib.SDL_Init.restype = ctypes.c_int
    lib.SDL_CreateWindow.restype = ctypes.c_void_p
    lib.SDL_CreateWindow.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_uint]
    lib.SDL_CreateRenderer.restype = ctypes.c_void_p
    lib.SDL_CreateRenderer.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                       ctypes.c_uint]
    lib.SDL_CreateRGBSurfaceWithFormat.restype = ctypes.c_void_p
    lib.SDL_CreateRGBSurfaceWithFormat.argtypes = [ctypes.c_uint,
                                                   ctypes.c_int, ctypes.c_int,
                                                   ctypes.c_int, ctypes.c_uint]
    lib.SDL_CreateTextureFromSurface.restype = ctypes.c_void_p
    lib.SDL_CreateTextureFromSurface.argtypes = [ctypes.c_void_p,
                                                 ctypes.c_void_p]
    lib.SDL_GetDisplayBounds.restype = ctypes.c_int
    lib.SDL_GetDisplayBounds.argtypes = [ctypes.c_int,
                                         ctypes.POINTER(SDL_Rect)]
    lib.SDL_NumJoysticks.restype = ctypes.c_int
    lib.SDL_JoystickOpen.restype = ctypes.c_void_p
    lib.SDL_JoystickOpen.argtypes = [ctypes.c_int]
    lib.SDL_PollEvent.restype = ctypes.c_int
    lib.SDL_PollEvent.argtypes = [ctypes.c_char_p]
    return lib


class Menu:
    def __init__(self):
        self.lib = _load_sdl()
        if self.lib.SDL_Init(SDL_INIT_VIDEO | SDL_INIT_JOYSTICK) != 0:
            debug("SDL_Init failed: %s" % self.lib.SDL_GetError().decode(
                errors="replace") if hasattr(self.lib, "SDL_GetError") else
                "SDL_Init failed")
            raise OSError("SDL_Init failed")
        bounds = SDL_Rect()
        if self.lib.SDL_GetDisplayBounds(0, ctypes.byref(bounds)) != 0 or \
                bounds.w <= 0:
            bounds.x, bounds.y, bounds.w, bounds.h = 0, 0, 720, 720
        self.w, self.h = bounds.w, bounds.h
        self.win = self.lib.SDL_CreateWindow(
            b"Rice N64", bounds.x, bounds.y, self.w, self.h,
            SDL_WINDOW_FULLSCREEN_DESKTOP)
        if not self.win:
            raise OSError("SDL_CreateWindow failed (DRM master busy?)")
        self.rend = self.lib.SDL_CreateRenderer(
            self.win, -1, SDL_RENDERER_SOFTWARE)
        if not self.rend:
            raise OSError("SDL_CreateRenderer failed")
        if self.lib.SDL_NumJoysticks() <= 0:
            debug("no SDL joystick")
            raise OSError("no SDL joystick")
        if not self.lib.SDL_JoystickOpen(0):
            raise OSError("SDL_JoystickOpen failed")
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location(
            "rice_font", here + "/rice-font.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.font = mod.FONT
        self._tex = {}
        debug("sdl menu %dx%d" % (self.w, self.h))

    def close(self):
        try:
            self.lib.SDL_DestroyRenderer(self.rend)
            self.lib.SDL_DestroyWindow(self.win)
            self.lib.SDL_Quit()
        except Exception:
            pass

    # -- drawing -----------------------------------------------------
    def rect(self, x, y, w, h, rgb):
        self.lib.SDL_SetRenderDrawColor(self.rend, *rgb, 255)
        self.lib.SDL_RenderFillRect(self.rend, ctypes.byref(SDL_Rect(x, y, w, h)))

    def _text_texture(self, s, scale, rgb):
        key = (s, scale, rgb)
        if key in self._tex:
            return self._tex[key]
        w = max(1, len(s) * 9 * scale)
        h = 12 * scale
        surf = self.lib.SDL_CreateRGBSurfaceWithFormat(
            0, w, h, 32, SDL_PIXELFORMAT_ARGB8888)
        if not surf:
            return None
        self.lib.SDL_SetSurfaceBlendMode(surf, SDL_BLENDMODE_BLEND)
        self.lib.SDL_LockSurface(surf)
        pixels = ctypes.cast(SDL_Surface.from_address(surf).pixels,
                             ctypes.POINTER(ctypes.c_uint32))
        color = (255 << 24) | (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]
        for ci, ch in enumerate(s):
            rows = self.font.get(ch)
            if not rows:
                continue
            for ry in range(12):
                byte = int(rows[ry * 2:ry * 2 + 2], 16)
                for rx in range(8):
                    if byte & (1 << (7 - rx)):
                        for sy in range(scale):
                            base = ((ry * scale + sy) * w
                                    + ci * 9 * scale + rx * scale)
                            for sx in range(scale):
                                pixels[base + sx] = color
        self.lib.SDL_UnlockSurface(surf)
        tex = self.lib.SDL_CreateTextureFromSurface(self.rend, surf)
        self.lib.SDL_FreeSurface(surf)
        self._tex[key] = tex
        return tex

    def text(self, x, y, s, scale=2, rgb=(207, 207, 207)):
        tex = self._text_texture(s, scale, rgb)
        if tex:
            self.lib.SDL_RenderCopy(
                self.rend, tex, None,
                ctypes.byref(SDL_Rect(x, y, len(s) * 9 * scale,
                                      12 * scale)))

    def render_menu(self, items, sel, preset, aspect, game):
        self.rect(0, 0, self.w, self.h, (24, 24, 24))
        self.rect(0, 0, self.w, 52, (20, 20, 22))
        self.text(16, 14, "Rice N64  -  %s" % game, 2, (255, 255, 255))
        left_w = 380 if self.w >= 640 else self.w - 32
        self.rect(16, 64, left_w, self.h - 96, (34, 34, 36))
        for i, (key, label) in enumerate(items):
            if key == "aspect":
                label = "Toggle aspect (%s)" % ("4:3 fit" if aspect == "43"
                                               else "Widescreen")
            y = 72 + i * 34
            if i == sel:
                self.rect(16, y - 4, left_w, 30, (47, 111, 189))
                self.text(28, y, ("* " if key == preset else "  ") + label,
                          2, (255, 255, 255))
            else:
                self.text(28, y, ("* " if key == preset else "  ") + label,
                          2, (207, 207, 207))
        if self.w >= 640:
            self.rect(412, 64, self.w - 428, self.h - 96, (34, 34, 36))
            title, body = DESCRIPTIONS.get(items[sel][0], ("", ""))
            self.text(428, 80, title, 2, (125, 179, 232))
            yy = 128
            for line in body.split("\n"):
                self.text(428, yy, line, 2, (207, 207, 207))
                yy += 28
            yy += 20
            self.text(428, yy, "Preset: %s" % preset, 2, (140, 140, 140))
            yy += 28
            self.text(428, yy, "Aspect: %s" % ("4:3 fit" if aspect == "43"
                                               else "Widescreen"),
                      2, (140, 140, 140))
        self.text(16, self.h - 28, "D-pad: move    A/B: select", 2,
                  (140, 140, 140))
        self.lib.SDL_RenderPresent(self.rend)
        debug("menu rendered (sel=%d preset=%s aspect=%s)"
              % (sel, preset, aspect))

    def render_confirm(self, c, game):
        self.rect(0, 0, self.w, self.h, (24, 24, 24))
        self.rect(60, 240, self.w - 120, 180, (34, 34, 36))
        self.text(80, 264, "Delete save for %s?" % game, 2, (255, 255, 255))
        self.text(80, 320, "> Yes" if c == 0 else "  Yes", 2,
                  (255, 111, 111) if c == 0 else (207, 207, 207))
        self.text(80, 356, "> No" if c == 1 else "  No", 2,
                  (255, 111, 111) if c == 1 else (207, 207, 207))
        self.lib.SDL_RenderPresent(self.rend)

    # -- input -------------------------------------------------------
    def poll(self):
        """Wait for one move/select; return True on select, 'up'/'down'
        on move, 'quit' on Escape/q."""
        hat_locked = False
        while True:
            buf = ctypes.create_string_buffer(56)
            if not self.lib.SDL_PollEvent(buf):
                time.sleep(0.01)
                continue
            etype = ctypes.unpack_from("<I", buf.raw, 0)[0]
            if etype == EV_JOYBUTTONDOWN:
                button = buf.raw[8]
                if button == BTN_UP:
                    return "up"
                if button == BTN_DOWN:
                    return "down"
                if button in BTN_SELECT:
                    return True
            elif etype == EV_JOYHATMOTION:
                value = buf.raw[9]  # 1=up 2=right 4=down 8=left
                if value & 1 and not hat_locked:
                    hat_locked = True
                    return "up"
                if value & 4 and not hat_locked:
                    hat_locked = True
                    return "down"
                if value == 0:
                    hat_locked = False
            elif etype == EV_KEYDOWN:
                key = ctypes.unpack_from("<I", buf.raw, 16)[0]
                if key == SDLK_UP:
                    return "up"
                if key == SDLK_DOWN:
                    return "down"
                if key in (SDLK_RETURN,):
                    return True
                if key in (SDLK_ESCAPE, SDLK_Q):
                    return "quit"
            # EV_JOYAXISMOTION and everything else ignored: analog
            # sticks must not move the menu.


def main():
    try:
        menu = Menu()
    except Exception as e:
        debug("SDL menu unavailable: %s" % e)
        return 2
    try:
        preset = os.environ.get("RICE_PRESET", "balanced")
        aspect = os.environ.get("RICE_ASPECT", "43")
        in_game = bool(os.environ.get("RICE_IN_GAME"))
        items = [
            ("launch", "Restart with new settings" if in_game
             else "Launch game"),
        ] + ([("resume", "Resume game")] if in_game else []) + [
            ("performance", "Performance (fastest)"),
            ("balanced", "Balanced (default)"),
            ("compatibility", "Compatibility (slowest)"),
            ("visual", "Visual (prettiest)"),
            ("aspect", "Toggle aspect (%s)" % ("4:3 fit" if aspect == "43"
                                               else "Widescreen")),
            ("fps", "Toggle FPS counter"),
            ("deletesave", "Delete this game's save"),
            ("quit", "Back to EmulationStation"),
        ]
        sel = 0

        def activate():
            nonlocal sel, preset, aspect
            key = items[sel][0]
            if key == "resume":
                print("resume")
                return 0
            if key in ("performance", "balanced", "compatibility", "visual"):
                preset = key
            elif key == "aspect":
                aspect = "wide" if aspect == "43" else "43"
            elif key == "fps":
                print("fps")
                return 0
            elif key == "deletesave":
                c = 0
                while True:
                    menu.render_confirm(c, os.environ.get("RICE_GAME", ""))
                    ev = menu.poll()
                    if ev in ("up", "down"):
                        c ^= 1
                    elif ev == "quit":
                        return 1
                    elif ev is True:
                        if c == 0:
                            print("deletesave")
                            return 0
                        break
            elif key == "quit":
                print("quit")
                return 1
            elif key == "launch":
                print("launch %s %s" % (preset, aspect))
                return 0
            menu.render_menu(items, sel, preset, aspect,
                             os.environ.get("RICE_GAME", "no game"))
            return None

        menu.render_menu(items, sel, preset, aspect,
                         os.environ.get("RICE_GAME", "no game"))
        while True:
            ev = menu.poll()
            if ev == "quit":
                print("quit")
                return 1
            if ev == "up":
                sel = (sel - 1) % len(items)
                menu.render_menu(items, sel, preset, aspect,
                                 os.environ.get("RICE_GAME", "no game"))
            elif ev == "down":
                sel = (sel + 1) % len(items)
                menu.render_menu(items, sel, preset, aspect,
                                 os.environ.get("RICE_GAME", "no game"))
            elif ev is True:
                rc = activate()
                if rc is not None:
                    return rc
    finally:
        menu.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
