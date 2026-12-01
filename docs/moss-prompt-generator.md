# MOSS prompt generator

## Complete workflow

Drag `workflows/moss_sft_umi.json` into ComfyUI after restarting. It uses the
native MOSS loader support in this checkout and the following files:

- Diffusion: `mossImageINT8INT6_mossImageSFTINT8.safetensors`
- Encoder: `qwen3.5_9b_int8_convrot.safetensors`, from Comfy-Org/MOSS-Image,
  including its quantized language-model head for prompt generation.
- VAE: `moss_image_vae_fp32.safetensors`, from OpenMOSS-Team/MOSS-Image-SFT.

The Wildcard Processor rolls a draft caption from `wildcards/moss` and supplies
the canvas size. The generator polishes that draft, passes it through as-is, or
writes a comic layout. Its prompt goes straight to the positive encoder, Umi Save
Image and Preview as Text. It never passes through a second Wildcard Processor,
because the wildcard engine rewrites the braces, brackets and `|` characters in
comic layout JSON.

The workflow samples the full SFT model: 1008 × 1504 portrait, batch 1, Euler,
`sgm_uniform`, 28 steps, CFG 3, and Simple SLG skipping layer 22 on the
negative pass, about 26 s per image on a 16 GB card. The negative prompt is the
MOSS user guide's `nsfw, worst quality, bad anatomy, watermark, jpeg artifact`;
edit the Text (Multiline) node to change it. The native MOSS model supplies
shift 5 and timestep multiplier 1. Do not add generic ModelSamplingSD3: its
default multiplier is 1000 in this checkout.

In fixed-seed A/B tests the 8-step turbo LoRA at strength 1 lost the requested
medium (an impasto oil painting rendered as a glossy photo), posed candid
subjects toward the camera, and flattened action poses. 28 steps matched the
official 50. For speed, enable the bypassed turbo LoRA node, bypass SLG, and set
8 steps, CFG 1, Euler/`simple` (about 6 s). LoRA strength 0.5 with 16 steps,
CFG 2 and the negative prompt is a middle ground (about 16 s) that keeps more of
the medium. A latent hires pass on turbo output added sharpness but not
adherence. Turbo LoRA: https://civitai.red/models/3006599/moss-image-turbo-loras?modelVersionId=3411385

Use multiples of 16 and roughly 1–2 megapixels, the range the MOSS user guide
recommends. The INT8 encoder is approximately 9.75 GB on disk; its default
device setting allows ComfyUI's normal offloading. Use `--fp32-vae` if the
launch configuration otherwise forces a lower VAE precision.

Sources: [MOSS sampling defaults](https://huggingface.co/OpenMOSS-Team/MOSS-Image-SFT),
[user guide](https://github.com/OpenMOSS/MOSS-Image/blob/main/USERGUIDE.md),
[official ComfyUI workflow notes](https://github.com/OpenMOSS/MOSS-Image/blob/main/comfyui/README.md).

## Wildcard drafts

The recipes live in `wildcards/moss` as UMI YAML, so they can be edited in the
Wildcard Editor and nested without a restart. `wildcards/` is user data and is
not tracked in git.

| Text | Draws |
| --- | --- |
| `__moss/any__` | the existing art and photo libraries, curated genres, recipes and twists, plus new exploration and people recipes |
| `__moss/recipes__` | 46 hand-picked subject and medium pairings, such as liminal spaces on analog film |
| `__moss/twists__` | a twisted subject (a hybrid creature, an odd material, a snow globe, an era swap) in a random medium |
| `__moss/twist[hybrid]__` | twisted subjects for `$moss_subject`: `material`, `container`, `change`, `hybrid`, `mashup`, `era`, `job`, `scale` |
| `__moss/art__` | 381 art templates across the existing families plus surface relief, graphic processes and technical visuals |
| `__moss/photo__` | 127 photo templates including documentary series, detail studies and restoration comparisons |
| `__moss/painting_styles__` | 109 painting styles from old masters to digital, each with its own composition, light, palette and handling (below); the painting slot in `any` |
| `__moss/painting_fusion__` | a painting style carried into a medium it never used, such as Caravaggesque spray paint; not in `any` |
| `__moss/photo_genres__` | 106 photography genres, each with its own composition, light, lens, shutter, film or sensor and processing (below); the photography slot in `any` |
| `__moss/photography__`, `__moss/painting__`, `__moss/anime__`, `__moss/craft__` | the curated genres, each with genre-matched light, framing and camera pools |
| `__moss/concept__` | concept and surreal genres; not in `any` |
| `__moss/art[games]__`, `__moss/photo[devices]__` | one family, by tag |
| `__moss/photography[candid_snapshot]__` | one curated genre, by tag |
| `__moss/subjects__` | 1,106 subject entries in 37 categories, many built from nested pools |
| `__moss/explore__` | 37 additional scene types, including specialist character and fashion presets |
| `__moss/explore[explore]__` | 27 general exploration types that accept `$moss_subject` |
| `__moss/explore_recipes__` | eight new combinations of subjects and media |
| `__moss/people_recipes__` | eight people-oriented combinations, also included in `any_people` |

Subject categories include people, portraits, animals, pets, architecture,
interiors, urban, landscapes, weather, space, underwater, micro, plants, still
life, food, vehicles, fantasy, Lovecraftian, horror, sci-fi, conceptual,
history, festivals, sport, performance, cozy, abstract, absurd and liminal. Each is tagged with
scopes (`earthly`, `everyday`, `small`, `figure`, `wide`, `space`,
`imaginative`), and every medium draws from a scope that suits it: CCTV and
webcam frames use `everyday`, microscopy uses `small`, astrophotography uses
`space`. People combine about 100 ethnicities with age, gender, outfit and
activity, so they rarely repeat.

To fix the subject, set `$moss_subject` before the draft:

```text
$moss_subject={__moss/subjects[lovecraftian]__} __moss/art__
$moss_subject={a red fox in a frosted meadow} __moss/photo__
$moss_subject={__moss/characters[naruto]__} __moss/any_people__
```

`__moss/any_people__` keeps only genres, mediums and photo types that suit a
person or character. `scripts/build_moss_characters.py` builds
`moss/characters.yaml` and `moss/characters_styled.yaml` from
`wildcards/AllCharacters.txt`: name, series and look as prose, an adult age, and
an action. The styled file adds the series' art style. Filter by series slug or
danbooru fame tier: `__moss/characters[genshin_impact]__`,
`__moss/characters[famous]__`. Rerun the script after editing AllCharacters.
Naming the series' style can make MOSS add a show logo.

Each template ends with an aspect ratio from `moss/pools/aspect.yaml`, all
near 1.5 MP: film stills 2.39:1, panoramas 2:1, background art 16:9, portraits
4:5, Polaroids and product shots square, scrolls 1:2, and mixed portrait,
landscape and square for most art. The UMI node outputs that size to the
generator and the latent, and the last `@@width=…,height=…@@` in the prompt
wins, so append `@@width=1008,height=1504@@` to the UMI text to force one size.

Put `$moss_size=1mp` on its own line before the draft for sizes near 1 MP. An
unbraced assignment runs to the end of its line, so it cannot share a line with
the draft. `workflows/krea2_moss_drafts.json` uses this to render the drafts
with Krea 2 Turbo, without an LLM or LoRAs.

Templates add medium-matched LoRA tags from `moss/pools/loras.yaml`. The local
catalog covers 70 style adapters and 12 subject/effect adapters in 46 automatic
pools, plus six utilities for explicit selection. These counts describe LoRA
files, not the generator's medium coverage: all existing 357 art templates,
119 photo templates, 61 curated genre templates and 46 recipes are retained.
The latest additions bring art to 381 and photo to 127 templates.
The adapters cover photography and camera types,
anime, painterly anime, manga, fantasy painting, cartoons, pixel art, pencil
drawing, CGI and liminal interiors. `__moss/anime[anime_realism]__` and
`__moss/anime[watercolour_anime]__` provide matching drafts for those styles;
the photo device library also includes Hi8 camcorder stills. Each automatic
pool holds one blank `{ }` entry per LoRA, so about half its drafts have none.
Trigger words appear only with the chosen LoRA. The model passes through UMI
so the LoRA applies; the tag is removed before polishing, which preserves the
trigger words. `$moss_size=1mp` suppresses both generated tags and triggers for
the Krea 2 workflow.

To choose a style explicitly, disable automatic routing on its own line and
append a named selector to a matching draft:

```text
$moss_lora=off
__moss/anime[anime_key_visual]__ __moss/loras[umi_akabur]__
```

The four UMI selector aliases are `umi_akabur`, `umi_angelarium`, `umi_siserg`
and `umi_eiichiroyoda`. Their installed files record the actual training
triggers as `Akabur`, `Angelarium`, `umi_siserg` and `EiichiroYoda`, respectively;
the selectors insert those exact values. Other selectors include `[wlop]`,
`[reverse1999]`, `[1041uuu]`, `[pencil]`, `[nokia]` and `[mtg]`. The generated
`moss/loras.yaml` lists the style selectors. Without an explicit selector,
`$moss_lora=off` simply disables automatic LoRAs.

Subject and effect adapters have their own selector file,
`__moss/lora_subjects[albedo]__`, with corresponding composed drafts such as
`__moss/explore[albedo]__`, `[renamon]`, `[malfoid]`, `[team_rocket]`,
`[two_tone_hair]`, `[redhead_portrait]`, `[gyaru_fashion]`, `[curvy_fashion]`, `[petite_fashion]`
and `[lettering]`. These ten presets fix their own subject; use a general
exploration type when supplying `$moss_subject`. General types include
`[social_feed]`, `[video_call]`, `[online_meeting]`, `[chat_photo]`,
`[crystal_art]`, `[worldbuilding]`, `[cutaway]`, `[miniature]`,
`[paper_theatre]` and `[fantasy_card]`. `any` includes general exploration;
`any_people` includes people recipes that preserve a supplied subject.

Utilities are explicit: `__moss/lora_utilities[sharp_details]__`,
`[background_detail]`, `[destripe]`, `[natural_proportions]`, `[turbo_sft]` and `[turbo_dmd2]`.
They never enter random style rolls. Turbo selection only loads the adapter;
set the compatible step count, CFG and sampler separately as described above.
All generated selectors, including utilities, are suppressed in 1 MP mode.

Photo drafts use narrower subject pools for architecture, food, wildlife,
microscopy, astronomy and road cameras, with added tonal descriptions appropriate
to colour or monochrome processes. Generic palettes are skipped when a subject
already names its colours; medium-specific monochrome palettes remain intact.
Framing pools have more choices, and several generic light phrases now describe
illumination without adding windows or landscapes.

The additional art treatments include ceramic sgraffito, copper relief,
wood marquetry, blind embossing, e-ink, point clouds and wireframes.
Use `__moss/art[additions]__` or `__moss/photo[additions]__` to sample the new
entries directly; they also roll through the existing art, photo and any routes.
New exploration selectors include `[field_guide]`, `[habitat_section]`,
`[invention_sheet]`, `[environment_keys]`, `[seasonal_triptych]`,
`[architectural_axonometric]`, `[object_inventory]` and `[quiet_story]`.
The 96 added subjects cover repair workshops, working infrastructure,
field science, small mechanisms, intertidal worlds, community scenes,
speculative ecology and impossible archives. Their scope tags keep the last
two categories out of ordinary earthly photo rolls. For example:

```text
$moss_subject={__moss/subjects[small_mechanisms]__} __moss/explore[invention_sheet]__
__moss/art[surface_relief]__
__moss/explore[quiet_story]__
```

After fetching metadata in the LoRA browser, back up `wildcards/moss`, then run
these from C-UMI to rebuild the additions, exploration, subject flags,
colour/light gates and routing. `build_additions.py` owns only its named new
entries in art, photo and subjects; edit that source to retain changes on rebuild.

```powershell
..\..\..\python_embeded\python.exe wildcards\moss\tools\build_additions.py .
..\..\..\python_embeded\python.exe wildcards\moss\tools\build_exploration.py .
..\..\..\python_embeded\python.exe wildcards\moss\tools\improve_drafts.py .
..\..\..\python_embeded\python.exe wildcards\moss\tools\patch_aspect_lora.py .
```

The catalog reads local browser
sidecars/cache and embedded training metadata; verified sample-prompt keywords
fill selected gaps. Sample captions inform the medium assignments but are not
copied into drafts. Edit `wildcards/moss/tools/lora_catalog.py` to add a style
or adjust its media and strength, and `patch_aspect_lora.py` to attach pools to
templates. These tools and the library are untracked local data. Generated
`wildcards/moss/tools/lora_report.json` records the selected triggers, their
sources, and files kept for manual selection or omitted for missing/incompatible
models. The report accounts for all 109 local files: 88 are selectable, and 21
are omitted with individual reasons. Omitted files include a byte-identical
webcam duplicate, two ZImage adapters, a full checkpoint, an adapter requiring
a control workflow, one undocumented style, and 15 dedicated sexual-content
or anatomy adapters. Selection and prompt checks do not establish image quality.

Keep parentheses, brackets, braces and `|` out of wildcard text: the engine or
the text encoder reads them as syntax.

### Painting styles

`scripts/build_moss_painting.py` builds `painting_styles.yaml`,
`painting_fusion.yaml` and `pools/painting_styles.yaml` from
`moss_painting_library.json`, and points the painting line of `any` and
`any_people` at the new file. Rerun it after editing the library; it reads the
light and colour patterns from the installed gate pools.

Each style owns its media, subjects, aspect, composition, light, palette,
handling and, for some, an aged surface, so a Baroque draft does not roll a
pastel palette. Composition places the subject instead of adding objects, so
any `$moss_subject` fits. The light and palette gates work as in the other
libraries. Filter by group, style, medium or both:

| Groups | Styles |
| --- | --- |
| `old_masters` (21) | Early Netherlandish, Leonardesque, Venetian, Caravaggesque, Dutch Golden Age portrait, interior, still life and landscape, Rococo, veduta, Boschian, Arcimboldesque |
| `nineteenth_century` (22) | Romantic, Turneresque, Hudson River School, Pre-Raphaelite, Realist, Impressionist, Post-Impressionist, Pointillist, Symbolist, Golden Age storybook |
| `modern` (25) | Art Nouveau, Vienna Secession, Fauvist, Expressionist, Cubist, Futurist, Art Deco, Surrealist, Mexican muralist, Hopper-style realism, pulp covers, Pop Art |
| `contemporary` (10) | photorealist, hyperrealist, brushy figurative, pop surrealist, street mural, plein-air, palette-knife |
| `world` (13) | gongbi, shan shui, sumi-e, Nihonga, Rinpa, Persian, Mughal and Pahari miniature, Byzantine icon, Palekh, retablo, minhwa |
| `out_there` (16) | visionary, fantastic realist, space art, blacklight, trompe-l'oeil, outsider, glitch, maximalist, plus Bosch, Arcimboldo, Goya, Surrealism and others |
| `digital_art` (9) | environment concept art, matte painting, book covers, card art, speed painting, splash art, 1980s airbrush |

```text
__moss/painting_styles[old_masters]__
__moss/painting_styles[impressionist AND pastel]__
$moss_subject={a red fox in a frosted meadow} __moss/painting_styles[caravaggesque]__
__moss/painting_fusion[spray]__
```

Styles whose masters worked before about 1950 add one sentence such as
`In the manner of Caravaggio.`; contemporary styles are described by traits
only. Put `$moss_artists=off` on its own line before the draft to drop the
names, for example to compare name and trait-only renders at a fixed seed.
Concept art, book covers and card art use the `fantasy_paint` LoRA pool.

### Anime and manga styles

`scripts/build_moss_anime.py` builds `anime_styles.yaml` and
`pools/anime_styles.yaml` from `moss_anime_library.json` the same way, and
points the anime line of `any` and `any_people` at the new file. Each of the 75
styles owns composition, light, palette, linework, shading and surface, and
composition only places the subject, so catalog characters keep their identity.
70 styles add one sentence such as `In the manner of Satoshi Kon.`, naming
mangaka, directors, studios or illustrators; `$moss_artists=off` drops it as
for paintings. Most styles also route to a style LoRA pool (`anime`,
`anime_illustration`, `anime_paint`, `manga`, `watercolour_anime`, `chibi`,
`anime_realism`).

| Groups | Styles |
| --- | --- |
| `retro_cel` (7) | 1970s, 1980s and 1990s cel, 1980s OVA, 1990s cyberpunk, city pop, 1990s shoujo |
| `digital_tv` (4) | modern TV anime, slice of life, shonen action, impact frame |
| `theatrical` (4) | hand-drawn feature, luminous film still, realist feature, background painting |
| `key_visual` (4) | light novel, gacha splash art, key visual, visual-novel CG |
| `manga_mono` (7) | black-and-white shonen, 1960s, pen-hatched seinen, horror, brush-ink, gekiga, shoujo |
| `seinen` (4), `shoujo` (4) | the seinen and shoujo styles above plus colour seinen, colour shoujo and josei |
| `super_deformed` (2) | chibi, chibi sticker |
| `fan_art` (8) | pencil sketch, painterly, thick paint, alcohol marker, flat colour, lineless, watercolour, semi-realistic |
| `webtoon` (3) | full colour, romance fantasy, action |
| `mangaka` (33) | one style per artist, filtered by slug such as `tite_kubo`: Yusuke Murata, ONE, Tite Kubo, Masashi Kishimoto, Eiichiro Oda, Akira Toriyama, Hirohiko Araki, Yoshihiro Togashi, Takeshi Obata, Hiromu Arakawa, Kohei Horikoshi, Gege Akutami, Tatsuki Fujimoto, Hajime Isayama, Naoki Urasawa, Inio Asano, Taiyo Matsumoto, Katsuhiro Otomo, Kaoru Mori, Rumiko Takahashi, Shigeru Mizuki, Kengo Hanazawa, Sui Ishida, Makoto Yukimura, Posuka Demizu, Boichi, Yasuhiro Nightow, Go Nagai, Mitsuru Adachi, Ryoichi Ikegami, Q Hayashida, Atsushi Ohkubo, Tetsuya Chiba |

```text
__moss/anime_styles[manga_mono]__
__moss/anime_styles[yusuke_murata]__
$moss_subject={__moss/catalog_characters__} __moss/anime_styles[people]__
$moss_subject={__moss/catalog_characters__} __moss/anime_styles[nineties_cel]__
```

Polishing an anime draft adds anime guidance: line weight, cel or painted
shading, screentone for black-and-white manga, one illustration rather than a
comic page, no camera words, and character identity and LoRA trigger words kept.

### Photography genres

`scripts/build_moss_photo.py` builds `photo_genres.yaml` and
`pools/photo_genres.yaml` from `moss_photo_library.json`, and points the
photography line of `any` and `any_people` at the new file; `__moss/photography__`
still works directly. Each genre owns its subjects (subject tags or the curated
photo subject pools), aspect, composition, light, optics, shutter, capture and
processing, chosen to agree: macro never gets a 14mm lens, an f/11 landscape
never claims shallow focus. Composition only places the subject, and the light
and processing gates work as above. Genres route to the photo LoRA pools that
fit, such as `candid`, `portrait_realism`, `surveillance` or `atmospheric`.

| Groups | Genres |
| --- | --- |
| `landscape` (8) | grand, intimate, long-exposure seascape, storm, black-and-white, woodland, Rückenfigur, edgelands |
| `astro` (7) | Milky Way, deep sky, star trails, lunar, hydrogen-alpha solar, aurora, telephoto moonrise |
| `portrait` (11) | studio, environmental, natural light, low key, beauty, boudoir, wet plate, fashion editorial, Rückenfigur, performative self-portrait, Brenizer method |
| `street` (6) | street, candid, voyeuristic telephoto, night street, nocturnal, covert surveillance |
| `documentary` (11) | reportage, aftermath, forensic, event, concert, sports, motorsport, aerial and industrial archaeology, urban exploration, trace documentary |
| `nature` (9) | wildlife, birds, macro, extreme macro, focus stacked, botanical, underwater, pets, trail camera |
| `built` (7), `commercial` (4) | architecture, interiors, blue-hour cityscape, aerial, ghost signs, aerial and industrial archaeology; food, product, still life, cross-polarised |
| `vernacular` (9) | CCTV, webcam, smartphone, camcorder, dashcam, vintage snapshot, point-and-shoot flash, candid, trail camera |
| `conceptual` (18) | tableau, deadpan, covert surveillance, appropriation, performative self-portrait, constructed reality, New Topographics, typology, psychogeographic drift, edgelands, ghost signs, liminal, uncanny, nocturnal, aftermath, urban exploration, trace documentary, rephotography |
| `process` (24) | infrared, UV fluorescence, time slice, intentional camera movement, slit scan, solargraphy, photogram, lumen print, chemigram, anthotype, chlorophyll print, mordançage, Sabattier effect, scanography, camera obscura room, pinhole, stereoscopic, ten-stop long exposure, high speed, double exposure, tilt-shift miniature, light painting, wet plate, focus stacking |
| `science` (8) | schlieren, Kirlian, cross-polarised, polarised-light and dark-field photomicrographs, multispectral, chronophotography, stroboscopic |
```text
__moss/photo_genres[astro]__
$moss_subject={a granite sea stack} __moss/photo_genres[seascape]__
$moss_subject={__moss/catalog_characters__} __moss/photo_genres[people]__
```

Polishing any photo draft adds photo guidance: keep the camera, lens, film and
device, describe their visible effects such as depth of field, grain, motion
blur and flare, light by direction, hardness and colour temperature, and list
painting, illustration, CGI and plastic skin in the negative prompt.

### Video-game styles

`scripts/build_moss_game.py` builds `game_styles.yaml` and
`pools/game_styles.yaml` from `moss_game_library.json`, and adds one
`__moss/game_styles__` line to `any` and `__moss/game_styles[people]__` to
`any_people`; the `games` art family and the `game` catalog styles still roll as
before. Each of the 67 styles owns composition, light, palette, rendering and a
finish layer such as CRT scanlines, LCD ghosting, affine texture warping or
print grain, and composition only places the subject. Every opener says
`video-game` and says whether the draft is a screenshot or cutscene frame (a
flat in-engine image) or an illustration (key art, box art, concept art, a
visual-novel CG). No style adds HUD, logos or text. Each style adds one
`In the manner of ...` sentence naming a game, studio or artist;
`$moss_artists=off` drops it. Styles route to the `pixel`, `botw`, `cgi`,
`cartoon`, `fantasy_paint`, `matte_3d` and `anime_illustration` LoRA pools where
they fit.

| Groups | Styles |
| --- | --- |
| `pixel` (18) | 8-bit and 16-bit console, Mega Drive, arcade fighter, beat-em-up, JRPG town and battle, Metroidvania, isometric tactics, VGA and EGA adventure, modern pixel art, HD-2D, top-down roguelike, Game Boy, Game Boy Advance, 1980s box art and arcade flyers |
| `handheld` (3) | monochrome Game Boy, Game Boy Advance, Nintendo DS 3D |
| `early_3d` (10) | PS1 low-poly, fixed-camera survival horror, N64, Dreamcast, PS2, fog-bound horror, software-rendered PC, late-1990s CGI cutscene, PS1-style indie horror, Nintendo DS 3D |
| `stylised_3d` (14) | cel-shaded, painterly open world, comic-inked, anime toon 3D, hand-painted textures, hero shooter, voxel, flat low-poly, isometric puzzle, cozy life sim, toy platformer, sumi-e ink wash, papercraft, HD-2D |
| `modern_3d` (7) | photoreal AAA, photo mode, dark-fantasy action RPG, neon open world, in-engine cinematic, over-the-shoulder, late-2000s HD era |
| `hand_drawn` (9) | hand-drawn platformer, luminous painterly 2D, rubber-hose cartoon, Flash vector, silhouette, painted isometric action RPG, isometric CRPG, oil-painted RPG, painted point-and-click |
| `adventure` (4) | VGA and EGA adventure, painted point-and-click, visual-novel CG |
| `marketing` (11) | key art, 1980s box art, JRPG concept art, character render, MOBA splash art, loading-screen art, environment concept art, ink-brush character concept, arcade flyer, fighting-game select portrait, graphic JRPG key art |

```text
__moss/game_styles[early_3d]__
__moss/game_styles[ps1_lowpoly]__
$moss_subject={__moss/catalog_characters__} __moss/game_styles[people]__
```

Any draft whose opening medium phrase says `video-game` polishes with game
guidance: name the rendering technology and its era-correct resolution and
artefacts, keep screenshots flat with no screen, hands or camera words (photo
mode excepted), frame illustrations as artwork, and add no HUD, logo or text.

### Actresses, Harry Potter and wardrobes

`scripts/build_moss_people.py` builds these editable YAML files from
`moss_people_library.json`. They are installed locally under `wildcards/moss`.
Rerunning the script replaces only its 18 generated files; save any direct YAML
edits in the source library if you want to preserve them across a rebuild.

| Subject wildcard | Contents |
| --- | --- |
| `__moss/actresses__` | 243 adult actresses, each with a regular fashion outfit |
| `__moss/actress_names__` | The same names, without an outfit |
| `__moss/harry_potter__` | 37 female characters, including Draco Malfoid, with matching house or school clothes |
| `__moss/harry_potter_names__` | Character descriptions without an outfit |
| `__moss/anime_adults__` | 24 curated adult anime women with outfits suited to their setting |
| `__moss/anime_adults_normal__` | The same characters in ordinary fashion |
| `__moss/anime_adults_spicy__`, `__moss/anime_adults_lingerie__` | The same adult fictional characters in clubwear or lingerie |
| `__moss/original_women__`, `__moss/original_women_spicy__`, `__moss/original_women_lingerie__` | Original adult fictional women; normal and lingerie also have four house-themed witch presets |

Filter subjects by name slug, for example `[emma_watson]`, `[yor_forger]`,
`[hermione_granger]` or `[malfoid]`. Harry Potter also supports house,
`[students]`, `[grownups]` and `[beauxbatons]` filters. Malfoid is explicitly a
fan-created female Draco, with platinum-blonde hair and Slytherin styling;
the trend does not have one fixed character design.

Regular wardrobes have 152 complete outfits in 22 categories. Use
`__moss/clothing__` for any or filter it, for example `[casual]`, `[formal]`,
`[office]`, `[athleisure]`, `[sleepwear]`, `[gothic]`, `[period]` or `[cultural]`.
`__moss/clothing_anime__` has 92 outfits across 12 settings; filters include
`[naruto]`, `[one_piece]`, `[bleach]`, `[spy_x_family]`, `[military]`,
`[cyberpunk]` and `[fantasy]`. Its templates suggest appropriate outfits rather
than guarantee an exact canonical costume. For the full general character
library, explicitly select a matching setting when adding clothes.

`__moss/clothing_house__` has 120 outfits across robes, casual, formal, sport
and school clothes, with house filters such as `[slytherin]`. Colours and
emblems stay paired; Ravenclaw uses the books' blue and bronze. Beauxbatons
has its own blue wardrobe, while characters whose Hogwarts house is unconfirmed
use neutral wizarding fashion rather than an invented affiliation.

Lingerie and spicy wardrobe files are separate, opt-in pools for adult fictional
subjects. Actress and Harry Potter presets always draw regular clothes;
student characters, including Malfoid, do not use the adult pools. The curated
adult anime roster is separate from the general character library, which has
no reliable age classification. House-themed lingerie is available through
`__moss/original_women_lingerie[slytherin]__` and the other three houses.

Paste one complete line into the workflow's Wildcard Processor and choose
**polish wildcard draft**, or **wildcard draft as-is** to skip the LLM:

```text
$moss_subject={__moss/actresses__} __moss/photography[environmental_portrait]__
$moss_subject={__moss/actress_names[emma_watson]__ wearing __moss/clothing[office]__} __moss/photography[studio_portrait]__
$moss_subject={__moss/harry_potter[malfoid]__} __moss/any_people__
$moss_subject={__moss/anime_adults__} __moss/anime[people]__
$moss_subject={__moss/anime_adults_lingerie[yor_forger]__} __moss/anime[people]__
$moss_subject={__moss/original_women_lingerie[slytherin]__} __moss/photography[studio_portrait]__
```

Each subject fixes identity and clothing; the surrounding draft supplies the
setting, action and presentation. Put a specific pose or location in
`instructions` when polishing. Name recognition and likeness depend on MOSS;
these lists do not install identity LoRAs.

Sources: [Malfoid fan-character trend](https://knowyourmeme.com/memes/malfoid-female-draco-malfoy),
[official adult Hogwarts house list](https://www.harrypotter.com/features/the-hogwarts-house-of-every-grown-up-in-harry-potter).

`direction` on the generator chooses what happens to the draft:

- **polish wildcard draft** has the LLM rewrite the draft as one coherent
  caption. It keeps the medium, subject and every choice, resolves clashing
  choices, and turns terse items into visible detail. About 7 s per caption.
  A subject or character named in `instructions` replaces the draft's subject,
  for example `The main subject is Hinata Hyuga from Naruto.`
- **wildcard draft as-is** passes the draft through with no LLM call. Drafts
  read as terse sentence lists and can contain small clashes (dusk with even
  daylight), but photo genres render well this way. Painted, printed and craft
  media benefit most from polishing.
- **comics: …** ignores the draft and writes a panel layout (below).

## Design layouts and the full character catalog

Restart ComfyUI after the Python update. The existing generator's `direction`
menu now includes `layout: any`, `layout: character sheet`, `layout: trading card`,
`layout: field guide`, `layout: poster`, `layout: two subjects` and
`layout: object inventory`. These produce native MOSS layout JSON with fixed,
non-overlapping regions fitted to the connected latent dimensions. Qwen writes
the content; Python owns the boxes and validates the returned region count and
types. Boxes guide generation rather than guaranteeing exact placement.
Unused text fields may be omitted from non-text regions. A malformed layout
response gets one automatic correction attempt with the same region plan;
persisting errors identify the affected region and field.

Load `workflows/moss_layouts_umi.json` for a ready-to-roll example. Its blank
Wildcard Processor text lets each layout select a compatible seeded subject
from 18 starting briefs. Enter a subject or wildcard there to supply your own.
The generator uses 2,048 output tokens for the region descriptions. Keep its
width/height connected to the same source as the latent, and send the generated
JSON directly to the positive text encoder. Do not pass it through wildcard
processing or the ordinary caption polisher. Existing comic and caption modes
retain their defaults. No additional node installation is needed.

Poster and card text regions can generate a short title. Put exact wording in
`instructions` to control it, or request no text to omit those regions. Text
strings retain their line breaks and punctuation. Design layouts do not add
comic speech balloons or panel borders.

The [MOSS Character & Style Catalog v0.1.0](https://github.com/ukr8b3g-cmyk/MOSS-Image-Character-Catalog/releases/tag/v0.1.0)
has been imported locally as **33,937 character entries across 3,956 series**.
These include variants and tests: there are 33,935 distinct name/series pairs,
not 33,937 verified unique identities. The source collection is not quality
filtered. The import retains names and selected appearance traits, adds ordinary
clothing for human subjects, and omits body-size and erotic appearance tags.
It does not replace `moss/characters` or add the full collection to default rolls.

| Selector | Purpose |
| --- | --- |
| `__moss/catalog_characters__` | Any entry in the full catalog |
| `__moss/catalog_characters[name_pikachu]__` | Character-name filter |
| `__moss/catalog_characters[series_pokemon]__` | Series filter |
| `__moss/catalog_character_art__` | Full-catalog subject in a curated style |
| `__moss/catalog_styles__` | One of 24 curated, scene-independent style treatments |
| `__moss/catalog_styles[beardsley]__` | A specific treatment |

`wildcards/moss/tools/character_catalog.csv` lists every entry's name, series,
exact ID selector and imported subject. Use the ID selector to distinguish
variants. The text wildcard format keeps the large list out of YAML startup
parsing. The metadata was extracted from the release ZIP with CRC verification;
images and the external catalog application were not installed.

Load `workflows/moss_catalog_characters_umi.json` to roll the full list, or use:

```text
$moss_subject={__moss/catalog_characters[series_pokemon]__} __moss/catalog_styles[character_art]__
```

The 24 curated styles include graphic animation, physical puppets and figures,
regional painting traditions and selected artist treatments. Their descriptions
remove the source catalog's fixed flower-workshop scene. They are available in
`any` and compatible `any_people` rolls. This is prompt curation, not a claim
that all source images or artist likenesses were visually validated. Existing
media and LoRA routing remain available; these presets add no adapters.

The compact local source includes all 221 original style descriptions and the
full character metadata. Rebuild the import offline with:

```powershell
..\..\..\python_embeded\python.exe scripts\import_moss_catalog.py wildcards\moss\tools\catalog_source.json
..\..\..\python_embeded\python.exe scripts\build_moss_catalog_workflows.py
```

The importer owns `catalog_characters.txt`, `catalog_styles.yaml`,
`catalog_character_art.txt`, the CSV and report under `moss/tools`. It appends
its selector once to each existing roll file and preserves other entries.
The new workflows copy the local `moss_sft_umi.json` graph and retain its model,
sampler, guidance and save connections.

## Comics

Comic genres compile to MOSS's layout prompt (`canvas: "multi_panel"`). Python
chooses a panel template that fits the canvas orientation, places panels with
margins and gutters, mirrors them for right-to-left manga, and positions a
speech balloon in each panel's reading-start corner. Premise, lead character,
setting, tone and inking come from the comics recipe in
`moss_prompt_library.json`. The LLM writes only a page summary that fixes every
character's look, one caption per panel, and optional dialogue of up to eight
words. The result is JSON with `yxyx` boxes in pixels relative to the canvas
centre, as the MOSS layout format requires.

The `subject` input replaces the premise, so clear the Wildcard Processor text
or type a premise there when switching to comics. Comics need the generator's
width and height connected, and those must be the latent size. The MOSS user
guide marks layout input as experimental. A wrong panel count or malformed
panel raises an error; try another seed. Comic references rotate three built-in
examples per attempt; grounded runs only use grounded examples.

## Standalone node

Restart ComfyUI and add **Umi MOSS Prompt Generator** under **UmiAI/prompt**.
Connect the CLIP output of your MOSS text encoder loader to this node and to
your text encoding node, connect a Wildcard Processor's text to `subject`, and
connect `prompt` to that encoder's text input.
Connect width and height from the same source as the latent. The generator
returns text, not conditioning.

This uses the loaded Qwen 3.5 encoder's `tokenize`, `generate`, and `decode`
methods through ComfyUI's model management. It does not load another LLM or
call a remote service. A ComfyUI build with generative MOSS/Qwen 3.5 support
and an encoder checkpoint with its language-model output head is required.

Sampling follows Qwen 3.5's non-thinking recommendation: top-k 20, top-p 0.8,
repetition penalty 1.0, presence penalty 1.5 (0.5 for comics, which repeat
character descriptions across panels on purpose). `temperature` defaults to
0.7. Variety comes from the wildcard roll and comic recipe, so raising
temperature mostly makes captions less coherent. `surrealism` applies to
comics; polished drafts keep whatever the draft states.

- `negative_mode=empty` follows the MOSS model card. **scene-specific** writes
  exclusions for the negative encoder; they only matter with CFG above 1.
- With `reference_mode` on the rotating library, polishing also gets two
  example captions from ten per family, matched to the draft's medium (photo, anime, painting or art), to show
  the level of detail. In tests it occasionally reused a phrase when the draft's
  genre matched an example; set `custom only` to turn the examples off.
- A draft whose opening medium names a painting, fresco, icon, watercolour,
  gouache, tempera, encaustic, mural or oil also gets painting guidance in
  polish and scene directions. The caption keeps the style and artist names,
  spends about a third on the paint itself and ends on the surface, without
  camera words. Its scene-specific negative lists photographic and 3D looks,
  except for photorealist, hyperrealist and digital styles.
- A draft whose opening medium names anime, manga, cel, light-novel or webtoon
  gets the anime guidance described under Anime and manga styles; anime
  drafts take this guidance before the painting check.
- If output is truncated or malformed, increase `max_tokens` or change seed.
  Invalid output raises an error rather than sending JSON fragments to MOSS.

## MossYume

[MossYume](https://civitai.red/models/3050125/mossyume) is a fine-tune of
MOSS-Image trained on danbooru tags followed by a prose caption. Load
`workflows/moss_yume_umi.json`, or set the generator's `model` to `MossYume` in
an existing graph. The workflow uses `MossYume_v01_int8_convrot.safetensors`,
er_sde/`simple`, 30 steps, CFG 4, with SLG bypassed, which is the model author's
recipe.

In this mode polish and scene directions return `@artist, tags. prose`:

- The LLM also writes 10 to 25 danbooru tags. Tags missing from
  `autocomplete-tags/danbooru_2025-12-07_pt20-ia-dd.csv` are dropped,
  parentheses are escaped, and only the largest `1girl`/`2girls` count is kept.
- An `@artist` in the draft, for example from `__artists/danbooru[artist]__`,
  moves to the front. The prose then becomes two or three sentences about who
  is shown and what they do. Line, shading, palette, light and atmosphere are
  left out, and `length` maps to 15-25, 25-40 and 45-70 words. A medium the
  draft states, such as monochrome or sketch, goes into the tags.
- Without an `@artist` the caption is written as for MOSS, with the tags in
  front. "In the manner of" lines stay in the prose.
- `quality_tags`: `auto` adds `masterpiece, best quality, absurdres.` only when
  there is no `@artist`; `on` and `off` force it.

Why: in fixed-seed tests an artist's look survived tags and a short scene
description, and was replaced by a generic polished style when the prose
described line work, palette or lighting, when it ran long, or when quality
tags were added. A busy outdoor scene can still outweigh the artist. The LLM
occasionally adds a detail the draft did not state; reroll the generator seed.

Put `$moss_lora=off` on its own line before the draft: the automatic style
LoRAs were trained on MOSS SFT. Comics, layouts and as-is ignore `model`.

## Weighted exploration

Load `workflows/moss_weighted_umi.json` after restarting ComfyUI. This uses the
existing MOSS graph, model settings and wildcard library with `__moss/any__`.
Both direction and surrealism are set to `random (weighted)`. Their optional
weight fields accept JSON mappings; blank uses defaults, zero disables an
option, and omitted options are excluded. Weights are relative and need not
sum to 100. A fixed seed repeats the choices, logged in the ComfyUI console.

Default direction weights: polish 30; candid moment, action, environmental
story, cinematic wide shot, intimate detail and visual metaphor 8 each;
layouts 14; comics 8. Surrealism weights: grounded 55, subtle uncanny 25,
surreal 15, dream logic 5. Specific layout and comic direction names may also
be used as weight keys. Comics and layouts require connected width/height.

Scene directions may restage the draft while retaining medium, character
identity and triggers. They apply surrealism and request anatomy-appropriate
actions. Polish and as-is preserve the draft's reality and do not apply
surrealism. These prompting rules are not a verified character classifier.

The weighted workflow connects the generator's `negative_prompt` output to
the negative encoder and saved metadata, with `scene-specific` selected.
`empty` intentionally returns an empty string; as-is also returns empty
because it bypasses the LLM. Older example workflows retain their static
negative connection. For an existing loaded graph, select `scene-specific`
and wire the generator's negative output to the negative text encoder and
the save node's negative prompt input. New nodes default to scene-specific;
saved workflows keep their existing selection.

For character rolls, set the wildcard text to
`$moss_subject={__moss/catalog_characters__} __moss/any__`, or add a name/series
filter to the catalog selector. This retains the full existing style pool.

## Recent-prompt memory

`novelty_memory=recent 50` stores the last 50 accepted captions per
`memory_group` in `cache/moss_prompt_history.sqlite3`, across restarts. Comic
pages are stored as their summary and panel captions. A local check compares
normalized content-word overlap, ignoring common photographic and style words.
It rejects at least 18 shared content words with 30% Jaccard overlap, at least
five shared words with 55% overlap, or exact matches. A match retries with a
new seed, which draws a new recipe, up to three attempts total, and passes only
a short motif list from the rejected caption. Three duplicates raise an error.

This is heuristic duplicate avoidance, not an embedding-based semantic check.
History records generated captions even if later image sampling fails. Use a
new `memory_group` for a fresh collection, or set memory to **off** for
intentional variations and seed-only reproducibility.
