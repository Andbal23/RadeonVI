#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
apps_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
desktop_file="$apps_dir/vodka-linux-amd.desktop"

mkdir -p "$apps_dir"
cat > "$desktop_file" <<EOF
[Desktop Entry]
Type=Application
Name=VODKA Linux + AMD
Comment=Launch and tune GTA VI (Xbox Series X) on Linux + AMD RADV
Exec=python3 $root/launcher/vodka_launcher.py
Path=$root
Icon=applications-games
Terminal=false
Categories=Game;
EOF

chmod +x "$root/launcher/vodka_launcher.py" "$desktop_file"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$apps_dir" >/dev/null 2>&1 || true
fi
echo "Installed desktop entry: $desktop_file"
