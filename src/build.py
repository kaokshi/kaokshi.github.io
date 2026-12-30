#!/usr/bin/env python3
"""Build a three-channel static site with gated publication and RSS 2.0."""
import html
from html.parser import HTMLParser
from hashlib import sha256
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

if __package__:
    from .editorial_length import check_article_length
    from .editorial_image_provenance import with_attribution, ProvenanceError
else:
    from editorial_length import check_article_length
    from editorial_image_provenance import with_attribution, ProvenanceError

BASE = Path(__file__).resolve().parents[1]
OUT = BASE / "site"
ARTICLES = BASE / "content" / "articles"
# The site follows the shared channel registry, so a new channel gets its
# page, its feed and its sitemap entry without a second list here.
if __package__:
    from .editorial_channels import CHANNEL_KEYS, CHANNELS as REGISTRY
    from . import editorial_dzen_feed as dzen_feed
else:
    from editorial_channels import CHANNEL_KEYS, CHANNELS as REGISTRY
    import editorial_dzen_feed as dzen_feed

# The glyph is decoration only and stays outside the registry.
GLYPHS = {"cinema": "🎬", "legends": "☾", "science": "✦"}
CHANNELS = {
    key: (REGISTRY[key]["title"], REGISTRY[key]["blurb"],
          GLYPHS.get(key, "✦"), REGISTRY[key]["accent"])
    for key in CHANNEL_KEYS
}
def esc(s):
    return html.escape(str(s), quote=True)
def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
def config():
    result = json.loads((BASE / "config" / "site.json").read_text(encoding="utf-8"))
    url = result["site_url"].rstrip("/")
    if urlparse(url).scheme not in ("https", "http"):
        raise ValueError("Invalid public site_url")
    return result, url
def strip_tags(raw):
    """The visible text of a body, with the blocks separated by a space.

    A tag is a block of its own, so the words around it must not be glued
    together: the description of a feed item is shown in the card of the
    material, and a readable card is part of the quality of the material.
    """
    text = re.sub(r"</(p|div|figure|figcaption|h1|h2|h3|h4|li|ul|ol|blockquote)>",
                  " ", raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()
def page_heading(post):
    """Keep the original body intact; only legacy pages need a template title."""
    embedded, _ = dzen_feed.split_source_headline(post["title"], post["body_html"])
    if embedded:
        return ""
    return f'<h1>{esc(post["title"])}</h1>'


class _ReaderIntro(HTMLParser):
    """Collect reader-facing blocks only. The site uses the first paragraph."""
    VISIBLE = {"html", "body", "main", "article", "section", "div", "p", "h2",
               "span", "a", "strong", "em", "b", "i", "u", "s", "sup", "sub", "mark"}
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
            "meta", "param", "source", "track", "wbr"}

    NON_PROSE = re.compile(
        r"^(?:#{1,6}\s|---(?:\s|$)|```|https?://\S+$|(?:title|slug|description|caption|author|source|metadata)\s*:)"
        r"|\[[^\]]*\]\(|\*\*|__[^_]+__", re.I)

    def __init__(self, *, feed=False):
        super().__init__(convert_charrefs=True)
        self.feed_blocks = [] if feed else None
        self.skip = []
        self.block = None
        self.parts = []
        self.contents = False
        self.intro = ""

    def handle_starttag(self, tag, attrs):
        if self.intro:
            return
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.append(tag)
            return
        # Both supported TOC shapes end before the cover or a new section.
        if tag in ("figure", "img", "ol", "ul"):
            self.contents = False
        if tag in self.VOID:
            if tag == "br" and self.block:
                self.parts.append(" ")
            return
        attributes = dict(attrs)
        if tag == "h2" and re.search(r"\btoc\b", attributes.get("class") or "", re.I):
            self.contents = True
        if (tag not in self.VISIBLE or dzen_feed.non_reader_element(tag, attrs)
                or (attributes.get("aria-hidden") or "").strip().casefold() == "true"
                or re.search(r"\b(?:caption|credits?|meta(?:data)?|sources?|toc|markdown|byline)\b",
                             attributes.get("class") or "", re.I)):
            self.skip.append(tag)
        elif tag in ("p", "h2"):
            self.block = tag
            self.parts = []

    def handle_data(self, data):
        if self.block and not self.skip:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[-1] == tag:
                self.skip.pop()
            return
        if self.intro or tag != self.block:
            return
        value = " ".join("".join(self.parts).split())
        self.block = None
        if tag == "h2":
            self.contents = value.casefold() == "оглавление"
        if not value or self.contents or self.NON_PROSE.search(value):
            return
        if self.feed_blocks is not None:
            self.feed_blocks.append(value)
        elif tag == "p":
            self.intro = value


def web_preview(post):
    """Plain text for HTML only. The listing and meta attribute escape it once."""
    parser = _ReaderIntro()
    parser.feed(post.get("body_html") or "")
    parser.close()
    text = parser.intro
    if len(text) <= 150:
        return text
    head = text[:149]
    if not text[149].isspace() and " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,.;:…") + "…"


def description_of(post):
    """The short text of a material for the card of a feed item.

    It is the beginning of the article itself, without the title and the
    table of contents: a card that lists the sections of the article is
    noise, not a description.
    """
    # Keep section headings in the feed, unlike the website's shorter teaser.
    # HTMLParser decodes entities once; the XML writer escapes the result once.
    parser = _ReaderIntro(feed=True)
    parser.feed(post.get("body_html") or "")
    parser.close()
    return " ".join(parser.feed_blocks)[:320].strip()


def parse_date(s):
    return dzen_feed.publication_time(s)


def article_assets_match(post):
    """The cover and every following file must match this article, *in order*."""
    images = post.get("image_files")
    if not isinstance(images, list) or len(images) not in (7, 8):
        return False
    directory = "content/assets/" + post["channel"] + "/"
    if any(not isinstance(f, str) or not re.fullmatch(
            re.escape(directory) + r"[0-9a-f]{64}/[A-Za-z0-9._-]+\.jpg", f) for f in images):
        return False
    if len(set(images)) != len(images) or len({f.rsplit("/", 1)[0] for f in images}) != 1:
        return False
    used = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', post["body_html"])
    if used != [f.removeprefix("content") for f in images] or any(not (BASE / f).is_file() for f in images):
        return False
    origin = post.get("publish_source") or {}
    if not isinstance(origin, dict):
        return False
    transfer = origin.get("version") == "private-transfer-v1"
    if transfer or origin.get("version") == "publish-private-v2":
        if (not isinstance(origin.get("article"), str)
                or images[0].split("/")[3] != sha256(origin["article"].encode()).hexdigest()
                or any(not isinstance(origin.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", origin[key])
                       for key in ("package_sha256", "text_sha256"))):
            return False
        if transfer:
            # Compact private-transfer-v1 sidecars omit redundant URL paths.
            # Bind every slot to the article and the already checked HTML order.
            if images != [directory + images[0].split("/")[3] + f"/image-{i:02d}.jpg"
                          for i in range(len(images))]:
                return False
        elif origin.get("body_sha256") != sha256(post["body_html"].encode()).hexdigest():
            return False
    sources = post.get("image_sources")
    if sources is None:  # Older manually approved records predate provenance sidecars.
        return not transfer and post.get("release_mode") != "owner_approved_private_publication"
    if not isinstance(sources, list) or len(sources) != len(images):
        return False
    seen = set()
    for name, path, source in zip(images, used, sources):
        if not isinstance(source, dict) or source.get("file") != name:
            return False
        compact = transfer and set(source) == {"file", "sha256", "size"}
        if not compact and source.get("path") != path:
            return False
        raw = (BASE / name).read_bytes()
        fingerprint = sha256(raw).hexdigest()
        size = dzen_feed.jpeg_size(raw)
        if (fingerprint in seen or source.get("sha256") != fingerprint or not size
                or size[0] < dzen_feed.MIN_IMAGE_WIDTH or list(size) != source.get("size")):
            return False
        seen.add(fingerprint)
    return True


def read_posts(now):
    # Global publication freeze: NO articles or populated RSS without explicit approval.
    settings, _ = config()
    if settings.get('publication_enabled') is not True:
        return []
    published = []
    claimed_paths = set()
    for path in sorted(ARTICLES.glob("*.json")):
        post = json.loads(path.read_text(encoding="utf-8"))
        if post.get("channel") not in CHANNELS:
            raise ValueError("Unknown channel in " + str(path))
        if post.get("status") != "approved":
            continue
        # A bad schedule belongs to one record, not its siblings. Never
        # substitute the build time or stage its images on a parse failure.
        try:
            date = parse_date(post.get("publish_at"))
        except dzen_feed.FeedContractError:
            continue
        if date > now:
            continue
        # For a machine-approved release validate its original content digest and
        # the locked 20-point triage limit. Legacy manually approved releases are
        # still subject to their separate explicit authorization fields.
        if post.get("release_mode") == "automatic_with_verified_evidence":
            from editorial_auto_route import digest_article, ACTIVE_CHANNELS, RISK_THRESHOLD
            record = post.get("auto_release_record") or {}
            if (post.get("channel") not in ACTIVE_CHANNELS or
                    record.get("article_sha256") != digest_article(post) or
                    record.get("evidence_version") != "editorial-auto-route-v1" or
                    not isinstance(record.get("editorial_risk_score"), (int, float)) or
                    isinstance(record.get("editorial_risk_score"), bool) or
                    not 0 <= record["editorial_risk_score"] <= RISK_THRESHOLD):
                continue
        elif post.get("release_mode") == "automatic_private_verified_v1":
            # The post-launch private bridge has its own exact ledger/package
            # evidence and launch boundary. Recheck the record and actual bytes.
            if __package__:
                from .editorial_private_release_record import validate as validate_private_release
            else:
                from editorial_private_release_record import validate as validate_private_release
            try:
                policy = json.loads((BASE / "config/ai_revision_policy.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not validate_private_release(post, BASE, settings, policy, now):
                continue
        elif post.get("release_mode") == "held_private_transfer":
            # A staged bundle cannot be released by merely flipping legacy flags.
            continue
        elif post.get("auto_release_candidate") is True:
            # An unprocessed candidate must never bypass the auto-release record
            # through legacy approval flags.
            continue
        # A separate, per-article release command is mandatory.
        if post.get("publication_authorized") is not True or post.get("release_hold") is not False:
            continue
        if post.get("editorial_reviewed") is not True or post.get("rights_reviewed") is not True:
            continue
        # Legacy single-detector ai_score is not sufficient for publication.
        # A documented review of at least two independent completed checks is required.
        checks = post.get("ai_checks", [])
        if post.get("ai_reviewed") is not True or not isinstance(checks, list):
            continue
        providers = {
            check.get("provider", "").strip().lower()
            for check in checks
            if isinstance(check, dict)
            and check.get("status") == "completed"
            and isinstance(check.get("provider"), str)
            and check.get("provider", "").strip()
        }
        if len(providers) < 2:
            continue
        # Main editorial detector must have an actual traceable, completed review.
        # The other three checks are comparison-only, never averaged or thresholded.
        # This does NOT grant publication: user authorization remains mandatory.
        by_provider = {
            ch.get("provider", "").strip().lower(): ch
            for ch in checks
            if isinstance(ch, dict)
            and isinstance(ch.get("provider"), str)
            and ch.get("status") == "completed"
        }
        required = {"modernbert", "lightgbm", "transformer", "ai_accent_detector"}
        if not required.issubset(by_provider):
            continue
        if any(not isinstance(by_provider[k].get("report_ref"), str)
               or not by_provider[k]["report_ref"].strip() for k in required):
            continue
        # Model A >80 flags editorial review; no legacy ruBERT <=25 release cutoff.
        # Publication is still separately forbidden before an explicit project launch.
        if post.get("ai_editorial_escalation_unresolved") is True:
            continue
        _, length_issue = check_article_length(post.get("body_html", ""), post.get("length_exception_reason"))
        if length_issue:
            continue
        if post.get("release_mode") == "held_private_transfer":
            continue
        if post.get("release_mode") == "automatic_private_verified_v1":
            # Never interpret a future auto-transfer as a legacy manual approval
            # when the separate release bridge is absent from this checkout.
            try:
                if __package__:
                    from .editorial_private_release_record import validate
                else:
                    from editorial_private_release_record import validate
                policy = json.loads((BASE / "config/ai_revision_policy.json").read_text(encoding="utf-8"))
            except (ImportError, OSError, ValueError):
                continue
            if not validate(post, BASE, settings, policy, now):
                continue
        if not article_assets_match(post):
            continue
        if not re.fullmatch("[a-z0-9][a-z0-9-]{1,100}", post.get("slug", "")):
            raise ValueError("Unsafe slug")
        try:
            # One malformed headline must not produce a conflicting page or
            # abort the build for other approved articles.
            dzen_feed.split_source_headline(post.get("title"), post["body_html"])
            with_attribution(post["body_html"], post.get("image_sources"))
        except (ProvenanceError, dzen_feed.FeedContractError):
            continue
        post["date"] = date
        post["path"] = "/%s/%s/" % (post["channel"], post["slug"])
        # The path is also the feed GUID. Two otherwise eligible records
        # must not silently overwrite a page or claim the same feed item.
        # Fail before build() writes anything; never pick a winner by date.
        if post["path"] in claimed_paths:
            raise ValueError("duplicate_publication_path")
        claimed_paths.add(post["path"])
        published.append(post)
    return sorted(published, key=lambda a: a["date"], reverse=True)
CSS = r"""
:root{color-scheme:dark;font-family:system-ui,-apple-system,"Segoe UI",Arial,sans-serif;background:#0c1422;color:#e8eef8}*{box-sizing:border-box}
body{margin:0}a{color:inherit;text-decoration:none}.container{max-width:1080px;margin:auto;padding:0 24px}
header{border-bottom:1px solid #ffffff20;background:#101a2a;position:sticky;top:0;z-index:10}nav{display:flex;align-items:center;justify-content:space-between;gap:16px;min-height:72px}
.brand{font-size:20px;font-weight:800;letter-spacing:.02em}.navlinks{display:flex;gap:20px;flex-wrap:wrap;color:#cbd9e8;font-size:14px}
.hero{padding:80px 0 55px;background:radial-gradient(ellipse at 82% 25%,#2a4c7770,transparent 60%),linear-gradient(145deg,#0a1729,#152c41)}
h1{font-size:clamp(32px,5vw,58px);line-height:1.11;margin:0 0 18px;letter-spacing:-.03em}h2{font-size:23px;margin:0 0 11px}.lead{max-width:720px;color:#bbcadb;font-size:19px;line-height:1.5}
.eyebrow{color:#83bfd4;letter-spacing:.12em;font-size:12px;font-weight:700;text-transform:uppercase}
main{min-height:55vh;padding-top:48px!important;padding-bottom:62px!important}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.card,.post{border:1px solid #ffffff20;border-radius:16px;overflow:hidden;background:#172438;display:block;transition:transform .2s}.card:hover,.post:hover{transform:translateY(-3px)}
.art{height:170px;display:flex;align-items:center;justify-content:center;font-size:72px;background:radial-gradient(ellipse at 35% 35%,#507da9,#182c44)}
.art.legends{background:radial-gradient(ellipse at 80% 35%,#785f73,#15192d)}.art.science{background:radial-gradient(ellipse at 25% 35%,#43849b,#10213f)}
.info{padding:23px}.info p,.post p{color:#b8c7d8;line-height:1.5}.chip{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:#a0b5d0}
.posts{display:grid;grid-template-columns:repeat(2,1fr);gap:16px}.post{padding:22px}.date{color:#8ca2ba;font-size:12px;margin-bottom:8px}
.rss{display:inline-block;margin:25px 0;padding:9px 15px;border:1px solid #50738e;border-radius:30px;color:#a4d6e9}.article{max-width:750px;margin:auto}
.article h1{font-size:clamp(30px,5vw,46px)}.article-body{font-size:18px;line-height:1.75}.article-body figure{margin:28px 0}.article-body img{width:100%;height:auto;border-radius:12px}
.empty{border:1px dashed #506078;border-radius:12px;padding:32px;color:#a9bdd3}footer{border-top:1px solid #ffffff20;padding:26px 0;color:#a1b4c9;font-size:14px}
@media(max-width:750px){.grid,.posts{grid-template-columns:1fr}.hero{padding:50px 0 30px}nav{flex-direction:column;padding:16px 0}.art{height:130px}}
"""
def shell(title, body, desc, canonical, site_url):
    return ( '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{esc(title)} — Три истории мира</title>'
        f'<meta name="description" content="{esc(desc)}">'
        f'<link rel="canonical" href="{esc(canonical)}">'
        '<link rel="stylesheet" href="/styles.css">'
        '</head><body><header><nav class="container"><a href="/" class="brand">✦ Три истории мира</a>'
        '<div class="navlinks"><a href="/cinema/">Кино</a><a href="/legends/">Легенды</a>'
        '<a href="/science/">Наука</a></div></nav></header>'
        + body + '<footer><div class="container">© Редакция · <a href="/rss/">RSS</a> · '
        '<a href="/about/">О проекте</a></div></footer></body></html>' )
def abs_content(raw, url):
    return re.sub(r'(src|href)="/', lambda m: m.group(1)+'="'+url+'/', raw)
def image_widths(posts):
    """The real pixel width of every image of every published post.

    Dzen rejects an image narrower than 700 pixels, so the feed must be built
    from measured files, never from the declared sizes in the article. The
    result is keyed by the published path of the image, the same key the body
    of the item uses.
    """
    return _site_images(posts)[0]


def _site_images(posts, *, output=None):
    """Measure and optionally stage one image at a time, never reopening it for copying."""
    widths, lengths = {}, {}
    for post in posts:
        sources = post.get("image_sources")
        for index, name in enumerate(post.get("image_files") or []):
            path = BASE / name
            if output is None and not path.is_file():
                continue
            raw = path.read_bytes()
            public = name.removeprefix("content/")
            if output is not None:
                # The input may have changed since article_assets_match().
                # Bind the actual output bytes to the recorded proof, when
                # present, before creating any page or RSS for this build.
                if sources is not None and sha256(raw).hexdigest() != sources[index]["sha256"]:
                    raise ValueError("publication_image_changed")
                destination = output / public
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(raw)
            lengths[name] = len(raw)
            size = dzen_feed.jpeg_size(raw)
            if size:
                widths["/" + public] = size[0]
    return widths, lengths


def rss(channel_key, channel, posts, site_url, widths=None, *, lengths=None):
    """A Dzen-compatible RSS 2.0 feed for one channel.

    The item structure follows the Dzen specification: the publication method,
    the format, the indexing and the commenting mode travel in `category`,
    the headline is duplicated inside `content:encoded`, and the body keeps
    only the elements Dzen renders. A post whose images are narrower than
    Dzen's minimum, or whose body carries an unsupported element, is refused
    instead of being published in a broken form.
    """
    name, desc, icon, color = channel
    widths = widths if widths is not None else {}
    # The link of the feed is the page of the channel. The combined feed
    # covers the whole site, and its page is the site itself, not a page of
    # a channel that does not exist.
    channel_link = site_url + "/" if channel_key == "all" else site_url + "/" + channel_key + "/"
    items = []
    for post in posts[:dzen_feed.MAX_ITEMS_PER_SUBMISSION]:
        # The width check runs on the site-relative paths, the same keys the
        # measured widths use; the body itself is made absolute afterwards.
        try:
            _, images = dzen_feed.sanitize_body(post["body_html"])
        except dzen_feed.FeedContractError:
            continue
        images = [path for path in images if path]
        if not dzen_feed.image_widths_ok(images, widths):
            continue
        cover = None
        cover_length = None
        if post["image_files"]:
            cover_name = post["image_files"][0]
            cover = site_url + "/" + cover_name.replace("content/assets/", "assets/")
            if lengths is not None:
                cover_length = lengths[cover_name]
            else:
                cover_file = BASE / cover_name
                cover_length = cover_file.stat().st_size if cover_file.is_file() else None
        try:
            item = dzen_feed.build_item(
                title=post["title"], link=site_url + post["path"],
                guid=site_url + post["path"], date=post["date"],
                description=description_of(post),
                body_html=abs_content(with_attribution(post["body_html"], post.get("image_sources")), site_url),
                cover_url=cover, cover_length=cover_length)
        except (dzen_feed.FeedContractError, ProvenanceError):
            continue
        problems = dzen_feed.check_item(item)
        if problems:
            continue
        items.append("<item>" + item + "</item>")
    return dzen_feed.build_feed(
        title=name, link=channel_link, description=desc,
        items=items, last_build=datetime.now(timezone.utc))
def build(now=None):
    now=now or datetime.now(timezone.utc)
    _,url=config()
    posts=read_posts(now)
    widths,lengths=_site_images(posts, output=OUT)
    OUT.mkdir(parents=True,exist_ok=True)
    write(OUT/"styles.css",CSS)
    cards=''.join(f'<a class="card" href="/{k}/"><div class="art {k}">{v[2]}</div><div class="info"><span class="chip">Направление</span><h2>{esc(v[0])}</h2><p>{esc(v[1])}</p></div></a>' for k,v in CHANNELS.items())
    landing='<section class="hero"><div class="container"><p class="eyebrow">Независимая редакция</p><h1>Истории, которые меняют взгляд на мир.</h1><p class="lead">Кино, городские легенды и удивительные открытия. Три направления, каждый день новые идеи.</p></div></section><main class="container"><h2>Наши каналы</h2><div class="grid">'+cards+'</div></main>'
    write(OUT/"index.html",shell("Главная",landing,"Три тематических направления",url+"/",url))
    for key,ch in CHANNELS.items():
        subset=[p for p in posts if p["channel"]==key]
        previews = [(p, web_preview(p)) for p in subset]
        listing = "".join(
            f'<a class="post" href="{esc(p["path"])}"><div class="date">{p["date"].strftime("%d.%m.%Y")}</div>'
            f'<h2>{esc(p["title"])}</h2><p>{esc(preview)}</p></a>' for p, preview in previews)
        content=f'<main class="container"><h1>{esc(ch[0])}</h1><p class="lead">{esc(ch[1])}</p><a class="rss" href="/feeds/{key}.xml">RSS-лента</a>'
        content+=(f'<div class="posts">{listing}</div>' if listing else '<div class="empty">Готовим первые публикации. Они появятся после редакционного утверждения.</div>')+'</main>'
        write(OUT/key/"index.html",shell(ch[0],content,ch[1],url+"/"+key+"/",url))
        for p, preview in previews:
            credited_body = with_attribution(p["body_html"], p.get("image_sources"))
            body=f'<main class="container"><article class="article"><p class="date">{p["date"].strftime("%d.%m.%Y")}</p>{page_heading(p)}<div class="article-body">{credited_body}</div></article></main>'
            write(OUT/key/p["slug"]/"index.html",shell(p["title"],body,preview,url+p["path"],url))
        feed=rss(key,ch,subset,url,widths,lengths=lengths)
        ET.fromstring(feed)
        write(OUT/"feeds"/(key+".xml"),feed)
    # Dzen wants at least ten materials in the first marked-up feed. The
    # channel feeds carry the material of one channel each, so a combined
    # feed carries the whole site and satisfies the requirement on its own.
    combined=rss("all",("Три истории мира","Кино, городские легенды и доступный научпоп.","✦","#50738e"),
                 posts,url,widths,lengths=lengths)
    ET.fromstring(combined)
    write(OUT/"feeds"/"all.xml",combined)
    feed_links=''.join(f'<p><a class="rss" href="/feeds/{k}.xml">{esc(v[0])}</a></p>' for k,v in CHANNELS.items())
    write(OUT/"rss"/"index.html",shell("RSS",'<main class="container"><h1>RSS-ленты</h1>'
        '<p><a class="rss" href="/feeds/all.xml">Все материалы</a></p>'+feed_links+'</main>',"RSS-ленты",url+"/rss/",url))
    write(OUT/"about"/"index.html",shell("О проекте",'<main class="container"><h1>О проекте</h1><p class="lead">Три редакционных направления: кино, авторские художественные истории и доступный научпоп.</p></main>',"О проекте",url+"/about/",url))
    paths=["/","/rss/","/about/"]+[f"/{k}/" for k in CHANNELS]+[p["path"] for p in posts]
    sitemap=ET.Element("urlset",{"xmlns":"http://www.sitemaps.org/schemas/sitemap/0.9"})
    for path in paths:
        ET.SubElement(ET.SubElement(sitemap,"url"),"loc").text=url+path
    write(OUT/"sitemap.xml",'<?xml version="1.0" encoding="utf-8"?>\n'+ET.tostring(sitemap,encoding="unicode"))
    # Dzen reads the feed only when robots.txt does not forbid it, so the
    # feed paths are allowed explicitly.
    feed_allows = "Allow: /feeds/all.xml\n" + "".join(f"Allow: /feeds/{key}.xml\n" for key in CHANNELS)
    write(OUT/"robots.txt",f"User-agent: *\nAllow: /\n{feed_allows}Sitemap: {url}/sitemap.xml\n")
    write(OUT/".nojekyll","")
    print(json.dumps({"url":url,"published":len(posts),"feeds":[f"/feeds/{k}.xml" for k in CHANNELS]+["/feeds/all.xml"]},ensure_ascii=False))
if __name__=="__main__":
    build()
