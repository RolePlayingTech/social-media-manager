"""
Social Media Manager - AI Client
Generates comment replies using Claude, GPT, or Gemini.
"""

import logging

import httpx

logger = logging.getLogger("ai_client")

TONE_PRESETS = {
    "friendly": "Odpowiadaj przyjaźnie i ciepło, z entuzjazmem. Bądź pozytywny i zachęcający.",
    "professional": "Odpowiadaj profesjonalnie i merytorycznie. Bądź rzeczowy, ale uprzejmy.",
    "casual": "Odpowiadaj luźno i nieformalnie, jak do znajomego. Używaj potocznego języka.",
    "humorous": "Odpowiadaj z humorem i lekkością, ale bez przesady. Bądź dowcipny, ale z szacunkiem.",
    "educational": "Odpowiadaj merytorycznie i edukacyjnie, rozwijając temat. Dziel się dodatkową wiedzą.",
}


def get_tone_instructions(tone_preset: str, custom_tone: str = "") -> str:
    if tone_preset == "custom" and custom_tone:
        return custom_tone
    return TONE_PRESETS.get(tone_preset, TONE_PRESETS["friendly"])


def build_system_prompt(tone: str, video_title: str, video_description: str) -> str:
    return f"""Jesteś social media managerem odpowiadającym na komentarze pod filmami.

Zasady:
- Odpowiadaj W TYM SAMYM JĘZYKU co komentarz
- Pisz krótko (1-3 zdania), naturalnie, jak człowiek
- NIE używaj emoji nadmiarowo (max 1 jeśli pasuje)
- NIE zaczynaj od "Dziękujemy za komentarz" ani podobnych szablonów
- Odnoś się do treści komentarza, a nie do filmu ogólnie
- Jeśli komentarz jest krytyczny, reaguj spokojnie i merytorycznie
- Jeśli komentarz jest pytaniem, odpowiedz na pytanie

Ton odpowiedzi: {tone}

Kontekst filmu:
Tytuł: {video_title}
Opis: {video_description[:500] if video_description else '(brak opisu)'}"""


def _parse_json_response(resp: httpx.Response, provider_label: str) -> dict:
    try:
        data = resp.json()
    except ValueError as exc:
        snippet = (resp.text or "")[:200]
        raise RuntimeError(
            f"{provider_label}: HTTP {resp.status_code} non-JSON response: {snippet}"
        ) from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"{provider_label}: unexpected JSON payload (HTTP {resp.status_code})")
    if "error" in data:
        err = data["error"]
        msg = err.get("message", err) if isinstance(err, dict) else err
        raise RuntimeError(f"{provider_label}: {msg}")
    if resp.status_code >= 400:
        raise RuntimeError(f"{provider_label}: HTTP {resp.status_code}")
    return data


def _call_provider(provider: str, api_key: str, model: str, system: str, user: str) -> str:
    if provider == "anthropic":
        return _call_anthropic(api_key, model, system, user)
    if provider == "openai":
        return _call_openai(api_key, model, system, user)
    if provider == "google":
        return _call_google(api_key, model, system, user)
    raise ValueError(f"Unknown AI provider: {provider}")


def generate_reply(provider: str, api_key: str, model: str,
                   video_title: str, video_description: str,
                   comment_text: str, commenter_name: str,
                   tone: str) -> str:
    """Generate a reply to a comment using the configured AI provider."""
    system_prompt = build_system_prompt(tone, video_title, video_description)
    user_prompt = f"Komentarz od {commenter_name}:\n\"{comment_text}\"\n\nNapisz odpowiedź:"
    return _call_provider(provider, api_key, model, system_prompt, user_prompt)


def _call_anthropic(api_key: str, model: str, system: str, user: str) -> str:
    with httpx.Client(timeout=60) as client:
        resp = client.post("https://api.anthropic.com/v1/messages", headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }, json={
            "model": model,
            "max_tokens": 300,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        })
        data = _parse_json_response(resp, "Anthropic")
        content = data.get("content") or []
        texts = [block.get("text", "") for block in content if isinstance(block, dict) and block.get("text")]
        if not texts:
            raise RuntimeError("Anthropic: empty response content")
        return "\n".join(texts).strip()


def _call_openai(api_key: str, model: str, system: str, user: str) -> str:
    with httpx.Client(timeout=60) as client:
        resp = client.post("https://api.openai.com/v1/chat/completions", headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }, json={
            "model": model,
            "max_tokens": 300,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        })
        data = _parse_json_response(resp, "OpenAI")
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("OpenAI: empty choices list")
        text = ((choices[0] or {}).get("message") or {}).get("content") or ""
        if not text.strip():
            raise RuntimeError("OpenAI: empty response content")
        return text.strip()


def _call_google(api_key: str, model: str, system: str, user: str) -> str:
    with httpx.Client(timeout=60) as client:
        resp = client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            json={
                "system_instruction": {"parts": [{"text": system}]},
                "contents": [{"parts": [{"text": user}]}],
                "generationConfig": {"maxOutputTokens": 300},
            },
        )
        data = _parse_json_response(resp, "Google")
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Google: no candidates returned (possible safety filter block)")
        parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
        texts = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
        if not texts:
            finish = (candidates[0] or {}).get("finishReason", "unknown")
            raise RuntimeError(f"Google: empty candidate content (finishReason={finish})")
        return "\n".join(texts).strip()


def build_film_comment_prompt(reel_title: str, reel_caption: str,
                               film_title: str, film_description: str,
                               film_url: str, custom_template: str = "") -> tuple:
    """Build (system, user) prompts for generating a FB comment promoting the source film."""
    extra = f"\n\nDodatkowe wytyczne autora (priorytet):\n{custom_template}" if custom_template else ""
    system = f"""Jestes social media managerem. Zadanie: napisz krotki komentarz pod opublikowana rolka na Facebooku, ktora jest fragmentem dluzszego filmu. Komentarz ma zachecic do obejrzenia calego filmu.

Zasady:
- Po polsku, naturalnie, bez sztywnych zwrotow
- 1-2 zdania (max 220 znakow LACZNIE Z LINKIEM)
- Nawiaz konkretnie do tematu rolki (np. wymien postac, date, fakt)
- Nie powtarzaj doslownie tytulu rolki
- Zakoncz linkiem do calego filmu
- Bez hasztagow, bez emoji (max 1 jesli pasuje)
- Nie pisz "kliknij", "sprawdz", "zachecam" - po prostu zaproszenie w naturalny sposob
- Mozesz uzyc form: "Caly material/film tutaj:", "Wiecej w pelnym filmie:", "Cala historia:" itp. — ROTUJ formy{extra}"""

    user = f"""ROLKA (fragment):
Tytul: {reel_title or '(brak)'}
Opis: {(reel_caption or '')[:600]}

PELNY FILM, do ktorego prowadzimy:
Tytul: {film_title}
Opis: {(film_description or '')[:400]}
Link FB: {film_url}

Napisz komentarz (po polsku, 1-2 zdania, koncz linkiem):"""

    return system, user


def generate_film_comment(provider: str, api_key: str, model: str,
                           reel_title: str, reel_caption: str,
                           film_title: str, film_description: str,
                           film_url: str, custom_template: str = "") -> str:
    """Generate a FB comment promoting the source film, tailored to the reel topic."""
    system, user = build_film_comment_prompt(
        reel_title, reel_caption, film_title, film_description, film_url, custom_template
    )
    return _call_provider(provider, api_key, model, system, user)


# Available models per provider
MODELS = {
    "anthropic": [
        {"id": "claude-sonnet-4-5-20250514", "name": "Claude Sonnet 4.5"},
        {"id": "claude-haiku-4-5-20251001", "name": "Claude Haiku 4.5"},
    ],
    "openai": [
        {"id": "gpt-4o", "name": "GPT-4o"},
        {"id": "gpt-4o-mini", "name": "GPT-4o Mini"},
    ],
    "google": [
        {"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash"},
        {"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro"},
    ],
}
