"""APCA 0.0.98G (SAPC 0.0.98) checks against the shipped sRGB palettes.

Lc is polarity sensitive: positive for dark text, negative for light text.
The dashboard requirements use its absolute magnitude, not a WCAG ratio.
"""

from pathlib import Path
import ast
import fnmatch
import re
import tomllib

import pytest

UI = Path(__file__).resolve().parents[1] / "src/nexo/ui"
CSS = (UI / "vendor/radix-colors.css").read_text(encoding="utf-8")
HTML = (UI / "index.html").read_text(encoding="utf-8")
TOKENS = (UI / "css/tokens.css").read_text(encoding="utf-8")


def luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return sum(channel ** 2.4 * weight for channel, weight in
               zip(channels, (0.2126729, 0.7151522, 0.0721750)))


def apca(text, background):
    """Return signed Lc, including the black clamp and low-contrast cutoff."""
    text_y, bg_y = luminance(text), luminance(background)
    text_y = text_y if text_y >= 0.022 else text_y + (0.022 - text_y) ** 1.414
    bg_y = bg_y if bg_y >= 0.022 else bg_y + (0.022 - bg_y) ** 1.414
    if abs(bg_y - text_y) < 0.0005:
        return 0.0
    if bg_y > text_y:
        contrast = (bg_y ** 0.56 - text_y ** 0.57) * 1.14
        return 0.0 if contrast < 0.1 else (contrast - 0.027) * 100
    contrast = (bg_y ** 0.65 - text_y ** 0.62) * 1.14
    return 0.0 if contrast > -0.1 else (contrast + 0.027) * 100


def palette(theme):
    values = {}
    for color in ("slate", "indigo", "green", "amber", "red", "violet"):
        marker = f"/* {color}: light */" if theme == "light" else f"/* {color}-dark: explicit */"
        # Only the first block is sRGB. P3 declarations follow @supports.
        block = CSS.split(marker, 1)[1].split("}", 1)[0]
        values.update(re.findall(r"(--[\w-]+):\s*(#[0-9a-f]{6});", block))
    return values


def semantic(name, values, theme):
    base = TOKENS.split(":root {", 1)[1].split("}", 1)[0]
    if theme == "dark":
        base += TOKENS.split(':root[data-theme="dark"] {', 1)[1].split("}", 1)[0]
    declarations = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", base))

    def resolve(key):
        if key in values:
            return values[key]
        value = declarations[key]
        alias = re.fullmatch(r"var\((--[\w-]+)\)", value)
        if alias:
            return resolve(alias[1])
        mix = re.fullmatch(r"color-mix\(in srgb, var\((--[\w-]+)\) (\d+)%, var\((--[\w-]+)\)\)", value)
        assert mix, f"Unsupported semantic color: {value}"
        first, second, weight = resolve(mix[1]), resolve(mix[3]), int(mix[2]) / 100
        return '#' + ''.join(f'{round(int(first[i:i+2], 16) * weight + int(second[i:i+2], 16) * (1-weight)):02x}' for i in (1, 3, 5))

    return resolve(name)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("text,bg,minimum", [
    ("--text", "--bg", 75),
    ("--text", "--surface-2", 75),
    ("--text-2", "--bg", 60),
    ("--text-2", "--surface-2", 60),
    ("--accent-text", "--bg", 60),
])
def test_semantic_contrast(theme, text, bg, minimum):
    colors = palette(theme)
    lc = apca(semantic(text, colors, theme), semantic(bg, colors, theme))
    assert abs(lc) >= minimum, f"{theme}: {text} on {bg}: Lc {lc:.1f} < {minimum}"
    assert (lc > 0) == (theme == "light")


def test_apca_reference_and_low_contrast():
    assert apca("#000000", "#ffffff") == pytest.approx(106.04, abs=0.02)
    assert apca("#ffffff", "#000000") == pytest.approx(-107.88, abs=0.02)
    assert apca("#60646c", "#60646c") == 0
    assert apca("#fcfcfc", "#fdfdfd") == 0


def test_vendor_scales_and_theme_precedence():
    assert "Permission is hereby granted" in CSS
    for color in ("slate", "indigo", "green", "amber", "red", "violet"):
        for suffix, kind in [("", "light"), ("-alpha", "light"), ("-dark", "system"), ("-dark-alpha", "system"), ("-dark", "explicit"), ("-dark-alpha", "explicit")]:
            block = CSS.split(f"/* {color}{suffix}: {kind} */", 1)[1].split("/*", 1)[0]
            prefix = f"--{color}-" + ("a" if "alpha" in suffix else "")
            for step in range(1, 13):
                assert f"{prefix}{step}:" in block
            assert "color(display-p3" in block
            if kind == "system":
                assert '@media (prefers-color-scheme: dark)' in block
                assert ':root:not([data-theme="light"]):not([data-theme="dark"])' in block
            if kind == "explicit":
                assert ':root[data-theme="dark"]' in block
    assert '<script src="/theme.js"></script>' in HTML
    assert HTML.index('/vendor/radix-colors.css') < HTML.index('/css/tokens.css')
    assert '--bg:' in TOKENS


def test_theme_assets_are_served_and_packaged():
    repo = UI.parents[2]
    module = ast.parse((repo / 'src/nexo/server.py').read_text(encoding='utf-8'))
    assets = next(ast.literal_eval(node.value) for node in module.body if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Name) and target.id == 'ASSETS' for target in node.targets))
    package = tomllib.loads((repo / 'pyproject.toml').read_text(encoding='utf-8'))
    patterns = package['tool']['setuptools']['package-data']['nexo']
    for url, mime in [('/vendor/radix-colors.css', 'text/css'), ('/design-system.css', 'text/css'), ('/theme.js', 'text/javascript')]:
        path, actual_mime = assets[url]
        assert actual_mime == mime
        assert (repo / 'src/nexo' / path).is_file()
        assert any(fnmatch.fnmatch(path, pattern) for pattern in patterns)
        assert f'"{url}"' in HTML
