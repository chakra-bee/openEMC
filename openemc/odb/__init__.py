"""ODB++ ingestion subpackage: turns an ODB++ job into a normalized Board.

The public surface is intentionally tiny:

>>> from openemc.odb import load, Board
>>> board = load("board.zip")          # or a .tgz / exploded directory
>>> board.step, len(board.stackup)

Downstream modules must import the reader facade or the model only; all other
modules in this package are implementation details and may change.
"""

from .model import Board
from .reader import load

__all__ = ["Board", "load"]
