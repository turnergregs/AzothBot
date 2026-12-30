# Card Rendering

`/render` draws an Azoth card in Python and posts it to Discord — an **animated
GIF** for cards with eigenfunction art, a PNG for the rest. The same command
covers aspects and rites; see [COMMANDS.md](COMMANDS.md#content-lookup).

`show_upgrade:True` renders a side-by-side against the card's upgraded state —
see [Upgrade comparison](#upgrade-comparison) below. Off by default.

Rewritten 2026-08-26. The previous renderer targeted a card template the game had
since replaced.

## What it reproduces, and what it doesn't

It recreates `scenes/cards/card.tscn` from the azoth repo: background, element
border, art, valence, name, subtype and rules text with inline symbols, plus the
two things the game generates on a face that content never writes: a weapon's
damage badge and escalate, and a Magnify badge.

**Brought up to date 2026-10-17**, after the game moved on for seven weeks
without it. What changed, and where each part is described below:

| The game changed | Since | Here |
|---|---|---|
| Rules text is set by its own typesetter (size, balanced breaks, lobe margins, centred on the ink), not a RichTextLabel | 2026-09-27 | [Rules text](#rules-text) |
| Numbered icons are blank bases with the number set in the card font; bonus and mult are tags | 2026-09-27 | [Inline icons](#inline-icons) |
| The border is four signed distance fields; the per-element PNGs are gone; a colourless card's blobs are a rainbow | 2026-09 | [The border](#the-border) |
| Weapons: the `[20damage]` / `[escalate3]` tokens, the corner damage badge, the escalate leading the text | 2026-10-09 to 10-17 | [Weapons and corner badges](#weapons-and-corner-badges) |
| Magnify glyphs (`[magnify_N]`) and a Magnify corner badge | 2026-09-27 | same |
| New tokens: `_inv` hearts, `[17life]`, `[perm_bonus]`, `[32perm_bonus]`, the rite / refract / revolving icons; `[ether]` removed | various | a re-sync |
| A rite's name moved up 20px and follows a short text down; aspects' too | 2026-09-28 | [Rules text](#rules-text) |

**Deliberately not reproduced:**

| Skipped | Why |
|---|---|
| `base_card_shader.gdshader` (1,136 lines) | Tilt, specular, drop shadow — responses to hovering or moving a card in-game. **Its holographic block is now ported** for upgraded cards: `azoth_logic/holo.py`, see [The upgraded card](#the-upgraded-card) |
| Enhancements (`enhancement_visuals.gd`) | Applied during a run; never present on a card as authored |
| Attributes | Same — granted in-game |
| Split-side dimming | `SPLIT_INACTIVE_DIM` fades the side you are not hovering — in-game state with no meaning in a snapshot |


## Display placeholders

Content text is authored with `{...}` tokens that resolve against a live run —
Gambit is stored as `"{luck_chance.50} Draw 3, {luck_chance_down.50} Discard 1"`,
Recollection as `"Create last used Rite ({last_rite})"`. Until 2026-09-02 the bot
drew those braces verbatim, which is what a card looks like in no run at all
rather than what a card looks like.

There is no run here, so they resolve the way the game's own **out-of-run**
surfaces resolve them — the Codex and Run History, both of which pass
`luck_display_flat`:

| Token | Renders | Live rows |
|---|---|---|
| `{luck_chance.N}` | `N%` — the authored base, no Luck, no colour | Gambit, Invoke, Flux, Imprint, Reverberation, Duality, Echo |
| `{luck_chance_down.N}` | `(100-N)%` — the other branch of a two-option Split | Gambit, Invoke |
| `{last_rite}` | `None` — nothing has been spent | Recollection |
| anything else | **left verbatim** | Twinning's `{2}` |

`azoth_logic/placeholders.py` is the port, of
`PlaceholderHelper._get_placeholder_value` and `LuckHelper.format_flat_chance`.

**Flat, not luck-adjusted, and that is the whole point.** In game the number
moves with the player's Luck and the digits turn green: Gambit reads *75% Draw 3,
25% Discard 1* at luck 1. A rendered card belongs to no run, so there is no Luck
to apply — the same reason Run History renders its tiles flat rather than
tinting a finished run against the current one's Luck. `format_chance_display`,
the luck-aware half, is deliberately **not** ported: it has nothing to read.

> **An unresolved token stays visible, and that is the game's behaviour.**
> `PlaceholderHelper._replace_placeholders` skips a token whose value comes back
> null, so the raw `{token}` reaches the player. `{hand.size}` has no honest
> answer on a card that is not in a hand, and inventing one would state something
> false; a malformed `{luck_chance.abc}` is obvious as itself and invisible as a
> silent `0%`. Both keep the braces.

**Rounding goes half away from zero**, because Godot's `round()` does.
`{luck_chance.2.5}` is 3%; Python's built-in `round()` is banker's rounding and
would print 2%. The `<1%` / `>99%` guards come across too — a rounded `0%` would
call a real chance impossible — even though no live row can currently reach
either, since a flat base is whatever was authored.

**Resolution happens in `rich_text.tokenize`, and only there.** Every string any
renderer draws reaches PIL through that one function, so a new surface cannot
forget it; the game funnels its own two surfaces through `CardTextComposer` for
the same reason. `/show` is the exception, because it prints the text into an
embed instead of drawing it, and calls `placeholders.resolve` itself. `/search`
and the bulk-diff reports keep the **raw** text — matching the game's rule that
non-rendering callers want the authored string, so `{luck_chance` stays findable.

Placeholders resolve **before** symbol tokens, matching the game's order: a
placeholder can sit inside a symbol (`[{levelup.level}life]`). Nothing live does
that here — levelups are not rendered — so it is insurance, not a fix.

## Rules text

`azoth_logic/typesetter.py` is a port of the game's `Typesetter` and
`CardLobeMargin` (azoth `scripts/helpers/typesetter.gd`, `docs/TYPESETTER.md`);
`rich_text.typeset` runs it over words built from the card's tokens, and
`rich_text.draw_typeset` draws the result.

- **The search.** For every size 32 to 46, cheapest size cost first and
  stopping once a size's cost alone cannot win, and every line count from the
  fewest that fit to two more: centre the empty block so each line's available
  width is known, break each paragraph with the same dynamic program and the
  same costs (balance, fill, widows, clinging words, punctuation discounts,
  detached numbers, zigzags), place it on its real ink and check every line
  where it landed. If nothing fits, the smallest size spills.
- **A lone icon** (`[2bonus]`, `[magnify_2]`, an escalate alone) skips the
  search and is set at 1.33 x 40.
- **The region.** A card's text is centred in TextLabel's rect (x +-220,
  from the art's bottom to the card's visible bottom edge at y 829.5), its ink
  16px inside top and bottom. Lines also keep 11px plus the border's breathing
  from the two bottom-right lobes, read from the same blobs the border is
  painted from, with a running minimum so a lower line never gets room back.
  Aspects and rites have no lobes; rites use a 12px clearance.
- **The name follows the text** on aspects and rites (`aspect_card.gd
  _on_text_laid_out`): its box sits `clearance` above the first line's ink,
  never above its authored spot. The rite's name moved up 20px (184.5 ->
  164.5) when the typesetter went in.
- **No advance correction.** The typesetter measures with
  `Font.get_string_size`, which agrees with PIL. The 2.6% `GODOT_ADVANCE_RATIO`
  below was measured on the old RichTextLabel and now applies only to the name
  and subtype Labels. Run over every shipped text, the port chose the game's
  size and breaks for 204 of 223 with the correction and 222 without it.

**Checked against the game.** `tests/fixtures/typeset_reference.json` holds
what the game's typesetter chose for every shipped card, aspect and rite text,
and `tests/test_typesetter.py` asserts the port agrees on all but one (the one
miss is a size one point apart). Regenerate it when the game's typesetter or the
shipped content changes a lot:

```bash
# in the azoth repo, windowed (docs/DEVELOPMENT_PROCESS.md)
printf '[display]\n\nwindow/size/mode=0\nwindow/size/window_width_override=1280\nwindow/size/window_height_override=720\n' > override.cfg
$GODOT --path . tools/CardRenderTool.tscn -- --windowed --in=all.json --out=/tmp/ts --print > typeset.txt; rm -f override.cfg
```

`all.json` is a JSON array of `assets/game_data/{cards,aspects,rites}/*.json`
(each with its `content_type`); the `typeset NAME size N ... | line / line`
rows are the reference. Leave out texts with run-time tokens: `{...}`
placeholders, and aspects' rolled `[Easy]` / `[Medium repeatable]` conditions,
which the tool rolls and the bot (like the Codex) shows as written.

## Inline icons

`azoth_logic/inline_icons.py` is the port of `InlineIcons` and the icon half
of the typesetter. A token resolves to a file through the vendored
`card_symbols.json` (or, for a weapon token, through the number in its name),
and the file to how it is drawn:

| Kind | Files | Drawn as |
|---|---|---|
| Recipe: blank base + number | `generic_N`, `Nlife`, `Nlife_inv`, `Ncombo` | `generic_empty` / `life` / `combo` with "N" set in Aldrich on its ink: caps 0.45 of the ink height, held to 0.62 of its width, raised 2%, near-black (white on a black heart for `_inv`), stroked to thicken it |
| Recipe: tag | `Nbonus` -> "xN", `NptMbonus` -> "xN.M", `Nmult` -> "N" | A rounded rectangle 0.8 x 1.25 x the size tall, as wide as its label plus padding and never narrower than tall; the token's tint lands on it (perma bonus is a gold tag). A bare `bonus` (`[bonus]`, `[perm_bonus]`) is the tag empty |
| Recipe: pointer | `Ndamage`, `escalateN` | A pointer, square left edge and a point right: white with "N" (damage), or gold with a triangle and "N" (escalate). A bare `damage` is the white one empty, one digit wide |
| Symbol | the hexagons, valence and element icons, the pattern icons | Its PNG, anchored on `generic_empty`'s hexagon so a pattern icon's badge hangs below |
| Operator | `and_icon`, `or_icon` | Bold "&" / "\|\|" words with ordinary spacing |
| Anything else | `[up]`, `[inert]`, `[magnify_N]`, ... | Its PNG at its token's authored height (50, or 67.5 for life / mult / bonus / magnify) x size / 40 |

Every symbol's anchor is 1.25 x the size; every icon occupies its INK width
in the line and is centred on the capitals by its anchor. Tints multiply, as
Godot's `modulate` does, so a hexagon's black outline stays black. Shapes and
labels are drawn at 4x and scaled down for antialiasing.

## The border

The game paints a card's body and element blobs with `card_border_dim.gdshader`
over four signed distance fields fitted to the old border PNG
(`card_border_blobs.gdshaderinc`), and no longer loads the per-element or split
border PNGs. `card_render._border` is that shader: `sync_assets` parses the
blobs into `assets/card_art/border_blobs.json`, each blob a log-sum-exp smooth
maximum of a few half-planes, coverage `clamp(0.5 - d / fwidth(d))`.

- The body is `dim_color` (22, 22, 22); the blobs are the element's colour.
- **A split card** paints its second element on the left-right mirror of the
  blobs, which is what the old split PNG was.
- **A colourless card** (catalyst, boss reward) wears the shader's rainbow,
  frozen at TIME = 0, and shows no valence corner
  (`BaseCard._apply_colorless_visuals`).
- **`hide_badge_lobe`** drops blob 1, the small lobe under the top-left
  corner, whenever a corner badge shows.
- The blobs' breathing and edge wave are motion and are not drawn; at rest
  they sit on the fitted shape. The silhouette is still the background PNG's
  alpha.

## Weapons and corner badges

A card whose `Weapon` property prints `damage` is a weapon (azoth
`docs/WEAPONS.md`). `azoth_logic/weapons.py` reads its numbers as
`GameContentData.get_effective_attr` does: a key on the row first (an upgrade
tier writes `{"damage": 150}` there), then the property.

- **The escalate is in the card's own text** (since the game's Escalate
  rollout, 2026-10-27): an `[escalateN]` token the author writes (`[escalate2]
  per card in hand`), drawn as a gold pointer like any token (`inline_icons`).
  Until 2026-11-12 the bot generated a lead from the Weapon property's
  `escalate` / `escalate_on` / `escalate_per` fields and the game's
  `WEAPON_ESCALATES_*` wording; the game removed both, and so did the bot.
- **The damage is a corner badge** (`BaseCard._push_badge_uniforms`): the
  damage pointer in the element's colour with a near-black number, 1.3 x the
  lone escalate pointer's height, its left edge and vertical centre from
  `card.tscn`'s hidden `Damage_Badge` node.
- **Magnify gets a badge too**: the `magnify_N` glyph (`magnify_big` past 9)
  for the extra copies its Magnify properties grant, fitted into
  `Magnify_Badge`'s rect and moved below the damage pointer when both show.
  The printed `[magnify_N]` in the text stays.

Both badges hang past the card's left edge, where the game draws them from
`base_card_shader` rather than inside the card's viewport. So
`card_render._with_badges` puts a badged card on a canvas `BADGE_PAD` (56px)
wider on the left, and every card renderer goes through `card_render.compose`
(face + art + badges). Sheets scale a tile by the card's body, not its badge
(`card_render.fit_width`), and give every tile the widest overhang as a left
margin, so a weapon is the same size as the card beside it.

Not reproduced: the badges' drop shadow and glow rim (the shader unions their
shapes into the card's), as no drop shadow is drawn for the card either.

## Holographic sheen

**Every card wears it**, not just upgraded ones. `card.tscn`, `aspect_card.tscn`
and `rite_card.tscn` all load `scenes/cards/base_card_material.tres`, where
`_enableHolographic = true` at `_holoIntensity = 0.06`. `azoth_logic/holo.py` is
the port.

⚠️ **Take the constants from the MATERIAL, not the shader's uniform defaults.**
`base_card_shader.gdshader` declares `_brightnessThreshold = 0.15`,
`_saturationWeight = 1.5`, `_metallicness = 0.7`; the material overrides all six
with `0.1`, `2.0` and `3.0`. The first version of this port used the declared
defaults and the sheen was invisible on white faces — which is most of what a
**catalyst** is, since a colourless card gets the white border and white art and
is coloured by nothing else. They rendered flat white in Discord while
shimmering in-game.

`_metallicness = 3.0` is outside `[0, 1]` deliberately: GLSL `mix` extrapolates,
so `mix(tinted, reflection, 3.0)` overshoots hard toward the rainbow. That
overshoot is what lets white pick up colour at an intensity of 0.06. Clamping it
to a normal blend puts the bug back.

**Where it is applied, and where it deliberately is not:**

| Path | Sheen |
|---|---|
| `/render` single face (`render_png`, `render_gif`, `render_aspect`, `render_rite`) | ✅ 0.06 |
| Upgrade comparison, base face | ✅ 0.06 |
| Upgrade comparison, upgraded face | ✅ 0.15 |
| Deck grid, sample hand, `/search` results | ❌ `sheen=False` |

Grids draw at 200px, where the effect cannot be seen, and a 110-card deck would
pay for it once per card to show nothing. `deck_render._still_for` passes
`sheen=False` for that reason, which is also why the comparison applies it
itself — the two faces need different intensities.

**Cost:** ~70ms per face at full card size, so ~4s of a 60-frame loop. Measured
worst case through the real commands, cold: **8.0s for a comparison, 7.1s for a
single animated card**, against a 30s timeout — and cached after.

## The upgraded card

Two things mark the upgraded face, both matching the game.

**A `+` on the name.** `base_card.gd::set_upgrade_card_visuals` appends a single
one and guards against doubling it — `Harbinger` becomes `Harbinger+`. It is a
label, never data: the row that reaches the cache key and the filename is still
the row the database holds.

**A stronger sheen.** Every card is foiled at `0.06`; `set_upgrade_card_visuals`
raises an upgraded one to `0.15`. The difference is the marker — a base card is
not un-foiled. The rainbow itself ports exactly — a spectrum
through three sines at 0, 2pi/3 and 4pi/3, saturation-boosted around a
`dot(colour, vec3(0.633))` grey. So does the `holoAppeal` mask, including the
part that keeps white suppressed: the rules text is white, and shimmering text
is unreadable text.

What could not port is what made the effect exist. In-game the spectrum comes
off a surface normal tilted by where the card sits and where the pointer is;
there is no tilt in a rendered image, so that term is constant and the rainbow
would be frozen. It is replaced by a phase that advances once around the
animation loop — the motion a player gets from tilting, a viewer gets from the
GIF playing. `_fresnelPower` is the same kind of term, and its visible
consequence (stronger toward the edges) is kept as a radial falloff, because a
foil that shimmers hardest in the middle of the card reads as a smudge.

It is subtle in a single frame and much clearer in motion, which is how the
game's own is. `holo.HOLO_INTENSITY` and `holo.UPGRADED_INTENSITY` are the dials.

## Upgrade comparison

`/render` composes a card beside its upgraded state through
`deck_render.render_comparison`, which takes parallel `items` / `kinds` /
`labels`. `kinds` is **required** here, unlike the deck paths that default
everything to `card`: 28 cards upgrade into aspects, and the two sides of a
comparison are routinely different content types.

It reuses `_faces` and `fetch_art_many`, so mixed kinds and parallel art fetch
come for free — the same machinery `/search` uses for a mixed result grid.

**Animated**, unlike the grid and the hand. `_frames_for` mirrors
`card_render.render_gif` and `fate_render.render_aspect` up to but *not*
including `to_gif` — stopping short of the encoder is what makes them
composable. Frames are composed side by side and handed to the same
`card_render.to_gif` every other renderer uses.

A side with one frame holds it while the other moves, so the common
animated-card-into-flat-aspect case still animates on the left. When no side
animates it returns a PNG (16 of 197 cards).

Each side is cropped to its **own** alpha box, computed across all of its frames
at once so the crop cannot jitter mid-animation. A card face carries ~63px of
empty canvas above and below (which `render_png` crops for exactly this reason)
and an aspect face does not, so scaling both to one box without cropping drew the
card visibly smaller than the aspect beside it.

This paragraph used to open "cropping matters more here than in a grid". It does
not — the grid had the identical bug and kept it until 2026-08-28. See
[One tile shape for every kind](#one-tile-shape-for-every-kind).

⚠️ **Only the width is fixed; each face's height follows from its own crop.**
Deriving the height from `CARD_W x CARD_H` — which this did at first — squeezes
the card, because the crop is not that shape: a 552x766 crop (0.72) forced into a
380x609 box (0.624) loses **13% of its width**. The point of cropping is that the
face is no longer the full canvas, so the full canvas cannot supply the target
shape. A card crop and an aspect crop are also different shapes, so the row is as
tall as the tallest face and shorter ones are centred in it.

`COMPARE_GIF_COLORS = 128`, double the single-card 64, because one palette now
covers two colour schemes — an orange card beside a pink aspect. That is the same
budget per side, and costs about 15% on the file.

Measured across 60 comparisons: 0.71 MB largest GIF against Discord's 10 MB cap,
4.5s slowest render against a 30s timeout, instant on a cache hit.

Captions are **ASCII only**. The card font has no arrow glyph and a missing glyph
renders as a silent gap, so `Upgraded -> Aspect` came out as `Upgraded   Aspect`.

## Modules

| File | Role |
|---|---|
| `azoth_logic/card_layout.py` | Geometry and type styling, transcribed from `card.tscn` |
| `azoth_logic/rich_text.py` | Tokens to runs, words, Label rows (names), and drawing the typeset text |
| `azoth_logic/inline_icons.py` | How each inline icon is drawn: recipes, tags, weapon pointers, ink and anchor. See [Inline icons](#inline-icons) |
| `azoth_logic/typesetter.py` | The game's typesetter: size, breaks, lobe margins, placement. See [Rules text](#rules-text) |
| `azoth_logic/weapons.py` | A weapon's numbers and the escalate text. See [Weapons and corner badges](#weapons-and-corner-badges) |
| `azoth_logic/placeholders.py` | `{...}` display placeholders — see [Display placeholders](#display-placeholders) |
| `azoth_logic/eigenfunction_art.py` | `.exr` art — the port of `split_card_image.gdshader` — and `item_frames` / `item_still`, which pick an item's art source |
| `azoth_logic/procedural_art.py` | Procedural art (`image_data.art`) — the port of `procedural_art.gdshaderinc` and `ArtVisuals`. See [Procedural art](#procedural-art) |
| `azoth_logic/solved_art.py` | Solved art (`image_data.art` version 2): the game's outline solver (`OutlineModes`, `ModeSet`), the combination helpers it needs (`ModeMix`) and `art_field`'s solved branch. See [Solved art](#solved-art) |
| `azoth_logic/solved_zones.py` | Solved art's colour zone map (`SolvedZones`): mirror colours and the main share |
| `azoth_logic/rite_background.py` | A rite's procedural background (`image_data.background`) — `reactant_card.gdshader`'s procedural branch and `RiteVisuals`' frames. See [Procedural rite backgrounds](#procedural-rite-backgrounds) |
| `azoth_logic/card_render.py` | Composites the face; PNG and GIF output |
| `tools/sync_assets.py` | Refreshes vendored art from a local azoth checkout |

## Three art paths

Checked in the game's order (`ImageCache.has_animated_art`): procedural art
first, then the `image` extension, mirroring
`ImageCache.eigenfunction_name_for_image()`:

| Source | Bucket | Output | Count |
|---|---|---|---|
| `image_data.art` | none: computed from the row | Animated GIF | new (2026-09-25) |
| `image` ends `.exr` | `eigenfunctions` | Animated GIF | 246 / 400 |
| `image` ends `.png` | `cardimages` | Static PNG | 154 / 400 |

A card with procedural art usually still names an `.exr` in `image`: the game
keeps it for older clients, which cannot draw the art. The bot ignores it and
downloads nothing (`eigenfunction_art.needs_download`), exactly as a current
client draws the art rather than the image.

Wrapping a static PNG in a GIF would be a larger file showing the same thing, so
it isn't done.

### How the animation works

`split_card_image.gdshader` treats the EXR's three colour channels as three
eigenfunction **modes** and superposes them with time-varying weights:

```
Z     = ef.r + w1*ef.g + w2*ef.b
alpha = smoothstep(thr - fwidth(Z), thr + fwidth(Z), abs(Z))
color = secondary if ef.a > 0.75 else primary
```

The alpha channel is a **zone map** (0.5 base / 1.0 accent), not opacity. `w1`
and `w2` come from `organic()`, a phase-modulated sine, scaled by `departure`
(`0.15` from `GlobalVars.EIGENFUNCTION_DEPARTURE`, overridable per card via
`image_data.departure`). At `t = 0` both weights are zero, so the still frame is
just `Z = ef.r`.

**The loop needs a cross-fade.** The shader's frequencies are incommensurate on
purpose — searching 2–60s finds no duration where the motion returns to its start
(the best, at 48.2s, still lands ~30% of the weight range away). The last 25% of
frames blend toward the pre-start frame **in field space**, on `Z`, before
thresholding. Blending rendered pixels instead would cross-dissolve two
hard-edged images and ghost; blending the smooth scalar field slides the edge and
keeps it crisp.

Defaults: **4s at 15fps, cropped to the card, ~283 KB.**

### Procedural art

Art made in the game's Codex is stored as numbers under `image_data.art` (three
eigenfunction families, framing, gap, warp, fill; see the game's
`docs/PROCEDURAL_ART.md`) and evaluated per pixel by
`procedural_art.gdshaderinc`. `azoth_logic/procedural_art.py` is that shader,
the three families from `eigenfunctions.gdshaderinc`, and the uniform
derivation from `ArtVisuals.apply_params`, in numpy.

- **It reads like an .exr to everything downstream.** `procedural_art.Field`
  gives a field per frame (`at(t)`, already shaped by the gap rescale and the
  envelope: one of six silhouettes fixed to the art's square, which the field
  fades to zero inside, with softness and rounded corners) and a zone map
  (`zone(z)`, 1.0 / 0.5 like an `.exr`'s alpha). `eigenfunction_art._animate` thresholds, loops and
  cross-fades both kinds the same way, and the GIF encoding is shared.
- **The zone map moves with the field.** Under the sign rule a blob's colour
  follows the field's sign, so the zone is taken from each frame's (blended)
  field, as the shader does, where an `.exr`'s is fixed.
- **The circle reads the game's own Bessel table**
  (`assets/card_art/bessel_lookup.exr`, vendored by `tools/sync_assets.py`),
  sampled as the shader samples it (linear in x, each order's row at its texel
  centre) and blended into the same asymptotic form above x = 20.
- **Verified against the GPU, not by eye.** `tests/test_procedural_art.py`
  compares the port with values the game rendered from the real shader
  (`tests/fixtures/procedural_art_reference.json`, made by the azoth repo's
  `tools/procedural_art_reference.gd`): 24 renders over every family and
  silhouette, softness, roundness, warp, Neumann circles and the wobble, every
  sample within 0.01 of the threshold (measured worst 0.0022, where art peaks at
  5-8) and every colour zone equal. **Regenerate the fixture after a change
  to either side's maths**; the tool's header has the command.
- **Cost.** The art itself is ~0.85s for a 4s GIF; the holographic sheen, as on
  every animated card, is most of the ~7s.

### Solved art

**Built 2026-11-12.** Art made from an outline's own vibration modes, the
game's `image_data.art` **version 2** (azoth repo, `docs/SOLVED_ART_PLAN.md`):
an outline, the modes mixed into its base, its wobble partners, gap and zones.
Nothing big is stored; every machine solves the outline, so the bot does too.

- **The same solve as the game's.** `solved_art.mask_of_outline` is
  `OutlineModes.mask_of_outline` (the outline's distance, already ported; a
  mirrored outline's right half copied from its left), then the five-point
  Laplacian on the inside pixels with the edge clamped. The game finds the
  lowest modes with Lanczos; the bot solves the same matrix densely
  (`numpy.linalg.eigh`), so the modes agree to rounding. A mirrored mask is two
  half solves (the axis free for the mirrored modes, clamped for the flipped),
  merged by eigenvalue with a tied mirrored and flipped pair numbered mirrored
  first (both sides do it, so the numbers never hang on the solvers' last
  digits); a tied cluster of one kind is turned to the game's fixed form; each
  mode is scaled to peak 1 and signed by its first peak pixel.
- **Half precision made as Godot makes it** (`godot_half`): the game stores
  modes at half precision through `Image.convert(FORMAT_RH)`, which truncates the
  mantissa and flushes values under 2^-14 to zero. numpy's float16 rounds to
  nearest, which differed in about one value in six; with `godot_half` the bot's
  modes are bit for bit the game's.
- **`SolvedField` has `Field`'s interface** (`at(t)`, `zone(z)`), and
  `procedural_art.field_for` picks it by version, so `eigenfunction_art`
  draws both. It is the shader's `art_solved_waves`: framed on its ink
  (`solved_frame`, as the game crops, on everywhere the wobble can take it),
  each mode read through the shader's cubic B-spline (`sample_smooth`), the
  base divided by its peak, two
  partners (the look's, or `ModeMix`'s rule) wobbling it by `departure`, the
  outline's own edge faded over 0.015.
- **Outlines that repeat** (`turns`, 2026-12-23): every piece is also drawn
  turned round the middle (`procedural_art._piece_symmetric`), and partners
  keep to modes that turn the same way (`turn_kinds`). The game added `turns`
  on 2026-11-19 and the bot ignored it until a month later, so those cards
  drew as a different shape, with nothing failing: **a new key in the game's
  `image_data.art` is silently ignored here until it is ported.**
- **Mirror colours and the main share** (`fill.base` `mirror`, `fill.main`,
  2026-12-23): `solved_zones.py` colours whole islands into a zone map, as the
  game's `SolvedZones` does.
- **Verified against the game**: `tests/test_solved_art.py` and
  `tests/fixtures/solved_art_reference.json` (the azoth repo's
  `tools/SolvedArtReference.tscn`, headless): eleven looks (one mode, a mix,
  chosen partners with colour by piece, an unmirrored outline, a tied pair
  turned, three repeating outlines, three zone maps) whose sets match exactly and whose fields and zones match the game's
  formula. **Regenerate the fixture when the game's solver changes** (its
  `solver_version`, which the test checks).
- **Cost**: a solve at the game's 64 grid takes 0.3-0.6 s for a mirrored
  outline and about 4 s for an unmirrored one; solves are kept in memory
  (`SOLVE_CACHE`), and drawing a frame after is ~0.02 s.

### The card is transparent, and cropped to itself

Output carries real transparency and is cropped to the card's own bounds. Both
matter more than they sound:

- **Transparency.** GIF alpha is 1 bit, so the antialiased rim has to be cut
  somewhere — `ALPHA_CUTOFF = 128`. Measured on a rendered face, that rim is only
  **~3px wide and 98% of the card is fully opaque**, so the midpoint is
  imperceptible. Before this, the card was flattened onto `#313338` — Discord's
  *Dark* theme colour — which on Darker, Midnight or Light read as a grey
  rectangle around the card.
- **The crop.** The 560×897 viewport carried ~63px of empty canvas above and
  below. Discord scaled that down along with the card, so the card arrived
  smaller than it needed to be. A card crops to 552×766, an aspect or rite to
  544×759 — exactly the silhouette measured from Godot.

The crop box is the **union of every frame's** opaque pixels, never per frame:
cropping each frame to its own bounds would make the card jitter as the art moves
inside it. For a card that is currently defensive — the face is identical in
every frame — so it is pinned by a unit test on `alpha_bbox`, not by a render
test, which could not tell the difference.

### One palette for the whole animation

`GIF_COLORS = 64`, shared across every frame rather than adaptive per frame.

Per-frame palettes defeat the GIF optimiser's frame differencing: it can only
encode a changed sub-rectangle when successive frames share a colour table.
Measured on Restoration, 60 frames:

| | Size |
|---|---|
| Per-frame palettes | 806 KB |
| **Shared palette** | **272 KB** |
| Old flattened output, for reference | 453 KB |

So transparency came out **cheaper** than not having it. `disposal=1` ("leave the
previous frame") rather than `2` is part of that — and it is safe only because
**the transparent region is identical in every frame**: the art is composited
onto an opaque card face, so nothing but the outer rim is ever transparent. A
renderer whose transparent area moves would need `disposal=2` or the holes would
ghost.

> **The palette is padded to a full `GIF_COLORS` entries before the transparent
> one is appended.** `getpalette()` returns only the entries actually *used*, so a
> low-colour animation comes back short — a rite background yields four. Appending
> the transparent entry to a short palette puts it at index 4 while the pixel data
> references index 64: a GIF whose pixels point past its own colour table. Pillow
> tolerates reading that back; a stricter decoder need not.

**Rites get `RITE_GIF_COLORS = 16` instead.** A rite's *whole* background changes
each frame, so differencing cannot help it and the palette is its only size
control. Its frames measure ~4,680 distinct colours, but those are all
antialiasing between two hues — checked side by side at 16/32/64 against the
source, they are indistinguishable. 3.0 MB at 64 against **1.7 MB at 16**.

WebP was measured as the alternative: it carries 8-bit alpha and would need no
cutoff, but came out ~20% *larger* than the shared-palette GIF, and GIF is what
was wanted.

## Split cards

11 of 400 cards carry `split: {element, valence}` — a second face. Three things
change, all driven off that one field:

**A second element on the mirrored blobs.** See [The border](#the-border). Until
2026-10-17 this blended a second border PNG over the first, a port of the
shader's texture era; the game draws the mirrored SDF now.

**A second valence** in the opposite top corner (`VALENCE2_REL`), hidden by
default in `card.tscn` and shown only by `set_split_card_visuals()`.

**Every number is drawn twice** (2026-12-30), as the game does: again in the bottom
corner diagonally opposite its top one (`VALENCE_BOTTOM_REL`,
`VALENCE2_BOTTOM_REL`; `BaseCard.ALWAYS_BOTTOM_NUMBERS`). So a plain card has it top
left and bottom right, and a split card one in all four corners.

**Two-toned art.** From `GlobalVars.get_eigenfunction_colors()`: the accent zone
(alpha 1.0) keeps the card's own element, and the base zone (alpha 0.5) takes the
**split element's** colour instead of white. That is what makes a split card read
as split at a glance.

> **The `split` field is `null` on every non-split card**, not absent — every
> card exported from the database carries it explicitly. A bare key check treats
> all 400 cards as split. The game guards this with `is Dictionary`; here it is
> `isinstance(split, dict) and split`.

## Three things measured, not read

Each of these is somewhere the code alone is misleading. All are pinned by tests.

**Symbols were sized 50px, not the label's 40** — in the RichTextLabel era.
The typesetter keeps the proportion (a symbol's anchor is 1.25 x the size) but
measures it on the ink and scales it with the chosen size; see
[Inline icons](#inline-icons).

**Godot's Label advance is ~2.6% wider than PIL's.** Measured on `"per card
drawn"` at size 40 in the old RichTextLabel: Godot 321px, PIL 312.8px.
`card_layout.wrap_width()` still applies it to the name and subtype Labels. It
does **not** apply to rules text: the typesetter measures with
`Font.get_string_size`, which matches PIL (see [Rules text](#rules-text)).

**The valence outline is black.** `ValenceLabel` sets `outline_size = 3` but not
`font_outline_color`, so it takes Godot's black theme default — black text with a
black outline reads as *bold*, not as an outline. `NameLabel` is the opposite: it
explicitly overrides the outline to white.

## Deck and hand layouts

`/render_deck` tiles every card in a deck; `/render_hand` fans a random sample;
`/search` and `/render` on a deck reuse the same grid. All are **static, opaque
PNGs** — unlike a single card, a sheet reads better with a background separating
the tiles, and it cannot be transparent: the gutters between tiles would show
the theme through and the grid would read as holes. A 110-card deck animating at
60 frames each would be tens of megabytes and unreadable at thumbnail size, so
animation stays on `/render`, where one card fills the message.

### One tile shape for every kind

`/search` draws cards, aspects and rites on one sheet, and until 2026-08-28
`_faces` resized every face to `(width, CARD_H × width / CARD_W)`. A card face
**is** that shape, so cards looked correct and the bug stayed invisible on a
deck sheet, which is cards only. A mixed sheet showed both halves of it:

| | Face | Forced to | Result |
|---|---|---|---|
| Card | 560×897 canvas (1.602) | 1.602 | Right shape, but ~63px of empty canvas scaled down with it — the body drew **smaller** |
| Aspect / rite | 544×759 crop (1.395) | 1.602 | **15% too tall**, and filling the whole tile, so it drew **larger** |

`_faces` now crops each face to its own silhouette first, then scales by width
with that face's own ratio — the same two steps `_comparison_sides` has always
done. Cropped, the two silhouettes agree to within 1% (552×766 against
544×759), so the tiles come out the same size and shape without either being
distorted to get there. The residual pixel or two of height is **padded**, never
scaled away; stretching to match is the defect this removes.

**That background is black** (`deck_render.SHEET_BG`), since 2026-08-28. It was
two different greys before: the sheet filled with `(30, 31, 34)` while every
tile on it was flattened onto `card_render.DISCORD_BG` `(49, 51, 56)`, so each
card wore a faintly lighter rectangle around it — visible in Discord, invisible
in the code, because the two constants lived in different modules. Both were
Discord dark-theme colours, matching no theme exactly on a client set to Darker,
Midnight or Light. `DISCORD_BG` had no callers left afterwards and was removed.
The comparison sheet behind `/show` shares `SHEET_BG`, label band included.

**Art fetching is the bottleneck, not drawing** — measured at 0.68s per card
downloading versus 0.04s rendering. `deck_render.fetch_art_many()` parallelises
downloads across 12 threads and deduplicates by filename, since decks repeat art.
That takes a 110-card deck from ~79s serially — past the command timeout — to
about 27s. `/render_deck` runs on a **120s** timeout to leave room for a cold
process paying DNS and TLS.

A download that fails maps to `None` and the card renders without art rather than
sinking the whole sheet.

| | Default | Notes |
|---|---|---|
| Grid | 10 columns, 200px cards | 110 cards → 2110×3640, ~2 MB |
| Grid cap | 200 cards | Refused with a message rather than silently truncated |
| Hand | 6 cards, 300px, 26° spread | Seeded draws are reproducible |

A badged card's badge overhangs its tile into a left margin every tile in the
sheet shares (see [Weapons and corner badges](#weapons-and-corner-badges)).

The hand fans about a pivot **below** the cards, so they splay from a common
point. Rotating each card about its own centre reads as scattered rather than
fanned. The horizontal step is 0.80 of a card width — a held hand in-game
overlaps far more, but there you hover to read a card; in a screenshot the name
and rules text have to survive the overlap, and both sit on the card's left.

**Non-card deck items are skipped** and the count is reported in the reply.
Aspects and rites would need the fate renderer.

## Aspects and rites

`/render` dispatches aspects and rites to `fate_render.py`. Three content types,
three shapes:

| | Card | Aspect | Rite |
|---|---|---|---|
| Background | Static PNG + element border | One shader pattern, tinted per aspect | `image_data.background` (procedural), else one of **four** baked shader patterns |
| Art | `.exr` or PNG, 275×275 | `.exr`, 210×210 | **None** — the Image node is hidden |
| Valence | Yes, plus a split face | No | No |
| Colours | Element-driven | `image_data` primary/secondary | `image_data` background/primary/secondary, else the material's |
| Animates | `.exr` cards | Yes | Yes |

### Procedural rite backgrounds

Since 2026-09-25 every live rite (22) carries `image_data.background`: a look in
card art's format, made in the game's rite look editor (the azoth repo's
`docs/PROCEDURAL_ART.md` § The rite adapter). The game's
`reactant_card.gdshader` draws it in its `procedural` branch instead of the
legacy pattern; `azoth_logic/rite_background.py` is that branch plus the parts
of `RiteVisuals` it depends on. **Until then `/render` ignored the key and drew
the old baked pattern for every rite**, which is what
`tests/test_rite_background.py` guards.

- **The field is card art's.** `procedural_art.Field`, the GPU-verified port,
  sampled over the whole 560×897 viewport instead of a 275px square (its `uv`
  argument) with the placement replaced (`placement`), as
  `RiteVisuals.apply_frame` overwrites `art_scale` / `art_center`.
- **The frame.** The art sits in a square fixed on the card, picked by the
  background's `frame`: `card` (the top 560px square) or `full` (a square
  1757px across centred 222px above the card, the legacy look's full-art
  circle; 21 of the 22 use it). Scale, centre and rotation are read against the
  `card` square whatever the frame, and `wave_mapping` converts them, so a
  frame switch moves only the silhouette. Only the card sizes are ported: the
  Rites bar's bigger frames never reach a render.
- **The colour.** `fill` defaults to `off` here (card art's default is `sign`):
  the shimmer, `mix(primary, secondary, cp)` with `cp` the shader's radial wave
  `0.5 + 0.5·cos(3·dist − t)` about the attribute material's one SDF object.
  Any other fill paints each blob flat in one of the pair. One colour of the
  pair stands in for a missing other (`RiteVisuals._apply_colors`); neither
  keeps the act-1 ladder pair.
- **The card's rounded silhouette** is the alpha of the vendored
  `rite_background_attribute_mask.png`, which already carries it in place.
- **The loop** is a 4s, 15fps cross-fade, like card art's, blending both the
  field and `cp` over the last quarter (both are smooth). About 9s and 0.9 MB
  with the sheen. Ping-pong (below) is only for the legacy WebP.
- **Not checked against the GPU.** The field is; the frame mapping and the
  colouring are ported by reading the shader and `RiteVisuals`, and have not
  yet been compared against the game side by side. **Keep `FRAMES`, `REFERENCE_FRAME`, the Background
  node's box and the shimmer constants in step with `rite_visuals.gd` and
  `reactant_card.gdshader` by hand.**

A rite without a readable background (none, malformed, an unknown `version`)
takes the legacy path below, as the game does.

### The backgrounds are pre-rendered

Unlike a card's static PNG, aspect and rite backgrounds are **procedural
shaders**. AzothBot cannot run a shader, so they are exported once from Godot and
vendored under `assets/card_art/backgrounds/` (~3.3 MB, 10 files — one aspect
background, four baked rite backgrounds, four rite masks, one animated mask):

```bash
godot --path ../azoth tools/BackgroundExportTool.tscn -- --out=/tmp/bgs
cp /tmp/bgs/*.png assets/card_art/backgrounds/
```

**Aspects need only one.** `aspect_card.gd` sets `u_color`, `is_shiny` and two
attuned-state params — the pattern itself comes from the material's defaults, so
every aspect shares it. Verified at **0.99+ structural correlation** across three
aspects over pure-background regions. It is exported **white** so Python can
multiply in each aspect's `image_data.primary_color`; exporting it pre-tinted
would bake one aspect's hue into all 149.

**Rites need eight — four baked, four as recolourable masks.**

`rite_card.gd::set_rite_visuals()` picks one of four materials by **display
name** (Smith/Upgrade, Trash/Sever, Rest/Heal, everything else). That mapping is
data, not a field, so `fate_layout.RITE_BACKGROUND_BY_NAME` tracks that match
statement by hand.

But those four are only the **baseline**. A rite's `image_data` may override
`background_color`, `primary_color` and `secondary_color` — **21 of the 44 live
rites do** — and `reactant_card.gdshader` composes them as:

```glsl
col    = mix(primary_color, secondary_color, combinedPattern)
output = mix(background_color, col, pattern * pattern)
```

So a baked PNG is right only for a rite that overrides nothing. The **mask**
export renders each variant with background = red, primary = blue, secondary =
green, so each channel carries one term:

```
R = 1 - pattern²      G = pattern² · cp      B = pattern² · (1 - cp)
```

from which `pattern² = G + B` and `cp = G / (G + B)`. Python then composes with
whatever colours the rite actually carries. Feeding the material's own colours
back through reconstructs the baked export to **0.003 mean error** — the residue
being the shader's dither and its TIME terms.

Rites with no palette use the baked PNG directly, so they need no reconstruction.

### Rites animate too

`reactant_card.gdshader` modulates its pattern amplitudes from `TIME`
(`getModulatedAmplitude`, `noise_speed = 0.5` on the attribute material), so the
blobs breathe. The animated mask is a **30-frame WebP** at 15fps (806 KB),
recoloured per rite exactly as the still path is.

**Only the `attribute` variant is exported animated.** All 21 rites in the live
"Rites" deck resolve to it; the other three back **boons**
(Boon_Left/Center/Right), which are a different mechanic, and stay static.

**Ping-pong, not cross-fade.** The shader's noise is not periodic, so there is no
natural loop — and unlike the eigenfunction art there is no smooth field to blend
in: the pattern has crisp edges, so blending two frames would ghost. Playing the
sequence forward then backward loops exactly, and reads naturally because the
motion is amplitude modulation rather than travel. 30 source frames become a
58-frame, 3.9s loop at no extra vendored cost.

Output is ~1.9 MB — larger than a card's 700 KB because the *whole* card changes
each frame, so GIF's frame differencing has nothing to elide. Colour reduction
does not help (the palette is already 2–3 colours); only frame count does.

> **Exporting frames needs a warm-up.** The SubViewport does not begin redrawing
> until the engine has been running a couple of seconds. Captures taken before
> that are byte-identical, which looks exactly like a shader with no animation —
> the export tool waits 150 frames first for this reason.

### A rite's palette also tints its text

`rite_card.gd::set_rite_text_color()` overrides **both** the name and the rules
text — and the name's outline — with `text_color` if authored, else
`primary_color`. A rite with no palette keeps the scene's blue name and orange
text.

Verified against Godot: Amplification's name renders at exactly `#ffb01f`, its
`primary_color`; Etching's at `#8f2a14`; Sever and Echo, which author nothing,
stay at the scene's `#04b7ff`.

`text_color` exists so a row whose pattern colour is too dark to read can
override just the foreground — it must win over `primary_color`.

Re-export only when the aspect shader or the rite materials change. `sync_assets`
does **not** cover them — it has no Godot.

> **These exports are full-VIEWPORT captures, not raw textures**, and the
> difference matters. They already carry the card silhouette — rounded corners
> and all — at its final position (x 8–551, y 69–827 of the 560×897 viewport), so
> they are composited at the ORIGIN at native size.
>
> A card's background is the opposite: a raw texture file that has to be fitted
> into its node's box. Fitting the aspect/rite captures the same way stretches
> them to the node's 660×897 and pushes the rounded edges off-canvas, leaving
> **square-cornered cards**. `fate_layout.ASPECT_BACKGROUND_NODE` keeps the
> scene's box for reference; `ASPECT_BACKGROUND` is what to draw into. Pinned by
> `test_backgrounds_keep_the_card_silhouette`.

### Two nodes the scenes ship hidden

Both are `visible = false`, and drawing them produces a card the game never
shows:

- **`Type`** on both scenes ("Item" / "Event"). The rite's box sits at y 811–868,
  past the card's opaque extent — it would render *below* the card.
- **`Image` on rites.** A rite's visual IS its background pattern. The `image`
  column feeds the draft thumbnail, not the card face.

### Aspect colours are reversed

From `GlobalVars.get_eigenfunction_colors()` and `aspect_card.gd`:

- The **name label** takes `secondary_color`.
- The **art's accent zone** takes `primary_color`, and its base takes
  `secondary_color`.

So label and art key off opposite fields — the reverse of the card convention,
and the easiest thing here to get backwards since either way produces a
plausible-looking card. Pinned by a test.

## Naming: rite vs event

**"Rite" was the code's name for what the database called an "event."** The rename
landed 2026-08-26 in code and commands; the game's 0.9.5 client and the
migration `db/migrations/2026-09-14_rename_events_to_rites.sql` (plus
`2026-09-14_riteimages_bucket.sql`) finish it in the database. Those migrations
were applied by hand on 2026-09-14.

Not every Rite-typed row is a rite. The live rites are the **21 in the
"Rites" deck** (`usage_type = weighted`, `rite` before 2026-09-15), and they are exactly the 21 that carry a
palette. `Boon_Left/Center/Right` hold nine more of the same type — Augury, Echo,
Sever and the `Random *` set — which are **boons**, a different mechanic.
`/render` covers everything of that type, boons included, since the command
is for inspecting content.

| | Before the migration | After |
|---|---|---|
| Table | `events` | `rites` |
| `content_type` / `item_type` value | `event` | `rite` |

Nothing binds those names. `azoth_logic/rite_schema.py` probes which side the
database is on (cached 5 minutes, printed on each change), and anything that
names the table or type asks `rite_schema.current()` at call time.
Anything that reads rows or refs accepts both spellings. `rites.py` keeps only
`MODEL_NAME`; a test asserts it binds no `TABLE_NAME`, so a hard-coded table
cannot creep back.

## Retired

**Hero commands** (`/create_hero`, `/render_hero`, …) were unregistered
2026-08-26. `azoth_commands/heroes.py` still exists but its attacher is
deliberately not called from `__init__.py` — do **not** "fix" that the way you
would for a module left out by accident. Hero cards were also never ported to the
new renderer, so `/render_hero` would draw the wrong frame.

Two modules are kept as **archives**, both marked at the top of the file. Neither
is reachable at runtime; both record templates the game has replaced.

| File | Superseded by | Note |
|---|---|---|
| `azoth_logic/card_renderer.py` | `card_render.py` + `deck_render.py` | Its only importer is the retired `heroes.py`, which is itself never imported |
| `azoth_logic/fate_renderer.py` | `fate_render.py` | Nothing imports it. Was `ritual_renderer.py` before the 2026-08-26 rename |

Do not wire either back up. If hero cards are rendered again they should go
through `card_render.py` against `hero_card.tscn`.

## Caching

`azoth_logic/art_cache.py` holds two on-disk caches under `cache/` (gitignored;
deleting it is always safe). Art fetching is ~95% of every render's cost —
measured at 0.68s per item downloading versus 0.04s drawing.

| Cache | Keyed by | Why |
|---|---|---|
| **Art** | `(bucket, filename)`, with a 7-day TTL | Storage uploads are flat-named and **upserting**, so a filename's content changes when art is regenerated. The TTL bounds how long that goes unnoticed |
| **Renders** | A content hash: the item's rendered fields + the art bytes + `RENDERER_VERSION` + render params | Only **animated** results are cached. A still is 0.04s and not worth the bookkeeping; a GIF is 1.3–2.8s |

Measured effect: `/render` 1.77s → 0.00s on a repeat, `/render_deck` 1.35s →
0.38s.

**Art is dropped explicitly when it is re-uploaded.** `supabase_storage.upload_image`
writes a FLAT name with `x-upsert: true`, so `regenerate_image=True` puts new
bytes behind an unchanged filename — the one case a `(bucket, filename)` key
cannot see. `create_card` and `update_card` call `art_cache.forget_art()` at the
upload site; without it the 7-day `ART_TTL` is how long the old art keeps
showing.

> **The render key is a content hash on purpose.** The old renderer keyed on card
> *name*, so editing a card kept serving its previous image. Here, changing the
> text, the valence, the element, the art, or the renderer version all produce a
> different key. Bump `RENDERER_VERSION` whenever the renderer's output changes.

Both writes go through a temp file plus `os.replace`, so a crash mid-write cannot
leave a truncated file that later reads as valid. Every cache operation swallows
`OSError` — a cache is never worth failing a render over.

### Eviction

**Size-capped, on write, not on a timer.** Art 300 MB, renders 400 MB, evicting
oldest-first down to 80% of the cap so eviction runs on roughly every other write
rather than every one. The invariant is *never above the cap* — the cache
oscillates between the target and the cap by design.

The two caches grow completely differently, which is why only one of them
actually needs the policy:

| | Bounded? | Why |
|---|---|---|
| **Art** | **Yes, ~250 MB** | Keyed by `(bucket, filename)`, and the content pool is finite — at most one file per item. Measured at 579 KB per `.exr` across ~395 animatable items. Its cap is a backstop that should never fire |
| **Renders** | **No** | Keyed by a content *hash*, so every edit to an item orphans its previous render permanently, at ~1.96 MB a time. This cap is the real control |

**Why not a daily sweep.** Two reasons, both specific to this bot:

- It is **hand-started and not reliably always-on** ([DEPLOYMENT.md](DEPLOYMENT.md)),
  so a timer may not fire for weeks — exactly when growth has accumulated. Tying
  eviction to the thing that *causes* growth makes the cap an actual ceiling.
- Growth is **bursty, not time-proportional**. One `/bulk_apply` update plus a
  re-render sweep can add hundreds of megabytes in a minute; a sweep every 24h
  permits an arbitrarily large spike in between.

**Why LRU and not age.** A cache entry's value is not correlated with its age.
The card someone renders every day is the *most* valuable entry in the cache, and
a "delete anything older than a week" rule deletes it while keeping something
rendered once, six days ago, and never touched since.

> **`mtime` means two different things, and that is deliberate.**
>
> Renders are keyed by a content hash, so they can never go stale — which frees
> `mtime` to mean **last used**. `get_render` touches on a hit, because
> filesystem `atime` cannot be relied on (most systems mount `relatime` or
> `noatime`).
>
> `get_art` must **not** do the same. There `mtime` is the *fetch* time that
> `ART_TTL` measures, and touching it on a hit would mean art never expires —
> and since Storage uploads are flat-named and upserting, never expiring means
> never noticing the bytes changed. Both directions are pinned by tests.

`/cache status` shows both caches against their caps; `/cache clear` drops them
(authorized only, and `renders` alone is usually what you want — art is expensive
to re-download and bounded anyway).

## Assets

Vendored under `assets/card_art/` (~2 MB) so the bot runs standalone — the host
has no Godot and no game checkout.

```bash
python -m tools.sync_assets --azoth ../azoth
python -m tools.sync_assets --azoth ../azoth --dry-run   # report only
```

It copies the background, the font, the Bessel table and every symbol the
tokens reference, and generates two files from the game's source:
`assets/card_art/card_symbols.json` from `Utils.replace_dict` and
`border_blobs.json` from `card_border_blobs.gdshaderinc` (`weapon_text.json`
until 2026-11-12, when the game had dropped the words it held). A new symbol
token or a refitted border needs a sync, not a code change. A new numbered FAMILY (a recipe) or weapon token does need code:
`inline_icons.RECIPES`. The sync never deletes, so a symbol the game retires
stays vendored until removed by hand.

**It does not copy the aspect and rite backgrounds, and cannot.** They are shader
output, not files in the game repo — see [The backgrounds are
pre-rendered](#the-backgrounds-are-pre-rendered). What it *does* do is verify
they are present and exit non-zero when one is missing, naming the export command
rather than sending you round the loop again:

```
10 shader-exported background(s) present (not managed by this script)
```

`missing_asset_hint()` in `azoth_commands/helpers.py` applies the same split at
runtime: a missing symbol says "run sync_assets", a missing background says
"re-export from Godot".

## When the card template changes

**The sync script cannot detect layout changes.** It copies art. Everything else
is hand-maintained, and this is the second time the renderer has gone stale, so
here is the checklist:

1. **Re-run the sync.** New or renamed art and any new symbol tokens.
2. **Diff `card.tscn` against `card_layout.py`.** Every box there is
   `centre + offset` from the scene. Node moved, resized, font changed → update
   the constant.
3. **Check the render path in `base_card.gd`.** `configure_display()`,
   `apply_card_image()` and `_render_dynamic_text()` are where behaviour lives;
   `_push_badge_uniforms()` lays out the corner badges.
4. **Check the typesetter.** `typesetter.gd` and `inline_icons.gd` against
   `azoth_logic/typesetter.py` and `inline_icons.py` (constants by the same
   names), then regenerate `tests/fixtures/typeset_reference.json`
   ([Rules text](#rules-text)).
5. **Re-verify the measured constants above** if text or symbols look off. The
   method that produced them: render a card in Godot, render the same card here,
   and difference the two.
6. **Run the tests.** `pytest tests/test_card_render.py` fails on layout drift —
   but only where a constant is asserted on. There is no golden-file comparison
   against Godot in the suite (see [TESTING.md § Gaps](TESTING.md#gaps)), so a
   node that moves without changing a pinned constant will not be caught.

### Comparing against Godot

`tools/card_render_tool.gd` + `CardRenderTool.tscn` in the **azoth** repo render
cards through the game's own scene, which is what the constants above were
calibrated against:

```bash
godot --path . tools/CardRenderTool.tscn -- --in=cards.json --out=/tmp/ref
```

Needs a real display driver — `--headless` installs the dummy renderer, whose
`texture_2d_get()` returns null, so viewport captures come back empty. This is a
development aid only; the bot never calls it.

Launch it **windowed** (the `override.cfg` + `-- --windowed` recipe in the azoth
repo's `docs/DEVELOPMENT_PROCESS.md`; a plain launch goes fullscreen). Two
things it does not show: the corner badges (they are drawn by the card's
shader, outside the viewport it captures) and the card's rounded silhouette
(captured before the shader crops it). `--print` logs each text's chosen size
and breaks, which is what the typesetter fixture is made from. Aspects are
cloned for a run first, so their rolled conditions come out as icons.

## Known differences from the game

- **Rules text matches the game's size and breaks for 222 of 223 shipped
  texts** ([Rules text](#rules-text)). Glyph shaping still differs a little
  (PIL vs Godot's FreeType settings), so a line's ink can sit a pixel off.
- **Text that fits nowhere spills** at 32pt, as the game's does.
- **Rolled aspect conditions read as written** (`[Easy]: $20`): the game rolls
  them when a run starts; out of a run, the Codex shows the same tag.
- **The catalyst rainbow and the border's breathing are frozen** at one moment;
  in game both move.
- **Subtype-less cards render a blank line here, `Arcane` in-game.** That is a
  *game* bug: `card.tscn` ships `TypeLabel` with `text = "[center]Arcane"` and
  `base_card.gd` only overwrites it when `subtypes` is non-empty, so the scene
  placeholder leaks through on every subtype-less card (`Multmaxer`, `Five 5`,
  and others). Not reproduced.
