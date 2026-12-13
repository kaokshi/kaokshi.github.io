"""Length policy shared by drafting, delivery and the existing release gates."""
from html.parser import HTMLParser
import re

from contextlib import contextmanager
from contextvars import ContextVar

# Versioned length policies (non-whitespace characters): (minimum, standard maximum,
# exceptional maximum that needs a recorded length_exception_reason).
# v1: legacy rule; orders created before 2026-11-29 stay on it so their saved,
#     already-paid prompts and checkpoints keep matching.
# v2: owner rule of 2026-11-29: 4000-6000, up to 6500 only when necessary and
#     justified; volume follows the material instead of gravitating to the minimum.
# v3 keeps the modern QA route and restores the owner-requested length window.
POLICIES = {"v1": (3000, 6000, 7000), "v2": (4000, 6000, 6500), "v3": (3000, 6000, 7000)}
DEFAULT_POLICY = "v1"
CURRENT_POLICY = "v3"  # assigned to newly submitted orders

# Legacy constants (v1) for callers that validate historical material.
MIN_CHARS, STANDARD_MAX, HARD_MAX = POLICIES["v1"]

_active = ContextVar("editorial_length_policy", default=DEFAULT_POLICY)


def active_policy():
    return _active.get()


def limits():
    return POLICIES[active_policy()]


@contextmanager
def length_policy(name):
    """Apply one order's pinned length policy for the duration of its pipeline run."""
    if name not in POLICIES:
        raise ValueError("unknown_length_policy")
    token = _active.set(name)
    try:
        yield
    finally:
        _active.reset(token)


def check_length(visible_text, reason=None):
    minimum, standard, hard = limits()
    size = len(re.sub(r"\s", "", visible_text))
    if size < minimum:
        return size, "short_text"
    if size > hard:
        return size, "long_text"
    if size > standard and (not isinstance(reason, str) or not reason.strip()):
        return size, "length_exception_reason_missing"
    return size, None


class VisibleBody(HTMLParser):
    HIDDEN = {"script", "style", "head", "template", "noscript", "figcaption"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def check_html_length(html, reason=None):
    body = VisibleBody()
    body.feed(html)
    body.close()
    return check_length(" ".join(body.text), reason)


CONTENTS = re.compile(r"<h2[^>]*>\s*Оглавление\s*</h2>(?:\s*<p>.*?</p>|\s*<ul>.*?</ul>)*",
                       re.S | re.I)


def article_body_text(html):
    """The text of an article body, without the parts that repeat it.

    The body of an article carries the title as its first element and the
    table of contents as a list of the section headings. Both repeat what the
    article already says, so they are not part of its text: the length policy
    counts the prose of the article, and the same article must have the same
    length whether it is measured in the private pipeline or in the site
    build.
    """
    if not isinstance(html, str):
        return ""
    body = CONTENTS.sub(" ", html)
    # The package appends a system-generated bibliography, not reviewed
    # prose. Only the exact URL-only trailer is excluded from the count.
    body = re.sub(r"<h2>Научные источники</h2>(?:\s*<p>https://[^<\s]+</p>)+\s*$", "", body)
    body = re.sub(r"^\s*<h1[^>]*>.*?</h1>", " ", body, flags=re.S)
    parser = VisibleBody()
    parser.feed(body)
    parser.close()
    return " ".join(parser.text)


def check_article_length(html, reason=None):
    """The length of an article body, without its title and its contents."""
    return check_length(article_body_text(html), reason)
