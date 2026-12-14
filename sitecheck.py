#!/usr/bin/env python3
"""sitecheck: a crawl checker for static HTML sites.

Point it at the output folder of a static-site build (the folder you would
upload to your host) and it walks every HTML file and reports:

  * internal links that do not resolve to a file
  * fragment links (#section) whose target id does not exist on that page
  * images, scripts, stylesheets, srcset candidates, posters and favicons
    that are missing from the folder
  * JSON-LD blocks that do not parse, or parse without @context / @type
  * duplicate id attributes on one page
  * pages with no <h1> or more than one
  * pages missing a <title>, a meta description or a canonical link (warnings)
  * <img> tags without an alt attribute (warnings)

It uses only the Python standard library, so it runs anywhere Python 3.9+
runs, and it exits non-zero when it finds an error, so it can gate a deploy.

    python sitecheck.py ./public
    python sitecheck.py ./public --base-url https://example.com --json report.json

Author: ARC Affiliates, https://arcaffiliates.com/web-design/
License: MIT
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field, asdict
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit, unquote

__version__ = "1.0.0"

HTML_SUFFIXES = {".html", ".htm"}
SKIP_SCHEMES = ("mailto:", "tel:", "sms:", "javascript:", "data:", "blob:")
# Attributes that point at files the page needs.
ASSET_ATTRS = {
    "img": ("src",),
    "source": ("src",),
    "script": ("src",),
    "video": ("src", "poster"),
    "audio": ("src",),
    "iframe": ("src",),
    "embed": ("src",),
    "object": ("data",),
    "track": ("src",),
}
LINK_REL_ASSETS = {"stylesheet", "icon", "shortcut icon", "apple-touch-icon",
                   "manifest", "preload", "modulepreload", "prefetch"}


@dataclass
class Finding:
    level: str          # "error" or "warning"
    check: str          # short machine name of the check
    page: str           # page path relative to the root
    detail: str         # what was found
    target: str = ""    # the href/src/id involved, when there is one


@dataclass
class PageReport:
    path: str
    title: Optional[str] = None
    h1_count: int = 0
    links: int = 0
    assets: int = 0
    jsonld_blocks: int = 0
    findings: List[Finding] = field(default_factory=list)


class _PageParser(HTMLParser):
    """Collects the handful of things sitecheck cares about from one page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: List[str] = []
        self._in_title = False
        self.h1_count = 0
        self.ids: List[str] = []
        self.hrefs: List[str] = []
        self.assets: List[str] = []
        self.jsonld: List[str] = []
        self._in_jsonld = False
        self._jsonld_buf: List[str] = []
        self.has_meta_description = False
        self.has_canonical = False
        self.imgs_without_alt = 0
        self.noindex = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        tag = tag.lower()
        if "id" in a and a["id"].strip():
            self.ids.append(a["id"].strip())
        if tag == "title":
            self._in_title = True
        elif tag == "h1":
            self.h1_count += 1
        elif tag == "a" and a.get("href"):
            self.hrefs.append(a["href"])
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name == "description" and a.get("content", "").strip():
                self.has_meta_description = True
            if name == "robots" and "noindex" in a.get("content", "").lower():
                self.noindex = True
        elif tag == "link":
            rels = {r.strip().lower() for r in a.get("rel", "").split()}
            if "canonical" in rels and a.get("href"):
                self.has_canonical = True
            if rels & LINK_REL_ASSETS and a.get("href"):
                self.assets.append(a["href"])
        elif tag == "script":
            if a.get("type", "").lower().strip() == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_buf = []
            elif a.get("src"):
                self.assets.append(a["src"])
        if tag == "img":
            if "alt" not in a:
                self.imgs_without_alt += 1
        if tag in ASSET_ATTRS:
            for attr in ASSET_ATTRS[tag]:
                if tag == "script" and attr == "src":
                    continue  # handled above
                if a.get(attr):
                    self.assets.append(a[attr])
        if tag in ("img", "source") and a.get("srcset"):
            for cand in a["srcset"].split(","):
                url = cand.strip().split()[0] if cand.strip() else ""
                if url:
                    self.assets.append(url)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self.jsonld.append("".join(self._jsonld_buf))

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._in_jsonld:
            self._jsonld_buf.append(data)

    @property
    def title(self) -> Optional[str]:
        t = "".join(self.title_parts).strip()
        return t or None


class SiteChecker:
    def __init__(self, root: Path, base_url: Optional[str] = None,
                 index_names: Tuple[str, ...] = ("index.html", "index.htm"),
                 ignore_prefixes: Tuple[str, ...] = ()) -> None:
        self.root = root.resolve()
        self.base_host = urlsplit(base_url).netloc.lower() if base_url else None
        self.index_names = index_names
        self.ignore_prefixes = ignore_prefixes
        self.pages: Dict[str, PageReport] = {}
        self._ids_by_page: Dict[str, Set[str]] = {}
        self._files: Set[str] = set()   # every file under root, as "/a/b.ext"
        self._dirs: Set[str] = set()    # every folder under root, as "/a/b"
        self._index_files()

    # ----- file resolution -------------------------------------------------

    def html_files(self) -> List[Path]:
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for f in filenames:
                if Path(f).suffix.lower() in HTML_SUFFIXES:
                    out.append(Path(dirpath) / f)
        return sorted(out)

    def _index_files(self) -> None:
        """Walk the root once so every later lookup is a set membership test."""
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            d = Path(dirpath).relative_to(self.root).as_posix()
            d = "" if d == "." else "/" + d
            self._dirs.add(d or "/")
            for f in filenames:
                self._files.add((d + "/" + f) if d else "/" + f)

    @staticmethod
    def _norm(rel: str) -> str:
        rel = "/" + rel.lstrip("/")
        while "//" in rel:
            rel = rel.replace("//", "/")
        return rel

    def _exists(self, rel: str) -> bool:
        """True if `rel` (root-relative) is a file or a folder inside the root."""
        n = self._norm(rel)
        return n in self._files or n.rstrip("/") in self._dirs

    def _is_file(self, rel: str) -> bool:
        return self._norm(rel) in self._files

    def resolve_page(self, rel: str) -> Optional[str]:
        """Return the site-relative path of the file that serves `rel`, or None."""
        rel = unquote(rel)
        candidates = [rel]
        if rel.endswith("/"):
            candidates += [rel + i for i in self.index_names]
        else:
            candidates.append(rel + ".html")
            candidates += [rel + "/" + i for i in self.index_names]
        for c in candidates:
            if self._is_file(c):
                return self._norm(c)
        return None

    def _is_internal(self, url: str) -> Optional[Tuple[str, str]]:
        """Split a URL into (path, fragment) if it points inside this site."""
        u = url.strip()
        if not u or u.startswith(SKIP_SCHEMES):
            return None
        parts = urlsplit(u)
        if parts.scheme in ("http", "https"):
            if not self.base_host or parts.netloc.lower() != self.base_host:
                return None
        elif parts.scheme or parts.netloc:
            return None  # ftp:, //cdn.example.com, etc.
        return parts.path, parts.fragment

    @staticmethod
    def _join(page_rel: str, path: str) -> str:
        """Resolve `path` against the page's directory, returning a root-relative path."""
        if path.startswith("/"):
            base = ""
            parts = path.split("/")
        else:
            base = page_rel.rsplit("/", 1)[0]
            parts = (base + "/" + path).split("/")
        out: List[str] = []
        for seg in parts:
            if seg in ("", "."):
                if seg == "" and not out:
                    continue
                if seg == ".":
                    continue
                out.append(seg)
            elif seg == "..":
                if out and out[-1] != "":
                    out.pop()
            else:
                out.append(seg)
        joined = "/" + "/".join(s for s in out if s != "")
        if path.endswith("/") and not joined.endswith("/"):
            joined += "/"
        return joined

    # ----- the checks ------------------------------------------------------

    def check_page(self, file: Path) -> PageReport:
        rel = "/" + file.relative_to(self.root).as_posix()
        rep = PageReport(path=rel)
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            rep.findings.append(Finding("error", "read", rel, f"could not read file: {e}"))
            return rep
        p = _PageParser()
        p.feed(text)
        p.close()

        rep.title = p.title
        rep.h1_count = p.h1_count
        rep.links = len(p.hrefs)
        rep.assets = len(p.assets)
        rep.jsonld_blocks = len(p.jsonld)
        self._ids_by_page[rel] = set(p.ids)

        if not p.title:
            rep.findings.append(Finding("warning", "title", rel, "page has no <title>"))
        if not p.has_meta_description:
            rep.findings.append(Finding("warning", "meta-description", rel,
                                        "page has no meta description"))
        if not p.has_canonical and not p.noindex:
            rep.findings.append(Finding("warning", "canonical", rel,
                                        "page has no <link rel=canonical>"))
        if p.h1_count != 1:
            rep.findings.append(Finding("error", "h1", rel,
                                        f"page has {p.h1_count} <h1> elements (want exactly 1)"))
        if p.imgs_without_alt:
            rep.findings.append(Finding("warning", "img-alt", rel,
                                        f"{p.imgs_without_alt} <img> without an alt attribute"))

        seen: Set[str] = set()
        dupes: Set[str] = set()
        for i in p.ids:
            if i in seen:
                dupes.add(i)
            seen.add(i)
        for d in sorted(dupes):
            rep.findings.append(Finding("error", "duplicate-id", rel,
                                        "duplicate id attribute", target=d))

        for n, block in enumerate(p.jsonld, 1):
            try:
                data = json.loads(block)
            except json.JSONDecodeError as e:
                rep.findings.append(Finding("error", "jsonld", rel,
                                            f"JSON-LD block {n} does not parse: {e.msg} "
                                            f"(line {e.lineno}, col {e.colno})"))
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    rep.findings.append(Finding("error", "jsonld", rel,
                                                f"JSON-LD block {n} is not an object"))
                    continue
                if "@graph" in item and isinstance(item["@graph"], list):
                    nodes = item["@graph"]
                    if "@context" not in item:
                        rep.findings.append(Finding("error", "jsonld", rel,
                                                    f"JSON-LD block {n} has @graph but no @context"))
                else:
                    nodes = [item]
                    if "@context" not in item:
                        rep.findings.append(Finding("error", "jsonld", rel,
                                                    f"JSON-LD block {n} has no @context"))
                for node in nodes:
                    if isinstance(node, dict) and "@type" not in node:
                        rep.findings.append(Finding("error", "jsonld", rel,
                                                    f"JSON-LD block {n} has a node without @type"))

        for href in p.assets:
            split = self._is_internal(href)
            if not split:
                continue
            path, _frag = split
            if not path:
                continue
            target = self._join(rel, path)
            if any(target.startswith(pre) for pre in self.ignore_prefixes):
                continue
            if not self._is_file(unquote(target)):
                rep.findings.append(Finding("error", "missing-asset", rel,
                                            "referenced file is missing", target=href))

        # Links are checked in a second pass (fragments need every page's ids).
        rep._hrefs = p.hrefs  # type: ignore[attr-defined]
        return rep

    def check_links(self, rep: PageReport) -> None:
        for href in getattr(rep, "_hrefs", []):
            split = self._is_internal(href)
            if not split:
                continue
            path, frag = split
            if not path and not frag:
                continue
            if not path:
                # same-page fragment
                if frag and frag not in self._ids_by_page.get(rep.path, set()) and frag != "top":
                    rep.findings.append(Finding("error", "broken-fragment", rep.path,
                                                "fragment target id not found on this page",
                                                target=href))
                continue
            target = self._join(rep.path, path)
            if any(target.startswith(pre) for pre in self.ignore_prefixes):
                continue
            served = self.resolve_page(target)
            if served is None:
                rep.findings.append(Finding("error", "broken-link", rep.path,
                                            "internal link does not resolve to a file",
                                            target=href))
                continue
            if frag and frag != "top":
                ids = self._ids_by_page.get(served)
                if ids is not None and frag not in ids:
                    rep.findings.append(Finding("error", "broken-fragment", rep.path,
                                                f"fragment target id not found on {served}",
                                                target=href))

    def run(self) -> Dict[str, PageReport]:
        files = self.html_files()
        for f in files:
            rep = self.check_page(f)
            self.pages[rep.path] = rep
        for rep in self.pages.values():
            self.check_links(rep)
            if hasattr(rep, "_hrefs"):
                del rep._hrefs  # type: ignore[attr-defined]
        return self.pages


# ----- reporting -----------------------------------------------------------

def summarize(pages: Dict[str, PageReport]) -> Dict[str, int]:
    counts: Dict[str, int] = {"pages": len(pages), "errors": 0, "warnings": 0}
    for rep in pages.values():
        for f in rep.findings:
            counts[f.level + "s"] += 1
            counts[f.check] = counts.get(f.check, 0) + 1
    return counts


def print_text(pages: Dict[str, PageReport], show_warnings: bool) -> None:
    for rel in sorted(pages):
        rep = pages[rel]
        shown = [f for f in rep.findings if show_warnings or f.level == "error"]
        if not shown:
            continue
        print(rel)
        for f in shown:
            tgt = f"  [{f.target}]" if f.target else ""
            print(f"  {f.level.upper():7} {f.check:16} {f.detail}{tgt}")
    s = summarize(pages)
    print()
    print(f"{s['pages']} HTML pages checked: {s['errors']} errors, {s['warnings']} warnings")
    detail = ", ".join(f"{k} {v}" for k, v in sorted(s.items())
                       if k not in ("pages", "errors", "warnings"))
    if detail:
        print("  " + detail)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="sitecheck",
        description="Crawl a folder of built static HTML and report broken links, "
                    "missing assets, invalid JSON-LD, duplicate ids and h1 problems.")
    ap.add_argument("root", help="folder that holds the built site (the deploy root)")
    ap.add_argument("--base-url", help="the site's public origin, e.g. https://example.com; "
                                       "absolute links to it are checked as internal")
    ap.add_argument("--ignore-prefix", action="append", default=[],
                    help="skip link/asset targets under this path (repeatable), e.g. /api/")
    ap.add_argument("--json", metavar="FILE", help="also write the full report as JSON")
    ap.add_argument("--no-warnings", action="store_true", help="print errors only")
    ap.add_argument("--fail-on-warnings", action="store_true",
                    help="exit non-zero on warnings too")
    ap.add_argument("--version", action="version", version=f"sitecheck {__version__}")
    args = ap.parse_args(argv)

    root = Path(args.root)
    if not root.is_dir():
        print(f"sitecheck: {root} is not a folder", file=sys.stderr)
        return 2

    checker = SiteChecker(root, base_url=args.base_url,
                          ignore_prefixes=tuple(args.ignore_prefix))
    pages = checker.run()
    print_text(pages, show_warnings=not args.no_warnings)

    if args.json:
        out = {
            "version": __version__,
            "root": str(root),
            "summary": summarize(pages),
            "pages": [asdict(p) for p in pages.values()],
        }
        Path(args.json).write_text(json.dumps(out, indent=2), encoding="utf-8")

    s = summarize(pages)
    if s["errors"] or (args.fail_on_warnings and s["warnings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
