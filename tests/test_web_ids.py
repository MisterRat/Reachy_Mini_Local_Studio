"""Every element the web UI's code looks up by id exists in the page.

A control removed from index.html but still wired in the code stops Studio from
starting ("Cannot set properties of null"), so catch that here.
"""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def test_every_id_the_code_uses_is_in_the_page() -> None:
    page_ids = set(re.findall(r'id="([^"]+)"', (WEB / "index.html").read_text(encoding="utf-8")))
    missing = []
    for ts in sorted((WEB / "src").glob("*.ts")):
        text = ts.read_text(encoding="utf-8")
        used = re.findall(r"\$(?:<[^>()]+>)?\('([^'$`{]+)'\)", text)
        # ids in plain lists that are looked up in a loop: ['q-camera', 'cv-camera']
        for group in re.findall(r"for \(const \w+ of \[([^\]]+)\]\)", text):
            used += re.findall(r"'([a-z]+-[\w-]+)'", group)  # ids have a dash; other strings rarely do
        missing += [f"{ts.name}: {i}" for i in sorted(set(used)) if i not in page_ids]
    assert not missing, "Not in index.html: " + ", ".join(missing)
