#!/bin/bash
# Installs the transcription engine into a runtime location the app can actually read.
#
# macOS protects ~/Desktop, ~/Documents and ~/Downloads with TCC. An app launched from
# Finder gets "Operation not permitted" for anything inside them, and a headless child
# process can't show the permission prompt — it just blocks forever. So the engine is
# installed (non-editable, i.e. copied) into Application Support, which is not
# protected. The source tree can stay wherever you like; re-run this after changing it.
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME_DIR="${HOME}/Library/Application Support/VEXNotebook/engine"

# Homebrew's Python, not python.org's: both work, but we need one outside a protected
# folder and consistently available.
PYTHON_BIN="${PYTHON_BIN:-/opt/homebrew/opt/python@3.11/bin/python3.11}"
if [ ! -x "$PYTHON_BIN" ]; then
    echo "error: no Python 3.11 at $PYTHON_BIN (brew install python@3.11)" >&2
    exit 1
fi

echo "Installing engine from ${SOURCE_DIR}"
echo "                    to ${RUNTIME_DIR}"
mkdir -p "$(dirname "$RUNTIME_DIR")"
[ -d "$RUNTIME_DIR" ] || "$PYTHON_BIN" -m venv "$RUNTIME_DIR"

"$RUNTIME_DIR/bin/python" -m pip install --quiet --upgrade pip
# Deliberately NOT -e: an editable install would leave imports pointing back at the
# protected source directory, which is the whole problem this script exists to avoid.
"$RUNTIME_DIR/bin/python" -m pip install --quiet --upgrade "${SOURCE_DIR}[speaker,llm,gui,pdf]"

echo "Verifying the engine can start where the app will run it…"
# From a neutral directory: run inside the source tree and '.' on sys.path would
# import the Desktop copy and mask the very problem we're checking for.
cd /
"$RUNTIME_DIR/bin/python" -c "import vex_notebook_stt, pathlib, sys
p = pathlib.Path(vex_notebook_stt.__file__).resolve()
assert 'Desktop' not in p.parts, f'engine still resolves into a protected folder: {p}'
print('  installed at', p.parent)"

echo "Done."
