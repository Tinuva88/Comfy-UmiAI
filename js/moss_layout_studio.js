import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { ensureUmiTheme } from "./umi_theme.js";

// =============================================================================
// Umi MOSS Layout Studio
//
// MOSS-Image takes a JSON layout: a scene caption plus items, each with a box.
// Nobody writes those boxes by hand, so this draws them. The draft lives in the
// node's `layout` widget (canvas size, boxes as [x0, y0, x1, y1] pixels from
// the top-left); the server turns it into the model's centred yxyx form, so
// that conversion exists once, in moss_layout.py.
//
// Captions are ordinary Umi text. Send the node's prompt through a Wildcard
// Processor and every caption can hold wildcards, choices and variables.
// =============================================================================

const NODE_TYPE = "UmiMossLayoutStudio";
const GRID = 16;
const MIN_SIDE = 256;
const MAX_SIDE = 4096;
const STORAGE_KEY = "umi.mossLayoutStudio.draft";
const LABELS = ["object", "character", "text"];
const CANVAS_TYPES = ["single", "multi_panel", "collage"];
const LABEL_COLOR = {
    object: "var(--umi-accent)",
    character: "var(--umi-ok)",
    text: "var(--umi-warn)",
};
const ASPECTS = ["1:1", "2:3", "3:4", "9:16", "9:21", "3:2", "4:3", "16:9", "21:9"];
const MEGAPIXELS = [1, 1.5, 2, 4];
const META_PRESETS = [
    "poster", "photograph", "illustration", "anime", "manga page", "comic",
    "watercolor", "oil painting", "logo", "infographic", "product shot",
    "album cover", "cinematic still", "character sheet",
];

// --- pure layout maths (exported for tests) ---------------------------------

export function emptyLayout() {
    return { version: 1, width: 1024, height: 1024, canvas: "single", caption: "", meta: [], items: [] };
}

/** A usable draft from whatever the widget holds. The server validates fully. */
export function parseLayout(text) {
    let raw = {};
    try { raw = JSON.parse(text || "{}"); } catch (_) { raw = {}; }
    const layout = { ...emptyLayout(), ...(raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {}) };
    layout.width = Number(layout.width) || 1024;
    layout.height = Number(layout.height) || 1024;
    layout.meta = Array.isArray(layout.meta) ? layout.meta.filter((tag) => typeof tag === "string") : [];
    layout.items = (Array.isArray(layout.items) ? layout.items : [])
        .filter((item) => item && Array.isArray(item.box) && item.box.length === 4)
        .map((item) => ({
            label: LABELS.includes(item.label) ? item.label : "object",
            caption: typeof item.caption === "string" ? item.caption : "",
            text: typeof item.text === "string" ? item.text : "",
            box: item.box.map(Number),
            enabled: item.enabled !== false,
        }));
    return layout;
}

export function snap(value, on = true) {
    return on ? Math.round(value / GRID) * GRID : Math.round(value);
}

/** Canvas size for an aspect ratio at about `megapixels`, in 16-pixel steps. */
export function sizeFor(aspect, megapixels) {
    const [a, b] = String(aspect).split(":").map(Number);
    const height = Math.sqrt((megapixels * 1024 * 1024) / (a / b));
    const side = (value) => Math.max(MIN_SIDE, Math.min(MAX_SIDE, Math.round(value / GRID) * GRID));
    return [side(height * (a / b)), side(height)];
}

/** Move a box, keeping its size and keeping it on the canvas. */
export function moveBox(box, dx, dy, width, height, snapOn = true) {
    const w = box[2] - box[0];
    const h = box[3] - box[1];
    const x = Math.max(0, Math.min(width - w, snap(box[0] + dx, snapOn)));
    const y = Math.max(0, Math.min(height - h, snap(box[1] + dy, snapOn)));
    return [x, y, x + w, y + h];
}

/** Drag one handle ("n", "se", ...). Edges cannot cross or leave the canvas. */
export function resizeBox(box, handle, dx, dy, width, height, snapOn = true) {
    let [x0, y0, x1, y1] = box;
    if (handle.includes("w")) x0 = Math.max(0, Math.min(x1 - GRID, snap(x0 + dx, snapOn)));
    if (handle.includes("e")) x1 = Math.min(width, Math.max(x0 + GRID, snap(x1 + dx, snapOn)));
    if (handle.includes("n")) y0 = Math.max(0, Math.min(y1 - GRID, snap(y0 + dy, snapOn)));
    if (handle.includes("s")) y1 = Math.min(height, Math.max(y0 + GRID, snap(y1 + dy, snapOn)));
    return [x0, y0, x1, y1];
}

/** Keep boxes in the same relative place when the canvas changes size. */
export function rescaleItems(items, oldWidth, oldHeight, width, height) {
    const sx = width / oldWidth;
    const sy = height / oldHeight;
    return items.map((item) => {
        const x0 = Math.max(0, Math.min(width - GRID, snap(item.box[0] * sx)));
        const y0 = Math.max(0, Math.min(height - GRID, snap(item.box[1] * sy)));
        const x1 = Math.min(width, Math.max(x0 + GRID, snap(item.box[2] * sx)));
        const y1 = Math.min(height, Math.max(y0 + GRID, snap(item.box[3] * sy)));
        return { ...item, box: [x0, y0, x1, y1] };
    });
}

/** Panel boxes for a cols x rows grid with a margin and gutter. */
export function gridBoxes(cols, rows, width, height, gap = 32) {
    const cellW = (width - gap * (cols + 1)) / cols;
    const cellH = (height - gap * (rows + 1)) / rows;
    const boxes = [];
    for (let row = 0; row < rows; row += 1) {
        for (let col = 0; col < cols; col += 1) {
            const x0 = snap(gap + col * (cellW + gap));
            const y0 = snap(gap + row * (cellH + gap));
            boxes.push([x0, y0, snap(x0 + cellW), snap(y0 + cellH)]);
        }
    }
    return boxes;
}

const item = (label, box, caption = "", text = "") => ({ label, caption, text, box, enabled: true });
const fraction = (width, height, x0, y0, x1, y1) =>
    [snap(width * x0), snap(height * y0), snap(width * x1), snap(height * y1)];

/** Starting points. Each returns { canvas, items } for the current canvas size. */
export const TEMPLATES = {
    "Two subjects": (w, h) => ({ canvas: "single", items: [
        item("character", fraction(w, h, 0.06, 0.12, 0.47, 0.96)),
        item("character", fraction(w, h, 0.53, 0.12, 0.94, 0.96)),
    ] }),
    "Poster: title and art": (w, h) => ({ canvas: "single", items: [
        item("text", fraction(w, h, 0.1, 0.06, 0.9, 0.2), "Large bold title centered at the top.", "TITLE"),
        item("object", fraction(w, h, 0.12, 0.26, 0.88, 0.86)),
        item("text", fraction(w, h, 0.2, 0.89, 0.8, 0.95), "Small tagline centered at the bottom.", "tagline"),
    ] }),
    "Character and caption box": (w, h) => ({ canvas: "single", items: [
        item("character", fraction(w, h, 0.05, 0.08, 0.6, 0.97)),
        item("text", fraction(w, h, 0.64, 0.14, 0.95, 0.3), "Name in a clean sans-serif.", "NAME"),
        item("object", fraction(w, h, 0.64, 0.36, 0.95, 0.9)),
    ] }),
    "Comic: 2 x 2 panels": (w, h) => ({ canvas: "multi_panel",
        items: gridBoxes(2, 2, w, h).map((box) => item("object", box)) }),
    "Comic: 3 rows": (w, h) => ({ canvas: "multi_panel",
        items: gridBoxes(1, 3, w, h).map((box) => item("object", box)) }),
    "Collage: 3 x 2": (w, h) => ({ canvas: "collage",
        items: gridBoxes(3, 2, w, h, 16).map((box) => item("object", box)) }),
};

// --- small DOM helpers --------------------------------------------------------

function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
        if (key === "style") Object.assign(node.style, value);
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else if (key === "attrs") for (const [name, v] of Object.entries(value)) node.setAttribute(name, v);
        else node[key] = value;
    }
    for (const child of children) if (child) node.append(child);
    return node;
}

function ensureStyles() {
    ensureUmiTheme();
    if (document.getElementById("umi-ls-styles")) return;
    const style = document.createElement("style");
    style.id = "umi-ls-styles";
    style.textContent = `
        .umi-ls-overlay { position: fixed; inset: 0; z-index: 10000; background: rgba(0,0,0,.6);
            display: flex; align-items: center; justify-content: center; }
        .umi-ls-modal { width: min(1500px, 97vw); height: min(940px, 95vh); display: flex; flex-direction: column;
            background: var(--umi-surface); color: var(--umi-ink); border: 1px solid var(--umi-rule-strong);
            border-radius: 10px; font: 13px system-ui, -apple-system, sans-serif; overflow: hidden; }
        .umi-ls-head { display: flex; align-items: center; gap: 8px; padding: 10px 14px;
            border-bottom: 1px solid var(--umi-rule); flex-wrap: wrap; }
        .umi-ls-title { font-size: 15px; font-weight: 600; margin-right: auto; }
        .umi-ls-btn { background: var(--umi-surface-alt); color: var(--umi-ink); font: inherit; cursor: pointer;
            border: 1px solid var(--umi-rule-strong); border-radius: 5px; padding: 5px 10px; }
        .umi-ls-btn:hover { background: var(--umi-surface-hover); }
        .umi-ls-btn:disabled { opacity: .45; cursor: not-allowed; }
        .umi-ls-body { flex: 1; display: flex; min-height: 0; }
        .umi-ls-stage { flex: 1; min-width: 0; display: flex; align-items: center; justify-content: center;
            padding: 18px; background: var(--umi-ground); }
        .umi-ls-canvas { position: relative; max-width: 100%; max-height: 100%; background-color: var(--umi-surface);
            outline: 1px solid var(--umi-rule-strong); overflow: hidden; touch-action: none; cursor: crosshair; }
        .umi-ls-ref { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; pointer-events: none; }
        .umi-ls-guide { position: absolute; background: var(--umi-danger); pointer-events: none; }
        .umi-ls-box { position: absolute; box-sizing: border-box; border: 2px solid; cursor: move;
            background: color-mix(in srgb, currentColor 14%, transparent); }
        .umi-ls-box[data-off="1"] { border-style: dashed; opacity: .45; }
        .umi-ls-box[data-selected="1"] { background: color-mix(in srgb, currentColor 26%, transparent); z-index: 2; }
        .umi-ls-chip { position: absolute; left: 0; top: 0; max-width: 100%; padding: 1px 6px; font-size: 11px;
            background: currentColor; white-space: nowrap; overflow: hidden;
            text-overflow: ellipsis; pointer-events: none; }
        .umi-ls-chip span { color: var(--umi-surface); }
        .umi-ls-handle { position: absolute; width: 11px; height: 11px; background: var(--umi-surface);
            border: 2px solid currentColor; box-sizing: border-box; }
        .umi-ls-side { width: 400px; flex: 0 0 400px; overflow-y: auto; border-left: 1px solid var(--umi-rule);
            padding: 12px 14px; display: flex; flex-direction: column; gap: 10px; }
        .umi-ls-side h3 { margin: 6px 0 0; font-size: 11px; letter-spacing: .06em; text-transform: uppercase;
            color: var(--umi-ink-3); }
        .umi-ls-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
        .umi-ls-row label { color: var(--umi-ink-2); font-size: 12px; }
        .umi-ls-field { background: var(--umi-field); color: var(--umi-ink); font: inherit; box-sizing: border-box;
            border: 1px solid var(--umi-rule-strong); border-radius: 5px; padding: 5px 8px; }
        textarea.umi-ls-field { width: 100%; resize: vertical; min-height: 52px; }
        .umi-ls-card { border: 1px solid var(--umi-rule); border-left: 4px solid; border-radius: 6px;
            padding: 8px; display: flex; flex-direction: column; gap: 6px; }
        .umi-ls-card[data-selected="1"] { background: var(--umi-accent-wash); }
        .umi-ls-tag { display: inline-flex; gap: 4px; align-items: center; padding: 2px 8px; border-radius: 999px;
            background: var(--umi-surface-alt); border: 1px solid var(--umi-rule); font-size: 12px; cursor: pointer; }
        .umi-ls-status { padding: 7px 14px; border-top: 1px solid var(--umi-rule); color: var(--umi-ink-2);
            font-size: 12px; min-height: 18px; white-space: pre-wrap; max-height: 150px; overflow-y: auto; }
        .umi-ls-status[data-kind="error"] { color: var(--umi-danger); }
        .umi-ls-status[data-kind="ok"] { color: var(--umi-ok); }
        .umi-ls-mini { position: relative; width: 100%; height: 100%; display: flex; align-items: center;
            justify-content: center; cursor: pointer; }
        .umi-ls-mini > div { position: relative; max-width: 100%; max-height: 100%; background: var(--umi-ground);
            outline: 1px solid var(--umi-rule-strong); overflow: hidden; }
        @media (max-width: 900px) {
            .umi-ls-body { flex-direction: column; }
            .umi-ls-side { width: auto; flex: 1 1 50%; border-left: none; border-top: 1px solid var(--umi-rule); }
            .umi-ls-stage { flex: 1 1 50%; }
        }
    `;
    document.head.appendChild(style);
}

function percentBox(box, width, height) {
    return {
        left: `${(box[0] / width) * 100}%`,
        top: `${(box[1] / height) * 100}%`,
        width: `${((box[2] - box[0]) / width) * 100}%`,
        height: `${((box[3] - box[1]) / height) * 100}%`,
    };
}

const HANDLES = {
    nw: { left: "-6px", top: "-6px", cursor: "nwse-resize" },
    n: { left: "calc(50% - 5px)", top: "-6px", cursor: "ns-resize" },
    ne: { right: "-6px", top: "-6px", cursor: "nesw-resize" },
    e: { right: "-6px", top: "calc(50% - 5px)", cursor: "ew-resize" },
    se: { right: "-6px", bottom: "-6px", cursor: "nwse-resize" },
    s: { left: "calc(50% - 5px)", bottom: "-6px", cursor: "ns-resize" },
    sw: { left: "-6px", bottom: "-6px", cursor: "nesw-resize" },
    w: { left: "-6px", top: "calc(50% - 5px)", cursor: "ew-resize" },
};

// --- the studio ---------------------------------------------------------------

class MossLayoutStudio {
    constructor() {
        this.layout = emptyLayout();
        this.selected = -1;
        this.undoStack = [];
        this.redoStack = [];
        this.snapOn = true;
        this.addLabel = "object";
        this.refUrl = "";
        this.refOpacity = 0.45;
        this.node = null;
        this.overlay = null;
    }

    /** The layout node the user means: the selected one, else the only one. */
    findNode() {
        const selected = Object.values(app.canvas?.selected_nodes || {}).filter((n) => n?.type === NODE_TYPE);
        if (selected.length) return selected[0];
        const all = (app.graph?._nodes || []).filter((n) => n?.type === NODE_TYPE);
        return all.length === 1 ? all[0] : null;
    }

    widget() {
        return this.node?.widgets?.find((w) => w.name === "layout") || null;
    }

    show(node = null) {
        if (this.overlay) return;
        this.node = node || this.findNode();
        let stored = "";
        try { stored = localStorage.getItem(STORAGE_KEY) || ""; } catch (_) { stored = ""; }
        this.layout = parseLayout(this.widget() ? this.widget().value : stored);
        this.selected = -1;
        this.undoStack = [];
        this.redoStack = [];
        ensureStyles();
        this.render();
        this.status(this.node
            ? "Drag on the canvas to draw a box. Changes are saved to the node as you go."
            : "No Umi MOSS Layout Studio node is selected, so this draft is kept in the browser. Copy the JSON, or add the node and reopen.");
    }

    close() {
        if (!this.overlay) return;
        document.removeEventListener("keydown", this._onKey, true);
        this.overlay.remove();
        this.overlay = null;
    }

    // -- state -----------------------------------------------------------------

    /** Remember the current draft before a change, for undo. */
    checkpoint() {
        this.undoStack.push(JSON.stringify(this.layout));
        if (this.undoStack.length > 100) this.undoStack.shift();
        this.redoStack = [];
    }

    /** Write the draft where it lives and repaint what depends on it. */
    save(repaintSide = false) {
        const text = JSON.stringify(this.layout);
        const widget = this.widget();
        if (widget) {
            widget.value = text;
            widget.callback?.(text);
            this.node.__umiLayoutRefresh?.();
            app.graph?.setDirtyCanvas?.(true, true);
        } else {
            try { localStorage.setItem(STORAGE_KEY, text); } catch (_) { /* private mode: the draft lasts until close */ }
        }
        this.paintStage();
        if (repaintSide) this.paintSide();
        this.paintHead();
    }

    step(from, to) {
        if (!from.length) return;
        to.push(JSON.stringify(this.layout));
        this.layout = parseLayout(from.pop());
        this.selected = Math.min(this.selected, this.layout.items.length - 1);
        this.save(true);
    }

    undo() { this.step(this.undoStack, this.redoStack); }
    redo() { this.step(this.redoStack, this.undoStack); }

    addItem(label = this.addLabel, box = null) {
        const { width, height } = this.layout;
        this.checkpoint();
        this.layout.items.push({
            label, caption: "", text: "", enabled: true,
            box: box || [snap(width * 0.3), snap(height * 0.3), snap(width * 0.7), snap(height * 0.7)],
        });
        this.selected = this.layout.items.length - 1;
        this.save(true);
    }

    removeItem(index = this.selected) {
        if (!this.layout.items[index]) return;
        this.checkpoint();
        this.layout.items.splice(index, 1);
        this.selected = Math.min(index, this.layout.items.length - 1);
        this.save(true);
    }

    duplicateItem(index = this.selected) {
        const source = this.layout.items[index];
        if (!source) return;
        this.checkpoint();
        const { width, height } = this.layout;
        this.layout.items.splice(index + 1, 0, {
            ...source, box: moveBox(source.box, GRID * 2, GRID * 2, width, height),
        });
        this.selected = index + 1;
        this.save(true);
    }

    reorderItem(index, delta) {
        const target = index + delta;
        if (!this.layout.items[index] || !this.layout.items[target]) return;
        this.checkpoint();
        const [moved] = this.layout.items.splice(index, 1);
        this.layout.items.splice(target, 0, moved);
        this.selected = target;
        this.save(true);
    }

    setSize(width, height) {
        const side = (value) => Math.max(MIN_SIDE, Math.min(MAX_SIDE, snap(Number(value) || 1024)));
        width = side(width);
        height = side(height);
        if (width === this.layout.width && height === this.layout.height) return;
        this.checkpoint();
        this.layout.items = rescaleItems(this.layout.items, this.layout.width, this.layout.height, width, height);
        this.layout.width = width;
        this.layout.height = height;
        this.save(true);
    }

    applyTemplate(name) {
        const build = TEMPLATES[name];
        if (!build) return;
        if (this.layout.items.length && !confirm(`Replace the ${this.layout.items.length} boxes on the canvas with "${name}"?`)) return;
        this.checkpoint();
        const made = build(this.layout.width, this.layout.height);
        this.layout.canvas = made.canvas;
        this.layout.items = made.items;
        this.selected = -1;
        this.save(true);
    }

    select(index, focusCaption = false) {
        if (this.selected === index) return;
        this.selected = index;
        this.paintStage();
        this.paintSide();
        if (focusCaption) this.sideEl?.querySelector?.(`[data-card="${index}"] textarea`)?.focus?.();
    }

    // -- server ----------------------------------------------------------------

    async post(path, body) {
        const response = await api.fetchApi(path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
        const data = await response.json();
        if (!data.success) throw new Error(data.error || "request failed");
        return data;
    }

    async copy(field, what) {
        try {
            const data = await this.post("/umiapp/moss-layout/compile", { layout: this.layout });
            await navigator.clipboard.writeText(data[field]);
            this.status(`Copied ${what} for a ${data.width}x${data.height} canvas.`, "ok");
        } catch (error) {
            this.status(`Could not copy: ${error.message}`, "error");
        }
    }

    async importText(text) {
        try {
            const data = await this.post("/umiapp/moss-layout/import",
                { text, width: this.layout.width, height: this.layout.height });
            this.checkpoint();
            this.layout = parseLayout(JSON.stringify(data.layout));
            this.selected = -1;
            this.save(true);
            this.status(`Imported ${this.layout.items.length} boxes on a ${this.layout.width}x${this.layout.height} canvas.`, "ok");
        } catch (error) {
            this.status(`Could not import: ${error.message}`, "error");
        }
    }

    /** Roll the wildcards in the captions once, to see what a run would send. */
    async rollPreview() {
        try {
            const compiled = await this.post("/umiapp/moss-layout/compile", { layout: this.layout });
            const seed = Math.floor(Math.random() * 2 ** 32);
            const rolled = await this.post("/umiapp/preview-roll", { text: compiled.prompt, seed });
            const parsed = JSON.parse(rolled.prompt);
            const lines = [`Rolled with seed ${seed}:`, `Scene: ${parsed.summary?.caption || "(empty)"}`];
            (parsed.items || []).forEach((entry, index) => {
                lines.push(`${index + 1}. ${entry.label}: ${entry.text ? `"${entry.text}" ` : ""}${entry.caption}`);
            });
            if (rolled.warnings?.length) lines.push("", ...rolled.warnings);
            this.status(lines.join("\n"), rolled.warnings?.length ? "error" : "");
        } catch (error) {
            this.status(`Could not roll a preview: ${error.message}`, "error");
        }
    }

    // -- painting --------------------------------------------------------------

    status(message, kind = "") {
        if (!this.statusEl) return;
        this.statusEl.textContent = message;
        this.statusEl.dataset.kind = kind;
    }

    render() {
        const button = (text, title, onclick) => el("button", { className: "umi-ls-btn", type: "button", textContent: text, title, onclick });
        this.undoBtn = button("Undo", "Ctrl+Z", () => this.undo());
        this.redoBtn = button("Redo", "Ctrl+Y", () => this.redo());
        const addType = el("select", { className: "umi-ls-field", title: "Type of the next box",
            onchange: () => { this.addLabel = addType.value; } },
            ...LABELS.map((label) => el("option", { value: label, textContent: label })));
        addType.value = this.addLabel;
        const head = el("div", { className: "umi-ls-head" },
            el("div", { className: "umi-ls-title", textContent: "MOSS Layout Studio" }),
            addType,
            button("+ Add box", "Or drag on the canvas", () => this.addItem()),
            this.undoBtn, this.redoBtn,
            button("Roll preview", "Expand the wildcards in the captions once", () => this.rollPreview()),
            button("Copy JSON", "The MOSS layout prompt", () => this.copy("prompt", "the layout JSON")),
            button("Copy text", "A plain prompt for models without layout JSON", () => this.copy("text_prompt", "the text prompt")),
            button("Close", "Esc", () => this.close()));

        this.canvasEl = el("div", { className: "umi-ls-canvas",
            onpointerdown: (event) => this.startDraw(event) });
        const stage = el("div", { className: "umi-ls-stage" }, this.canvasEl);
        this.sideEl = el("div", { className: "umi-ls-side" });
        this.statusEl = el("div", { className: "umi-ls-status", attrs: { role: "status" } });
        const modal = el("div", { className: "umi-ls-modal", attrs: { role: "dialog", "aria-modal": "true", "aria-label": "MOSS Layout Studio" } },
            head, el("div", { className: "umi-ls-body" }, stage, this.sideEl), this.statusEl);
        this.overlay = el("div", { className: "umi-ls-overlay",
            onmousedown: (event) => { if (event.target === this.overlay) this.close(); } }, modal);
        document.body.appendChild(this.overlay);

        this._onKey = (event) => this.onKey(event);
        document.addEventListener("keydown", this._onKey, true);
        this.paintStage();
        this.paintSide();
        this.paintHead();
    }

    paintHead() {
        if (!this.overlay) return;
        this.undoBtn.disabled = !this.undoStack.length;
        this.redoBtn.disabled = !this.redoStack.length;
    }

    paintStage() {
        if (!this.overlay) return;
        const { width, height, items } = this.layout;
        const canvas = this.canvasEl;
        canvas.textContent = "";
        const cell = GRID * 4;
        Object.assign(canvas.style, {
            aspectRatio: `${width} / ${height}`,
            width: width >= height ? "100%" : "auto",
            height: width >= height ? "auto" : "100%",
            backgroundImage: "linear-gradient(to right, var(--umi-rule) 1px, transparent 1px), "
                + "linear-gradient(to bottom, var(--umi-rule) 1px, transparent 1px)",
            backgroundSize: `${(cell / width) * 100}% ${(cell / height) * 100}%`,
        });
        if (this.refUrl) {
            canvas.appendChild(el("img", { className: "umi-ls-ref", src: this.refUrl, alt: "",
                style: { opacity: String(this.refOpacity) } }));
        }
        items.forEach((entry, index) => {
            const selected = index === this.selected;
            const box = el("div", { className: "umi-ls-box",
                style: { ...percentBox(entry.box, width, height), color: LABEL_COLOR[entry.label] },
                onpointerdown: (event) => this.startDrag(event, index, "move") });
            box.dataset.selected = selected ? "1" : "0";
            box.dataset.off = entry.enabled ? "0" : "1";
            const name = entry.label === "text" && entry.text ? `"${entry.text}"` : entry.caption;
            box.appendChild(el("div", { className: "umi-ls-chip" },
                el("span", { textContent: `${index + 1} ${entry.label}${name ? ` · ${name}` : ""}` })));
            if (selected) {
                for (const [handle, place] of Object.entries(HANDLES)) {
                    box.appendChild(el("div", { className: "umi-ls-handle", style: place,
                        onpointerdown: (event) => this.startDrag(event, index, handle) }));
                }
            }
            canvas.appendChild(box);
        });
        // A line through the canvas centre while the selected box is centred on it.
        const active = items[this.selected];
        if (active) {
            if (active.box[0] + active.box[2] === width) {
                canvas.appendChild(el("div", { className: "umi-ls-guide", style: { left: "50%", top: "0", width: "1px", height: "100%" } }));
            }
            if (active.box[1] + active.box[3] === height) {
                canvas.appendChild(el("div", { className: "umi-ls-guide", style: { top: "50%", left: "0", height: "1px", width: "100%" } }));
            }
        }
    }

    paintSide() {
        if (!this.overlay) return;
        const side = this.sideEl;
        const scroll = side.scrollTop;
        side.textContent = "";
        const layout = this.layout;
        const field = (tag, props, ...children) => el(tag, { className: "umi-ls-field", ...props }, ...children);
        const edit = (target, key, repaintSide = false) => (event) => {
            if (!this._typing) { this.checkpoint(); this._typing = true; }
            target[key] = event.target.value;
            this.save(repaintSide);
        };
        const doneTyping = () => { this._typing = false; };

        // Scene
        side.appendChild(el("h3", { textContent: "Scene" }));
        side.appendChild(field("textarea", { value: layout.caption, rows: 3,
            placeholder: "Describe the whole image and its style. Wildcards work here: __style__, {dawn|dusk}",
            oninput: edit(layout, "caption"), onblur: doneTyping }));

        const canvasType = field("select", { onchange: (event) => { this.checkpoint(); layout.canvas = event.target.value; this.save(); } },
            ...CANVAS_TYPES.map((type) => el("option", { value: type, textContent: type })));
        canvasType.value = layout.canvas;
        const widthIn = field("input", { type: "number", min: MIN_SIDE, max: MAX_SIDE, step: GRID, value: layout.width, style: { width: "84px" },
            onchange: () => this.setSize(widthIn.value, heightIn.value) });
        const heightIn = field("input", { type: "number", min: MIN_SIDE, max: MAX_SIDE, step: GRID, value: layout.height, style: { width: "84px" },
            onchange: () => this.setSize(widthIn.value, heightIn.value) });
        const aspect = field("select", {}, el("option", { value: "", textContent: "aspect…" }),
            ...ASPECTS.map((ratio) => el("option", { value: ratio, textContent: ratio })));
        const megapixels = field("select", {}, ...MEGAPIXELS.map((mp) => el("option", { value: mp, textContent: `~${mp} MP` })));
        megapixels.value = String(MEGAPIXELS.reduce((best, mp) =>
            Math.abs(mp * 1048576 - layout.width * layout.height) < Math.abs(best * 1048576 - layout.width * layout.height) ? mp : best));
        const preset = () => { if (aspect.value) this.setSize(...sizeFor(aspect.value, Number(megapixels.value))); };
        aspect.onchange = preset;
        megapixels.onchange = preset;
        side.appendChild(el("div", { className: "umi-ls-row" },
            el("label", { textContent: "Canvas" }), canvasType, aspect, megapixels));
        side.appendChild(el("div", { className: "umi-ls-row" },
            el("label", { textContent: "Size" }), widthIn, el("span", { textContent: "×" }), heightIn,
            el("label", {}, el("input", { type: "checkbox", checked: this.snapOn,
                onchange: (event) => { this.snapOn = event.target.checked; } }), " snap to 16 px")));

        // Meta tags
        const tags = el("div", { className: "umi-ls-row" });
        layout.meta.forEach((tag, index) => tags.appendChild(el("span", { className: "umi-ls-tag", title: "Remove",
            textContent: `${tag} ×`, onclick: () => { this.checkpoint(); layout.meta.splice(index, 1); this.save(true); } })));
        const tagInput = field("input", { placeholder: "meta tag, Enter to add", style: { flex: "1", minWidth: "120px" },
            attrs: { list: "umi-ls-meta" },
            onkeydown: (event) => {
                const value = tagInput.value.trim();
                if (event.key !== "Enter" || !value) return;
                event.preventDefault();
                if (!layout.meta.includes(value)) { this.checkpoint(); layout.meta.push(value); }
                this.save(true);
            } });
        tags.append(tagInput, el("datalist", { id: "umi-ls-meta" },
            ...META_PRESETS.map((tag) => el("option", { value: tag }))));
        side.appendChild(tags);

        // Templates, reference image, import
        const template = field("select", { onchange: () => { this.applyTemplate(template.value); template.value = ""; } },
            el("option", { value: "", textContent: "Start from a template…" }),
            ...Object.keys(TEMPLATES).map((name) => el("option", { value: name, textContent: name })));
        const refFile = el("input", { type: "file", accept: "image/*", style: { display: "none" },
            onchange: () => {
                const file = refFile.files?.[0];
                if (!file) return;
                if (this.refUrl) URL.revokeObjectURL(this.refUrl);
                this.refUrl = URL.createObjectURL(file);
                this.paintStage();
                this.paintSide();
            } });
        const refRow = el("div", { className: "umi-ls-row" }, template, refFile,
            el("button", { className: "umi-ls-btn", type: "button", textContent: this.refUrl ? "Change reference" : "Reference image",
                title: "Show a local image under the canvas to trace over. It is not uploaded or saved.", onclick: () => refFile.click() }));
        if (this.refUrl) {
            refRow.append(
                el("input", { type: "range", min: 0.1, max: 1, step: 0.05, value: this.refOpacity, title: "Reference opacity",
                    oninput: (event) => { this.refOpacity = Number(event.target.value); this.paintStage(); } }),
                el("button", { className: "umi-ls-btn", type: "button", textContent: "Remove",
                    onclick: () => { URL.revokeObjectURL(this.refUrl); this.refUrl = ""; this.paintStage(); this.paintSide(); } }));
        }
        side.appendChild(refRow);

        const importArea = field("textarea", { rows: 2, placeholder: "Paste MOSS layout JSON here to edit it (from this studio, the Umi MOSS Prompt Generator, or anywhere else)" });
        side.appendChild(el("details", {}, el("summary", { textContent: "Import JSON", style: { cursor: "pointer", color: "var(--umi-ink-2)" } }),
            importArea, el("button", { className: "umi-ls-btn", type: "button", textContent: "Load onto canvas", style: { marginTop: "6px" },
                onclick: () => this.importText(importArea.value) })));

        // Items
        side.appendChild(el("h3", { textContent: `Boxes (${layout.items.length})` }));
        if (!layout.items.length) {
            side.appendChild(el("div", { style: { color: "var(--umi-ink-3)" },
                textContent: "No boxes yet. Drag on the canvas to draw one, press + Add box, or start from a template." }));
        }
        layout.items.forEach((entry, index) => {
            const small = (text, title, onclick) => el("button", { className: "umi-ls-btn", type: "button", textContent: text, title,
                style: { padding: "2px 7px" }, onclick });
            const label = field("select", { onchange: (event) => { this.checkpoint(); entry.label = event.target.value; this.save(true); } },
                ...LABELS.map((name) => el("option", { value: name, textContent: name })));
            label.value = entry.label;
            const card = el("div", { className: "umi-ls-card", style: { borderLeftColor: LABEL_COLOR[entry.label] },
                attrs: { "data-card": String(index) }, onfocusin: () => { if (this.selected !== index) { this.selected = index; this.paintStage(); markCards(); } } },
                el("div", { className: "umi-ls-row" },
                    el("strong", { textContent: String(index + 1) }), label,
                    el("label", {}, el("input", { type: "checkbox", checked: entry.enabled,
                        onchange: (event) => { this.checkpoint(); entry.enabled = event.target.checked; this.save(); } }), " on"),
                    el("span", { style: { marginLeft: "auto", color: "var(--umi-ink-3)", fontSize: "11px" },
                        textContent: `${entry.box[2] - entry.box[0]}×${entry.box[3] - entry.box[1]} at ${entry.box[0]},${entry.box[1]}` }),
                    small("↑", "Move earlier", () => this.reorderItem(index, -1)),
                    small("↓", "Move later", () => this.reorderItem(index, 1)),
                    small("⧉", "Duplicate (Ctrl+D)", () => this.duplicateItem(index)),
                    small("×", "Delete", () => this.removeItem(index))));
            if (entry.label === "text") {
                card.appendChild(field("textarea", { value: entry.text, rows: 1, placeholder: "The exact text to render",
                    oninput: edit(entry, "text"), onblur: doneTyping }));
            }
            card.appendChild(field("textarea", { value: entry.caption, rows: 2,
                placeholder: entry.label === "text" ? "How the text looks: font, colour, style"
                    : "What is in this box. Do not say where it is; the box does that. Wildcards work.",
                oninput: edit(entry, "caption"), onblur: doneTyping }));
            side.appendChild(card);
        });
        const markCards = () => {
            for (const card of side.querySelectorAll?.("[data-card]") || []) {
                card.dataset.selected = Number(card.dataset.card) === this.selected ? "1" : "0";
            }
        };
        markCards();
        side.scrollTop = scroll;
    }

    // -- pointer and keyboard --------------------------------------------------

    /** Canvas pixels per screen pixel. */
    scale() {
        const rect = this.canvasEl.getBoundingClientRect();
        return rect.width ? this.layout.width / rect.width : 1;
    }

    track(event, onMove) {
        event.preventDefault();
        event.stopPropagation();
        const startX = event.clientX;
        const startY = event.clientY;
        const scale = this.scale();
        let changed = false;
        const move = (e) => {
            if (!changed) { this.checkpoint(); changed = true; }
            onMove((e.clientX - startX) * scale, (e.clientY - startY) * scale);
            this.paintStage();
        };
        const up = () => {
            window.removeEventListener("pointermove", move);
            window.removeEventListener("pointerup", up);
            if (changed) this.save(true);
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", up);
    }

    startDrag(event, index, mode) {
        this.select(index);
        const entry = this.layout.items[index];
        const start = [...entry.box];
        const { width, height } = this.layout;
        this.track(event, (dx, dy) => {
            entry.box = mode === "move"
                ? moveBox(start, dx, dy, width, height, this.snapOn)
                : resizeBox(start, mode, dx, dy, width, height, this.snapOn);
        });
    }

    /** Dragging on empty canvas draws a new box of the chosen type. */
    startDraw(event) {
        if (event.target !== this.canvasEl) return;
        const rect = this.canvasEl.getBoundingClientRect();
        const scale = this.scale();
        const { width, height } = this.layout;
        const x = Math.max(0, Math.min(width - GRID, snap((event.clientX - rect.left) * scale, this.snapOn)));
        const y = Math.max(0, Math.min(height - GRID, snap((event.clientY - rect.top) * scale, this.snapOn)));
        let entry = null;
        this.track(event, (dx, dy) => {
            if (!entry) {
                entry = { label: this.addLabel, caption: "", text: "", enabled: true, box: [x, y, x + GRID, y + GRID] };
                this.layout.items.push(entry);
                this.selected = this.layout.items.length - 1;
            }
            entry.box = resizeBox([x, y, x + GRID, y + GRID], "se", dx - GRID, dy - GRID, width, height, this.snapOn);
        });
        if (this.selected !== -1) this.select(-1);
    }

    onKey(event) {
        if (!this.overlay) return;
        const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(event.target?.tagName);
        const mod = event.ctrlKey || event.metaKey;
        if (event.key === "Escape") {
            event.stopPropagation();
            if (typing) event.target.blur(); else this.close();
            return;
        }
        if (typing) return;
        const key = event.key.toLowerCase();
        const entry = this.layout.items[this.selected];
        const arrows = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] };
        if (mod && key === "z") { event.shiftKey ? this.redo() : this.undo(); }
        else if (mod && key === "y") this.redo();
        else if (mod && key === "d" && entry) this.duplicateItem();
        else if ((key === "delete" || key === "backspace") && entry) this.removeItem();
        else if (arrows[key] && entry) {
            const unit = (this.snapOn ? GRID : 1) * (event.shiftKey ? 4 : 1);
            this.checkpoint();
            entry.box = moveBox(entry.box, arrows[key][0] * unit, arrows[key][1] * unit,
                this.layout.width, this.layout.height, this.snapOn);
            this.save(true);
        } else return;
        event.preventDefault();
        event.stopPropagation();
    }
}

const studio = new MossLayoutStudio();
window.umiMossLayoutStudio = studio;

// --- the node -----------------------------------------------------------------

/** A small picture of the layout on the node itself. Click it to edit. */
function paintMini(node, host) {
    const widget = node.widgets?.find((w) => w.name === "layout");
    const layout = parseLayout(widget?.value);
    host.textContent = "";
    const frame = el("div", { style: {
        aspectRatio: `${layout.width} / ${layout.height}`,
        width: layout.width >= layout.height ? "100%" : "auto",
        height: layout.width >= layout.height ? "auto" : "100%",
    } });
    layout.items.forEach((entry) => {
        frame.appendChild(el("div", { className: "umi-ls-box",
            style: { ...percentBox(entry.box, layout.width, layout.height), color: LABEL_COLOR[entry.label],
                borderWidth: "1px", cursor: "pointer", opacity: entry.enabled ? "1" : ".4" } }));
    });
    if (!layout.items.length) {
        frame.appendChild(el("div", { textContent: "Click to draw a layout",
            style: { position: "absolute", inset: "0", display: "flex", alignItems: "center", justifyContent: "center",
                color: "var(--umi-ink-3)", font: "12px system-ui, sans-serif", textAlign: "center" } }));
    }
    host.appendChild(frame);
    host.title = `${layout.width}x${layout.height}, ${layout.items.length} box${layout.items.length === 1 ? "" : "es"}`;
}

function hideLayoutWidget(node) {
    const widget = node.widgets?.find((w) => w.name === "layout");
    if (!widget || widget.type === "hidden") return;
    widget.type = "hidden";
    widget.hidden = true;
    widget.computeSize = () => [0, -4];
    if (widget.element?.style) widget.element.style.display = "none";
    if (widget.inputEl?.style) widget.inputEl.style.display = "none";
}

app.registerExtension({
    name: "Umi.MossLayoutStudio",

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData?.name !== NODE_TYPE) return;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            onNodeCreated?.apply(this, arguments);
            ensureStyles();
            hideLayoutWidget(this);
            this.addWidget("button", "Open Layout Studio", null, () => studio.show(this));
            if (typeof this.addDOMWidget === "function") {
                const host = el("div", { className: "umi-ls-mini", onclick: () => studio.show(this) });
                const mini = this.addDOMWidget("umi_layout_preview", "div", host, { serialize: false, hideOnZoom: false });
                mini.computeSize = () => [this.size?.[0] ?? 260, 190];
                mini.options = { ...mini.options, getMinHeight: () => 190, getMaxHeight: () => 190 };
                this.__umiLayoutRefresh = () => paintMini(this, host);
                this.__umiLayoutRefresh();
            }
        };

        // Saved values land after onNodeCreated.
        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            onConfigure?.apply(this, arguments);
            hideLayoutWidget(this);
            this.__umiLayoutRefresh?.();
        };
    },
});

export { MossLayoutStudio, NODE_TYPE };
