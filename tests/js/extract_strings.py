"""Every Chinese source string the window can show: fixed page text, t("...") in the script, and the localized maps."""
from html.parser import HTMLParser
from pathlib import Path
import re
import sys

WEB = Path(__file__).resolve().parents[2] / "src/attention/resources/web"
CJK = re.compile(r"[一-鿿]")
UNTRANSLATED = {"中文"}  # language names stay in their own language


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self.skip = set(), 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        for name, value in attrs:
            if name in ("placeholder", "aria-label", "title") and value and CJK.search(value):
                self.found.add(value)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and CJK.search(data):
            self.found.add(data.strip())


def strings() -> set[str]:
    page = Page()
    page.feed((WEB / "secretary.html").read_text(encoding="utf-8"))
    script = (WEB / "secretary.js").read_text(encoding="utf-8")
    found = set(page.found)
    found |= {bytes(m, "utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8") if "\\" in m else m
              for m in re.findall(r'\bt\("((?:[^"\\]|\\.)*)"', script)}
    for block in re.findall(r"localized\(\{(.*?)\}\)", script) + re.findall(r"localized\(\[(.*?)\]\)", script):
        found |= set(re.findall(r'"([^"]*[一-鿿][^"]*)"', block))
    return {s for s in found if CJK.search(s)} - UNTRANSLATED


if __name__ == "__main__":
    for s in sorted(strings()):
        print(s)
