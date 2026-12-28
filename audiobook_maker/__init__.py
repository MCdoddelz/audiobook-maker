"""Turn an English EPUB or PDF into an audiobook with a local AI voice."""
import os

__version__ = "0.18.0"

# AMD's PyTorch hangs on the CPU when its two maths libraries both start threads.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
