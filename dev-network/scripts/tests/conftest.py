import sys
from pathlib import Path

# studies_matrix.py is a standalone, dependency-free script, not an installed
# package -- add its directory to sys.path so tests can import it directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
