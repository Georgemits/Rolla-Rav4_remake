import sys
from pathlib import Path

NODE = Path(__file__).resolve().parent
sys.path[:0] = [str(NODE), str(NODE.parent)]
