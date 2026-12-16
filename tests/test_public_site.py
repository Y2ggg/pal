"""Public project page and GitHub Pages workflow contract.

Traceability: PRD-TECH-001; ACC-012; 验收 44. This checks repository presentation,
not PAL runtime behavior.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
PAGE_URL = "https://y2ggg.github.io/pal/"
GITHUB_BLOB = "https://github.com/Y2ggg/pal/blob/main/"


class SitePage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lang: str | None = None
        self.meta: dict[str, str] = {}
        self.assets: list[str] = []
        self.links: list[str] = []
        self.script_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {name: value or "" for name, value in attrs}
        if tag == "html":
            self.lang = data.get("lang")
        elif tag == "meta" and data.get("name"):
            self.meta[data["name"]] = data.get("content", "")
        elif tag == "a" and data.get("href"):
            self.links.append(data["href"])
        elif tag == "link":
            if data.get("rel") == "canonical":
                self.links.append(data.get("href", ""))
            elif data.get("rel") in {"icon", "stylesheet", "preload", "manifest"}:
                self.assets.append(data.get("href", ""))
        elif tag in {"img", "source"}:
            if data.get("src"):
                self.assets.append(data["src"])
            if data.get("srcset"):
                for candidate in data["srcset"].split(","):
                    parts = candidate.strip().split()
                    if parts:
                        self.assets.append(parts[0])
        elif tag == "script":
            self.script_count += 1


def site_page() -> SitePage:
    page = SitePage()
    page.feed((SITE / "index.html").read_text(encoding="utf-8"))
    page.close()
    return page


def assert_local_asset(reference: str) -> None:
    assert reference, "空资源引用"
    assert not reference.startswith(("http://", "https://", "//", "/")), reference
    assert ".." not in Path(reference).parts, reference
    path = reference.split("#", 1)[0].split("?", 1)[0]
    assert (SITE / path).is_file(), reference


def test_site_assets_are_local_and_brand_copies_match_public_sources() -> None:
    page = site_page()
    assert page.lang == "zh-CN"
    assert page.meta.get("description")
    assert page.script_count == 0
    assert "styles.css" in page.assets
    assert "assets/pal-icon.svg" in page.assets
    for reference in page.assets:
        assert_local_asset(reference)

    css = (SITE / "styles.css").read_text(encoding="utf-8")
    for target in re.findall(r"url\(([^)]+)\)", css):
        reference = target.strip().strip("'\"")
        if not reference.startswith("data:"):
            assert_local_asset(reference)

    for source, copy in (
        (ROOT / "docs/brand/pal-icon.svg", SITE / "assets/pal-icon.svg"),
        (ROOT / "docs/brand/pal-wordmark.svg", SITE / "assets/pal-wordmark.svg"),
        (ROOT / "docs/brand/pal-wordmark-light.svg", SITE / "assets/pal-wordmark-light.svg"),
        (ROOT / "docs/images/console.png", SITE / "assets/console.png"),
    ):
        assert copy.read_bytes() == source.read_bytes(), f"{copy} 与 {source} 不一致"


def test_site_links_to_existing_public_documents_and_release_entry() -> None:
    page = site_page()
    assert "https://github.com/Y2ggg/pal/releases/latest" in page.links
    assert PAGE_URL in page.links
    linked_paths = set()
    for href in page.links:
        if href.startswith(GITHUB_BLOB):
            relative = href.removeprefix(GITHUB_BLOB).split("#", 1)[0].split("?", 1)[0]
            assert (ROOT / relative).is_file(), relative
            linked_paths.add(relative)
    expected = {
        "CHANGELOG.md",
        "docs/ARCHITECTURE.md",
        "docs/QUICKSTART.md",
        "docs/USER-GUIDE.md",
    }
    assert expected <= linked_paths


def test_pages_workflow_deploys_site_from_main_with_pinned_actions() -> None:
    workflow = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
    workflow = workflow.replace("\r\n", "\n")
    assert "workflow_dispatch:" in workflow
    assert "branches: [main]" in workflow
    assert "pull_request:" not in workflow
    assert "path: site" in workflow
    assert "pages: write" in workflow
    assert "id-token: write" in workflow
    uses = []
    for line in workflow.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- uses:", "uses:")):
            uses.append(stripped.split("uses:", 1)[1].split("#", 1)[0].strip())
    assert any(action.startswith("actions/upload-pages-artifact@") for action in uses)
    for action in uses:
        assert re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}", action), (
            f"action 未固定完整提交：{action}"
        )
