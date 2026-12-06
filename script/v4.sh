#!/usr/bin/env bash
###############################################################################
# OpenList Lite Manage Script — MIT
# Based on OpenListTeam/OpenList-Resource/script/v4.sh, version 1.4.0.
# Original authors: ILoveScratch and OpenList Dev Team.
# Source: https://raw.githubusercontent.com/OpenListTeam/OpenList-Resource/refs/heads/main/script/v4.sh
# Adapted for bingbinghj/OpenList: standalone site and systemd management only.
###############################################################################
set -Eeuo pipefail

RED_COLOR='\e[1;31m'
GREEN_COLOR='\e[1;32m'
CYAN_COLOR='\e[1;36m'
RES='\e[0m'

GITHUB_REPO="${OPENLIST_LITE_REPO:-bingbinghj/OpenList}"
SCRIPT_REF="${OPENLIST_LITE_REF:-main}"
export OPENLIST_LITE_REPO="$GITHUB_REPO"

error() { printf '%b错误：%s%b\n' "$RED_COLOR" "$*" "$RES" >&2; exit 1; }

CHECK_ENV() {
    [[ "$(uname -s)" == Linux ]] || error '仅支持 Linux。'
    [[ $EUID == 0 ]] || error '请使用 root 运行。'
    [[ -f /proc/1/comm && "$(cat /proc/1/comm)" == systemd ]] || error '需要 systemd。'
    command -v apt-get >/dev/null || error '当前安装器支持 Debian/Ubuntu。'
    if ! command -v python3 >/dev/null || ! command -v curl >/dev/null; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update
        apt-get install -y --no-install-recommends python3 curl ca-certificates
    fi
}

LOAD_MANAGER() {
    local script_dir
    script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    MANAGER_FILE="$script_dir/../lite/install/manager.py"
    if [[ ! -f "$MANAGER_FILE" ]]; then
        MANAGER_FILE=$(mktemp /tmp/openlist-lite-manager.XXXXXX.py)
        trap 'rm -f -- "$MANAGER_FILE"' EXIT
        curl --fail --silent --show-error --location \
            "https://raw.githubusercontent.com/$GITHUB_REPO/$SCRIPT_REF/lite/install/manager.py" \
            -o "$MANAGER_FILE"
    fi
}

lite_action() { python3 "$MANAGER_FILE" lite "$@"; }
INSTALL() { lite_action install "$@"; }
UPDATE() { lite_action update "$@"; }
UNINSTALL() { lite_action uninstall "$@"; }
RESET_PASSWORD() { lite_action passwd "$@"; }
SHOW_MENU() {
    printf '%bOpenList Lite%b\n' "$CYAN_COLOR" "$RES"
    lite_action menu "$@"
}

CHECK_ENV
LOAD_MANAGER

action="${1:-menu}"
if (( $# )); then shift; fi
case "$action" in
    install)
        # Preserve the official script's optional installation-directory argument.
        if (( $# )) && [[ "$1" != -* ]]; then
            prefix="$1"
            shift
            INSTALL --prefix "$prefix" "$@"
        else
            INSTALL "$@"
        fi
        ;;
    update) UPDATE "$@" ;;
    uninstall) UNINSTALL "$@" ;;
    passwd|password|resetpw) RESET_PASSWORD "$@" ;;
    menu) SHOW_MENU "$@" ;;
    status|start|stop|restart|logs|useradd) lite_action "$action" "$@" ;;
    -h|--help) lite_action --help ;;
    *) error '未知动作。使用 install/update/uninstall/status/passwd 或 --help。' ;;
esac
