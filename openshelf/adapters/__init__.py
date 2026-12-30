"""Source adapters. Every module in this package registers itself on import."""

import importlib
import pkgutil

from ..errors import OpenShelfError
from .base import REGISTRY, Adapter, register

for module in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{module.name}")


def get_adapter(source_id):
    try:
        return REGISTRY[source_id]()
    except KeyError:
        raise OpenShelfError(f"unknown source {source_id!r}; see 'openshelf catalog list'") from None


__all__ = ["REGISTRY", "Adapter", "get_adapter", "register"]
