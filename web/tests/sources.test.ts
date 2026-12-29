import { describe, expect, it } from "vitest";
import { describeSource } from "@/lib/sources";

describe("describeSource", () => {
  it("labels known arXiv papers and links to the abstract page", () => {
    expect(describeSource("https://arxiv.org/pdf/2106.09685")).toEqual({
      label: "LoRA: Low-Rank Adaptation of Large Language Models",
      detail: "arXiv:2106.09685",
      href: "https://arxiv.org/abs/2106.09685",
    });
  });

  it("falls back to the arXiv id for unknown papers and handles .pdf and versions", () => {
    expect(describeSource("https://arxiv.org/pdf/2501.00001v2.pdf")).toMatchObject({
      label: "arXiv:2501.00001v2",
      href: "https://arxiv.org/abs/2501.00001v2",
    });
  });

  it("labels Wikipedia pages", () => {
    expect(describeSource("https://en.wikipedia.org/wiki/Large_language_model")).toEqual({
      label: "Large language model (Wikipedia)",
      href: "https://en.wikipedia.org/wiki/Large_language_model",
    });
  });

  it("shows plain file names without a link", () => {
    expect(describeSource("report.pdf")).toEqual({ label: "report.pdf" });
  });

  it("never links non-web protocols", () => {
    expect(describeSource("javascript:alert(1)").href).toBeUndefined();
    expect(describeSource("file:///etc/passwd").href).toBeUndefined();
  });

  it("links other web pages", () => {
    expect(describeSource("https://www.example.com/docs/a")).toEqual({
      label: "example.com/docs/a",
      href: "https://www.example.com/docs/a",
    });
  });
});
