import { describe, expect, it } from "vitest";

import { answerParts, plainAnswer } from "./answer";

describe("an agent's answer", () => {
  it("shows marked words bold, without the stars", () => {
    expect(answerParts("A trim costs **17 EUR**, open **9 to 18**.")).toEqual([
      { text: "A trim costs ", bold: false },
      { text: "17 EUR", bold: true },
      { text: ", open ", bold: false },
      { text: "9 to 18", bold: true },
      { text: ".", bold: false },
    ]);
  });

  it("turns headings and star lists into plain lines", () => {
    expect(plainAnswer("## Prices\n* Haircut\n  * **Colour:** 93\n- Beard")).toBe(
      "Prices\n• Haircut\n  • Colour: 93\n- Beard",
    );
    expect(answerParts("# Prices\nText")[0]).toEqual({ text: "Prices", bold: true });
  });

  it("leaves everything else as written", () => {
    for (const s of [
      "2**3 and 4**5",
      "5 * 3",
      "**",
      "****",
      "a ** b ** c",
      "**open",
      "#1 choice",
      "<b>x</b>",
      "",
    ])
      expect(plainAnswer(s)).toBe(s);
  });
});
