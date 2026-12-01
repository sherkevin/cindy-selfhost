"""Fixed checks on inert text. No shell, browser, imports from the project, or network."""

from html.parser import HTMLParser
import re


class PlainPage(HTMLParser):
    tags = set(
        "html head title meta link body header footer main aside section article nav div span h1 h2 h3 h4 h5 h6 p a small strong em b i ul ol li dl dt dd time figure figcaption table thead tbody tr th td caption br hr address details summary code pre blockquote".split()
    )
    attrs = set(
        "lang dir id class role title tabindex datetime scope colspan rowspan open charset name content rel href media type".split()
    )

    def handle_starttag(self, tag, attrs):
        if tag not in self.tags:
            raise ValueError("Remove unsupported HTML tag: " + tag)
        for attr, value in attrs:
            if attr not in self.attrs and not attr.startswith(("data-", "aria-")):
                raise ValueError("Remove unsupported HTML attribute: " + attr)
            if attr == "href" and not (
                tag == "a"
                and value
                and value.startswith("#")
                or tag == "link"
                and value
                and re.fullmatch(r"[a-z][a-z0-9_-]{0,39}\.css", value)
            ):
                raise ValueError("Use only an in-page anchor or a local stylesheet")
        properties = dict(attrs)
        if tag == "link" and properties.get("rel") != "stylesheet":
            raise ValueError("Use link only for a local stylesheet")
        if (
            tag == "meta"
            and "charset" not in properties
            and properties.get("name") not in ("viewport", "description", "author")
        ):
            raise ValueError(
                "Use a standard charset, viewport, description or author meta tag"
            )


def check_text(rule, text):
    if "mustContain" in rule:
        for item in rule["mustContain"]:
            if item not in text:
                return "Missing required text: " + item
        for item in rule["mustOmit"]:
            if item in text:
                return "Remove unsupported text: " + item
        return None
    if "contains" in rule:
        return (
            None
            if rule["contains"] in text
            else "Missing required text: " + rule["contains"]
        )
    if rule["format"] == "plain-html":
        parser = PlainPage()
        try:
            parser.feed(text)
            parser.close()
        except (ValueError, AssertionError) as problem:
            return str(problem)[:160]
    if rule["format"] == "local-css":
        if re.search(
            r"[\\]|(?:url|expression|image-set|image|src)\s*\(|@import\b|javascript\s*:",
            text,
            re.I,
        ):
            return "Remove external resources, escaped identifiers and executable CSS"
    return None
