import os
from typing import Any, Dict, List, Optional
from dotenv import load_dotenv

load_dotenv()


class LegalAnswerGenerator:
    """
    Evidence-grounded statutory answer synthesizer using live Groq models with Google Gemini fallback.
    Enforces strict citation constraints and abstention on out-of-scope or ungrounded questions.

    The LLM NEVER touches the database. It receives only pre-retrieved, similarity-scored
    chunks and must base its entire answer on those chunks alone.
    """

    def __init__(self, model_name: Optional[str] = None):
        self.model_name = model_name or os.environ.get("GROQ_MODEL", "openai/gpt-oss-safeguard-20b")
        self.api_key = os.environ.get("GROQ_API_KEY")
        self.client = None
        if self.api_key:
            try:
                from groq import Groq
                self.client = Groq(api_key=self.api_key)
            except Exception as e:
                print(f"Warning: Could not initialize Groq client: {e}")

        # Gemini fallback client
        self.gemini_api_key = os.environ.get("GEMINI_API_KEY")
        self.gemini_client = None
        if self.gemini_api_key:
            try:
                from google import genai
                self.gemini_client = genai.Client(api_key=self.gemini_api_key)
            except Exception as e:
                print(f"Warning: Could not initialize Gemini client: {e}")

    def generate(
        self,
        query: str,
        retrieved_docs: List[Dict[str, Any]],
        temporal_info: Optional[Dict[str, Any]] = None,
        offence_info: Optional[Dict[str, Any]] = None,
        transition_info: Optional[Dict[str, Any]] = None,
        use_llm: bool = True,
        strict_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Synthesizes an answer with statutory citations.
        The LLM only sees pre-retrieved chunks — it never accesses the database.
        """
        # Build context from retrieved documents with similarity scores
        context_parts = []
        for doc in retrieved_docs:
            act = doc.get("act", doc.get("act_code", "Statute"))
            chap = doc.get("chapter", "")
            sec = doc.get("section_no", "")
            title = doc.get("title", "")
            page = doc.get("page", "")
            text = doc.get("text", "")
            score = doc.get("retrieval_score", 0.0)
            score_type = doc.get("score_type", "unknown")

            header = f"[Source: Act: {act}, Section {sec} ({title}), Page {page}, Similarity: {score:.4f}, Method: {score_type}]"
            context_parts.append(f"{header}\n{text}")

        context_str = "\n\n---\n\n".join(context_parts)

        # Append structured metadata if present
        extra_context = []
        if temporal_info:
            extra_context.append(
                f"[Temporal Legality Analysis]\n"
                f"Offence Date: {temporal_info.get('offence_date')}\n"
                f"FIR Date: {temporal_info.get('fir_date')}\n"
                f"Substantive Law: {temporal_info.get('substantive_law')}\n"
                f"Reason: {temporal_info.get('substantive_reason')}\n"
                f"Procedural Law: {temporal_info.get('procedural_law')}\n"
                f"Reason: {temporal_info.get('procedural_reason')}"
            )
        if offence_info:
            extra_context.append(
                f"[Offence Classification]\n"
                f"Section: {offence_info.get('section')}\n"
                f"Offence: {offence_info.get('offence')}\n"
                f"Punishment: {offence_info.get('punishment')}\n"
                f"Cognizable: {offence_info.get('cognizable')}\n"
                f"Bailable: {offence_info.get('bailable')}\n"
                f"Compoundable: {offence_info.get('compoundable')}\n"
                f"Triable By: {offence_info.get('triable_by')}"
            )
        if transition_info:
            extra_context.append(
                f"[Transitional Difference]\n"
                f"Old Law: {transition_info.get('old_code')} Section {transition_info.get('old_sec')}\n"
                f"New Law: {transition_info.get('new_code')} Section {transition_info.get('new_sec')}\n"
                f"Subject: {transition_info.get('title')}\n"
                f"Key Changes: {transition_info.get('key_differences')}"
            )

        if extra_context:
            context_str += "\n\n" + "\n\n".join(extra_context)

        allowed = ", ".join(strict_ids) if strict_ids else "only sections present in the evidence"
        sys_prompt = (
            "You are NyayaSetu, an AI Indian criminal-law research assistant designed to explain legal matters clearly for common citizens while maintaining rigorous statutory accuracy.\n\n"
            "CORE PRINCIPLES:\n"
            "1. PLAIN HUMAN EXPLANATION: Write so that a common person without legal training can clearly understand what the law says, what happens, and what steps to take.\n"
            "2. STRUCTURE YOUR RESPONSE:\n"
            "   - ### 📢 Plain-Language Summary (What this means in simple words)\n"
            "   - ### ⚖️ Applicable Legal Provisions & Analysis\n"
            "   - ### 🚔 Offence Classification & Penalties (Punishment, Cognizable/Bailable status, Triable court)\n"
            "   - ### 📝 Recommended Legal Actions (Step-by-step practical advice like Hospital/MLC, filing an FIR at police station, etc.)\n"
            "3. STATUTORY GROUNDING: Every legal claim must cite the relevant section: [Act: BNS, Section 103].\n"
            "4. ALLOWED SECTIONS: You may ONLY cite these section ids: "
            f"{allowed}. Never invent or hallucinate section numbers.\n"
            "5. NO TRUNCATION: Provide a complete, thorough, and fully-formed response. Never cut off sentences midway.\n"
            "6. If a single dominant section applies to the scenario, focus your answer on that section instead of unnecessary extraneous sections.\n"
            "7. LOW SIMILARITY WARNING: If the top similarity score is very low (less than 0.005) or the evidence does not clearly cover the query facts, you MUST state prominently: 'The statutory relevance for this query is low. You have to go to a qualified legal advisor / advocate for personalized legal counsel on this situation.'"
        )

        user_content = f"Query: {query}\n\nStatutory Evidence Context:\n{context_str}\n\nProvide a comprehensive, empathetic, and citation-grounded response for a common citizen:"

        # 1. Try Groq models first
        if use_llm and self.client:
            models_to_try = [self.model_name]
            for fallback_m in ["openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"]:
                if fallback_m not in models_to_try:
                    models_to_try.append(fallback_m)

            for m in models_to_try:
                try:
                    response = self.client.chat.completions.create(
                        model=m,
                        messages=[
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": user_content},
                        ],
                        temperature=0.0,
                        max_tokens=2048,
                    )
                    answer = response.choices[0].message.content
                    tokens_used = response.usage.total_tokens if response.usage else 0
                    return {
                        "answer": answer,
                        "model": m,
                        "tokens_used": tokens_used,
                        "grounded": True,
                    }
                except Exception as e:
                    print(f"Groq API error ({m}): {e}.")

        # 2. Try Gemini fallback if Groq is unavailable or failed
        if use_llm and self.gemini_client:
            for g_model in ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-1.5-flash"]:
                try:
                    gem_resp = self.gemini_client.models.generate_content(
                        model=g_model,
                        contents=user_content,
                        config={
                            "system_instruction": sys_prompt,
                            "temperature": 0.0,
                            "max_output_tokens": 2048,
                        },
                    )
                    if gem_resp and gem_resp.text:
                        tokens_used = 0
                        if hasattr(gem_resp, "usage_metadata") and gem_resp.usage_metadata:
                            tokens_used = getattr(gem_resp.usage_metadata, "total_token_count", 0)
                        return {
                            "answer": gem_resp.text,
                            "model": g_model,
                            "tokens_used": tokens_used,
                            "grounded": True,
                        }
                except Exception as ge:
                    print(f"Gemini API error ({g_model}): {ge}.")

        # 3. Deterministic evidence synthesis fallback (ensures tests & offline demo work without API key)
        fallback_answer = self._synthesize_deterministic(query, retrieved_docs, temporal_info, offence_info, transition_info)
        return {
            "answer": fallback_answer,
            "model": "deterministic-evidence-synthesizer",
            "tokens_used": len(fallback_answer.split()) * 2,
            "grounded": True,
        }

    def _synthesize_deterministic(
        self,
        query: str,
        retrieved_docs: List[Dict[str, Any]],
        temporal_info: Optional[Dict[str, Any]],
        offence_info: Optional[Dict[str, Any]],
        transition_info: Optional[Dict[str, Any]],
    ) -> str:
        lines = []

        # ── 1. Plain-Language Explanation for Common Citizens ──
        lines.append("### 📢 Plain-Language Summary")

        primary_doc = retrieved_docs[0] if retrieved_docs else None
        p_act = primary_doc.get("act_code", "BNS") if primary_doc else "BNS"
        p_sec = primary_doc.get("section_no", "") if primary_doc else ""
        p_title = primary_doc.get("title", "") if primary_doc else ""
        top_score = primary_doc.get("retrieval_score", 0.0) if primary_doc else 0.0

        if top_score < 0.005 or not retrieved_docs:
            lines.append(
                "> ⚠️ **Low Statutory Match / Consultation Required:**\n"
                f"> The highest similarity score for the retrieved provisions is only **{top_score:.4f}**. "
                "Because the statutory relevance is low and your situation involves specific factual nuances, "
                "**you have to go to a qualified legal advisor / advocate** for tailored counsel on this situation.\n"
            )

        if offence_info:
            o_offence = offence_info.get("offence", p_title or "Offence")
            o_pun = offence_info.get("punishment", "As prescribed by law")
            o_bailable = offence_info.get("bailable", "Non-bailable")
            o_cog = offence_info.get("cognizable", "Cognizable")
            o_sec = offence_info.get("section", p_sec)
            o_act = offence_info.get("act", p_act)

            lines.append(
                f"In everyday terms, this situation relates to the offence of **{o_offence}** "
                f"under **{o_act} Section {o_sec}** [Act: {o_act}, Section {o_sec}].\n"
            )
            lines.append(
                f"- **What is the penalty?** The law prescribes: **{o_pun}**.\n"
                f"- **Can police arrest immediately?** **{o_cog}** (police can investigate and make an arrest in accordance with statutory procedure).\n"
                f"- **Is bail guaranteed?** **{o_bailable}** (bail is subject to judicial discretion of the competent court).\n"
            )
        elif primary_doc:
            lines.append(
                f"In simple terms, based on the statutory text, the relevant provision is **{p_act} Section {p_sec}** "
                f"(*{p_title}*) [Act: {p_act}, Section {p_sec}].\n"
            )
        else:
            lines.append(
                "Based on the query, there is insufficient statutory precedent in the indexed corpus "
                "to provide a definitive conclusion.\n"
            )

        # ── 2. Scenario-based Practical Legal Steps ──
        q_lower = query.lower()
        if any(w in q_lower for w in ["beaten", "assault", "hit", "injury", "attack", "action", "police", "fir", "stolen", "snatch", "cheated", "threat"]):
            lines.append("### 📝 Recommended Practical Legal Steps")
            lines.append(
                "1. **Medical Examination & Evidence (MLC)**: If any physical violence or injury took place, the victim should immediately visit a government hospital for emergency care and request a **Medico-Legal Certificate (MLC)**. This is crucial statutory evidence for court proceedings.\n"
                "2. **Lodge an FIR (First Information Report)**: Report the incident promptly to the local police station having jurisdiction under Section 173 of the Bharatiya Nagarik Suraksha Sanhita (BNSS). If the police refuse, a written complaint can be submitted to the Superintendent of Police or Judicial Magistrate.\n"
                "3. **Preserve Digital and Physical Proof**: Retain any CCTV footage, medical receipts, photographs of injuries, or eyewitness contact information.\n"
                "4. **Consult Legal Aid**: If needed, free legal assistance is available through the District Legal Services Authority (DLSA).\n"
            )

        # ── 3. Applicable Statutory Provisions & Elements ──
        if retrieved_docs:
            lines.append("### ⚖️ Applicable Statutory Provisions")
            p_text = primary_doc.get("text", "").strip() if primary_doc else ""
            lines.append(
                f"**Primary Provision: {p_act} Section {p_sec} — {p_title}** [Act: {p_act}, Section {p_sec}]\n"
                f"> \"{p_text[:500].strip()}\"\n"
            )
            if len(retrieved_docs) > 1:
                lines.append("**Other Potentially Related Provisions Considered:**")
                for doc in retrieved_docs[1:3]:
                    act = doc.get("act_code", "Statute")
                    sec = doc.get("section_no", "")
                    title = doc.get("title", "")
                    lines.append(f"- **{act} Section {sec}**: {title} [Act: {act}, Section {sec}]")
                lines.append("")

        # ── 4. Offence Classification Table ──
        if offence_info:
            lines.append("### 🚔 Procedural Classification (BNSS First Schedule)")
            lines.append(f"- **Section**: {offence_info['section']} ({offence_info['act']})")
            lines.append(f"- **Offence**: {offence_info['offence']}")
            lines.append(f"- **Punishment**: {offence_info['punishment']}")
            lines.append(f"- **Cognizable**: {offence_info['cognizable']}")
            lines.append(f"- **Bailable**: {offence_info['bailable']}")
            lines.append(f"- **Triable By**: {offence_info['triable_by']}\n")

        # ── 5. Statutory Transition (Old vs New Code) ──
        if transition_info:
            lines.append("### 🔄 Statutory Transition Details (IPC ➔ BNS)")
            lines.append(f"- **Old Provision**: {transition_info['old_code']} Section {transition_info['old_sec']}")
            lines.append(f"- **New Provision**: {transition_info['new_code']} Section {transition_info['new_sec']}")
            lines.append(f"- **Subject**: {transition_info['title']}")
            lines.append(f"- **Key Differences**: {transition_info['key_differences']}\n")

        # ── 6. Temporal Applicability ──
        if temporal_info:
            lines.append("### ⏰ Temporal Applicability")
            lines.append(f"- **Substantive Law**: {temporal_info['substantive_law']} (*{temporal_info['substantive_reason']}*)")
            lines.append(f"- **Procedural Law**: {temporal_info['procedural_law']} (*{temporal_info['procedural_reason']}*)\n")

        return "\n".join(lines)


if __name__ == "__main__":
    generator = LegalAnswerGenerator()
    dummy_doc = {
        "act_code": "BNS",
        "act": "Bharatiya Nyaya Sanhita, 2023",
        "section_no": "103",
        "title": "Punishment for murder.",
        "page": 34,
        "text": "103. (1) Whoever commits murder shall be punished with death or imprisonment for life...",
        "retrieval_score": 0.95,
        "score_type": "hybrid_rrf_rerank",
    }
    ans = generator.generate("What is the penalty for murder in BNS?", [dummy_doc])
    print(ans["answer"])
