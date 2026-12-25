#!/bin/bash

# Launch audit: which branch actually ran (diagnoses "game + ES menu
# both alive" - if this log is empty, n64.sh was never invoked).
printf '%s emulator=%s core=%s args=%s\n' "$(date '+%F %T')" "${1:-?}" "${2:-?}" "$*" >> /home/ark/.config/mupen64plus/n64-launch.log 2>/dev/null

if ! compgen -G "/boot/rk3326-odroidgo*"; then
  xres="$(cat /sys/class/graphics/fb0/modes | grep -o -P '(?<=:).*(?=p-)' | cut -dx -f1)"
  yres="$(cat /sys/class/graphics/fb0/modes | grep -o -P '(?<=:).*(?=p-)' | cut -dx -f2)"
else
  xres="$(cat /sys/class/graphics/fb0/modes | grep -o -P '(?<=:).*(?=p-)' | cut -dx -f2)"
  yres="$(cat /sys/class/graphics/fb0/modes | grep -o -P '(?<=:).*(?=p-)' | cut -dx -f1)"
fi

if [ "$#" -gt 2 ]; then
  game="${3}"
else
  game="${2}"
fi

control_directory="$(dirname "$game" | cut -d "/" -f2)"

# The standalone mupen64plus emulator doesn not support 7z or zip archive files.  We'll take care of that here
ext="${game##*.}"
if ([[ "${ext,,}" == "zip" ]] || [[ "${ext,,}" == "7z" ]]) && [[ $1 == *"standalone"* ]]; then
  if [ ! -d "/dev/shm/n64roms" ]; then
    mkdir -p /dev/shm/n64roms
  else
    rm -rf /dev/shm/n64roms/*
  fi
  # game variable will be updated with the file that is found in the 7z or zip archive
  ROM="$game"
  if [[ "${ext,,}" == "zip" ]]; then
    unzip -qq -o "$ROM" -d /dev/shm/n64roms/
  else
    7z e "$ROM" -bd -aoa -o/dev/shm/n64roms/
  fi
  if [ $? != 0 ]; then
    printf "\nCouldn't decompress $ROM\nSomething seems to be wrong with this archive." > /dev/tty1
    sleep 5
    printf "\033c" > /dev/tty1
    exit
  fi

  for CART in z64 Z64 n64 N64 v64 V64; do
    game=`find /dev/shm/n64roms/ -iname "*.${CART}" | tac | head -n 1`
    if [ ! -z "$game" ]; then
      break;
    fi
  done
  if [ -z "$game" ]; then
    printf "\nCouldn't find a compatible rom of type .z64 .Z64 .n64 .N64 .v64 .V64 in $ROM\n" > /dev/tty1
    sleep 5
    printf "\033c" > /dev/tty1
    exit
  fi
fi

# Support for per game controls or alternate game controls for standalone mupen64plus
if [[ $1 == *"standalone"* ]]; then
  filename="$(basename -- "$game")"
  gamecontrols="${filename%.*}"
  if [ ! -d "/$directory/n64/controls" ]; then
    mkdir /$control_directory/n64/controls
  fi
  custom_gamecontrols="/$control_directory/n64/controls/${gamecontrols}.ini"
  if [ ! -f "/opt/mupen64plus/Default-InputAutoCfg.ini" ]; then
   cp -f /opt/mupen64plus/InputAutoCfg.ini /opt/mupen64plus/Default-InputAutoCfg.ini
   rm -f /opt/mupen64plus/InputAutoCfg.ini
  else
   rm -f /opt/mupen64plus/InputAutoCfg.ini
  fi

  if [[ ! -f /$control_directory/n64/controls/Sample.ini ]]; then
    controllername=$(timeout 1s sdljoytest | grep "Joystick 0 name '")
    controllername="$(echo $controllername | cut -d "'" -f 2)"
    awk "/${controllername}/,/Y Axis/" /opt/mupen64plus/Default-InputAutoCfg.ini > /$control_directory/n64/controls/Sample.ini
  fi

  if [[ -f  "$custom_gamecontrols" ]]; then
    ln -sf "$custom_gamecontrols" /opt/mupen64plus/InputAutoCfg.ini
  elif [[ -f  "/$control_directory/n64/controls/Default.ini" ]]; then
    ln -sf "/$control_directory/n64/controls/Default.ini" /opt/mupen64plus/InputAutoCfg.ini
  else
    ln -sf /opt/mupen64plus/Default-InputAutoCfg.ini /opt/mupen64plus/InputAutoCfg.ini
  fi
fi

if [[ $1 == standalone-Rice* ]]; then
  # One Rice launch at a time, and never on top of an orphan from a
  # previous session: without this, ES returning early left a live
  # game running while a second launch stacked another one on it.
  exec 9>/tmp/rice-launch.lock
  if ! flock -n 9; then
    printf '%s -> Rice already running, refusing second launch\n' "$(date '+%F %T')" >> /home/ark/.config/mupen64plus/n64-launch.log 2>/dev/null
    exit 0
  fi
  pkill -x mupen64plus 2>/dev/null
  sleep 1
  pkill -9 -x mupen64plus 2>/dev/null
fi

if [[ $1 == "standalone-Rice-Menu" ]]; then
  # In-game menu supervisor: launches Rice and watches for FN/L+R to
  # pause and show the menu (like RetroArch's quick menu).
  if [ -f /home/ark/rice-watch.py ] && command -v python3 >/dev/null; then
    printf '%s -> rice-watch.py %s\n' "$(date '+%F %T')" "$game" >> /home/ark/.config/mupen64plus/n64-launch.log 2>/dev/null
    exec python3 /home/ark/rice-watch.py "$game"
  fi
  printf '%s -> rice-watch unavailable, falling back\n' "$(date '+%F %T')" >> /home/ark/.config/mupen64plus/n64-launch.log 2>/dev/null
  # Fallback: pre-launch menu only.
  if [ -x /home/ark/rice-menu.sh ]; then
    /home/ark/rice-menu.sh "$game" || exit 0
    ASPECT=43
    [ -f /home/ark/.config/mupen64plus/rice-state ] && . /home/ark/.config/mupen64plus/rice-state 2>/dev/null
    if [ "${ASPECT:-43}" = wide ]; then
      /opt/mupen64plus/mupen64plus --fullscreen --resolution "${xres}x${yres}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-rice.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
      exit 0
    fi
  fi
  # No menu script / no tty: fall through to plain Rice launch below.
fi

if [[ $1 == "standalone-Rice" ]] || [[ $1 == "standalone-Rice-Menu" ]]; then
  if [[ $2 == "Widescreen_Aspect" ]]; then
    /opt/mupen64plus/mupen64plus --fullscreen --resolution "${xres}x${yres}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-rice.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
  else
    if [ -f "/home/ark/.config/.DEVICE" ] && [ ! -z "$(grep "RGB30" /home/ark/.config/.DEVICE | tr -d '\0')" ]; then
      /opt/mupen64plus/mupen64plus --resolution "700x500" --plugindir /opt/mupen64plus --gfx mupen64plus-video-rice.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
    else
      # Fit 4:3 into the panel without cropping: use the smaller of
      # width-based (xres x xres*3/4) and height-based (yres*4/3 x yres).
      # Square panel (720x720) -> 720x540; 16:9 (1280x720) -> 960x720.
      if (( xres * 3 < yres * 4 )); then
        ricewidthhack=${xres}
        riceheighthack=$((xres * 3 / 4))
      else
        ricewidthhack=$((yres * 4 / 3))
        riceheighthack=${yres}
      fi
      /opt/mupen64plus/mupen64plus --fullscreen --resolution "${ricewidthhack}x${riceheighthack}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-rice.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
    fi
  fi
elif [[ $1 == "standalone-Glide64mk2" ]]; then
  if [[ $2 == "Widescreen_Aspect" ]]; then
    /opt/mupen64plus/mupen64plus --set Video-Glide64mk2[aspect]=1 --resolution "${xres}x${yres}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-glide64mk2.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
  else
    /opt/mupen64plus/mupen64plus --set Video-Glide64mk2[aspect]=-1 --resolution "${xres}x${yres}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-glide64mk2.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
  fi
elif [[ $1 == "standalone-GlideN64" ]]; then
  if [[ $2 == "Widescreen_Aspect" ]]; then
    /opt/mupen64plus/mupen64plus --set Video-GLideN64[ThreadedVideo]=True --set Video-GLideN64[UseNativeResolutionFactor]=1 --set Video-GLideN64[AspectRatio]=3 --resolution "${xres}x${yres}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-GLideN64.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
  else
    /opt/mupen64plus/mupen64plus --set Video-GLideN64[ThreadedVideo]=True --set Video-GLideN64[UseNativeResolutionFactor]=1 --set Video-GLideN64[AspectRatio]=1 --resolution "${xres}x${yres}" --plugindir /opt/mupen64plus --gfx mupen64plus-video-GLideN64.so --corelib /opt/mupen64plus/libmupen64plus.so.2 --datadir /opt/mupen64plus "$game"
  fi
else
  /usr/local/bin/"$1" -L /home/ark/.config/"$1"/cores/"$2"_libretro.so "$3"
fi

