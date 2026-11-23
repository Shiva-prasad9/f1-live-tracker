"""The info-icon glossary (web/tips.js) and the places that use it must stay in step."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
TIPS = (WEB / "tips.js").read_text()
DEFINED = dict(re.findall(r'^  (\w+): \["([^"]+)", "', TIPS, re.M))


def card_keys():
    """Keys passed as the last element of the stat-card arrays in analysis.js: [value, "label", "key"]."""
    text = (WEB / "analysis.js").read_text()
    blocks = re.findall(r"const cards = \[(.*?)\n  \];", text, re.S) + re.findall(r"cards\.push\((.*?)\);", text)
    return {k for b in blocks for k in re.findall(r',\s*"(\w+)"\]', b)}


def kpi_keys():
    """Keys passed as the 4th element of the KPI cards: [value, "label", "sub", "key", hot]."""
    keys = set()
    for f in ("duel.js", "forecast.js"):
        text = (WEB / f).read_text()
        keys |= set(re.findall(r'"(\w+)",\s*(?:true|false)\]', text))
    return keys


def used_keys():
    used = {}
    for f in list(WEB.glob("*.js")) + list(WEB.glob("*.html")):
        if f.name == "tips.js":
            continue
        for k in re.findall(r'tipIcon\("(\w+)"\)|data-info="(\w+)"|data-tip="(\w+)"', f.read_text()):
            for key in k:
                if key:
                    used.setdefault(key, set()).add(f.name)
    for key in card_keys():
        used.setdefault(key, set()).add("analysis.js")
    for key in kpi_keys():
        used.setdefault(key, set()).add("duel.js")
    return used


def test_every_icon_has_a_definition():
    missing = {k: v for k, v in used_keys().items() if k not in DEFINED}
    assert not missing, f"icons without a glossary entry: {missing}"


def test_card_arrays_use_real_keys():
    keys = card_keys()
    assert len(keys) >= 10 and keys <= set(DEFINED), keys - set(DEFINED)      # a typo here would silently show no icon


def test_kpi_cards_use_real_keys():
    keys = kpi_keys() - {"true", "false"}
    assert {"duel_called", "model_pre", "one_ahead"} <= keys and keys <= set(DEFINED), keys - set(DEFINED)


def test_no_glossary_entry_is_unused():
    assert not (set(DEFINED) - set(used_keys())), "definitions nothing points at"


def test_entries_are_complete_and_safe():
    entries = re.findall(r'^  (\w+): \["([^"]+)", "((?:[^"\\]|\\.)+)"', TIPS, re.M)
    assert len(entries) == len(DEFINED) > 25
    titles = [t for _, t, _ in entries]
    assert len(set(titles)) == len(titles)                      # no two popups share a title
    for key, title, text in entries:
        assert title.strip() and len(text) > 25, key
        assert "<script" not in text.lower() and "onerror" not in text.lower() and "javascript:" not in text.lower(), key
        assert text.count("<b>") == text.count("</b>"), key     # balanced markup


def test_jargon_the_user_asked_about_is_explained():
    for key in ("representative", "lap_status", "conditions", "delta", "pace_state", "scatter", "lapline", "model_cal"):
        assert key in DEFINED and key in used_keys(), key


def test_tips_script_is_loaded_before_the_scripts_that_use_it():
    for page, script in (("index.html", "app.js"), ("analysis.html", "analysis.js")):
        html = (WEB / page).read_text()
        assert html.index("/static/tips.js") < html.index(f"/static/{script}"), page


# ---- chart hover cards and legends --------------------------------------------------------------------
HELPERS = {"chartHover", "hrow", "lgDot", "lgTri", "lgLine", "lgGroup"}


def test_chart_helpers_are_defined_in_the_shared_script_and_only_those_are_used():
    defined = set(re.findall(r"window\.(\w+)\s*=", TIPS))
    assert HELPERS <= defined
    for f in ("app.js", "analysis.js", "forecast.js", "duel.js"):
        text = (WEB / f).read_text()
        used = set(re.findall(r"\b(chartHover|hrow|lg[A-Z]\w*)\(", text))
        assert used and used <= defined, (f, used - defined)


def test_charts_use_the_instant_hover_card_not_slow_browser_tooltips():
    # a native <title> would show a second, delayed tooltip on top of the hover card
    for f in ("app.js", "analysis.js", "forecast.js", "duel.js"):
        assert "<title>" not in (WEB / f).read_text(), f


def test_every_chart_that_is_drawn_gets_hover_and_a_legend_in_groups():
    for f, charts in (("forecast.js", ["nextChart", "reviewChart", "trendChart"]), ("analysis.js", ["chart", "scatterSvg", "lapsSvg"]), ("app.js", ["drawPaceChart", "drawDuel"]),
                       ("duel.js", ["gapChart", "twoDriverChart", "nextCurves", "nextGap"])):
        text = (WEB / f).read_text()
        for name in charts:
            body = text[text.index(f"function {name}("):]
            body = body[:body.index("\nfunction ", 10)] if "\nfunction " in body[10:] else body
            assert "lgGroup(" in body, f"{f}:{name} has no grouped legend"
            assert "hover" in body or "chartHover(" in body, f"{f}:{name} has no hover"
    legend_text = (WEB / "forecast.js").read_text() + (WEB / "analysis.js").read_text()
    assert 'lgGroup("Actual lap time"' in legend_text and 'lgGroup("Predicted"' in legend_text    # actual and predicted are named
    assert "Representative lap" in legend_text and "Not representative" in legend_text           # solid and hollow dots are explained


def test_the_tab_named_in_the_address_is_opened_only_by_the_last_script_on_the_page():
    html = (WEB / "analysis.html").read_text()
    scripts = re.findall(r'<script src="/static/(\w+\.js)"', html)
    opens = [f for f in scripts if "showTab(location.hash" in (WEB / f).read_text()]
    assert opens == [scripts[-1]], (opens, scripts)                       # earlier scripts would run it before later tabs have registered
    for f in scripts:                                                      # every tab hook is registered by a script that loads before the opener
        for hook in re.findall(r"TAB_HOOKS\.(\w+)\s*=", (WEB / f).read_text()):
            assert scripts.index(f) <= scripts.index(opens[0]), (f, hook)
