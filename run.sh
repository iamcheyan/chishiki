#!/bin/sh
# chishiki v2 启动器
cd "$(dirname "$0")"
# Recover a previously interrupted online update before Python reads app.py.
python3 -c 'import sys; sys.path.insert(0, "bin"); from template_update_bootstrap import recover; recover(".")' || exit 1
exec python3 bin/app.py "$@"
