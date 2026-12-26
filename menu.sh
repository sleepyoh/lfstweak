#!/bin/sh
# Add lfstweak to the app menu, or take it away again. Usage: ./menu.sh [remove]
# The menu starts the program from this folder, so run it again only after moving the folder.
set -eu
dir="$(dirname "$(readlink -f "$0")")"; data="${XDG_DATA_HOME:-$HOME/.local/share}"
entry="$data/applications/lfstweak.desktop"; icon="$data/icons/hicolor/scalable/apps/lfstweak.svg"
if [ "${1:-}" = remove ]; then rm -f "$entry" "$icon"; echo "lfstweak is out of the menu"; exit; fi
# As an argument on the Exec line: quoted, with the characters escaped that mean something there.
quote() { printf '"%s"' "$(printf %s "$1" | sed 's/[\\"`$]/\\&/g; s/%/%%/g; s/\\/\\\\/g')"; }
# The menu does not know your shell's settings, so the command that starts LFS goes along if you have set one.
launch=""; if [ -n "${LFSTWEAK_LAUNCH:-}" ]; then launch="env $(quote "LFSTWEAK_LAUNCH=$LFSTWEAK_LAUNCH") "; fi
mkdir -p "$(dirname "$entry")" "$(dirname "$icon")"
cp "$dir/web/lfstweak.svg" "$icon"
cat > "$entry" <<END
[Desktop Entry]
Type=Application
Name=lfstweak
Comment=Live for Speed tweak tool (starts LFS and the tweak UI)
Exec=${launch}python3 $(quote "$dir/lfstweak.py") start
Icon=lfstweak
Terminal=false
Categories=Game;
END
touch "$data/icons/hicolor" # so that a running desktop notices the new icon
echo "lfstweak is in the menu"
