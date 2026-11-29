#!/usr/bin/env bash
# cortex-debug `serverpath` 包装：按与烧录脚本相同的规则启动 JLinkGDBServerCLExe，
# 保证调试与烧录选中同一支探针（零项目参数，原样拷贝即用）。
#   $JLINK_SN (env) > scripts/jlink/jlink.local.env (gitignored)
# 未配置时不加选择参数。GDB Server 路径可用 JLINK_GDB_SERVER 覆盖。
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
SERVER="${JLINK_GDB_SERVER:-/Applications/SEGGER/JLink/JLinkGDBServerCLExe}"

if [ -z "${JLINK_SN:-}" ] && [ -f "$DIR/jlink.local.env" ]; then
    # shellcheck disable=SC1090
    . "$DIR/jlink.local.env"
fi

ARGS=()
if [ -n "${JLINK_SN:-}" ]; then
    ARGS+=(-SelectEmuBySN "$JLINK_SN")
    echo "JLinkGDBServer 使用 J-Link SN: $JLINK_SN" >&2
fi

# `${ARGS[@]+...}` 防 macOS bash 3.2 空数组展开遇 set -u 报 unbound variable
exec "$SERVER" ${ARGS[@]+"${ARGS[@]}"} "$@"
