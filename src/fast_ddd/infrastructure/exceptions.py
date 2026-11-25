from abc import ABC

from fast_ddd.common import BaseError


class InfrastructureError(BaseError, ABC):
    """Base class for all infrastructure-level errors."""
