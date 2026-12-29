import re
import sys
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.generate import NO_ANSWER, SYSTEM_PROMPT, call_llm, format_context
from app.retrieval import retrieve

MAX_REWRITES = 2


class RAGState(TypedDict, total=False):
    question: str  # the user's original question
    query: str  # the current search query (changes when rewritten)
    chunks: list[dict]  # everything retrieved
    relevant: list[dict]  # chunks the grader kept
    attempts: int  # how many rewrites so far
    answer: str
    sources: list[dict]
    model: str | None


def retrieve_node(state: RAGState) -> dict:
    return {"chunks": retrieve(state["query"], k=8)}


def grade_node(state: RAGState) -> dict:
    chunks = state["chunks"]
    if not chunks:
        return {"relevant": []}

    numbered = "\n\n".join(
        f"[{i}] {c['content'][:600]}" for i, c in enumerate(chunks, 1)
    )
    prompt = (
        f"Question: {state['question']}\n\nPassages:\n{numbered}\n\n"
        "Which passages contain information that helps answer the question? "
        "Reply with only the passage numbers separated by commas (for example: 1, 3), "
        "or the word NONE."
    )
    text, _ = call_llm([{"role": "user", "content": prompt}])

    if not text:  # grader failed: keep everything, the answer prompt still guards us
        return {"relevant": chunks}
    nums = {int(n) for n in re.findall(r"\d+", text) if 1 <= int(n) <= len(chunks)}
    if nums:
        return {"relevant": [chunks[n - 1] for n in sorted(nums)]}
    return {"relevant": []}


def rewrite_node(state: RAGState) -> dict:
    prompt = (
        "The search query below did not find relevant passages.\n"
        f"Original question: {state['question']}\n"
        f"Last query: {state['query']}\n"
        "Write one improved search query using different keywords or key terms. "
        "Reply with the query only, no explanation."
    )
    text, _ = call_llm([{"role": "user", "content": prompt}])
    lines = text.strip().splitlines()
    new_query = lines[0].strip(' "') if lines else state["question"]
    return {
        "query": new_query or state["question"],
        "attempts": state.get("attempts", 0) + 1,
    }


def generate_node(state: RAGState) -> dict:
    docs = state["relevant"][:5]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Context:\n{format_context(docs)}\n\nQuestion: {state['question']}",
        },
    ]
    text, model = call_llm(messages)
    if not text:
        return {
            "answer": "The model returned an empty response. Please try again.",
            "sources": [],
            "model": model,
        }
    sources = (
        []
        if NO_ANSWER in text
        else [
            {
                "n": i,
                "source": c["metadata"].get("source"),
                "page": c["metadata"].get("page"),
            }
            for i, c in enumerate(docs, 1)
        ]
    )
    return {"answer": text, "sources": sources, "model": model}


def give_up_node(state: RAGState) -> dict:
    return {"answer": NO_ANSWER, "sources": []}


def route_after_grade(state: RAGState) -> str:
    if state["relevant"]:
        return "generate"
    if state.get("attempts", 0) < MAX_REWRITES:
        return "rewrite"
    return "give_up"


builder = StateGraph(RAGState)
builder.add_node("retrieve", retrieve_node)
builder.add_node("grade", grade_node)
builder.add_node("rewrite", rewrite_node)
builder.add_node("generate", generate_node)
builder.add_node("give_up", give_up_node)

builder.add_edge(START, "retrieve")
builder.add_edge("retrieve", "grade")
builder.add_conditional_edges(
    "grade",
    route_after_grade,
    {"generate": "generate", "rewrite": "rewrite", "give_up": "give_up"},
)
builder.add_edge("rewrite", "retrieve")  # the loop
builder.add_edge("generate", END)
builder.add_edge("give_up", END)

graph = builder.compile()


def run(question: str) -> dict:
    return graph.invoke({"question": question, "query": question, "attempts": 0})


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "What is LoRA?"
    state: dict = {}
    for update in graph.stream(
        {"question": q, "query": q, "attempts": 0}, stream_mode="updates"
    ):
        for node, out in update.items():
            state.update(out)
            extra = ""
            if node == "grade":
                extra = f" ({len(out['relevant'])} relevant)"
            elif node == "rewrite":
                extra = f" -> new query: {out['query']!r}"
            print(f"step: {node}{extra}")

    print("\n" + state["answer"])
    if state.get("sources"):
        print("\nSources:")
        for s_ in state["sources"]:
            page = f" p.{s_['page']}" if s_["page"] is not None else ""
            print(f"  [{s_['n']}] {s_['source']}{page}")
    print(f"\n(model: {state.get('model')})")