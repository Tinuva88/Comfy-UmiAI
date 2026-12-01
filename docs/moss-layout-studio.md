# Umi MOSS Layout Studio

A canvas for drawing MOSS-Image bounding-box layouts inside ComfyUI. Add the
node **Umi MOSS Layout Studio** (UmiAI/prompt), press **Open Layout Studio**,
draw, close. The node shows a small picture of the layout and outputs:

| Output | Use |
| --- | --- |
| `prompt` | MOSS layout JSON. To the MOSS text encoder, directly or through a Wildcard Processor. |
| `width`, `height` | The canvas size. Use them for the latent so the boxes mean what you drew. |
| `text_prompt` | The same scene as plain text, for a refine pass on a model that does not read layout JSON. |

The studio also opens from the UmiAI sidebar. With no layout node on the canvas
it keeps one draft in the browser and **Copy JSON** gives you the prompt.

## Wildcards in boxes

Captions, the scene description and text content are ordinary Umi text. Wire
`prompt` into a Wildcard Processor's `text` (convert the widget to an input) and
the processor expands every string and leaves the structure alone:

```text
box 1, character:  __moss/subjects__ wearing a {red|blue|green} coat
box 2, text:       {SALE|OPEN|CLOSED}
scene:             $mood={quiet|stormy}, a $mood harbour at {dawn|dusk}
```

One seed then gives a different cast in the same composition, and the
processor's preview, variations and lock work on it. **Roll preview** in the
studio expands the captions once so you can see what a run would send.

Give an assignment its braces or quotes (`$mood={quiet|stormy}`), as in any
JSON prompt.

## Working in the studio

- **Draw** by dragging on empty canvas. The type selector in the header sets
  what the next box is: `object`, `character` or `text`.
- **Move** by dragging a box; **resize** by its eight handles. Edges snap to
  16 pixels unless you turn snapping off.
- **Arrow keys** nudge the selected box (Shift for four steps), **Delete**
  removes it, **Ctrl+D** duplicates it, **Ctrl+Z / Ctrl+Y** undo and redo.
- A red line through the canvas centre appears while the selected box is
  centred on it.
- Each box has a card: type, on/off, order, caption, and for a text box the
  exact text to render. Order in the list is order in the prompt. A box that is
  off, or has neither caption nor text, is left out of the prompt.
- **Canvas**: type (`single`, `multi_panel`, `collage`), aspect and megapixel
  presets, or exact width and height. Changing the size keeps boxes in the same
  relative place.
- **Meta tags** go to `summary.meta`.
- **Templates** start a layout: two subjects, poster, character with caption
  box, comic grids, collage.
- **Reference image** shows a local image under the canvas to trace over. It
  stays in the browser; it is not uploaded, saved in the workflow or sent to
  the model.
- **Import JSON** loads a MOSS layout prompt back onto the canvas, including
  one written by the Umi MOSS Prompt Generator's layout and comic directions.
  A model prompt has no canvas size; the current size is used when the boxes
  fit it, otherwise the smallest canvas that holds them.

## What MOSS does with it

Boxes are pixels measured from the canvas centre, `[y_min, x_min, y_max,
x_max]`, as the [MOSS-Image user guide](https://github.com/OpenMOSS/MOSS-Image/blob/main/USERGUIDE.md)
defines; the node does that conversion. The guide marks layout input as
experimental, and boxes guide placement rather than fix it. Two things help:

- Do not describe position in a caption ("on the left"). The text wins over the
  box.
- Keep CFG in the guide's recommended range (3 to 6); layouts loosen below it.
