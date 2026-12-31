"""Norfa: https://www.norfa.lt/leidiniai/ shows "NORFA Nr. 23 (523)" + "2026.11.12 - 2026.11.25";
the PDF comes from /leidiniai/download/<n> (button "Atsisiųsti leidinį").

Also the short promotions on https://www.norfa.lt/akciju-puslapiai/akcijos/ (4 per page, ?start=0,4,8 …),
kept like Maxima's offers page: a snapshot "issue" keyed by the set of priced promotions."""
from __future__ import annotations

import hashlib
import re
from datetime import date

from ..textutil import parse_range
from .base import Fetcher, FileRef, IssueInfo


DATES = re.compile(r"20\d\d\.\d\d\.\d\d\s*[-–]\s*20\d\d\.\d\d\.\d\d")
DOWNLOAD = re.compile(r"leidiniai/download/(\d+)")
DOWNLOAD_URL = "https://www.norfa.lt/leidiniai/download/{n}"
MAX_CANDIDATES = 3
ENOUGH_PRICES = 20


def pdf_score(path, number: str) -> tuple[bool, int]:
    """(prints the leaflet's number, prices in the text layer). number: '25 (525)'."""
    import pdfplumber
    m = re.match(r"(\d+)(?:\s*\((\d+)\))?", number)
    rx = re.compile("|".join([rf"\bNr\.?\s*{m.group(1)}\b"] + ([rf"\b{m.group(2)}\b"] if m.group(2) else []))) if m else None
    printed, prices = False, 0
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                t = page.extract_text() or ""
                printed = printed or bool(rx and rx.search(t))
                prices += len(re.findall(r"\b\d{1,3},\d\d\b", t))
                page.close()
    except Exception:
        return False, 0
    return printed, prices


class Norfa(Fetcher):
    chain = "norfa"
    listing_url = "https://www.norfa.lt/leidiniai/"

    def discover(self):
        html = self.http.text(self.listing_url, need=r"Nr\.\s*\d+")
        text = self.soup(html).get_text("\n", strip=True)
        downloads = [u for u, _ in self.links(html, r"https?://www\.norfa\.lt/leidiniai/download/\d+")]
        downloads += [f"https://www.norfa.lt/leidiniai/download/{n}"
                      for n in re.findall(r"leidiniai/download/(\d+)", html)]
        downloads = list(dict.fromkeys(downloads))
        out = []
        for m in re.finditer(r"NORFA\s+Nr\.\s*(\d+)\s*(?:\((\d+)\))?", text):
            short, total = m.group(1), m.group(2)
            vf, vt = parse_range(text[m.end():m.end() + 80], self.today)
            key = total or f"{self.today.year}-{short}"
            pos = len(DATES.findall(text[:m.start()]))  # leaflets listed above this one
            urls = self.pdf_candidates(html, m.group(0), pos, downloads)
            out.append(IssueInfo(
                chain=self.chain, key=key, series="leidinys", title=m.group(0).strip(),
                number=f"{short} ({total})" if total else short, valid_from=vf, valid_to=vt,
                source_url=self.listing_url, files=[FileRef(u, f"Norfa{key}.pdf") for u in urls], parser="pdf",
            ))
        try:
            promos = self.promotions()
        except Exception as e:  # the leaflet must not be lost because of the extra page
            self.log.warning("norfa: promotions page not read: %s", e)
            promos = None
        if promos:
            out.append(promos)
        return out

    # -- which PDF belongs to "NORFA Nr. N" ------------------------------------
    def pdf_candidates(self, html: str, heading: str, pos: int, listed: list[str]) -> list[str]:
        """Download addresses to try for one leaflet, best first. Since 2026-12 the page also shows a festive leaflet
        above it ("SKONIO STEBUKLAI ŠVENTĖMS"), so the first address is no longer always the price leaflet."""
        out = []
        num = re.sub(r"\s+", " ", heading)
        node = self.soup(html).find(string=lambda s: s and num in re.sub(r"\s+", " ", s))
        el = node.parent if node else None
        while el is not None and len(DATES.findall(el.get_text(" ", strip=True))) <= 1:  # stay inside its own block
            m = DOWNLOAD.search(str(el))
            if m:
                out.append(DOWNLOAD_URL.format(n=m.group(1)))
                break
            el = el.parent
        if pos < len(listed):
            out.append(listed[pos])
        out.append(DOWNLOAD_URL.format(n=pos + 1))
        out += listed + [DOWNLOAD_URL.format(n=1)]
        return list(dict.fromkeys(out))[:MAX_CANDIDATES]

    def download(self, issue, folder):
        """The leaflet's own PDF among the candidates: the one that prints its number and prices."""
        if len(issue.files) < 2:
            return super().download(issue, folder)
        best = None
        errors = []
        for n, f in enumerate(issue.files, 1):
            tmp = folder / f"kandidatas-{n}.pdf"
            try:
                got = self.http.download(f.url, tmp, referer=self.listing_url)
            except Exception as e:
                errors.append(f"{f.url}: {e}")
                self.log.info("norfa: %s not downloaded: %s", f.url, e)
                continue
            score = pdf_score(tmp, issue.number or "")
            self.log.info("norfa: %s – number printed: %s, %d price(s) in the text", f.url, "yes" if score[0] else "no", score[1])
            if best is None or score > best[0]:
                if best:
                    best[2].unlink(missing_ok=True)
                best = (score, got, tmp)
            else:
                tmp.unlink(missing_ok=True)
            if score[0] and score[1] >= ENOUGH_PRICES:
                break
        if best is None:
            raise RuntimeError("; ".join(errors) or "no PDF")
        _, got, tmp = best
        dest = folder / issue.files[0].name
        tmp.replace(dest)
        return [{**got, "name": dest.name, "path": str(dest)}]

    PROMOS_URL = "https://www.norfa.lt/akciju-puslapiai/akcijos?start={n}"
    MAX_PROMO_PAGES = 10

    def promotions(self) -> IssueInfo | None:
        from ..parsers import norfa_promos
        pages = []
        for p in range(self.MAX_PROMO_PAGES):
            html = self.http.text(self.PROMOS_URL.format(n=p * 4), browser_ok=False)
            if "c-discount-item" not in html:
                break
            pages.append(html)
        offers = norfa_promos.parse_pages(pages, self.today)
        if not offers:
            self.log.info("norfa: promotions page – %d page(s), no priced promotion", len(pages))
            return None
        ids = sorted(o.ext_id or o.name for o in offers)
        ends = [o.valid_to for o in offers if o.valid_to]
        starts = [o.valid_from for o in offers if o.valid_from]
        self.log.info("norfa: promotions page – %d page(s), %d priced promotion(s)", len(pages), len(offers))
        return IssueInfo(
            chain=self.chain, key="akcijos-" + hashlib.sha1("|".join(ids).encode()).hexdigest()[:10],
            series="akcijos", title=f"Akcijos svetainėje ({len(offers)})",
            valid_from=min(starts) if starts else self.today, valid_to=max(ends) if ends else None,
            source_url="https://www.norfa.lt/akciju-puslapiai/akcijos/",
            meta={"offers": len(offers), "min_to": min(ends).isoformat() if ends else None, "snapshot": True,
                  "parser": "norfa_promos"},
            prefetched={f"akcijos-{i}.html": h.encode("utf-8") for i, h in enumerate(pages)},
            parser="norfa_promos",
        )
