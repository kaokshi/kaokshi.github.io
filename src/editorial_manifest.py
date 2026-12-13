"""Delivery digest contract. Legacy files are immutable, never migrated in place."""
import re

SCHEMA = "zen-core/delivery-manifest-v2"
PIN_KEYS = ("quality_sha256", "text_qa_sha256", "title_sha256")


def delivery_hashes(manifest):
    """Return (raw Markdown, canonical DOCX prose or None), never interchange them."""
    if not isinstance(manifest, dict):
        raise ValueError("private_manifest_invalid")
    schema = manifest.get("schema")
    source = manifest.get("text_sha256")
    visible = None
    if schema == SCHEMA:
        source, visible = manifest.get("source_markdown_sha256"), source
        if not isinstance(visible, str) or not re.fullmatch(r"[a-f0-9]{64}", visible):
            raise ValueError("article_text_hash_invalid")
    elif "schema" in manifest or "source_markdown_sha256" in manifest:
        raise ValueError("private_manifest_schema_invalid")
    if not isinstance(source, str) or not re.fullmatch(r"[a-f0-9]{64}", source):
        raise ValueError("article_text_hash_invalid")
    if schema == SCHEMA or any(key in manifest for key in PIN_KEYS):
        if not all(isinstance(manifest.get(k), str) and re.fullmatch(r"[a-f0-9]{64}", manifest[k])
                   for k in PIN_KEYS):
            raise ValueError("review_pin_invalid")
    return source, visible
