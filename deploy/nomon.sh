#!/bin/sh
# Starts the nomon of a release with the packages beside it. uv could install nomon itself only by building it, with a
# program that no hash of the release covers.
here=$(dirname "$(dirname "$(readlink -f "$0")")")
exec "$here/.venv/bin/python" -I -c '
import sys

sys.path.insert(0, sys.argv[1])
sys.argv[:2] = ["nomon"]

from nomon.cli import main

sys.exit(main())
' "$here" "$@"
