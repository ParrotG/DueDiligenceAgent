// Build assets/video/DiligenceBrief_video_slides.pptx from content.js.
const fs = require("fs");
const path = require("path");
const pptxgen = require("pptxgenjs");
const { applyTheme } = require(process.env.SKILL + "/scripts/apply_theme.js");
const { MEMBERS, CONTRIB, AI_STATEMENT, SLIDES } = require("./content.js");

const FIG = "/home/gushucheng/CA6123/DiligenceBrief/assets/video/figures";
const OUT = "/home/gushucheng/CA6123/DiligenceBrief/assets/video/DiligenceBrief_video_slides.pptx";

const THEME = {
  name: "DiligenceBrief", headFontFace: "Cambria", bodyFontFace: "Calibri",
  colors: { dk1: "1B2333", lt1: "FFFFFF", dk2: "14213D", lt2: "EEF2F7",
            accent1: "C8811A", accent2: "1F5FBF", accent3: "6B46C1", accent4: "1E8A5A", accent5: "C66A12",
            accent6: "C0392B", hlink: "1F5FBF", folHlink: "6B46C1" },
};
const STAGE = { Overview: "accent1", Perceive: "accent2", Reason: "accent3", Action: "accent4", Learn: "accent5",
                Human: "accent1", Guardrail: "accent6" };

const pres = new pptxgen();
pres.layout = "LAYOUT_16x9";               // 10 x 5.625 in
pres.theme = { headFontFace: THEME.headFontFace, bodyFontFace: THEME.bodyFontFace };
pres.title = "DiligenceBrief: CA6123 group project";
pres.author = "CA6123 group: Gao Yaokun, Gu Shucheng, Guo Yunqi, Hu Jintian";
const C = pres.SchemeColor;

pres.defineSlideMaster({
  title: "Cover", background: { color: THEME.colors.dk2 }, objects: [],
});
pres.defineSlideMaster({
  title: "Content", background: { color: "FFFFFF" },
  objects: [
    { placeholder: { options: { name: "title", type: "title", x: 0.5, y: 0.5, w: 9, h: 0.62, fontFace: THEME.headFontFace,
                                fontSize: 28, bold: true, color: C.text1, valign: "middle", align: "left", margin: 0 }, text: "" } },
    { text: { text: "DiligenceBrief · CA6123 group project", options: { x: 0.5, y: 5.27, w: 5, h: 0.25, fontSize: 9,
                                                                       color: "6B7A90", margin: 0 } } },
  ],
  slideNumber: { x: 9.0, y: 5.27, w: 0.5, h: 0.25, fontSize: 9, color: "6B7A90", align: "right" },
});
pres.defineSlideMaster({
  title: "Dark", background: { color: THEME.colors.dk2 },
  objects: [
    { placeholder: { options: { name: "title", type: "title", x: 0.5, y: 0.5, w: 9, h: 0.62, fontFace: THEME.headFontFace,
                                fontSize: 28, bold: true, color: C.background1, valign: "middle", align: "left", margin: 0 }, text: "" } },
  ],
  slideNumber: { x: 9.0, y: 5.27, w: 0.5, h: 0.25, fontSize: 9, color: "AAB4C3", align: "right" },
});

function pngSize(file) {
  const b = fs.readFileSync(file);
  return { w: b.readUInt32BE(16), h: b.readUInt32BE(20) };
}
function fit(file, x, y, w, h, align = "center") {
  const s = pngSize(file); const r = Math.min(w / s.w, h / s.h);
  const iw = s.w * r, ih = s.h * r;
  const ix = align === "left" ? x : align === "right" ? x + w - iw : x + (w - iw) / 2;
  return { x: ix, y: y + (h - ih) / 2, w: iw, h: ih };
}
function image(slide, name, box, align, alt) {
  const file = path.join(FIG, name);
  const p = fit(file, box.x, box.y, box.w, box.h, align);
  slide.addShape(pres.shapes.RECTANGLE, { x: p.x - 0.02, y: p.y - 0.02, w: p.w + 0.04, h: p.h + 0.04,
    fill: { color: C.background2 }, line: { color: "C9D1DC", width: 0.75 }, objectName: "frame " + name,
    shadow: { type: "outer", color: "1B2333", opacity: 0.18, blur: 6, offset: 2, angle: 90 } });
  slide.addImage({ path: file, ...p, altText: alt || name, objectName: name });
  return p;
}
function header(slide, s) {
  const color = C[STAGE[s.stage] || "accent1"];
  if (s.stage) {
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 0.5, y: 0.22, w: 1.35, h: 0.26, rectRadius: 0.06,
      fill: { color }, line: { color }, objectName: "stage pill" });
    slide.addText(s.stage === "Human" ? "Human" : s.stage, { x: 0.5, y: 0.22, w: 1.35, h: 0.26, fontSize: 10, bold: true,
      color: C.background1, align: "center", valign: "middle", margin: 0, isTextBox: true, objectName: "stage" });
  }
  if (s.presenter && s.presenter !== "all") {
    const m = MEMBERS[s.presenter];
    slide.addText(`${s.presenter} · ${m.name}  |  ${s.section}`, { x: 4.5, y: 0.22, w: 5, h: 0.26, fontSize: 10,
      color: "6B7A90", align: "right", valign: "middle", margin: 0, isTextBox: true, objectName: "presenter" });
  }
  slide.addText(s.title, { placeholder: "title" });
}
function points(slide, list, color, x, y, w, h) {
  const gap = 0.18, ch = (h - gap * (list.length - 1)) / list.length;
  list.forEach(([head, body], i) => {
    const cy = y + i * (ch + gap);
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: cy, w, h: ch, rectRadius: 0.08,
      fill: { color: C.background2 }, line: { color: C.background2 }, objectName: `card ${i + 1}` });
    slide.addShape(pres.shapes.OVAL, { x: x + 0.18, y: cy + ch / 2 - 0.2, w: 0.4, h: 0.4, fill: { color },
      line: { color }, objectName: `badge ${i + 1}` });
    slide.addText(String(i + 1), { x: x + 0.18, y: cy + ch / 2 - 0.2, w: 0.4, h: 0.4, fontSize: 14, bold: true,
      color: C.background1, align: "center", valign: "middle", margin: 0, isTextBox: true });
    slide.addText([{ text: head, options: { bold: true, fontSize: 15, color: C.text1, breakLine: true } },
                   { text: body, options: { fontSize: 13, color: "4A5568" } }],
      { x: x + 0.75, y: cy + 0.05, w: w - 0.9, h: ch - 0.1, valign: "middle", margin: 0, isTextBox: true,
        paraSpaceAfter: 2, objectName: `point ${i + 1}` });
  });
}
function caption(slide, text, x, y, w, align = "center") {
  slide.addText(text, { x, y, w, h: 0.3, fontSize: 11, italic: true, color: "4A5568", align, margin: 0, isTextBox: true });
}
function notes(slide, s) {
  const who = s.presenter === "all" ? "All members" : s.presenter ? `${s.presenter} (${MEMBERS[s.presenter].name})` : "";
  let text = s.say || "(No narration: shown briefly at the end.)";
  if (s.contribution) text = MEMBERS[s.presenter].intro + " " + text;
  slide.addNotes((who ? who + ": " : "") + text);
}

let current = null;
for (const s of SLIDES) {
  if (s.section !== current) { pres.addSection({ title: s.section }); current = s.section; }
  const master = ["cover", "ai"].includes(s.kind) ? (s.kind === "cover" ? "Cover" : "Dark") :
                 s.kind === "closing" ? "Dark" : "Content";
  const slide = pres.addSlide({ masterName: master, sectionTitle: s.section });
  const color = C[STAGE[s.stage] || "accent1"];

  if (s.kind === "cover") {
    slide.addText("CA6123 Agentic AI and Applications · Group project", { x: 0.6, y: 0.6, w: 8.8, h: 0.35, fontSize: 14,
      color: "C9D3E3", margin: 0, isTextBox: true });
    slide.addText("DiligenceBrief", { x: 0.6, y: 1.15, w: 8.8, h: 0.95, fontFace: THEME.headFontFace, fontSize: 54,
      bold: true, color: C.background1, margin: 0, isTextBox: true });
    slide.addText("A multi-agent team that writes cited due-diligence briefs from public sources",
      { x: 0.6, y: 2.12, w: 8.8, h: 0.5, fontSize: 20, italic: true, color: "F2C98A", margin: 0, isTextBox: true });
    Object.entries(MEMBERS).forEach(([k, m], i) => {
      const x = 0.6 + i * 2.2;
      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: 3.35, w: 2.0, h: 1.25, rectRadius: 0.08,
        fill: { color: "22324F" }, line: { color: "33476B" }, objectName: "member " + k });
      slide.addText([{ text: k, options: { fontSize: 20, bold: true, color: "F2C98A", breakLine: true } },
                     { text: m.name, options: { fontSize: 13, bold: true, color: C.background1, breakLine: true } },
                     { text: m.part, options: { fontSize: 11, color: "C9D3E3" } }],
        { x: x + 0.15, y: 3.42, w: 1.75, h: 1.1, valign: "top", margin: 0, isTextBox: true });
    });
  } else if (s.kind === "opening") {
    header(slide, s);
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 0.5, y: 1.35, w: 9, h: 1.3, rectRadius: 0.1,
      fill: { color: C.background2 }, line: { color: C.background2 }, objectName: "request card" });
    slide.addText([{ text: "User request", options: { fontSize: 12, bold: true, color: C.accent1, breakLine: true } },
                   { text: "“" + s.request + "”", options: { fontSize: 18, italic: true, color: C.text1 } }],
      { x: 0.8, y: 1.45, w: 8.4, h: 1.1, valign: "middle", margin: 0, isTextBox: true });
    s.stats.forEach(([n, label], i) => {
      const x = 0.5 + i * 3.05;
      slide.addText(n, { x, y: 3.0, w: 2.9, h: 1.0, fontFace: THEME.headFontFace, fontSize: 60, bold: true,
        color: C.accent1, margin: 0, isTextBox: true });
      slide.addText(label, { x, y: 4.0, w: 2.9, h: 0.4, fontSize: 15, color: "4A5568", margin: 0, isTextBox: true });
    });
  } else if (s.kind === "figure") {
    header(slide, s);
    image(slide, s.img, { x: 0.5, y: 1.25, w: 9, h: 3.9 });
  } else if (s.kind === "two") {
    header(slide, s);
    const ws = [3.9, 4.9];
    let x = 0.5;
    s.imgs.forEach((img, i) => {
      const p = image(slide, img, { x, y: 1.35, w: ws[i], h: 3.3 });
      caption(slide, s.caps[i], x, p.y + p.h + 0.12, ws[i]);
      x += ws[i] + 0.2;
    });
  } else if (s.kind === "split") {
    header(slide, s);
    const iw = s.wide ? 5.3 : 3.7;
    image(slide, s.img, { x: 0.5, y: 1.25, w: iw, h: 3.9 }, "left");
    points(slide, s.points, color, 0.5 + iw + 0.35, 1.35, 9 - iw - 0.35, 3.7);
  } else if (s.kind === "loop") {
    header(slide, s);
    const w = 2.05, gap = 0.27;
    s.steps.forEach(([head, body], i) => {
      const x = 0.5 + i * (w + gap);
      const stepColor = i === 3 ? C.accent6 : color;
      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: 1.55, w, h: 2.6, rectRadius: 0.1,
        fill: { color: C.background2 }, line: { color: C.background2 }, objectName: "step " + (i + 1) });
      slide.addShape(pres.shapes.OVAL, { x: x + w / 2 - 0.35, y: 1.8, w: 0.7, h: 0.7, fill: { color: stepColor },
        line: { color: stepColor } });
      slide.addText(String(i + 1), { x: x + w / 2 - 0.35, y: 1.8, w: 0.7, h: 0.7, fontSize: 22, bold: true,
        color: C.background1, align: "center", valign: "middle", margin: 0, isTextBox: true });
      slide.addText([{ text: head, options: { fontSize: 17, bold: true, color: C.text1, breakLine: true } },
                     { text: body, options: { fontSize: 13, color: "4A5568" } }],
        { x: x + 0.15, y: 2.65, w: w - 0.3, h: 1.4, align: "center", valign: "top", margin: 0, isTextBox: true });
      if (i < 3) slide.addShape(pres.shapes.RIGHT_ARROW, { x: x + w + 0.03, y: 2.72, w: 0.21, h: 0.26,
        fill: { color: "9AA8BB" }, line: { color: "9AA8BB" } });
    });
    slide.addText("Blocking comments go back to the supervisor; the rest become caveats in the report",
      { x: 0.5, y: 4.4, w: 9, h: 0.4, fontSize: 14, italic: true, color: "4A5568", margin: 0, isTextBox: true });
  } else if (s.kind === "stats") {
    header(slide, s);
    image(slide, s.img, { x: 0.5, y: 1.3, w: 5.4, h: 3.5 }, "left");
    s.stats.forEach(([n, label], i) => {
      const y = 1.3 + i * 1.2;
      slide.addText(n, { x: 6.3, y, w: 3.2, h: 0.7, fontFace: THEME.headFontFace, fontSize: 40, bold: true,
        color, margin: 0, isTextBox: true });
      slide.addText(label, { x: 6.3, y: y + 0.68, w: 3.2, h: 0.35, fontSize: 14, color: "4A5568", margin: 0, isTextBox: true });
    });
  } else if (s.kind === "three") {
    header(slide, s);
    const ws = [2.75, 3.6, 2.25];
    let x = 0.5;
    s.imgs.forEach((img, i) => {
      const p = image(slide, img, { x, y: 1.3, w: ws[i], h: 3.4 });
      caption(slide, s.caps[i], x, Math.max(p.y + p.h + 0.1, 4.75), ws[i]);
      x += ws[i] + 0.2;
    });
  } else if (s.kind === "stack") {
    header(slide, s);
    const a = image(slide, s.imgs[0], { x: 0.5, y: 1.3, w: 6.2, h: 1.25 }, "left");
    caption(slide, s.caps[0], 6.95, a.y + a.h / 2 - 0.3, 2.55, "left");
    const b = image(slide, s.imgs[1], { x: 0.5, y: 2.85, w: 6.2, h: 2.25 }, "left");
    caption(slide, s.caps[1], 6.95, b.y + b.h / 2 - 0.3, 2.55, "left");
  } else if (s.kind === "closing") {
    slide.addText(s.title, { placeholder: "title" });
    s.cols.forEach(([head, items], i) => {
      const x = 0.5 + i * 4.6;
      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: 1.35, w: 4.4, h: 3.55, rectRadius: 0.1,
        fill: { color: "22324F" }, line: { color: "33476B" }, objectName: head });
      slide.addText(head, { x: x + 0.3, y: 1.5, w: 3.8, h: 0.45, fontSize: 20, bold: true,
        color: i ? "F2C98A" : "9FD3A8", margin: 0, isTextBox: true });
      slide.addText(items.map((t, j) => ({ text: t, options: { bullet: true, breakLine: j < items.length - 1 } })),
        { x: x + 0.3, y: 2.05, w: 3.85, h: 2.7, fontSize: 15, color: C.background1, valign: "top", margin: 0,
          paraSpaceAfter: 8, isTextBox: true });
    });
  } else if (s.kind === "table") {
    header(slide, s);
    const hdr = ["", "Member", "Part presented", "Main contributions"].map((t) => ({ text: t,
      options: { bold: true, color: C.background1, fill: { color: "14213D" } } }));
    const rows = [hdr, ...CONTRIB.map(([k, name, part, work]) => [
      { text: k, options: { bold: true, color: C.accent1, align: "center" } },
      { text: name, options: { bold: true } }, { text: part }, { text: work }])];
    slide.addTable(rows, { x: 0.5, y: 1.3, w: 9, colW: [0.45, 1.45, 1.9, 5.2], fontSize: 12, color: "1B2333",
      border: { type: "solid", color: "C9D1DC", pt: 0.75 }, valign: "middle", margin: 0.06, rowH: [0.4, 0.85, 0.85, 0.85, 0.85] });
  } else if (s.kind === "ai") {
    slide.addText(s.title, { placeholder: "title" });
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 0.5, y: 1.55, w: 9, h: 2.1, rectRadius: 0.1,
      fill: { color: "22324F" }, line: { color: "33476B" }, objectName: "statement" });
    slide.addText(AI_STATEMENT, { x: 0.85, y: 1.7, w: 8.3, h: 1.8, fontSize: 22, color: C.background1, valign: "middle",
      margin: 0, isTextBox: true });
    slide.addText("Thank you", { x: 0.5, y: 4.2, w: 9, h: 0.6, fontFace: THEME.headFontFace, fontSize: 30, bold: true,
      color: "F2C98A", margin: 0, isTextBox: true });
  }
  notes(slide, s);
}

(async () => {
  await pres.writeFile({ fileName: OUT });
  await applyTheme(OUT, THEME);
  console.log("wrote", OUT);
})();
