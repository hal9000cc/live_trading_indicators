"""Explicit, offline-by-default preparation of archived reference pairs."""

from .schema import CorpusError, load_manifest, validate_corpus

__all__ = ['CorpusError', 'load_manifest', 'validate_corpus']
