"""Portable JSON manifest of the catalog inventory."""

from .. import __version__
from ..database import now
from .registry import datasets, list_sources


def build(conn):
    return {
        "openshelf_version": __version__,
        "generated_at": now(),
        "sources": [{**source, "dataset_list": datasets(conn, source["id"])} for source in list_sources(conn)],
    }
