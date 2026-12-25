#!/bin/bash
# rice-menu.sh - slim pre-launch UI for standalone Mupen64Plus + Rice.
#
# Why a *pre-launch* menu: the Rice video plugin has no OSD/menu code at
# all, and the only GUI frontends (Mupen64Plus-Qt, RetroArch's
# mupen64plus_next) are heavier/slower on this RK3326/1 GB RAM hardware.
# So this menu runs on /dev/tty1 *before* the emulator starts, edits
# mupen64plus.cfg, and then n64.sh launches Rice with the chosen settings.
# No new packages: uses `dialog`, already present on dArkOS.
#
# Usage (from n64.sh, emulator "standalone-Rice-Menu"):
#   rice-menu.sh [game-path]
#   rice-menu.sh --apply PRESET ASPECT   # non-interactive, used for tests
# Presets: performance | balanced | compatibility | visual
# Aspect:  43 | wide
# State:   ~/.config/mupen64plus/rice-state  (PRESET=..., ASPECT=...)
# Cancelling the menu (ESC / Back) exits without launching the game.

CFG="${HOME:-/home/ark}/.config/mupen64plus/mupen64plus.cfg"
STATE="${HOME:-/home/ark}/.config/mupen64plus/rice-state"

load_state() {
  PRESET="balanced"; ASPECT="43"
  [ -f "$STATE" ] && . "$STATE" 2>/dev/null
  case "$PRESET" in performance|balanced|compatibility|visual) ;; *) PRESET="balanced";; esac
  case "$ASPECT" in 43|wide) ;; *) ASPECT="43";; esac
}
save_state() { printf 'PRESET=%s\nASPECT=%s\n' "$PRESET" "$ASPECT" > "$STATE"; }

# Set a single key inside a specific [section] of the cfg. The cfg is
# generated with one "Key = value" per line, so a section-scoped sed is
# safe and preserves comments/ordering (unlike a full INI rewrite).
set_cfg() { # section key value
  local section="$1" key="$2" val="$3" tmp
  tmp=$(mktemp) || return 1
  awk -v sec="[$1]" -v k="$2" -v v="$3" '
    $0 == sec { insec=1; print; next }
    /^\[/ { insec=0; print; next }
    insec && $0 ~ "^" k " = " { print k " = " v; done=1; next }
    { print }
    END { if (!done) print sec "\n" k " = " v }
  ' "$CFG" > "$tmp" && mv "$tmp" "$CFG"
}

apply_preset() { # preset
  # Safety: one backup, refreshed only if the previous one is >24h old,
  # so repeated menu use does not churn backups.
  if [ ! -f "$CFG.bak-rice-menu" ] || [ $(( $(date +%s) - $(stat -c %Y "$CFG.bak-rice-menu") )) -gt 86400 ]; then
    cp -f "$CFG" "$CFG.bak-rice-menu" 2>/dev/null
  fi
  case "$1" in
    performance) # Native-res framebuffer + nearest mips: cheapest path.
      set_cfg Video-Rice InN64Resolution True
      set_cfg Video-Rice Mipmapping 1
      set_cfg Video-Rice FastTextureLoading True
      set_cfg Video-Rice FullTMEMEmulation False ;;
    balanced)    # Defaults that were validated on the R36 Max.
      set_cfg Video-Rice InN64Resolution False
      set_cfg Video-Rice Mipmapping 2
      set_cfg Video-Rice FastTextureLoading False
      set_cfg Video-Rice FullTMEMEmulation False ;;
    compatibility) # Slowest, most faithful: no mips, full TMEM.
      set_cfg Video-Rice InN64Resolution False
      set_cfg Video-Rice Mipmapping 0
      set_cfg Video-Rice FastTextureLoading False
      set_cfg Video-Rice AccurateTextureMapping True
      set_cfg Video-Rice FullTMEMEmulation True ;;
    visual)      # Trilinear + 32-bit textures, if the GPU keeps up.
      set_cfg Video-Rice InN64Resolution False
      set_cfg Video-Rice Mipmapping 3
      set_cfg Video-Rice FastTextureLoading False
      set_cfg Video-Rice TextureQuality 1 ;;
  esac
}

if [ "${1:-}" = "--apply" ]; then
  [ -f "$CFG" ] || exit 1
  PRESET="${2:-balanced}"; ASPECT="${3:-43}"
  apply_preset "$PRESET"; save_state; exit $?
fi

if [ "${1:-}" = "--toggle-fps" ]; then
  [ -f "$CFG" ] || exit 1
  grep -q '^ShowFPS = True' "$CFG" && set_cfg Video-Rice ShowFPS False || set_cfg Video-Rice ShowFPS True
  exit $?
fi

if [ "${1:-}" = "--deletesave" ]; then
  # Rice saves live in /roms/n64 (SaveSRAMPath); names are
  # "<goodname[:32]>-<native-MD5>.<ext>". Match only this ROM:
  # native MD5, with .v64/.n64 2-byte word-swapped first.
  md5=$(python3 -c 'import hashlib,struct,sys
d=bytearray(open(sys.argv[1],"rb").read())
if d[:4]==bytes.fromhex("40801237"):
    d=bytearray(struct.unpack("<%dH"%(len(d)//2), d[:len(d)//2*2]))
print(hashlib.md5(bytes(d)).hexdigest().upper())' "$2" 2>/dev/null)
  if [ -n "$md5" ]; then
    dir="/roms/n64"; [ -d "$dir" ] || dir="$(dirname "$2")"
    rm -f "$dir"/*-"$md5".sra "$dir"/*-"$md5".eep "$dir"/*-"$md5".mpk "$dir"/*-"$md5".fla 2>/dev/null
  fi
  exit 0
fi

# Interactive UI: rice-menu.py reads the digital D-pad/buttons directly
# from /dev/input/js0 (dialog/ncurses is keyboard-only, so the pad
# never produced input). It prints one action line on exit.
GAME="${1:-}"
[ -f "$CFG" ] || exit 1
load_state
if ! command -v python3 >/dev/null || [ ! -f "$(dirname "$0")/rice-menu.py" ]; then
  exit 0  # No UI available: launch with saved cfg.
fi
SDL_VIDEODRIVER=kmsdrm RICE_PRESET="$PRESET" RICE_ASPECT="$ASPECT" \
  RICE_GAME="$(basename "${GAME:-no game}")" \
  python3 "$(dirname "$0")/rice-menu.py" > /tmp/rice-menu-action 2>/dev/null
rc=$?
[ $rc -eq 2 ] && exit 0   # No input device: launch with saved cfg.
[ $rc -eq 1 ] && exit 1   # Back to EmulationStation.
read -r action preset aspect < /tmp/rice-menu-action 2>/dev/null
case "$action" in
  launch)
    [ -n "$preset" ] && PRESET="$preset"
    [ -n "$aspect" ] && ASPECT="$aspect"
    apply_preset "$PRESET"; save_state; exit 0 ;;
  fps)
    grep -q '^ShowFPS = True' "$CFG" && set_cfg Video-Rice ShowFPS False || set_cfg Video-Rice ShowFPS True
    exit 0 ;;
  deletesave)
    # Rice saves live in /roms/n64 (SaveSRAMPath); names are
    # "<goodname[:32]>-<native-MD5>.<ext>". Match only this ROM:
    # native MD5, with .v64/.n64 2-byte word-swapped first.
    md5=$(python3 -c 'import hashlib,struct,sys
d=bytearray(open(sys.argv[1],"rb").read())
if d[:4]==bytes.fromhex("40801237"):
    d=bytearray(struct.unpack("<%dH"%(len(d)//2), d[:len(d)//2*2]))
print(hashlib.md5(bytes(d)).hexdigest().upper())' "$GAME" 2>/dev/null)
    if [ -n "$md5" ]; then
      dir="/roms/n64"; [ -d "$dir" ] || dir="$(dirname "$GAME")"
      rm -f "$dir"/*-"$md5".sra "$dir"/*-"$md5".eep "$dir"/*-"$md5".mpk "$dir"/*-"$md5".fla 2>/dev/null
    fi
    exit 0 ;;
  *) exit 0 ;;
esac
