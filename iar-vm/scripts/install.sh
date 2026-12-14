#!/bin/zsh
# 安装/重装「双击 .eww → 虚拟机 IAR（盘符路径）」。
# 用法: ./install.sh ["虚拟机名"] [UTI]
#   虚拟机名默认 "Windows 11 (1)"；UTI 默认取 .eww 的动态 UTI。
# 幂等：重复执行只会重写 ~/.iar-vm 与 ~/Applications/IAR VM.app，并重设默认打开程序。
set -euo pipefail

VM="${1:-Windows 11 (1)}"
UTI="${2:-dyn.ah62d4rv4ge80n751}"
HERE="$(cd "$(dirname "$0")" && pwd)"
CFG="$HOME/.iar-vm"
APP="$HOME/Applications/IAR VM.app"
PBUDDY=/usr/libexec/PlistBuddy
LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

mkdir -p "$CFG" "$HOME/Applications"

# 1) Mac 侧转换脚本 + 虚拟机侧批处理
sed "s|__VM__|$VM|" "$HERE/launch.sh" > "$CFG/launch.sh"
chmod +x "$CFG/launch.sh"
perl -pe 's/\r?\n/\r\n/' "$HERE/open.bat" > "$CFG/open.bat"
cp "$HERE/applet.applescript" "$CFG/applet.applescript"
cp "$HERE/set_default.swift" "$CFG/set_default.swift"

# 2) 生成 app（AppleScript applet，声明它处理 .eww，且不出现在 Dock）
rm -rf "$APP"
osacompile -o "$APP" "$CFG/applet.applescript"
PB="$APP/Contents/Info.plist"
$PBUDDY -c "Set :CFBundleIdentifier local.yl.iar-vm-launcher" "$PB" 2>/dev/null \
    || $PBUDDY -c "Add :CFBundleIdentifier string local.yl.iar-vm-launcher" "$PB"
$PBUDDY -c "Add :LSUIElement bool true" "$PB" 2>/dev/null || true
$PBUDDY -c "Delete :CFBundleDocumentTypes" "$PB" 2>/dev/null || true
$PBUDDY -c "Add :CFBundleDocumentTypes array" "$PB"
$PBUDDY -c "Add :CFBundleDocumentTypes:0 dict" "$PB"
$PBUDDY -c "Add :CFBundleDocumentTypes:0:CFBundleTypeName string IAR Workspace" "$PB"
$PBUDDY -c "Add :CFBundleDocumentTypes:0:CFBundleTypeRole string Editor" "$PB"
$PBUDDY -c "Add :CFBundleDocumentTypes:0:LSHandlerRank string Owner" "$PB"
$PBUDDY -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions array" "$PB"
$PBUDDY -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions:0 string eww" "$PB"
xattr -cr "$APP"

# 3) 注册到 LaunchServices 并设为 .eww 的默认打开程序
"$LSREG" -f "$APP"
if command -v swift >/dev/null 2>&1; then
    swift "$CFG/set_default.swift" "$UTI" "local.yl.iar-vm-launcher" || true
else
    echo "没有 swift，请在 Finder 里对任意 .eww 右键 →「显示简介」→「打开方式」选 IAR VM →「全部更改」"
fi

echo "已安装："
echo "  $APP"
echo "  $CFG/launch.sh (VM=$VM)"
echo '验证：双击任意 .eww，然后在虚拟机里确认 IarIdePm 命令行是 Y:\... 而不是 \\Mac\Home\...'
