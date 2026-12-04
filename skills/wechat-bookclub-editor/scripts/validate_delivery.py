#!/usr/bin/env python3
import argparse
import json
from html.parser import HTMLParser
from pathlib import Path


class StructureParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.h1 = self.h2 = self.articles = self.scripts = self.external_css = self.inline_styles = 0

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "h1": self.h1 += 1
        elif tag == "h2": self.h2 += 1
        elif tag == "article": self.articles += 1
        elif tag == "script": self.scripts += 1
        elif tag == "link" and attr.get("rel") == "stylesheet": self.external_css += 1
        if "style" in attr: self.inline_styles += 1


def require_file(path: Path, minimum: int, errors: list[str]) -> str:
    if not path.is_file():
        errors.append(f"missing file: {path}")
        return ""
    text = path.read_text(encoding="utf-8")
    if len(text.strip()) < minimum: errors.append(f"file too small: {path}")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate book-club delivery structure.")
    parser.add_argument("--article", required=True)
    parser.add_argument("--audit", required=True)
    parser.add_argument("--html", required=True)
    args = parser.parse_args()
    errors = []
    article = require_file(Path(args.article), 800, errors)
    audit = require_file(Path(args.audit), 800, errors)
    html = require_file(Path(args.html), 1200, errors)
    if article and article.count("# ") < 1: errors.append("article has no level-1 heading")
    if audit and not all(term in audit for term in ("逻辑", "修正")): errors.append("audit lacks logic/correction framing")
    structure = StructureParser()
    if html:
        try:
            structure.feed(html); structure.close()
        except Exception as exc:
            errors.append(f"HTML parse error: {exc}")
        if structure.h1 != 1: errors.append(f"HTML requires exactly one h1, found {structure.h1}")
        if structure.h2 < 3: errors.append(f"HTML requires at least three h2 headings, found {structure.h2}")
        if structure.articles != 1: errors.append(f"HTML requires exactly one article, found {structure.articles}")
        if structure.scripts: errors.append("HTML must not contain scripts")
        if structure.external_css: errors.append("HTML must not contain external stylesheets")
        if structure.inline_styles < 10: errors.append("HTML has too few inline styles")
    report = {
        "ok": not errors,
        "errors": errors,
        "html": {
            "h1": structure.h1,
            "h2": structure.h2,
            "article": structure.articles,
            "script": structure.scripts,
            "external_css": structure.external_css,
            "inline_styles": structure.inline_styles,
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
