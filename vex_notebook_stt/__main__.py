"""Entry point for `python -m vex_notebook_stt`.

The macOS app launches the engine this way rather than through the generated
`vex-notebook` console script. Because this project lives in a directory whose name
contains spaces, pip emits that script as a /bin/sh polyglot that re-execs Python —
and that extra sh hop has been observed to hang when spawned by the app instead of a
terminal, leaving an engine that never binds its port. Running the interpreter
directly removes the hop entirely.
"""
from .cli import app

if __name__ == "__main__":
    app()
