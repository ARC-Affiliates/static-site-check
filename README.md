# sitecheck

A crawl checker for static HTML sites. One Python file, standard library only.

Point it at the folder your static-site generator produces (the folder you
upload to your host) and it walks every HTML page and tells you what is broken
before you deploy.

```
python sitecheck.py ./public --base-url https://example.com
```

```
/about/index.html
  ERROR   h1               page has 2 <h1> elements (want exactly 1)
  ERROR   jsonld           JSON-LD block 1 has a node without @type
/index.html
  ERROR   duplicate-id     duplicate id attribute  [nav]
  ERROR   missing-asset    referenced file is missing  [/assets/photo@2x.webp]
  ERROR   broken-link      internal link does not resolve to a file  [/nowhere/]
  ERROR   broken-fragment  fragment target id not found on this page  [#nope]

2 HTML pages checked: 6 errors, 0 warnings
```

It exits `1` when it finds an error, so it can gate a build or a deploy.

## What it checks

| Check | Level | What it means |
|---|---|---|
| `broken-link` | error | An internal `<a href>` does not resolve to a file. `/about/`, `/about`, `/about.html` and `/about/index.html` are all tried. |
| `broken-fragment` | error | A link to `#section` (same page or another page) names an `id` that does not exist on the target page. |
| `missing-asset` | error | An `<img>`, `srcset` candidate, `<script src>`, stylesheet, icon, manifest, preload, `<video>`/`<audio>`/`<source>`, poster or `<iframe src>` points at a file that is not in the folder. |
| `jsonld` | error | A `<script type="application/ld+json">` block does not parse as JSON, has no `@context`, or contains a node (top level or inside `@graph`) with no `@type`. |
| `duplicate-id` | error | The same `id` attribute appears more than once on one page, which breaks fragment links, `aria-labelledby` and `<label for>`. |
| `h1` | error | The page has zero or more than one `<h1>`. |
| `title`, `meta-description`, `canonical` | warning | The page is missing one of the three. Pages marked `noindex` are not asked for a canonical. |
| `img-alt` | warning | `<img>` elements with no `alt` attribute at all (an empty `alt=""` is fine and is how you mark decorative images). |

External links are not fetched. This is a build-time check that runs in well
under a second on a few hundred pages, with no network access and no
dependencies.

## Install

There is nothing to install. Copy `sitecheck.py` into your project, or clone
this repository. Python 3.9 or newer.

## Usage

```
usage: sitecheck [-h] [--base-url BASE_URL] [--ignore-prefix IGNORE_PREFIX]
                 [--json FILE] [--no-warnings] [--fail-on-warnings] [--version]
                 root
```

- `root`: the folder that holds the built site.
- `--base-url https://example.com`: absolute links to this origin are treated as
  internal and checked. Without it, only relative and root-relative links are
  checked.
- `--ignore-prefix /api/`: skip targets under a path that your host serves
  from somewhere other than the folder (serverless functions, redirects,
  proxied paths). Repeatable.
- `--json report.json`: also write the full report as JSON (every page, every
  finding, counts per check).
- `--no-warnings`: print errors only.
- `--fail-on-warnings`: exit non-zero on warnings too.

### As a deploy gate

```sh
python build.py && python sitecheck.py public --base-url https://example.com || exit 1
```

Or in GitHub Actions, after your build step:

```yaml
- run: python sitecheck.py public --base-url https://example.com --json sitecheck.json
- uses: actions/upload-artifact@v4
  if: always()
  with: { name: sitecheck, path: sitecheck.json }
```

### From Python

```python
from pathlib import Path
import sitecheck

pages = sitecheck.SiteChecker(Path("public"), base_url="https://example.com").run()
errors = [f for p in pages.values() for f in p.findings if f.level == "error"]
```

## Why this exists

[ARC Affiliates](https://arcaffiliates.com/web-design/) builds websites for
local businesses as static HTML from a generator, then deploys the output to an
edge network. A site with a few hundred pages, a service-by-city matrix and a
JSON-LD graph on every page accumulates small breakages fast: a renamed image,
a city page that moved, a stray trailing comma in a schema block that quietly
turns the whole page's structured data into nothing. The checks in this file
are the ones that caught real problems on real builds, so every ARC build runs
them before it is allowed to deploy. This is a standalone version of that step.

## Tests

```
python -m unittest discover tests
```

The fixture in `tests/fixture/` is a two-page site with one of every problem
planted in it.

## License

MIT. See `LICENSE`.
