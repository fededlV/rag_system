"""Errors that every layer can raise. Their messages are safe to print.

A message can name a document, a limit, or a key, and never quotes the corpus.
"""


class CorpusError(Exception):
    """The corpus breaks a rule that ingestion depends on."""


class VectorStoreError(Exception):
    """The vector store failed, or its content is not the expected one."""
