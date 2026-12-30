"""0.8.3: found on the box in 2026-12 – wrong Norfa PDF, Maxima 'nėra', undated Rimi/Šilas leaflets, repeated events."""
import json
import logging
import shutil
from datetime import date, timedelta
from pathlib import Path

from leidiniai import db, ha_state, job
from leidiniai.textutil import parse_range
from test_step2 import FakeHttp

LOG = logging.getLogger("t")
TODAY = date.today()
SYN = Path(__file__).parent / "synthetic"


def iso(days=0):
    return (TODAY + timedelta(days=days)).isoformat()


def add(conn, chain, key, series="s", number=None, vf=None, vt=None, status="parsed", offers=1, meta=None, seen=None):
    seen = seen or f"{iso()}T03:30:00+02:00"
    with conn:
        return conn.execute("INSERT INTO issues(chain,key,series,title,number,valid_from,valid_to,status,offers,meta,first_seen,last_seen)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (chain, key, series, key, number, vf, vt, status, offers,
                                                                json.dumps(meta or {}), seen, seen)).lastrowid


def add_offer(conn, iid, name="Sviestas", price=199, old=299, vt=None):
    now = db.now_iso()
    chain = conn.execute("SELECT chain FROM issues WHERE id=?", (iid,)).fetchone()[0]
    with conn:
        conn.execute("INSERT OR IGNORE INTO products(chain,ident,name,name_key,first_seen,last_seen) VALUES(?,?,?,?,?,?)",
                     (chain, name, name, name.lower(), now, now))
        pid = conn.execute("SELECT id FROM products WHERE chain=? AND ident=?", (chain, name)).fetchone()[0]
        conn.execute("INSERT INTO offers(issue_id,product_id,chain,seq,page,kind,name,name_key,price,old_price,valid_to)"
                     " VALUES(?,?,?,1,1,'price',?,?,?,?,?)", (iid, pid, chain, name, name.lower(), price, old, vt))


def test_shared_month_range():
    ref = date(2026, 12, 2)
    assert parse_range("Kainos galioja 2026 m. gruodžio 2 – 15 d.", ref) == (date(2026, 12, 2), date(2026, 12, 15))
    assert parse_range("2026 m. gruodžio 16 d. – 2027 m. sausio 5 d.", ref) == (date(2026, 12, 16), date(2027, 1, 5))
    assert parse_range("2026 12 21 - 2027 01 06", ref) == (date(2026, 12, 21), date(2027, 1, 6))


def test_rimi_weekly_dates():
    from leidiniai.fetchers.rimi import Rimi
    u = "https://leidiniai.rimi.lt/2026/weekly/"
    h = FakeHttp({Rimi.listing_url: f'<a href="{u}rimi-savaitinis-leidinys-nr-52-53-20261229-20270104/">Savaitinis akcijų leidinys Nr. 53 (2026)</a>'
                                    f'<a href="{u}rimi-savaitinis-leidinys-sausis/">Savaitinis akcijų leidinys Nr. 1 (2027)</a>'
                                    f'<a href="{u}rimi-savaitinis-leidinys-nr-51/">Savaitinis akcijų leidinys Nr. 51 (2026)</a>'})
    a, b, c = Rimi(h, LOG, date(2026, 12, 30)).discover()
    assert (a.number, a.valid_from, a.valid_to, a.series) == ("53", date(2026, 12, 29), date(2027, 1, 4), "weekly")
    assert (b.number, b.valid_from, b.valid_to) == ("1", date(2027, 1, 5), date(2027, 1, 11))
    assert (c.number, c.valid_from) == ("51", date(2026, 12, 15))


def norfa_page(links: bool) -> str:
    def block(title, dates, n):
        a = f'<div onclick="get(\'/leidiniai/download/{n}\')">Atsisiųsti leidinį</div>' if links else "<div>Atsisiųsti leidinį</div>"
        return f"<div class=b><div>{title}</div><div>{dates}</div>{a}</div>"
    return ("<main>" + block("SKONIO STEBUKLAI ŠVENTĖMS", "2026.12.08 - 2027.01.04", 7)
            + block("NORFA Nr. 25 (525)", "2026.12.10 - 2027.01.04", 4) + "</main>")


class PdfHttp(FakeHttp):
    def __init__(self, pages, pdfs):
        super().__init__(pages)
        self.pdfs, self.asked = pdfs, []

    def download(self, url, dest, referer=None):
        self.asked.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if url not in self.pdfs:
            raise RuntimeError("HTTP 404")
        shutil.copy(self.pdfs[url], dest)
        return {"url": url, "name": dest.name, "path": str(dest), "sha256": "x", "bytes": dest.stat().st_size}


def make_pdf(path, lines):
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path))
    for i, t in enumerate(lines):
        c.drawString(40, 800 - i * 14, t)
    c.save()
    return path


def test_norfa_takes_its_own_pdf(tmp_path, monkeypatch):
    """The festive leaflet stands above Nr. 25: the first download address is not the price leaflet's any more."""
    from leidiniai.fetchers.norfa import DOWNLOAD_URL, Norfa
    monkeypatch.setattr(Norfa, "promotions", lambda self: None)
    fest = make_pdf(tmp_path / "f.pdf", ["Skonio stebuklai", "Receptai"])
    main = make_pdf(tmp_path / "m.pdf", ["NORFA Nr. 25 (525)"] + [f"Preke {i} 1,{i:02d}" for i in range(30)])
    ref = date(2026, 12, 10)
    # address inside the leaflet's own block: taken at once
    h = PdfHttp({Norfa.listing_url: norfa_page(True)}, {DOWNLOAD_URL.format(n=7): fest, DOWNLOAD_URL.format(n=4): main})
    f = Norfa(h, LOG, ref)
    i, = f.discover()
    got = f.download(i, tmp_path / "a")
    assert h.asked == [DOWNLOAD_URL.format(n=4)] and got[0]["name"] == "Norfa525.pdf"
    # no address in the page (JavaScript button): by position, then the others; the file's text decides
    for pdfs, asked in (({1: fest, 2: main}, 1), ({1: main, 2: fest}, 2), ({1: main}, 2)):
        h = PdfHttp({Norfa.listing_url: norfa_page(False)}, {DOWNLOAD_URL.format(n=n): p for n, p in pdfs.items()})
        f = Norfa(h, LOG, ref)
        i, = f.discover()
        d = tmp_path / f"b{len(h.pdfs)}{asked}"
        got = f.download(i, d)
        assert len(h.asked) == asked and Path(got[0]["path"]).read_bytes() == main.read_bytes()
        assert [p.name for p in d.iterdir()] == ["Norfa525.pdf"]


def fake_run(monkeypatch, settings, chain, infos):
    from leidiniai import fetchers
    from leidiniai.fetchers.base import Fetcher

    class F(Fetcher):
        def discover(self):
            return infos

    monkeypatch.setattr(fetchers, "get", lambda c: F)
    return job.run(chain, "manual", settings)


def info(chain, key, series, **kw):
    from leidiniai.fetchers.base import IssueInfo
    return IssueInfo(chain=chain, key=key, series=series, title=kw.pop("title", key), **kw)


def test_maxima_set_that_comes_back(settings, monkeypatch):
    conn = db.open_db(settings)
    a = add(conn, "maxima", "aaa", "pasiulymai", vt=iso(5), status="superseded", offers=196)
    b = add(conn, "maxima", "bbb", "pasiulymai", vt=iso(5), offers=206)
    s = fake_run(monkeypatch, settings, "maxima", [info("maxima", "aaa", "pasiulymai", valid_from=TODAY, valid_to=TODAY + timedelta(5))])
    assert s["status"] == "ok" and not s["new_issues"]
    st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM issues")}
    assert st == {a: "parsed", b: "superseded"}
    assert ha_state.chain_leaflet(conn, "maxima", TODAY)[1]["offers"] == 196


def test_unlisted_undated_leaflet_closes_and_reopens(settings, monkeypatch):
    conn = db.open_db(settings)
    old = add(conn, "rimi", "alko-25", "alko", seen=f"{iso(-7)}T03:30:00+02:00")
    add(conn, "rimi", "alko-26", "alko")
    add_offer(conn, old)
    fake_run(monkeypatch, settings, "rimi", [info("rimi", "alko-26", "alko")])
    assert [x["title"] for x in ha_state.chain_leaflet(conn, "rimi", TODAY)[1]["current"]] == ["alko-26"]
    assert conn.execute("SELECT valid_to FROM offers").fetchone()[0] == iso(-7)
    fake_run(monkeypatch, settings, "rimi", [info("rimi", "alko-26", "alko"), info("rimi", "alko-25", "alko")])
    r = conn.execute("SELECT valid_to, meta FROM issues WHERE id=?", (old,)).fetchone()
    assert r["valid_to"] is None and "unlisted" not in r["meta"]
    assert conn.execute("SELECT valid_to FROM offers").fetchone()[0] is None
    # an empty listing (page problem) closes nothing
    fake_run(monkeypatch, settings, "rimi", [])
    assert conn.execute("SELECT COUNT(*) FROM issues WHERE valid_to IS NULL").fetchone()[0] == 2


def test_reissued_leaflet_replaces_the_old_file(settings, monkeypatch):
    conn = db.open_db(settings)
    kw = dict(number="49", vf=iso(-3), vt=iso(3))
    a = add(conn, "iki", "B49_www", "kainu-leidinys", offers=397, **kw)
    b = add(conn, "iki", "B49_www-1", "kainu-leidinys", offers=397, **kw)
    c = add(conn, "iki", "pabrade-w49", "pabrade", offers=8, number="49", vf=iso(-1), vt=iso(3))
    d = dict(number="49", valid_to=TODAY + timedelta(3))
    fake_run(monkeypatch, settings, "iki", [info("iki", "B49_www-1", "kainu-leidinys", valid_from=TODAY - timedelta(3), **d),
                                            info("iki", "pabrade-w49", "pabrade", valid_from=TODAY - timedelta(1), **d)])
    st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM issues")}
    assert st == {a: "superseded", b: "parsed", c: "parsed"}
    # the weekly leaflet is the main one, not the newer one-shop leaflet
    assert ha_state.chain_leaflet(conn, "iki", TODAY)[0] == "B49_www-1"


def test_main_leaflet_without_offers_is_a_problem(settings):
    conn = db.open_db(settings)
    add(conn, "norfa", "523", "leidinys", vt=iso(-20), offers=345)
    add(conn, "norfa", "525", "leidinys", vt=iso(5), offers=0)
    add(conn, "lidl", "nauja-1", "nauja", vt=iso(-5), offers=40)
    add(conn, "lidl", "nauja-2", "nauja", vt=iso(5), offers=2)  # small one-shop leaflets vary: not a problem
    p = ha_state.problems(conn, ["norfa", "lidl"], TODAY)
    assert len(p) == 1 and "525" in p[0] and "345" in p[0]


def test_same_offer_in_the_next_snapshot_is_not_announced_again(settings):
    from leidiniai import mqtt
    conn = db.open_db(settings)
    with conn:
        conn.execute("INSERT INTO watch(term,term_key,created) VALUES('sviestas','sviestas','2026-01-01')")
    sent = []
    b = mqtt.Bridge.__new__(mqtt.Bridge)
    import threading
    b.settings, b.client, b.connected, b._lock, b.panel_path = settings, object(), True, threading.Lock(), None
    b.today = lambda: TODAY
    b._pub = lambda topic, payload, **k: sent.append(payload)
    one = add(conn, "maxima", "aaa", "pasiulymai", vt=iso(9))
    add_offer(conn, one, vt=iso(9))
    # 0.8.2 announced it under the leaflet's key only
    db.kv_set(conn, mqtt.WATCH_KV, [ha_state.watch_hits(conn, TODAY)[0]["key"]])
    b.announce_watch_hits()
    assert sent == []
    two = add(conn, "maxima", "bbb", "pasiulymai", vt=iso(9))
    add_offer(conn, two, vt=iso(9))
    b.announce_watch_hits()
    assert sent == []
    add_offer(conn, two, price=149, vt=iso(9))       # a new price is news
    three = add(conn, "maxima", "ccc", "pasiulymai", vt=iso(16))
    add_offer(conn, three, vt=iso(16))               # so is a new period
    b.announce_watch_hits()
    b.announce_watch_hits()
    assert [(x["price"], x["valid_to"]) for x in sent] == [(1.49, iso(9)), (1.99, iso(16))]
    assert "key" not in sent[0] and "content_key" not in sent[0]


def test_vynoteka_unknown_page_is_reported():
    from leidiniai.fetchers.vynoteka import Vynoteka
    f = Vynoteka(FakeHttp({}), LOG, date(2026, 12, 30))
    page = '<title>Gėrimų leidinys</title>Kainos galioja 2026 12 28 - 2027 01 10<iframe src="https://x.lt/view/1"></iframe>'
    assert f.issue_from_page("https://vynoteka.lt/gerimu-leidinys-2026-26", "Gėrimų leidinys", page) is None
    assert len(f.warnings) == 1


def test_migration_10(settings):
    conn = db.open_db(settings)
    rk = "2026/weekly/rimi-savaitinis-leidinys-nr-52-53-20261229-20270104"
    r = add(conn, "rimi", rk, "weekly")
    k = add(conn, "rimi", "2026/alko/katalogas-nr-26", "alko")
    s = add(conn, "silas", "2026-24", "leidinys")
    n = add(conn, "norfa", "525", "leidinys", vt=iso(5), offers=0)
    ok = add(conn, "norfa", "523", "leidinys", vt=iso(5), offers=345)
    for i in (r, k, s):
        add_offer(conn, i)
    conn.execute("PRAGMA user_version=9")
    assert db.migrate(conn) == 10
    g = {x["id"]: x for x in conn.execute("SELECT * FROM issues")}
    assert (g[r]["valid_from"], g[r]["valid_to"]) == ("2026-12-29", "2027-01-04")
    assert g[k]["valid_to"] is None and g[s]["valid_to"] == "2026-12-15"
    assert g[n]["status"] == "new" and g[ok]["status"] == "parsed"
    o = {x["issue_id"]: x["valid_to"] for x in conn.execute("SELECT * FROM offers")}
    assert o == {r: "2027-01-04", k: None, s: "2026-12-15"}
