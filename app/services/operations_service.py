"""
Backward-compatible facade for operations services.
Re-exports modularized operations services from app.services.operations.
"""

from app.services.operations import *  # noqa: F401,F403
from app.services.operations import __all__  # noqa: F401
