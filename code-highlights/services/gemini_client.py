"""Resilient Gemini AI client & academic professor prompts."""

import base64
import json
import socket
import time
import urllib.error
import urllib.request
from shared.config import (
    GEMINI_TIMEOUT_SECONDS,
    MAX_AI_GENERATE_CHARS,
    MAX_GEMINI_ATTEMPTS,
    RETRYABLE_HTTP_CODES,
    get_gemini_api_key,
    get_gemini_model,
)
from shared.responses import get_logger

logger = get_logger(__name__)


def _lang_directive(language: str) -> str:
    return "Respond strictly in English." if str(language).lower().startswith("en") else "Réponds strictement en français."


def _remaining_seconds(context) -> float | None:
    if context and hasattr(context, "get_remaining_time_in_millis"):
        return max(0.0, context.get_remaining_time_in_millis() / 1000.0)
    return None


def _generation_config(
    *,
    temperature: float,
    max_output_tokens: int,
    schema: dict | None = None,
    model: str | None = None,
) -> dict:
    resolved_model = (model or get_gemini_model()).lower()
    cfg = {"temperature": temperature, "maxOutputTokens": max_output_tokens}
    if schema is not None:
        cfg["responseMimeType"] = "application/json"
        cfg["responseSchema"] = schema
    if resolved_model.startswith("gemini-2.5"):
        cfg["thinkingConfig"] = {"thinkingBudget": 0}
    elif resolved_model.startswith("gemini-3"):
        cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
    return cfg


def call_gemini(
    payload: dict,
    *,
    api_key: str | None = None,
    model: str | None = None,
    context=None,
) -> dict:
    """Invoke Gemini generateContent with exponential backoff on 429/5xx/network/timeout errors."""
    resolved_key = api_key or get_gemini_api_key()
    resolved_model = model or get_gemini_model()
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{resolved_model}:generateContent"
    )
    encoded = json.dumps(payload).encode("utf-8")

    last_error = None
    for attempt in range(1, MAX_GEMINI_ATTEMPTS + 1):
        rem = _remaining_seconds(context)
        timeout = GEMINI_TIMEOUT_SECONDS if rem is None else max(1.0, min(GEMINI_TIMEOUT_SECONDS, rem - 1.5))
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": resolved_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            logger.warning(
                "Gemini HTTP error attempt=%d/%d status=%d body=%s",
                attempt,
                MAX_GEMINI_ATTEMPTS,
                exc.code,
                error_body[:400],
            )
            last_error = (exc.code, error_body)
            backoff = 2 ** (attempt - 1)
            rem_after = _remaining_seconds(context)
            can_retry = attempt < MAX_GEMINI_ATTEMPTS and (rem_after is None or rem_after > backoff + 2.5)
            if exc.code in RETRYABLE_HTTP_CODES and can_retry:
                time.sleep(backoff)
                continue
            raise RuntimeError(f"Erreur API Gemini ({exc.code}) : {error_body[:240]}") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            reason = getattr(exc, "reason", str(exc) or "timeout")
            logger.warning(
                "Gemini network/timeout error attempt=%d/%d reason=%s",
                attempt,
                MAX_GEMINI_ATTEMPTS,
                reason,
            )
            last_error = (0, str(reason))
            backoff = 2 ** (attempt - 1)
            rem_after = _remaining_seconds(context)
            if attempt < MAX_GEMINI_ATTEMPTS and (rem_after is None or rem_after > backoff + 2.5):
                time.sleep(backoff)
                continue
            raise RuntimeError(f"Impossible de joindre l'API Gemini : {reason}") from exc

    raise RuntimeError(f"Échec Gemini après {MAX_GEMINI_ATTEMPTS} tentatives : {last_error}")


def extract_text(result: dict) -> str:
    """Extract primary non-thought text from Gemini response payload safely."""
    candidates = result.get("candidates") or []
    if not candidates:
        raise ValueError("Réponse Gemini vide (aucun candidat retourné).")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    for part in parts:
        if isinstance(part, dict) and "text" in part and not part.get("thought"):
            return part["text"]
    raise ValueError("Réponse Gemini malformée.")


def parse_json_text(raw_text: str):
    """Strip optional markdown fences and parse strict JSON."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(line for line in lines if not line.strip().startswith("```")).strip()
    return json.loads(cleaned)


def generate_flashcards(
    *,
    notes_text: str = "",
    image_bytes: bytes | None = None,
    mime_type: str = "image/png",
    language: str = "fr",
    context=None,
) -> list[dict]:
    """Generate structured, atomic, self-contained flashcards from notes and/or an image."""
    prompt = (
        "You are a university professor specializing in cognitive science and instructional design. "
        "Convert the provided study material (text and/or diagram) into high-quality atomic flashcards.\n\n"
        "STRICT RULES:\n"
        "1. SELF-CONTAINED CONTEXT: Every question (front) must be understandable out of context by naming the exact topic.\n"
        "2. ATOMICITY: One core concept per card, ideal for active recall.\n"
        "3. VISUAL EXTRACTION: If an image/diagram is attached, capture component roles, flows, and relationships.\n"
        "4. PRECISION: Keep answers (back) direct, accurate, and concise.\n"
        f"5. LANGUAGE: {_lang_directive(language)}"
    )
    if notes_text:
        prompt += f"\n\nCourse material:\n{notes_text[:MAX_AI_GENERATE_CHARS]}"

    parts = []
    if image_bytes:
        parts.append(
            {
                "inlineData": {
                    "mimeType": mime_type,
                    "data": base64.b64encode(image_bytes).decode("utf-8"),
                }
            }
        )
    parts.append({"text": prompt})

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": _generation_config(
            temperature=0.25,
            max_output_tokens=2048,
            schema={
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "front": {"type": "STRING"},
                        "back": {"type": "STRING"},
                    },
                    "required": ["front", "back"],
                },
            },
        ),
    }

    parsed = parse_json_text(extract_text(call_gemini(payload, context=context)))
    if not isinstance(parsed, list):
        raise ValueError("La sortie Gemini n'est pas une liste de flashcards.")

    cards = []
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        front = str(entry.get("front", "")).strip()
        back = str(entry.get("back", "")).strip()
        if front and back:
            cards.append({"front": front, "back": back})

    if not cards:
        raise ValueError("Aucune flashcard valide n'a pu être générée.")
    return cards


def refine_card(*, front: str, back: str, instruction: str, language: str = "fr", context=None) -> dict:
    """Refine a draft flashcard according to the student's instruction."""
    prompt = (
        "You are a university professor editing a flashcard. Improve this card according to the instruction. "
        "No greetings, no filler.\n"
        f"{_lang_directive(language)}\n\n"
        f'Current question: "{front}"\n'
        f'Current answer: "{back}"\n'
        f'Instruction: "{instruction}"\n'
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": _generation_config(
            temperature=0.25,
            max_output_tokens=512,
            schema={
                "type": "OBJECT",
                "properties": {
                    "front": {"type": "STRING"},
                    "back": {"type": "STRING"},
                },
                "required": ["front", "back"],
            },
        ),
    }
    parsed = parse_json_text(extract_text(call_gemini(payload, context=context)))
    refined_front = str(parsed.get("front", "")).strip()
    refined_back = str(parsed.get("back", "")).strip()
    if not refined_front or not refined_back:
        raise ValueError("Impossible de raffiner la flashcard.")
    return {"front": refined_front, "back": refined_back}


def socratic_tutor(*, front: str, back: str, level: str = "explain", language: str = "fr", context=None) -> dict:
    """Provide serious, direct academic tutoring at 3 levels (zero greetings, zero roleplay)."""
    normalized = level if level in ("hint", "analogy", "explain") else "explain"

    if normalized == "hint":
        directive = (
            "Give ONE concise, subtle academic hint (1-2 sentences max) to guide recall "
            "WITHOUT revealing the exact answer or repeating its key terms."
        )
    elif normalized == "analogy":
        directive = (
            "Provide ONE clear real-world analogy or concrete mnemonic (2-3 sentences max) "
            "that helps anchor this concept in long-term memory."
        )
    else:
        directive = (
            "Explain the concept clearly and rigorously in at most 3 short, direct sentences "
            "using precise yet accessible academic language."
        )

    prompt = (
        "You are a serious, clear, helpful university professor.\n"
        "STRICT RULES:\n"
        "- NEVER write greetings (no 'Bonjour', 'Salutations', 'Hello', 'Bien sûr', 'Voici').\n"
        "- NEVER use roleplay or fantasy language.\n"
        "- Start directly with the substance.\n"
        f"- {_lang_directive(language)}\n"
        f"- Task: {directive}\n\n"
        f'Question: "{front}"\n'
        f'Expected answer: "{back}"\n'
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": _generation_config(temperature=0.2, max_output_tokens=384),
    }
    content = extract_text(call_gemini(payload, context=context)).strip()
    return {"level": normalized, "content": content, "explanation": content}


def evaluate_active_recall(*, front: str, back: str, user_answer: str, language: str = "fr", context=None) -> dict:
    """Evaluate a student's typed active-recall answer conceptually and suggest SM-2 grade."""
    prompt = (
        "You are a fair, rigorous university professor grading an active-recall answer. "
        "Grade CONCEPTUAL understanding (not word-for-word matching; accurate synonyms deserve full credit). "
        "No greetings, no roleplay, be direct and constructive.\n"
        f"{_lang_directive(language)}\n\n"
        f'Question: "{front}"\n'
        f'Reference answer: "{back}"\n'
        f'Student answer: "{user_answer}"\n\n'
        "Grading rubric for suggested_grade:\n"
        "- 3 (Easy): Complete, accurate mastery (score >= 90)\n"
        "- 2 (Good): Solid understanding, core idea correct (score 70-89)\n"
        "- 1 (Hard): Partial understanding or important nuance missing (score 40-69)\n"
        "- 0 (Again): Off-topic, major conceptual error, or empty (score < 40)"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": _generation_config(
            temperature=0.2,
            max_output_tokens=512,
            schema={
                "type": "OBJECT",
                "properties": {
                    "score": {"type": "INTEGER"},
                    "verdict": {"type": "STRING"},
                    "feedback": {"type": "STRING"},
                    "understood": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "missing": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "suggested_grade": {"type": "INTEGER"},
                },
                "required": ["score", "verdict", "feedback", "understood", "missing", "suggested_grade"],
            },
        ),
    }
    parsed = parse_json_text(extract_text(call_gemini(payload, context=context)))
    score = max(0, min(100, int(parsed.get("score", 0))))
    grade = max(0, min(3, int(parsed.get("suggested_grade", 2 if score >= 70 else 0))))
    verdict = parsed.get("verdict")
    if verdict not in ("mastered", "partial", "missed"):
        verdict = "mastered" if score >= 75 else ("partial" if score >= 40 else "missed")

    return {
        "score": score,
        "verdict": verdict,
        "feedback": str(parsed.get("feedback", "")).strip(),
        "understood": [str(x).strip() for x in (parsed.get("understood") or []) if str(x).strip()],
        "missing": [str(x).strip() for x in (parsed.get("missing") or []) if str(x).strip()],
        "suggested_grade": grade,
    }


def heal_leech_card(*, front: str, back: str, fail_count: int = 8, language: str = "fr", context=None) -> dict:
    """Diagnose a leech card and propose both a clearer rewrite and a 2-card atomic split."""
    prompt = (
        f"You are a university professor. This flashcard is a 'Leech' (missed {fail_count} times). "
        "No greetings, no roleplay. Provide:\n"
        "1. diagnosis: concise 1-2 sentence explanation of why it is hard to recall.\n"
        "2. mnemonic: one clear memory anchor or analogy.\n"
        "3. rewritten_card: a cleaner, clearer single flashcard.\n"
        "4. atomic_cards: exactly 2 simpler atomic flashcards splitting the concept.\n"
        f"{_lang_directive(language)}\n\n"
        f'Question: "{front}"\n'
        f'Answer: "{back}"\n'
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": _generation_config(
            temperature=0.3,
            max_output_tokens=1024,
            schema={
                "type": "OBJECT",
                "properties": {
                    "diagnosis": {"type": "STRING"},
                    "mnemonic": {"type": "STRING"},
                    "rewritten_card": {
                        "type": "OBJECT",
                        "properties": {
                            "front": {"type": "STRING"},
                            "back": {"type": "STRING"},
                        },
                        "required": ["front", "back"],
                    },
                    "atomic_cards": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "front": {"type": "STRING"},
                                "back": {"type": "STRING"},
                            },
                            "required": ["front", "back"],
                        },
                    },
                },
                "required": ["diagnosis", "mnemonic", "rewritten_card", "atomic_cards"],
            },
        ),
    }
    parsed = parse_json_text(extract_text(call_gemini(payload, context=context)))
    rewritten = parsed.get("rewritten_card") or {}
    atomic = [
        {"front": str(c.get("front", "")).strip(), "back": str(c.get("back", "")).strip()}
        for c in (parsed.get("atomic_cards") or [])
        if isinstance(c, dict) and str(c.get("front", "")).strip() and str(c.get("back", "")).strip()
    ]
    return {
        "diagnosis": str(parsed.get("diagnosis", "")).strip(),
        "mnemonic": str(parsed.get("mnemonic", "")).strip(),
        "rewritten_card": {
            "front": str(rewritten.get("front", front)).strip(),
            "back": str(rewritten.get("back", back)).strip(),
        },
        "atomic_cards": atomic[:3],
    }


def _summarize_chunk(chunk: str, title: str, language: str, context) -> dict:
    header = f"Document title: {title}\n" if title else ""
    prompt = (
        "You are a university professor summarizing course material for exam preparation. "
        "No greetings, no filler. Provide a clear summary (3-5 sentences), 4 to 8 structured key concepts "
        "(title + concise explanation), and 3 likely exam questions.\n"
        f"{_lang_directive(language)}\n\n"
        f"{header}Content:\n{chunk}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": _generation_config(
            temperature=0.2,
            max_output_tokens=1536,
            schema={
                "type": "OBJECT",
                "properties": {
                    "summary": {"type": "STRING"},
                    "key_concepts": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "title": {"type": "STRING"},
                                "explanation": {"type": "STRING"},
                            },
                            "required": ["title", "explanation"],
                        },
                    },
                    "exam_questions": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["summary", "key_concepts", "exam_questions"],
            },
        ),
    }
    parsed = parse_json_text(extract_text(call_gemini(payload, context=context)))
    return {
        "summary": str(parsed.get("summary", "")).strip(),
        "key_concepts": [
            {
                "title": str(c.get("title", "")).strip(),
                "explanation": str(c.get("explanation", "")).strip(),
            }
            for c in (parsed.get("key_concepts") or [])
            if isinstance(c, dict) and str(c.get("title", "")).strip()
        ],
        "exam_questions": [
            str(q).strip() for q in (parsed.get("exam_questions") or []) if str(q).strip()
        ],
    }


def summarize_course_document(*, text: str, title: str = "", language: str = "fr", context=None) -> dict:
    """Extract structured summary and key concepts from a course PDF/document (max 2 chunks, time-gated)."""
    chunk_size = MAX_AI_GENERATE_CHARS
    first = _summarize_chunk(text[:chunk_size], title, language, context)
    if len(text) <= chunk_size:
        return first
    rem = _remaining_seconds(context)
    if rem is not None and rem < 8.0:
        return first
    second = _summarize_chunk(text[chunk_size : chunk_size * 2], title, language, context)
    seen_titles = {c["title"].lower() for c in first["key_concepts"]}
    merged_concepts = list(first["key_concepts"]) + [
        c for c in second["key_concepts"] if c["title"].lower() not in seen_titles
    ]
    return {
        "summary": f"{first['summary']} {second['summary']}".strip(),
        "key_concepts": merged_concepts[:8],
        "exam_questions": (first["exam_questions"] + second["exam_questions"])[:5],
    }
