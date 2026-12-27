#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$root"
case "${1:-all}" in all|gui|images) ;; *) printf 'Uso: %s [all|gui|images]\n' "$0" >&2; exit 2 ;; esac
if [[ ${KITILIX_TEST_SKIP_BUILD:-0} != 1 ]]; then ./build.sh; fi
mkdir -p .build/tmp
export TMPDIR="$root/.build/tmp"
# The tests use their own X11 display and use a private socket only while running.
exec xvfb-run -a -s '-screen 0 1280x900x24 +extension GLX -noreset' python3 - "${1:-all}" <<'PY'
import os
import re
import runpy
import subprocess

# Keep xdotool from adding Alt for F11's CTRL+ALT XKB type, only on this private display.
keymap = subprocess.check_output(("xkbcomp", "-xkb", os.environ["DISPLAY"], "-"))
keymap = re.sub(rb'key\s+<FK11>\s*\{.*?\};', b'key <FK11> { type="ONE_LEVEL", [ F11 ] };',
                keymap, count=1, flags=re.S)
subprocess.run(("xkbcomp", "-w", "0", "-", os.environ["DISPLAY"]), input=keymap, check=True)
runpy.run_path("tests/test_x11.py", run_name="__main__")
PY
