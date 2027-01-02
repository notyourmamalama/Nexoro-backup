/** Models mark important words, headings and lists with stars and hashes. */

export type Part = { text: string; bold: boolean };

// shortcut: bold, headings and star lists only; use a markdown library when answers need tables or links
export function answerParts(text: string): Part[] {
  return text
    .replace(/^#{1,6} +(?:\*\*)?(.+?)(?:\*\*)?$/gm, "**$1**")
    .replace(/^([ \t]*)\* +/gm, "$1• ")
    .split(/(?<![\w*])\*\*(?=[^\s*])(.*?[^\s*])\*\*(?![\w*])/)
    .map((t, i) => ({ text: t, bold: i % 2 === 1 }))
    .filter((p) => p.text);
}

/** The same answer as plain text, for an email. */
export const plainAnswer = (text: string) =>
  answerParts(text)
    .map((p) => p.text)
    .join("");
