"""The floating phone tab bar stays distinct from the cards under it (#51)."""
from pathlib import Path

CSS = Path(__file__).parents[1] / "frontend/css"


def test_tabbar_has_its_own_fill_border_and_fade():
    tokens = (CSS / "tokens.css").read_text()
    phone = (CSS / "style.css").read_text().split("/* ── Mobile ── */")[1]
    assert "--tabbar-bg: #081815;" in tokens
    assert "background: var(--tabbar-bg); border: 1px solid var(--tile-line);" in phone
    fade = phone.split("#app::after {")[1].split("}")[0]
    assert "pointer-events: none" in fade
    assert "linear-gradient(to bottom, transparent, var(--ground))" in fade


def test_tabbar_is_frosted_only_where_blur_is_supported():
    phone = (CSS / "style.css").read_text().split("/* ── Mobile ── */")[1]
    before, frosted = phone.split("@supports (backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px)) {")
    assert "backdrop-filter:" not in before  # the fallback stays opaque
    frosted = frosted.split("#logo")[0]
    assert "color-mix(in srgb, var(--tabbar-bg) 78%, transparent)" in frosted
    assert "-webkit-backdrop-filter: blur(24px) saturate(1.6);" in frosted
    assert "  backdrop-filter: blur(24px) saturate(1.6);" in frosted


def test_content_can_scroll_clear_of_the_bar():
    css = (CSS / "style.css").read_text()
    assert ("--bar-clear: calc(var(--tabbar-h) + var(--space-4) + var(--safe-bot) + 24px);"
            in css)
