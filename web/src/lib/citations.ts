// Turns "[1]" and "[1, 2]" in an answer into markdown links (#cite-1) that the UI renders
// as clickable badges. Existing markdown links "[1](url)" and code blocks are left alone.
const CITATION = /\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\](?!\()/g;

export function linkCitations(markdown: string): string {
  return markdown
    .split(/(```[\s\S]*?```)/g)
    .map((part, i) =>
      i % 2 === 1
        ? part
        : part.replace(CITATION, (_m, nums: string) =>
            nums
              .split(",")
              .map((n) => `[${n.trim()}](#cite-${n.trim()})`)
              .join(" "),
          ),
    )
    .join("");
}
