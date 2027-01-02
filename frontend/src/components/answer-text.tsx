import { answerParts } from "@/lib/answer";

/** What an agent wrote, with its important words in bold. The parent keeps the line breaks. */
export function AnswerText({ text }: { text: string }) {
  return answerParts(text).map((p, i) => (p.bold ? <strong key={i}>{p.text}</strong> : p.text));
}
