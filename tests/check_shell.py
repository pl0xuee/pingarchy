#!/usr/bin/env python3
"""Static checks for the QML/JS shell side of Pingarchy.

- Every QML Text renders as PlainText (attacker-controlled strings).
- No String.prototype.arg in Model.js (not available to node tests).
- Every t("key", "fallback") key exists in i18n/en.json with that exact
  fallback; every tn() key is a plural object; dynamic key families
  (chip./notify.kind./kind./group.) cover every kind and group.
- Every Nerd Font glyph used exists in JetBrainsMono Nerd Font (when
  fontTools and the font are installed).
"""
import glob
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
errors = []

qml_files = sorted(glob.glob("*.qml") + glob.glob("components/*.qml"))
sources = {f: open(f, encoding="utf-8").read() for f in qml_files + ["Model.js"]}

# --- PlainText everywhere -------------------------------------------------
for f in qml_files:
    if f.endswith("PlainText.qml"):
        continue
    for n, line in enumerate(sources[f].splitlines(), 1):
        if re.match(r"\s*Text\s*\{", line):
            errors.append(f"{f}:{n}: bare Text; use PlainText")
        if "Text.RichText" in line or "Text.StyledText" in line or "Text.MarkdownText" in line:
            errors.append(f"{f}:{n}: rich text format is not allowed")

if ".arg(" in sources["Model.js"]:
    errors.append("Model.js: uses .arg(); use fmt()")

# --- translations -----------------------------------------------------------
en = json.load(open("i18n/en.json", encoding="utf-8"))
t_re = re.compile(r'(?<![A-Za-z_])t\(\s*"([A-Za-z0-9_.]+)"\s*,\s*"((?:[^"\\]|\\.)*)"')
tn_re = re.compile(r'(?<![A-Za-z_])tn\(\s*"([A-Za-z0-9_.]+)"')
for f, src in sources.items():
    for key, fb in t_re.findall(src):
        fb = json.loads('"' + fb + '"')
        if key not in en:
            errors.append(f"{f}: key {key} missing from en.json")
        elif en[key] != fb:
            errors.append(f"{f}: key {key} fallback {fb!r} != en.json {en[key]!r}")
    for key in tn_re.findall(src):
        if key.endswith("."):
            continue  # dynamic family, checked below
        if not isinstance(en.get(key), dict) or "one" not in en[key] or "other" not in en[key]:
            errors.append(f"{f}: plural key {key} needs one/other in en.json")

kinds = re.search(r"var DEFAULT_LEVELS = \{(.*?)\n\}", sources["Model.js"], re.S).group(1)
kinds = re.findall(r"([a-z_]+):", kinds)
for k in kinds:
    for fam in ("chip.", "notify.kind."):
        if fam + k not in en:
            errors.append(f"en.json: missing {fam}{k}")
    if not isinstance(en.get("notify.count." + k), dict):
        errors.append(f"en.json: missing plural notify.count.{k}")
for g in ["review", "assigned", "mention", "your_prs", "your_repos", "security", "ci", "activity", "system"]:
    if "group." + g not in en:
        errors.append(f"en.json: missing group.{g}")

for path in glob.glob("i18n/*.json"):
    try:
        json.load(open(path, encoding="utf-8"))
    except ValueError as e:
        errors.append(f"{path}: invalid JSON: {e}")

# --- glyphs -----------------------------------------------------------------
try:
    from fontTools.ttLib import TTFont
    font_path = subprocess.run(["fc-match", "-f", "%{file}", "JetBrainsMono Nerd Font"],
                               capture_output=True, text=True, timeout=10).stdout.strip()
    if font_path and "NerdFont" in font_path.replace(" ", ""):
        cmap = TTFont(font_path, lazy=True).getBestCmap()
        glyph_re = re.compile(r"\\u\{([0-9A-Fa-f]{4,6})\}|\\u([0-9A-Fa-f]{4})")
        for f, src in sources.items():
            for a, b in glyph_re.findall(src):
                cp = int(a or b, 16)
                if cp >= 0xE000 and cp not in cmap:
                    errors.append(f"{f}: glyph U+{cp:X} not in {os.path.basename(font_path)}")
            for ch in src:
                if 0xE000 <= ord(ch) <= 0xF8FF or ord(ch) >= 0xF0000:
                    if ord(ch) not in cmap:
                        errors.append(f"{f}: literal glyph U+{ord(ch):X} not in font")
    else:
        print("note: JetBrainsMono Nerd Font not found; glyph check skipped")
except ImportError:
    print("note: fontTools not installed; glyph check skipped")

# One version everywhere: manifest, backend and panel.
_versions = {
    "manifest.json": json.load(open("manifest.json")).get("version"),
    "backend/version.py": (re.search(r'^VERSION = "([^"]+)"', open("backend/version.py").read(), re.M) or [None, None])[1],
    "Model.js": (re.search(r'^var VERSION = "([^"]+)"', open("Model.js").read(), re.M) or [None, None])[1],
}
if len(set(_versions.values())) != 1 or None in _versions.values():
    errors.append(f"version mismatch: {_versions}")

if errors:
    print("\n".join(errors))
    sys.exit(1)
print(f"shell checks passed ({len(qml_files)} QML files, {len(en)} strings)")
