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

# A Python outside a protected folder and consistently available. Homebrew's prefix
# differs between Apple Silicon (/opt/homebrew) and Intel (/usr/local), so probe both
# rather than assuming the machine this was written on; python.org's framework build
# works too. PYTHON_BIN overrides all of it.
find_python() {
    if [ -n "${PYTHON_BIN:-}" ]; then
        printf '%s\n' "$PYTHON_BIN"
        return 0
    fi
    local candidates=()
    if command -v brew >/dev/null 2>&1; then
        local brew_prefix
        brew_prefix="$(brew --prefix python@3.11 2>/dev/null || true)"
        if [ -n "$brew_prefix" ]; then
            candidates+=("${brew_prefix}/bin/python3.11")
        fi
    fi
    candidates+=(
        /opt/homebrew/opt/python@3.11/bin/python3.11
        /usr/local/opt/python@3.11/bin/python3.11
        /Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11
    )
    local candidate
    for candidate in "${candidates[@]}"; do
        if [ -x "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

PYTHON_BIN="$(find_python || true)"
if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
    cat >&2 <<EOF
error: no Python 3.11 found.

Install it with:    brew install python@3.11
Or download the macOS installer from https://www.python.org/downloads/

If it is already installed somewhere unusual, point this script at it:
    PYTHON_BIN=/path/to/python3.11 $0
EOF
    exit 1
fi

echo "Installing engine from ${SOURCE_DIR}"
echo "                    to ${RUNTIME_DIR}"
echo "             using     ${PYTHON_BIN}"
mkdir -p "$(dirname "$RUNTIME_DIR")"

# A directory left behind by an interrupted run, or one whose base interpreter has since
# been upgraded away, is worse than no venv at all: every later run would reuse the
# broken one and fail the same way. --clear rebuilds in place, and only when needed, so
# a healthy install is never thrown away.
if [ -x "$RUNTIME_DIR/bin/python" ] && "$RUNTIME_DIR/bin/python" -c "import sys" >/dev/null 2>&1; then
    :
else
    if [ -d "$RUNTIME_DIR" ]; then
        echo "Existing install is incomplete — rebuilding it."
    fi
    "$PYTHON_BIN" -m venv --clear "$RUNTIME_DIR"
fi

"$RUNTIME_DIR/bin/python" -m pip install --quiet --upgrade pip
# Deliberately NOT -e: an editable install would leave imports pointing back at the
# protected source directory, which is the whole problem this script exists to avoid.
"$RUNTIME_DIR/bin/python" -m pip install --quiet --upgrade "${SOURCE_DIR}[speaker,llm,gui,pdf]"

echo "Verifying the engine can start where the app will run it…"
# From a neutral directory: run inside the source tree and '.' on sys.path would
# import the Desktop copy and mask the very problem we're checking for.
cd /
RUNTIME_DIR="$RUNTIME_DIR" "$RUNTIME_DIR/bin/python" - <<'PY'
import importlib
import os
import pathlib
import sys

import vex_notebook_stt

p = pathlib.Path(vex_notebook_stt.__file__).resolve()
root = pathlib.Path(os.environ["RUNTIME_DIR"]).resolve()

# The real invariant is that the engine lives inside the runtime directory. Checking
# that (rather than blacklisting one folder name) also covers ~/Documents and
# ~/Downloads, which are TCC-protected exactly like ~/Desktop.
if root not in p.parents:
    protected = {"Desktop", "Documents", "Downloads"} & set(p.parts)
    detail = f" — that is inside a protected folder ({', '.join(sorted(protected))})" if protected else ""
    sys.exit(f"error: engine resolves to {p}, outside {root}{detail}")

# Import every extra this script asks for. Importing the package, or running --help,
# proves almost nothing on its own: typer is a base dependency, so both succeed on an
# install that is missing torch, uvicorn or fpdf2.
missing = []
for module, extra in (
    ("faster_whisper", "base"),
    ("sounddevice", "base"),
    ("requests", "llm"),
    ("fastapi", "gui"),
    ("uvicorn", "gui"),
    ("fpdf", "pdf"),
    ("torch", "speaker"),
    ("speechbrain", "speaker"),
):
    try:
        importlib.import_module(module)
    except Exception as exc:
        missing.append(f"{module} (from the '{extra}' extra): {exc}")

if missing:
    sys.exit("error: these parts of the engine did not install:\n  " + "\n  ".join(missing))

print("  installed at", p.parent)
PY

"$RUNTIME_DIR/bin/python" -m vex_notebook_stt --help >/dev/null

echo "Done."
