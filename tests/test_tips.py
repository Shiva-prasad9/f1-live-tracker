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
    return used


def test_every_icon_has_a_definition():
    missing = {k: v for k, v in used_keys().items() if k not in DEFINED}
    assert not missing, f"icons without a glossary entry: {missing}"


def test_card_arrays_use_real_keys():
    keys = card_keys()
    assert len(keys) >= 10 and keys <= set(DEFINED), keys - set(DEFINED)      # a typo here would silently show no icon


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
