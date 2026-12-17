import sys
from pathlib import Path

# release/build_images_lock.py is a standalone, dependency-free script, not an
# installed package -- add its directory to sys.path so tests can import it
# directly, the same way `python release/build_images_lock.py ...` would run it.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
