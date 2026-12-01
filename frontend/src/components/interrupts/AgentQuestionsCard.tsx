import { useMutation, useQueryClient } from "@tanstack/react-query";
import { MessageCircleQuestion } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import type { UserQuestion } from "@/lib/types";
import { Badge, Button, ErrorNote, Textarea } from "../ui";

/** Non-blocking questions the agents (reviewer, supervisor) asked the user. The investigation
 *  continues on the stated default assumption until the user answers. */
export function AgentQuestionsCard({ caseId, questions }: { caseId: string; questions: UserQuestion[] }) {
  return (
    <div className="bg-accent-soft/30 p-3">
      <div className="mb-2 flex items-center gap-2 text-[13.5px] font-semibold text-accent">
        <MessageCircleQuestion className="size-4" />The agents ask you
        <Badge className="ml-auto bg-accent-soft text-accent">does not block</Badge>
      </div>
      <div className="flex flex-col gap-2">
        {questions.map((u) => <QuestionItem key={u.id} caseId={caseId} u={u} />)}
      </div>
    </div>
  );
}

function QuestionItem({ caseId, u }: { caseId: string; u: UserQuestion }) {
  const [answer, setAnswer] = useState("");
  const qc = useQueryClient();
  const send = useMutation({
    mutationFn: (text: string) => api.answerUserQuestion(caseId, u.id, text),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["case", caseId] });
      qc.invalidateQueries({ queryKey: ["board", caseId] });
      qc.invalidateQueries({ queryKey: ["cases"] });
    },
  });
  if (send.isSuccess) {
    return <div className="rounded-md bg-panel px-3 py-2 text-[12px] text-good">
      {u.id} answered; the supervisor receives it in its next round.
    </div>;
  }
  const useDefault = `Proceed with your assumption: ${u.default_assumption}`;
  return (
    <div className="rounded-md bg-panel p-2.5 text-[12.5px]">
      <div className="mb-0.5 flex items-start gap-1.5">
        <span className="text-[11.5px] text-ink-3">{u.id}</span>
        <span className="flex-1 font-medium">{u.question}</span>
      </div>
      {u.default_assumption && (
        <div className="mb-1.5 text-[12px] text-ink-3">Until you answer, the agents assume: {u.default_assumption}</div>
      )}
      <form onSubmit={(e) => { e.preventDefault(); if (answer.trim()) send.mutate(answer.trim()); }}>
        <Textarea rows={2} value={answer} onChange={(e) => setAnswer(e.target.value)} placeholder="Your answer" />
        <div className="mt-1.5 flex justify-end gap-1.5">
          {u.default_assumption && (
            <Button size="sm" variant="outline" type="button" disabled={send.isPending}
                    onClick={() => send.mutate(useDefault)}>Keep the assumption</Button>
          )}
          <Button size="sm" variant="primary" type="submit" disabled={!answer.trim()} loading={send.isPending}>Answer</Button>
        </div>
      </form>
      <ErrorNote error={send.error} />
    </div>
  );
}
