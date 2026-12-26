#!/bin/zsh
# 在本机浏览器中打开技能库。已运行时复用实例，绝不接管其他监听。
set -eu
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
python="$PWD/console/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  if command -v uv >/dev/null; then
    uv venv --python 3.12 "$PWD/console/.venv"
  else
    python3.12 -m venv "$PWD/console/.venv"
  fi
fi
if ! "$python" -c 'import yaml' 2>/dev/null; then
  if command -v uv >/dev/null; then
    uv pip install --python "$python" -r console/requirements.txt
  else
    "$python" -m pip install -r console/requirements.txt
  fi
fi
exec "$python" -B console/launch.py "$@"
