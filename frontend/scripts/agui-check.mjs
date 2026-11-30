// Protocol check: drives the API with the official @ag-ui/client (event verification on).
import { HttpAgent } from "@ag-ui/client";
const BASE = process.argv[2] ?? "http://127.0.0.1:8799";
const j = (r) => r.json();
const counts = {};
function sub(label) {
  return {
    onEvent: ({ event }) => { counts[event.type] = (counts[event.type] ?? 0) + 1; },
    onRunErrorEvent: ({ event }) => console.log(label, "RUN_ERROR", event.message),
    onRunFailed: ({ error }) => { console.log(label, "FAILED", error?.message); process.exitCode = 1; },
  };
}
async function attach(caseId, params = {}) {
  const agent = new HttpAgent({ url: `${BASE}/api/agui/workflow`, threadId: caseId });
  let fin = null;
  await agent.runAgent(params, { ...sub("workflow"), onRunFinishedEvent: ({ event }) => { fin = event; } });
  return fin;
}
const c = await fetch(`${BASE}/api/cases`, { method: "POST", headers: { "content-type": "application/json" },
  body: JSON.stringify({ request: "Due diligence on Acme Water Ltd as a potential supplier" }) }).then(j);
console.log("case", c.id);
let fin = await attach(c.id, { forwardedProps: { after_seq: 0 } });   // joins mid-run
const answers = { "diligence:confirm_brief": { action: "confirm" }, "diligence:approve_plan": { action: "approve" } };
for (let i = 0; i < 6; i++) {
  const intr = fin?.outcome?.interrupts?.[0];
  console.log("outcome", fin?.outcome?.type, intr?.reason ?? "");
  if (!intr || intr.reason === "diligence:review_report") break;
  fin = await attach(c.id, { resume: [{ interruptId: intr.id, status: "resolved", payload: answers[intr.reason] }] });
}
// assistant: question, then an action that needs approval
const bot = new HttpAgent({ url: `${BASE}/api/agui/copilot`, threadId: c.id });
bot.messages.push({ id: "u1", role: "user", content: "What is the status?" });
await bot.runAgent({}, sub("copilot"));
bot.messages.push({ id: "u2", role: "user", content: "Please accept the report." });
let approval = null;
await bot.runAgent({}, { ...sub("copilot"), onRunFinishedEvent: ({ event }) => { approval = event.outcome?.interrupts?.[0]; } });
console.log("approval", approval?.reason, approval?.metadata?.tool_name, "pending", bot.pendingInterrupts.length);
await bot.runAgent({ resume: [{ interruptId: approval.id, status: "resolved", payload: { approved: true } }] }, sub("copilot"));
console.log("assistant said:", bot.messages.at(-1)?.content?.slice(0, 80));
await new Promise((r) => setTimeout(r, 1500));
fin = await attach(c.id, {});
console.log("final", fin?.outcome?.type, fin?.result?.status);
console.log(JSON.stringify(counts));
