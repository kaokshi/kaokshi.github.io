#!/usr/bin/env python3
"""Private Wikimedia Commons illustration discovery (never automatic approval).

Searches candidate image metadata only. The editor must inspect each image,
its description page, rights and subject relevance before using it.
"""
import argparse
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen


API="https://commons.wikimedia.org/w/api.php"
KNOWN_LICENSES = {
    "CC0": "CC0-1.0",
    "CC0 1.0": "CC0-1.0",
    **{f"CC {code} {version}": f"CC-{code}-{version}"
       for code in ("BY", "BY-SA") for version in ("2.0", "2.5", "3.0", "4.0")},
    "PUBLIC DOMAIN": "PUBLIC_DOMAIN",
    "PD": "PUBLIC_DOMAIN",
}
EXTENSIONS={".jpg",".jpeg",".png",".webp"}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.data=[]
    def handle_data(self, data):
        self.data.append(data)


def plain(value):
    if not isinstance(value,str):
        return ""
    parser=PlainText()
    parser.feed(value[:12000])
    return html.unescape(" ".join(" ".join(parser.data).split()))[:1200]


def value(metadata, key):
    data=metadata.get(key,{})
    return plain(data.get("value", "")) if isinstance(data,dict) else ""


class InvalidResponse(ValueError):
    """The provider returned neither a valid result set nor an empty one."""


def asset_url_ok(url):
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in {"upload.wikimedia.org", "commons.wikimedia.org"}
                and parts.port in (None, 443) and parts.username is None and parts.password is None)
    except ValueError:
        return False


def matching_primary(hit):
    """A valid JPEG can belong to a different file than the search metadata."""
    try:
        source, asset = map(urlsplit, (hit["source_page"], hit["asset_url"]))
        if (source.hostname != "commons.wikimedia.org" or asset.hostname != "upload.wikimedia.org"
                or any(url.query or url.fragment for url in (source, asset))):
            return False
        title = hit["title"].replace(" ", "_")
        if unquote(source.path, errors="strict").replace(" ", "_") != "/wiki/" + title:
            return False
        filename = title.removeprefix("File:")
        if not filename or "/" in filename:
            return False
        path = unquote(asset.path, errors="strict").replace(" ", "_")
        root = "/wikipedia/commons/"
        if not path.startswith(root):
            # Preserve direct upload routes: no preview may claim this exception.
            return hit["asset_url"] == hit.get("original_asset_url")
        name = re.escape(filename)
        upload = r"[0-9a-f]/[0-9a-f]{2}/" + name
        if path.startswith(root + "thumb/"):
            return bool(re.fullmatch(root + "thumb/" + upload + r"/[1-9][0-9]*px-" + name, path))
        return bool(re.fullmatch(root + upload, path))
    except ValueError:
        return False


def compatible_original(hit):
    """After matching_primary, keep an optional source only for that exact thumbnail."""
    original = hit.get("original_asset_url")
    if not original or original == hit["asset_url"]:
        return original
    try:
        source, preview = map(urlsplit, (original, hit["asset_url"]))
        root = "/wikipedia/commons/"
        if (not asset_url_ok(original) or source.hostname != "upload.wikimedia.org"
                or source.query or source.fragment):
            return None
        path = unquote(source.path, errors="strict").replace(" ", "_")
        thumb = unquote(preview.path, errors="strict").replace(" ", "_")
        if (path.startswith(root) and thumb.startswith(root + "thumb/")
                and thumb.rsplit("/", 1)[0] == root + "thumb/" + path[len(root):]):
            return original
    except ValueError:
        pass
    return None


def candidate(page, *, description_reader=None):
    if not isinstance(page,dict) or page.get("ns")!=6:
        return None
    info=page.get("imageinfo",[])
    if not isinstance(info,list) or not info or not isinstance(info[0],dict):
        return None
    info=info[0]
    title=page.get("title","")
    if (not isinstance(title,str) or not title.startswith("File:")
            or Path(title).suffix.casefold() not in EXTENSIONS):
        return None
    metadata=info.get("extmetadata",{})
    if not isinstance(metadata,dict):
        return None
    license_label=value(metadata,"LicenseShortName")
    license_id=KNOWN_LICENSES.get(license_label.upper())
    pageurl=info.get("descriptionurl","")
    original=info.get("url")
    imageurl=info.get("thumburl") or original
    if (not isinstance(pageurl,str) or not pageurl.startswith("https://commons.wikimedia.org/wiki/")
            or not asset_url_ok(imageurl)
            or (original is not None and original != imageurl and not asset_url_ok(original))):
        return None
    result={"title":title,"source_page":pageurl,
            "asset_url":imageurl, "original_asset_url": original,
            "license_claimed":license_id,
            "license_status": "recognized_claim_unverified" if license_id else "unknown_or_restricted",
            "license_label":license_label,
            "license_url":value(metadata,"LicenseUrl"),
            "artist":value(metadata,"Artist"),
            "credit":value(metadata,"Credit"),
            "attribution":value(metadata,"Attribution"),
            "attribution_required":value(metadata,"AttributionRequired"),
            "description":value(metadata,"ImageDescription"),
            "restrictions": value(metadata,"Restrictions"),
            "categories": value(metadata,"Categories"),
            "width":info.get("width"),"height":info.get("height"),
            "candidate_only":True,
            "semantic_match_verified":False,
            "license_verified":False,
            "image_inspected":False,
            "editor_approved":False,
            "rights_warning":"All images may be found as candidates, including unknown or restricted licenses. Discovery does not give permission to republish; verify rights separately."}
    if description_reader is not None:
        # Keep the full plain description too: no negative evidence or
        # licensing restriction can disappear with a hidden wrapper.
        label = metadata.get("ImageDescription")
        result["visible_description"] = description_reader(label.get("value") if isinstance(label, dict) else None)
    return result


def search(query, limit=20, opener=urlopen, *, description_reader=None):
    if not isinstance(query,str) or not (2 <= len(query.strip()) <= 150):
        raise ValueError("Provide a short descriptive search phrase")
    if not isinstance(limit,int) or not 1 <= limit <= 50:
        raise ValueError("limit must be 1–50")
    params={"action":"query","format":"json","generator":"search",
            "gsrsearch":query,"gsrnamespace":"6","gsrlimit":str(limit),
            "prop":"imageinfo","iiprop":"url|size|extmetadata","iiurlwidth":"1440",
            "iiextmetadatafilter":"LicenseShortName|LicenseUrl|Artist|Credit|Attribution|AttributionRequired|ImageDescription|Restrictions|Categories"}
    url=API+"?"+urlencode(params)
    request=Request(url,headers={"User-Agent":"ZenEditorialResearch/0.1 (rights metadata research only)"})
    with opener(request,timeout=25) as response:
        try:
            payload=json.load(response)
        except ValueError:
            raise InvalidResponse("Unexpected Wikimedia API response") from None
    result=payload.get("query",{}) if isinstance(payload,dict) else None
    pages=result.get("pages",{}) if isinstance(result,dict) else None
    if not isinstance(pages,dict) or "error" in payload:
        raise InvalidResponse("Unexpected Wikimedia API response")
    results=[x for p in pages.values() if (x:=candidate(p, description_reader=description_reader))]
    return {"schema":"zen-commons-image-candidates-v1","query":query,
            "provider":"Wikimedia Commons API",
            "candidates":results,
            "count":len(results),
            "approval_status":"owner_review_required",
            "publication_authorized":False}
