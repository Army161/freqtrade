# Lets the suite run from the repository root (`pytest` there collects command_center/tests too)
# as well as from command_center/ with its own pyproject.
import sys
from pathlib import Path

_CC = str(Path(__file__).resolve().parents[1])
if _CC not in sys.path:
    sys.path.insert(0, _CC)
