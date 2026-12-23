"""Backend Test Server 1 (127.0.0.1:5001)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import run_test_server

if __name__ == "__main__":
    run_test_server("Server 1", 5001)
