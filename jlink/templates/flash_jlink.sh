#!/usr/bin/env bash
# 烧录固件镜像到目标板（macOS + J-Link）。占位符 {{...}} 按项目替换，见技能 SKILL.md 参数表。
#
#   ./scripts/flash_jlink.sh [debug|release]
#
# 探针选择：$JLINK_SN 环境变量 > scripts/jlink/jlink.local.env（gitignored）
#   > 仅一支探针时自动选定；多支未配置时拒绝执行，绝不静默兜底。
#
# 安全性：不整片 Erase（J-Link 只擦镜像覆盖的扇区）；VerifyBin 回读 + 退出码双判据。
set -euo pipefail

MODE="${1:-debug}"
case "$MODE" in
    debug|release) ;;
    *) echo "用法: $0 [debug|release]" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HEX="$ROOT/{{BUILD_DIR}}-$MODE/{{IMAGE_STEM}}.hex"
BIN="$ROOT/{{BUILD_DIR}}-$MODE/{{IMAGE_STEM}}.bin"
LOG="$ROOT/{{BUILD_DIR}}-$MODE/jlink_flash.log"
CMD="$ROOT/{{BUILD_DIR}}-$MODE/jlink_flash.jlink"

JLINK_EXE="${JLINK_EXE:-/Applications/SEGGER/JLink/JLinkExe}"
JLINK_DEVICE="${JLINK_DEVICE:-{{DEVICE}}}"
JLINK_SPEED="${JLINK_SPEED:-{{SPEED}}}"

if [ ! -x "$JLINK_EXE" ]; then
    echo "找不到 J-Link Commander: $JLINK_EXE" >&2
    exit 1
fi
if [ ! -f "$HEX" ] || [ ! -f "$BIN" ]; then
    echo "缺少 $MODE 固件，请先编译: $HEX" >&2
    exit 1
fi

# 探针必须对 macOS 可见；被 Parallels 等虚拟机占用时此列表为空。
EMU_LIST="$(mktemp /tmp/jlink_emu.XXXXXX)"
printf 'ShowEmuList\nExit\n' > "$EMU_LIST.cmd"
"$JLINK_EXE" -NoGui 1 -ExitOnError 0 -CommanderScript "$EMU_LIST.cmd" > "$EMU_LIST" 2>&1 || true
rm -f "$EMU_LIST.cmd"
EMU_LINES="$(grep 'Serial number' "$EMU_LIST" || true)"
rm -f "$EMU_LIST"
if [ -z "$EMU_LINES" ]; then
    echo "未发现连接到 macOS 的 J-Link（检查 USB 归属，虚拟机占用时先 suspend VM）。" >&2
    exit 1
fi

LOCAL_CONF="$ROOT/scripts/jlink/jlink.local.env"
if [ -z "${JLINK_SN:-}" ] && [ -f "$LOCAL_CONF" ]; then
    # shellcheck disable=SC1090
    . "$LOCAL_CONF"
fi

EMU_SN_COUNT="$(printf '%s\n' "$EMU_LINES" | grep -c 'Serial number')"
EMU_SN_LIST="$(printf '%s\n' "$EMU_LINES" | sed -n 's/.*Serial number: \([0-9A-Fa-f]*\).*/\1/p')"
JLINK_SN="${JLINK_SN:-}"

if [ -n "$JLINK_SN" ]; then
    if ! printf '%s\n' "$EMU_SN_LIST" | grep -qx "$JLINK_SN"; then
        echo "配置的 J-Link SN $JLINK_SN 不在当前连接的探针里：" >&2
        printf '%s\n' "$EMU_LINES" >&2
        exit 1
    fi
elif [ "$EMU_SN_COUNT" -gt 1 ]; then
    echo "检测到多个 J-Link 且未指定探针，拒绝盲烧：" >&2
    printf '%s\n' "$EMU_LINES" >&2
    echo "用 JLINK_SN=<序列号> 指定，或在 $LOCAL_CONF 写入 JLINK_SN=<序列号>（该文件不入库）。" >&2
    exit 1
else
    JLINK_SN="$(printf '%s\n' "$EMU_SN_LIST" | head -n 1)"
fi
echo "使用 J-Link SN: $JLINK_SN"

mkdir -p "$(dirname "$LOG")"
cat > "$CMD" <<EOF
SelectInterface SWD
Speed $JLINK_SPEED
Device $JLINK_DEVICE
Connect
LoadFile "$HEX"
VerifyBin "$BIN", {{VERIFY_BASE}}
Reset
Go
Exit
EOF

echo "烧录 $MODE 固件: $HEX"
set +e
"$JLINK_EXE" -NoGui 1 -ExitOnError 1 -SelectEmuBySN "$JLINK_SN" -CommanderScript "$CMD" 2>&1 | tee "$LOG"
RC=${PIPESTATUS[0]}
set -e

# 退出码只作辅助判据：部分版本命令失败仍返回 0，回读成功标记才是主判据。
if [ "$RC" -ne 0 ] \
    || grep -Eq "ERROR:|FAILED|Cannot connect|unknown device" "$LOG" \
    || ! grep -q "Verify successful" "$LOG"; then
    echo "烧录失败，请检查日志: $LOG" >&2
    exit 1
fi

echo "烧录并回读校验完成: $MODE"
