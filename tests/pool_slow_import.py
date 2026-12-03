"""Imported by the workers of one pool test: a worker that is slow to start (as a real one is,
importing the CAD kernel) and so does not read its pipe yet."""

import time

time.sleep(4)
