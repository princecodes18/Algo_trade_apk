import re
from pathlib import Path

PINE = Path(__file__).resolve().parent.parent / "app" / "static" / "pine" / "ict_skill_levels.pine"


REMOVED_PAGES = (
    "/tradingview",
    "/strategy",
    "/paper",
    "/signals",
    "/api/backtest/status",
    "/api/paper/status",
    "/api/signals/status",
)


def test_removed_strategy_pages_are_gone(client):
    for path in REMOVED_PAGES:
        assert client.get(path).status_code == 404, path


def test_nav_lists_every_page(client):
    for path, current in (("/login", None), ("/chart", "ICT chart")):
        html = client.get(path).get_data(as_text=True)
        labels = re.findall(r'class="nav-item[^"]*"[^>]*>([^<]+)</a>', html)
        assert labels == ["Dashboard", "Markets", "ICT chart", "Research"], path
        for gone in ("TradingView", "Strategy &amp; backtest", "Paper trading", "Trend signals"):
            assert gone not in html, (path, gone)
        if current:
            assert re.search(r'class="nav-item[^"]* active" aria-current="page">' + current, html)


def test_chart_page_uses_the_whole_window(client):
    html = client.get("/chart").get_data(as_text=True)
    assert 'class="topnav"' not in html and 'class="page-header"' not in html
    assert '<nav class="tv-nav"' in html  # page links moved into the chart toolbar


def test_pages_use_the_design_shell(client):
    html = client.get("/login").get_data(as_text=True)
    assert 'class="topnav"' in html and 'class="page-header"' in html and ">Sign in</h1>" in html
    assert 'class="brand-logo" src="/static/img/logo-nav.png"' in html  # navbar logo
    assert 'class="login-logo-img" src="/static/img/logo.png"' in html  # sign-in card logo
    css = (PINE.parent.parent / "style.css").read_text(encoding="utf-8")
    assert "--accent: #d0bcff" in css and "docs/ui/design-system.md" in css


def _tokens(block):
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", block))


def test_light_theme_redefines_every_colour_token():
    css = (PINE.parent.parent / "style.css").read_text(encoding="utf-8")
    dark = _tokens(re.search(r":root \{(.*?)\n\}", css, re.S).group(1))
    light = _tokens(re.search(r':root\[data-theme="light"\] \{(.*?)\n\}', css, re.S).group(1))
    colours = {k for k, v in dark.items() if re.match(r"#|rgba\(", v.strip())}
    assert colours and colours <= set(light), sorted(colours - set(light))
    assert "color-scheme: light" in css


def test_every_page_has_the_theme_switch_and_sets_it_before_paint(client):
    for path in ("/login", "/chart"):
        html = client.get(path).get_data(as_text=True)
        assert html.count("data-theme-toggle") == 1, path
        head = html.split("</head>")[0]
        assert head.index("theme.js") < head.index("style.css"), path  # no flash of the wrong theme
        assert 'theme.js" defer' not in head
    assert 'data-theme="dark"' not in client.get("/chart").get_data(as_text=True)  # follows the app


def test_existing_ict_chart_page_unchanged(client):
    html = client.get("/chart").get_data(as_text=True)
    assert 'id="tv-app"' in html and "ict-chart.js" in html


def test_pine_script_is_served_and_ports_the_skill_rules(client):
    resp = client.get("/static/pine/ict_skill_levels.pine")
    assert resp.status_code == 200
    src = PINE.read_text(encoding="utf-8")
    assert src.startswith("//@version=6")
    assert "barstate.isconfirmed" in src  # no repainting
    # closed HTF bars only: lookahead_on, and every series the HTF request returns is offset
    assert "lookahead = barmerge.lookahead_on" in src
    htf_tuple = re.search(r"^    \[(ph \?.*)\]$", src, re.M)
    assert htf_tuple, "HTF return tuple not found"
    assert not re.search(r"\b(open|high|low|close|time)\b(?!\[[1-9])", htf_tuple.group(1))
    for marker in (
        "BISI",
        "SIBI",
        "iFVG ▲",
        "MSS ▲",
        "MSS ▼",
        "MMBM",
        "MMSM",
        "HTF ",
        "PO3 accumulation",
    ):
        assert marker in src, marker
    assert "minRRR     = input.float(2.0" in src
    # brackets balance (cheap syntax sanity check; the real compile happens on TradingView)
    for a, b in ("()", "[]"):
        assert src.count(a) == src.count(b), (a, b)
