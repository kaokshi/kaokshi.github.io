"""Read-only triage of unpublished legends galleries, including private test packages.

This never copies a package, edits an immutable receipt, publishes or grants rights.
No title, prose, provider response, URL or unbounded string appears in the result.
"""
import re
from .editorial_image_provenance import image_record, metadata_sha256
from .editorial_memory import digest


class ReuseBlocked(ValueError):
    pass


def inspect_legend_reuse(store, article, quality):
    m = re.fullmatch(r'agent:([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})/legends/[1-9]', article)
    if not m or not re.fullmatch(r'[0-9a-f]{64}', quality):
        raise ReuseBlocked('reuse_identifier_invalid')
    prefix = 'articles/' + digest(article) + '/'
    flags = set()
    def record(raw):
        if not isinstance(raw, bytes):
            raise ReuseBlocked('reuse_artifact_missing')
        try:
            return image_record(raw)
        except ValueError:
            raise ReuseBlocked('reuse_artifact_invalid') from None
    # The sealed package is evidence only, not a substitute for the live delivery.
    raw, _ = store.read(prefix + 'delivery/manifest.json')
    if raw is None:
        flags.add('standard_delivery_missing')
        raw, _ = store.read('private-tests/' + m[1] + '/sealed/' + digest(article) + '/manifest.json')
    manifest = record(raw)
    n = manifest.get('images')
    if (manifest.get('article') != article or manifest.get('publication_authorized') is not False
            or type(n) is not int or n not in (7, 8)):
        raise ReuseBlocked('reuse_manifest_invalid')
    if 'quality_sha256' not in manifest:
        flags.add('delivery_does_not_pin_quality')
    elif manifest['quality_sha256'] != quality:
        raise ReuseBlocked('reuse_quality_mismatch')
    raw, _ = store.read(prefix + 'quality/' + quality + '.json')
    if not isinstance(raw, bytes) or digest(raw) != quality:
        raise ReuseBlocked('reuse_quality_mismatch')
    report = record(raw)
    rows = [record(store.read(prefix + f'accepted/{i}.json')[0]) for i in range(n)]
    hashes = [r.get('sha256') for r in rows]
    if (any(not isinstance(h, str) or not re.fullmatch(r'[a-f0-9]{64}', h) for h in hashes)
            or len(set(hashes)) != n):
        raise ReuseBlocked('reuse_image_identity_invalid')
    if 'image_sha256' not in report:
        flags.add('gallery_files_not_pinned')
    elif report['image_sha256'] != hashes:
        raise ReuseBlocked('reuse_gallery_files_mismatch')
    if 'image_metadata_sha256' not in report:
        flags.add('gallery_metadata_not_pinned')
    elif report['image_metadata_sha256'] != metadata_sha256(rows):
        raise ReuseBlocked('reuse_gallery_metadata_mismatch')
    sheet = report.get('contact_sheet')
    if not isinstance(sheet, dict) or sheet.get('reviewed_set_matches') is not True:
        flags.add('contact_sheet_not_verified')
    if isinstance(sheet, dict) and sheet.get('reviewed_set_matches') is True:
        if sheet.get('advisory_passed') is False:
            flags.add('gallery_advisory_requires_review')
        elif sheet.get('advisory_passed') is not True:
            flags.add('gallery_advisory_unverified')
    # These are *recorded* statuses, not a new rights decision. Other/unknown
    # statuses need independent evidence; never infer a grant from a model name.
    pending = sum(r.get('rights_status') not in ('license_metadata_verified', 'original_programmatic_graphic')
                  for r in rows)
    if pending:
        flags.add('image_rights_not_established')
    return {'schema': 'zen-legends-reuse-triage-v1', 'article': article, 'images': n,
            'rights_to_check': pending, 'findings': sorted(flags),
            'publication_authorized': False, 'mode': 'metadata_only_no_release_decision'}
