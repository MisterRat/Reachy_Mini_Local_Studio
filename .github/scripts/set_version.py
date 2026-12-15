"""Write the build's version into reachy_studio/__init__.py (in the build only, not committed)."""

import pathlib
import re
import sys

path = pathlib.Path("reachy_studio/__init__.py")
text = path.read_text(encoding="utf-8")
path.write_text(re.sub(r'__version__ = "[^"]*"', f'__version__ = "{sys.argv[1]}"', text), encoding="utf-8")
print(f"version {sys.argv[1]}")
