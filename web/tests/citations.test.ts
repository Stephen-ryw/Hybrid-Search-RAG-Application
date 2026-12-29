import { describe, expect, it } from "vitest";
import { linkCitations } from "@/lib/citations";

describe("linkCitations", () => {
  it("links single and multiple citations", () => {
    expect(linkCitations("LoRA is small [1].")).toBe("LoRA is small [1](#cite-1).");
    expect(linkCitations("Both agree [1, 2].")).toBe("Both agree [1](#cite-1) [2](#cite-2).");
    expect(linkCitations("Adjacent [1][2]")).toBe("Adjacent [1](#cite-1)[2](#cite-2)");
  });

  it("leaves real markdown links alone", () => {
    expect(linkCitations("See [2024](https://example.com)")).toBe("See [2024](https://example.com)");
  });

  it("leaves non-numeric brackets and code blocks alone", () => {
    expect(linkCitations("array[i] and [abc]")).toBe("array[i] and [abc]");
    const code = "```\nx = items[1]\n```";
    expect(linkCitations(`before [1]\n${code}\nafter [2]`)).toBe(
      `before [1](#cite-1)\n${code}\nafter [2](#cite-2)`,
    );
  });
});
