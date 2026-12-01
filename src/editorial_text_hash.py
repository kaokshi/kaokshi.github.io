"""Canonical content hashes for tracked text files.

Kept free of project imports so both package code (`from .editorial_text_hash
import ...`) and the standalone export scripts (`from editorial_text_hash
import ...`, run as `python src/<script>.py`) can use it.

Git checks text out with CRLF on Windows (`core.autocrlf=true`) and with LF
everywhere else, so a raw byte digest of one tracked file differs per
platform. Stored text hashes are part of saved request fingerprints, owner
packages and benchmark fixtures, so they must be computed over the canonical
LF form to stay comparable across machines and runs.
"""
from hashlib import sha256
from pathlib import Path


def canonical_text_bytes(raw):
    """Normalize line endings to LF; a lone CR is left untouched."""
    if b"\r\n" in raw:
        return raw.replace(b"\r\n", b"\n")
    return raw


def digest_text_bytes(raw):
    """SHA-256 of raw text bytes, independent of the checkout's line endings."""
    return sha256(canonical_text_bytes(raw)).hexdigest()


def digest_text_file(path):
    """SHA-256 of a text file's content, independent of the checkout's line endings."""
    return digest_text_bytes(Path(path).read_bytes())
