import sys
import os
import json

# 1. Add E:\LegalGround root so imports work from inside eval/
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from dotenv import load_dotenv
from langsmith import traceable
from ragas import EvaluationDataset, evaluate
from ragas.metrics import Faithfulness, LLMContextRecall, LLMContextPrecisionWithReference
from ragas.llms import LangchainLLMWrapper
from langchain_google_genai import ChatGoogleGenerativeAI

from src.nyayasetu.pipeline.dual_tier import DualTierPipeline

load_dotenv()

# Initialize once so indexes/models aren't reloaded 20 times
pipeline = DualTierPipeline()

def load_jsonl(path: str, limit: int = 5) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for _, line in zip(range(limit), f) if line.strip()]

@traceable(name="dual_layer_rag_pipeline", metadata={"version": "v1_baseline"})
def run_your_rag(question: str, top_k: int = 3) -> dict:
    res = pipeline.run(query=question, top_k=top_k)

    # Extract answer string safely
    answer = res.get("answer") or res.get("response") or str(res)

    # Extract list of chunk texts safely
    raw_docs = res.get("retrieved_sections") or []
    contexts = []
    for d in raw_docs:
        if isinstance(d, str):
            contexts.append(d)
        elif isinstance(d, dict):
            text = d.get("text") or d.get("content") or d.get("page_content") or str(d)
            contexts.append(text)
        else:
            contexts.append(getattr(d, "page_content", str(d)))

    return {"answer": answer, "contexts": contexts, "_keys": list(res.keys())}

def main():
    raw_data = load_jsonl("eval/golden/dev.jsonl", limit=5)
    print(f"Loaded {len(raw_data)} rows from eval/golden/dev.jsonl")

    samples = []
    for i, item in enumerate(raw_data):
        q = item["question"]
        pts = item["expected_points"]
        reference = "\n".join(pts) if isinstance(pts, list) else str(pts)

        out = run_your_rag(q)
        if i == 0:
            print(f"[Debug] DualTierPipeline.run() returned keys: {out['_keys']}")
            print(f"[Debug] Extracted {len(out['contexts'])} context chunks")

        samples.append({
            "user_input": q,
            "retrieved_contexts": out["contexts"],
            "response": out["answer"],
            "reference": reference,
        })

    eval_dataset = EvaluationDataset.from_list(samples)
    judge_llm = LangchainLLMWrapper(
    ChatGoogleGenerativeAI(model="gemini-3.5-flash-lite", temperature=0)
)
    
    metrics = [Faithfulness(), LLMContextRecall(), LLMContextPrecisionWithReference()]

    print("Running Ragas evaluation...")
    result = evaluate(dataset=eval_dataset, metrics=metrics, llm=judge_llm)
    df = result.to_pandas()
    df.to_csv("eval/baseline_results.csv", index=False)

    print("\n=== Baseline Scores ===")
    print(result)
    print("\nSaved to eval/baseline_results.csv")

if __name__ == "__main__":
    main()