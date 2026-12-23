"""Voice dictation language defaults (issue #30).

The pure default logic lives in frontend/js/app.js as buildDictationLangs /
dictationLangLabel. We execute the shipped functions with node when available;
otherwise the behavioral cases skip (same pattern as test_chat_first_send.py).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "frontend/js/app.js"


def _extract_function(name: str) -> str:
    src = APP_JS.read_text()
    # Match "function name(...) { ... }" at top level (brace-balanced enough for these).
    m = re.search(rf"function {re.escape(name)}\([^)]*\)\s*\{{", src)
    assert m, f"{name} not found in app.js"
    i = m.end() - 1  # at '{'
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start(): j + 1]
    raise AssertionError(f"unbalanced braces for {name}")


def _run_node(harness: str) -> subprocess.CompletedProcess:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    return subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=10)


def test_dictation_default_functions_exist():
    src = APP_JS.read_text()
    assert "function buildDictationLangs" in src
    assert "function dictationLangLabel" in src
    # exposed for tests / settings refresh
    assert "TrailCoachDictation" in src


def test_build_dictation_langs_defaults_and_legacy():
    build = _extract_function("buildDictationLangs")
    label = _extract_function("dictationLangLabel")
    cases = [
        # French browser, no settings -> FR + EN
        ({"browserLang": "fr-FR", "storedLangs": None, "legacyLang": None}, ["fr-FR", "en-US"]),
        # English browser -> EN only (deduped)
        ({"browserLang": "en-US", "storedLangs": None, "legacyLang": None}, ["en-US"]),
        # No browser lang at all -> EN fallback
        ({"browserLang": "", "storedLangs": None, "legacyLang": None}, ["en-US"]),
        # Existing he-IL legacy user keeps EN/HE pair and preserves choice first
        ({"browserLang": "fr-FR", "storedLangs": None, "legacyLang": "he-IL"}, ["he-IL", "en-US"]),
        # Existing en-US legacy user keeps EN/HE pair
        ({"browserLang": "fr-FR", "storedLangs": None, "legacyLang": "en-US"}, ["en-US", "he-IL"]),
        # Explicit custom list honored (deduped, normalized)
        ({"browserLang": "fr-FR", "storedLangs": ["fr-FR", "de-DE", "en-US", "fr_FR"], "legacyLang": "he-IL"},
         ["fr-FR", "de-DE", "en-US"]),
        # Empty stored list falls back to browser default
        ({"browserLang": "es-ES", "storedLangs": [], "legacyLang": None}, ["es-ES", "en-US"]),
    ]
    harness = build + "\n" + label + "\nconst cases = " + json.dumps(cases) + ";\n" + r"""
for (const [input, want] of cases) {
  const got = buildDictationLangs(input);
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) throw new Error(`buildDictationLangs(${JSON.stringify(input)}) = ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
}
"""
    out = _run_node(harness)
    assert out.returncode == 0, out.stderr or out.stdout


def test_dictation_lang_label():
    label = _extract_function("dictationLangLabel")
    cases = [
        ["en-US", "EN"],
        ["he-IL", "HE"],
        ["fr-FR", "FR"],
        ["de-DE", "DE"],
        ["es-ES", "ES"],
        ["it-IT", "IT"],
        ["pt_BR", "PT"],
        ["en", "EN"],
        ["", "EN"],
    ]
    harness = label + "\nconst cases = " + json.dumps(cases) + ";\n" + r"""
for (const [input, want] of cases) {
  const got = dictationLangLabel(input);
  if (got !== want) throw new Error(`dictationLangLabel(${JSON.stringify(input)}) = ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
}
"""
    out = _run_node(harness)
    assert out.returncode == 0, out.stderr or out.stdout
