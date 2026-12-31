"""
scripts/run_golden_gemini_benchmark.py

Runs the 150-question golden test set through Google Gemini (gemini-3.8-flash)
in batches of 40 questions per prompt, with a mandatory 5-second pause between sets.
Uses minimal token output format (compact JSON) to preserve quota and avoid limits.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from google import genai

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    raise ValueError("GEMINI_API_KEY is not set in environment or .env file.")

INPUT_FILE = PROJECT_ROOT / "eval" / "golden_test.jsonl"
OUTPUT_JSON = PROJECT_ROOT / "eval" / "results" / "gemini_golden_test_results.json"
OUTPUT_MD = PROJECT_ROOT / "eval" / "results" / "gemini_golden_test_results.md"
LOG_FILE = PROJECT_ROOT / "eval" / "results" / "gemini_run.log"
OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)


def log(msg: str):
    print(msg, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as lf:
        lf.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")


def load_dataset(file_path: Path):
    items = []
    with open(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def build_batch_prompt(batch: list) -> str:
    lines = [
        "Answer each of the following Indian Criminal Law questions (BNS, BNSS, BSA, IPC, CrPC, COI).",
        "Return ONLY a valid JSON array of objects with keys: 'id', 'sections', 'answer'.",
        "STRICT REQUIREMENTS:",
        "- 'id': The exact question ID string (e.g. 'DL-041').",
        "- 'sections': List of applicable section IDs like ['BNS-141'], ['IPC-302'], ['BNS-103'].",
        "- 'answer': Exactly 1 short sentence (maximum 15 words) summarizing the provision and penalty.",
        "Keep each answer under 15 words to minimize tokens.",
        "\nQuestions:\n",
    ]
    for item in batch:
        lines.append(f"[{item['id']}] {item['question']}")
    return "\n".join(lines)


def parse_gemini_json(raw_text: str) -> list:
    cleaned = raw_text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    if cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)
    except Exception:
        pass

    # If closing bracket was cut off, close at the last valid complete object
    if cleaned.startswith("["):
        last_brace = cleaned.rfind("}")
        if last_brace != -1:
            try:
                return json.loads(cleaned[:last_brace + 1] + "]")
            except Exception:
                pass

    # Regex fallback to extract individual JSON objects
    recovered = []
    pattern = re.compile(r'\{\s*"id"\s*:\s*"([^"]+)"\s*,\s*"sections"\s*:\s*(\[[^\]]*\])\s*,\s*"answer"\s*:\s*"([^"]*)"', re.DOTALL)
    for m in pattern.finditer(cleaned):
        try:
            sec_list = json.loads(m.group(2))
            recovered.append({
                "id": m.group(1),
                "sections": sec_list,
                "answer": m.group(3).strip(),
            })
        except Exception:
            pass

    if recovered:
        return recovered

    raise ValueError(f"Failed to parse JSON response ({len(cleaned)} chars).")


def run_benchmark():
    log("=" * 65)
    log("NyayaSetu Golden Benchmark — Google Gemini Batch Execution")
    log("=" * 65)

    client = genai.Client(api_key=GEMINI_API_KEY)
    items = load_dataset(INPUT_FILE)
    total_qns = len(items)
    log(f"Loaded {total_qns} questions from {INPUT_FILE}")

    batch_size = 40
    batches = [items[i:i + batch_size] for i in range(0, total_qns, batch_size)]
    log(f"Total batches to process: {len(batches)} (Batch size: {batch_size})")

    results_by_id = {}
    tokens_total = 0
    start_time = time.time()

    for idx, batch in enumerate(batches, 1):
        log(f"\n---> Processing Batch {idx}/{len(batches)} ({len(batch)} questions)...")
        prompt = build_batch_prompt(batch)

        models_to_try = ["gemini-3.8-flash", "gemini-flash-latest", "gemini-3.5-flash"]
        resp = None
        used_model = None

        for attempt in range(1, 4):
            for m in models_to_try:
                try:
                    log(f"Attempting with model: {m} (Attempt {attempt})...")
                    resp = client.models.generate_content(
                        model=m,
                        contents=prompt,
                        config={
                            "system_instruction": (
                                "You are an authoritative Indian legal expert specializing in BNS, BNSS, BSA, IPC, CrPC, and Constitution of India. "
                                "You answer scenario and direct legal questions with high statutory precision and concise phrasing."
                            ),
                            "response_mime_type": "application/json",
                            "temperature": 0.0,
                            "max_output_tokens": 4096,
                        },
                    )
                    used_model = m
                    break
                except Exception as e:
                    log(f"Model {m} failed (Attempt {attempt}): {e}")
                    time.sleep(3)
            if resp:
                break

        if resp and resp.text:
            batch_tokens = 0
            if hasattr(resp, "usage_metadata") and resp.usage_metadata:
                batch_tokens = getattr(resp.usage_metadata, "total_token_count", 0)
                tokens_total += batch_tokens
            log(f"Batch {idx} response received from {used_model} ({batch_tokens} tokens used).")

            try:
                parsed_list = parse_gemini_json(resp.text)
                for item in parsed_list:
                    qid = item.get("id")
                    if qid:
                        results_by_id[qid] = item
                log(f"Batch {idx} successfully parsed ({len(parsed_list)} answers).")
            except Exception as pe:
                log(f"JSON parse error for Batch {idx}: {pe}")
                for q in batch:
                    results_by_id[q["id"]] = {
                        "id": q["id"],
                        "sections": [],
                        "answer": f"Parse error: {pe}",
                    }
        else:
            log(f"Batch {idx} failed across all model attempts.")
            for q in batch:
                results_by_id[q["id"]] = {
                    "id": q["id"],
                    "sections": [],
                    "answer": "Failed across all model attempts",
                }

        # Wait minimum 5 seconds before asking another set (as requested by user)
        if idx < len(batches):
            log("Pausing 5 seconds before next batch...")
            time.sleep(5.5)

    duration = time.time() - start_time
    log("\n" + "=" * 65)
    log(f"Benchmark finished in {duration:.1f}s. Total tokens: ~{tokens_total}")
    log("=" * 65)

    # Evaluation against ground truth
    type_stats = {}
    matched_sections_total = 0
    eval_records = []

    for item in items:
        qid = item["id"]
        qtype = item.get("type", "unknown")
        expected_sections = [s.upper().replace(" ", "") for s in item.get("expected_section_ids", [])]
        pred_obj = results_by_id.get(qid, {})
        pred_sections = pred_obj.get("sections", [])
        pred_norm = [s.upper().replace(" ", "") for s in pred_sections]

        # Check section match (at least one expected section matched or substring matched)
        matched = False
        if not expected_sections:
            matched = True  # unanswerable / no specific section
        else:
            for exp in expected_sections:
                if any(exp in p or p in exp for p in pred_norm):
                    matched = True
                    break

        if matched:
            matched_sections_total += 1

        if qtype not in type_stats:
            type_stats[qtype] = {"total": 0, "correct": 0}
        type_stats[qtype]["total"] += 1
        if matched:
            type_stats[qtype]["correct"] += 1

        eval_records.append({
            "id": qid,
            "type": qtype,
            "question": item["question"],
            "expected_sections": item.get("expected_section_ids", []),
            "predicted_sections": pred_sections,
            "predicted_answer": pred_obj.get("answer", ""),
            "section_matched": matched,
        })

    accuracy = (matched_sections_total / total_qns) * 100 if total_qns else 0.0

    output_data = {
        "model": "gemini-3.8-flash",
        "dataset": "eval/golden_test.jsonl",
        "total_questions": total_qns,
        "matched_sections": matched_sections_total,
        "accuracy_pct": round(accuracy, 2),
        "type_breakdown": type_stats,
        "tokens_total": tokens_total,
        "duration_seconds": round(duration, 2),
        "results": eval_records,
    }

    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(output_data, f, indent=2, ensure_ascii=False)
    print(f"Saved full JSON results to: {OUTPUT_JSON}")

    # Generate Markdown summary
    md_lines = [
        "# Gemini 3.8 Flash Golden Test Benchmark Results",
        f"- **Model**: `gemini-3.8-flash`",
        f"- **Dataset**: `eval/golden_test.jsonl` ({total_qns} questions)",
        f"- **Overall Section Accuracy**: **{accuracy:.1f}%** ({matched_sections_total}/{total_qns})",
        f"- **Execution Time**: {duration:.1f}s",
        f"- **Estimated Tokens Used**: {tokens_total}",
        "\n## Accuracy by Question Type\n",
        "| Question Type | Correct | Total | Accuracy |",
        "|---|---|---|---|",
    ]
    for qtype, stats in sorted(type_stats.items()):
        pct = (stats['correct'] / stats['total']) * 100 if stats['total'] else 0
        md_lines.append(f"| `{qtype}` | {stats['correct']} | {stats['total']} | {pct:.1f}% |")

    md_lines.append("\n## Sample Evaluated Outputs (First 10)\n")
    for r in eval_records[:10]:
        status = "✅ PASS" if r["section_matched"] else "❌ MISMATCH"
        md_lines.append(f"### [{r['id']}] {r['question']}")
        md_lines.append(f"- **Type**: `{r['type']}` | **Status**: {status}")
        md_lines.append(f"- **Expected**: `{r['expected_sections']}`")
        md_lines.append(f"- **Predicted Sections**: `{r['predicted_sections']}`")
        md_lines.append(f"- **Answer**: {r['predicted_answer']}\n")

    with open(OUTPUT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))
    print(f"Saved Markdown report to: {OUTPUT_MD}")
    print("\nBenchmark completed successfully!")


if __name__ == "__main__":
    run_benchmark()
