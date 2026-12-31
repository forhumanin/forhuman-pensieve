"""Where your own data is kept: outside the code, so git can't upload it and cleaning the code folder can't delete it."""
import os
from pathlib import Path

DATA = Path(os.environ.get("PENSIEVE_DATA") or Path.home() / "Library" / "Application Support" / "Pensieve")
