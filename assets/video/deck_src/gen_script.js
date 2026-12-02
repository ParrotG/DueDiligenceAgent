const fs = require("fs");
const { MEMBERS, CONTRIB, AI_STATEMENT, SLIDES } = require("./content.js");
const CLIPS = {
  "Right subject, curated context": "03_new_case_and_clarify.webm",
  "Routing and task breakdown": "07_board_and_supervisor_note.webm",
  "Tools built for an LLM": "06_investigation_live_agents.webm",
  "In-context learning from use": "10_compare_and_memory.webm",
  "Humans where judgement matters": "05_scope_checkpoint.webm",
  "Review, revise, ask": "09_annotation_and_revision.webm, 11_case_assistant_mcp.webm",
  "Refuse early, check what goes out": "02_guardrail_refusals.webm",
};
const words = (t) => (t || "").split(/\s+/).filter(Boolean).length;
let total = 0;
const out = [];
out.push("# DiligenceBrief: video script (CA6123 group project)", "",
  "Generated together with the slide deck `DiligenceBrief_video_slides.pptx`. The narration is also in the deck's",
  "speaker notes. Sections follow the deliverables in §3 of the assignment brief.", "",
  "| Member | Name | Presents |", "|---|---|---|",
  ...Object.entries(MEMBERS).map(([k, m]) => `| ${k} | ${m.name} | ${m.part} |`), "");
let section = null, n = 0;
const body = [];
for (const s of SLIDES) {
  n += 1;
  if (s.section !== section) { section = s.section; body.push("", `## ${section}`, ""); }
  body.push(`### Slide ${n}: ${s.title || "Cover"}`, "");
  const who = s.presenter === "all" ? "all members" : s.presenter ? `${s.presenter} · ${MEMBERS[s.presenter].name}` : "no narration";
  const imgs = s.img ? [s.img] : s.imgs || [];
  body.push(`*Presenter:* ${who}`);
  if (imgs.length) body.push(`*On screen:* ${imgs.map((i) => "`figures/" + i + "`").join(", ")}` +
                             (CLIPS[s.title] ? ` (or clip \`../videos/${CLIPS[s.title]}\`)` : ""));
  let say = s.say || "";
  if (s.contribution) say = `**${MEMBERS[s.presenter].intro}** ` + say;
  total += words(say.replace(/\*\*/g, ""));
  body.push("", say ? "> " + say : "_(shown briefly at the end, no narration)_", "");
}
out.push(`Spoken words: about ${total} (≈${(total / 140).toFixed(1)} min at 140 words/min); with slide changes and`,
  "short demo clips the video runs about 10–11 minutes, under the 12-minute limit.", "", ...body);
out.push("## Team contributions (shown on the closing slide, not narrated)", "",
  "| | Member | Part presented | Main contributions |", "|---|---|---|---|",
  ...CONTRIB.map(([k, name, part, work]) => `| ${k} | ${name} | ${part} | ${work} |`), "",
  "## Use of AI tools (final slide)", "", AI_STATEMENT, "",
  "## Recording checklist (brief §4)", "",
  "* Every member appears on screen and narrates their own part in their own voice (no synthetic speech).",
  "* One continuous video, at most 12:00; the final slide acknowledges AI tool use.",
  "* Figures in `figures/` are 16:9 crops readable at 1080p; diagrams can be re-rendered from `diagrams/*.html`.", "");
fs.writeFileSync("/home/gushucheng/CA6123/DiligenceBrief/assets/video/SCRIPT.md", out.join("\n"));
console.log("words", total);
