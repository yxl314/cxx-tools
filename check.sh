#!/bin/sh
# 跨平台门禁入口的 POSIX 薄壳：真正的分派逻辑在 check.py，Windows 直接用
# python check.py 即可。用法：./check.sh [all|ci|style] [--root DIR] ...
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
# 与原 POSIX check.sh 一致：先进入脚本所在目录。这样从其它目录调用时，
# 项目根仍是脚本所在工程，而不是调用者的 cwd。
cd "$DIR" || exit 2
exec python3 "$DIR/check.py" "$@"
