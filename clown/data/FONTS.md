# embedded render fonts

fallback chain for `clown/art.py:render_png` (oz live bug dec 14
2026: fullcyrillic toilet banner rendered tofu — DejaVu Sans Mono
alone does not cover cyrillic-extended, enclosed alphanumerics,
math alphanumeric, or fullwidth glyphs). embedded so ec2 needs no
system fonts; per char, first font whose cmap covers it wins.

| file | covers | source / license |
|---|---|---|
| `DejaVuSansMono.ttf` | primary mono: ascii, box, block, ansi art | DejaVu fonts, permissive license (dejavu-fonts.github.io) |
| `DejaVuSans.ttf` | cyrillic-extended (ꙇ Ꙩ), hebrew, braille, ipa | DejaVu fonts, permissive license |
| `NotoSansSymbols-Regular.ttf` | enclosed alphanumerics (Ⓐ), dingbats | Noto, SIL OFL 1.1 (github.com/notofonts) |
| `NotoSansSymbols2-Regular.ttf` | braille, dice, chess, cards | Noto, SIL OFL 1.1 |
| `NotoSansMath-Regular.ttf` | math alphanumeric (𝕬, bfraktur toilet font) | Noto, SIL OFL 1.1 |
| `NotoSansCJK-subset.ttf` | fullwidth (Ａ), halfwidth, kana, 無 | subset of Noto Sans CJK (U+3000–30FF, U+31F0–31FF, U+FF00–FFEF, U+7121; full CJK unified subset timed out and is not embedded — arbitrary kanji/hanzi in art may still tofu, missing_chars() names them), SIL OFL 1.1 |

regenerate the subset (fontTools):

```bash
python3 -m fontTools.subset NotoSansCJK-Regular.ttc --font-number=0 \
  --output-file=NotoSansCJK-subset.ttf \
  --unicodes="U+3000-30FF,U+31F0-31FF,U+FF00-FFEF,U+7121" --no-hinting
```

coverage is tested in `test_clown_fonts.py`
(`art.missing_chars(...) == []` per fallback font).
