#!/bin/zsh
# 由 IAR VM.app 调用：$1 = 被双击的 .eww 的 Mac 路径。
# 作用：把路径换成盘符形式再交给虚拟机里的 IAR。
# 为什么：Finder 双击时 Parallels 传的是 \\Mac\Home\... UNC 路径，IAR 会拿它当工程目录，
#         预构建的 "cd <UNC>" 必然失败（Pre-build command FAILED）。
set -u
VM="__VM__"
PRL="/Applications/Parallels Desktop.app/Contents/MacOS/prlctl"
CFG="$HOME/.iar-vm"
p="${1:-}"
[[ -n "$p" ]] || exit 1

# Mac 路径 -> Windows 盘符路径
#   $HOME/...  -> Y:\...   (Y: = \\Mac\Home)
#   其它       -> Z:\...   (Z: = \\Mac\AllFiles，即整块 Mac 磁盘)
if [[ "$p" == "$HOME"/* ]]; then
    win="Y:\\${${p#$HOME/}//\//\\}"
else
    win="Z:\\${${p#/}//\//\\}"
fi
printf '%s' "$win" > "$CFG/req.txt"

if ! "$PRL" status "$VM" 2>/dev/null | grep -q running; then
    osascript -e 'display notification "虚拟机没运行，先启动 Parallels 里的 Windows" with title "IAR"' 2>/dev/null
    exit 2
fi

"$PRL" exec "$VM" --current-user cmd /c "\\\\Mac\\Home\\.iar-vm\\open.bat" >/dev/null 2>&1
