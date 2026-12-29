export type SourceInfo = { label: string; detail?: string; href?: string };

// Titles for the demo corpus. Unknown arXiv IDs fall back to "arXiv:<id>".
const ARXIV_TITLES: Record<string, string> = {
  "1706.03762": "Attention Is All You Need",
  "1810.04805": "BERT: Pre-training of Deep Bidirectional Transformers",
  "2005.14165": "Language Models are Few-Shot Learners (GPT-3)",
  "2001.08361": "Scaling Laws for Neural Language Models",
  "2302.13971": "LLaMA: Open and Efficient Foundation Language Models",
  "2005.11401": "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks",
  "2004.04906": "Dense Passage Retrieval for Open-Domain Question Answering",
  "2310.11511": "Self-RAG: Learning to Retrieve, Generate, and Critique",
  "2004.12832": "ColBERT: Efficient and Effective Passage Search",
  "2307.03172": "Lost in the Middle: How Language Models Use Long Contexts",
  "2210.03629": "ReAct: Synergizing Reasoning and Acting in Language Models",
  "2302.04761": "Toolformer: Language Models Can Teach Themselves to Use Tools",
  "2303.11366": "Reflexion: Language Agents with Verbal Reinforcement Learning",
  "2203.02155": "Training Language Models to Follow Instructions with Human Feedback",
  "2305.18290": "Direct Preference Optimization",
  "2106.09685": "LoRA: Low-Rank Adaptation of Large Language Models",
  "2212.08073": "Constitutional AI: Harmlessness from AI Feedback",
  "2201.11903": "Chain-of-Thought Prompting Elicits Reasoning in Large Language Models",
  "2309.15217": "RAGAS: Automated Evaluation of Retrieval Augmented Generation",
  "2306.05685": "Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena",
};

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

export function describeSource(source: string): SourceInfo {
  let url: URL;
  try {
    url = new URL(source);
  } catch {
    return { label: source }; // a file name such as "report.pdf"
  }
  // Only plain web links become clickable (never javascript:, data:, file:, ...).
  if (url.protocol !== "http:" && url.protocol !== "https:") return { label: source };

  const host = url.hostname.replace(/^www\./, "");

  if (host === "arxiv.org") {
    const m = url.pathname.match(/^\/(?:pdf|abs)\/(.+?)(?:\.pdf)?$/);
    if (m) {
      const id = m[1];
      return {
        label: ARXIV_TITLES[id] ?? `arXiv:${id}`,
        detail: `arXiv:${id}`,
        href: `https://arxiv.org/abs/${id}`,
      };
    }
  }

  if (host.endsWith("wikipedia.org")) {
    const m = url.pathname.match(/^\/wiki\/(.+)$/);
    if (m) {
      return { label: `${safeDecode(m[1]).replace(/_/g, " ")} (Wikipedia)`, href: url.toString() };
    }
  }

  const path = url.pathname === "/" ? "" : url.pathname;
  return { label: `${host}${path}`, href: url.toString() };
}
