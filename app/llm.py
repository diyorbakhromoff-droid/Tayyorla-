"""Matn yozuvchi AI: Anthropic (Claude) yoki Google (Gemini). Qaysi xizmat va model — admin paneldan tanlanadi.

Barcha AI chaqiruvlari shu yerdan o'tadi: generate(tier, system, prompt, ...) -> (matn, usage).
  tier «main»  — qo'shiq she'ri, sayt matni, sayt tahriri (sifat muhim)
  tier «light» — video matni, tarjima (oddiy ish, arzon model yetarli)
Narxlar rasmiy sahifalardan ($ / 1 mln token, kirish va chiqish; chiqishga fikrlash tokenlari ham kiradi):
  Anthropic: platform.claude.com/docs/en/about-claude/pricing; Google: aistudio.google.com/docs/pricing
"""

import asyncio
import json
import logging
import re
from collections import deque
from types import SimpleNamespace

import aiohttp
import anthropic

from . import store
from .config import settings

log = logging.getLogger(__name__)

KEY = "ai"
PROVIDERS = {"anthropic": "Anthropic (Claude)", "gemini": "Google (Gemini)"}
# model -> (nomi, kirish $, chiqish $)
MODELS = {
    "anthropic": {
        "claude-opus-5-5": ("Claude Opus 5.5 — eng kuchli", 4.0, 20.0),
        "claude-sonnet-5-5": ("Claude Sonnet 5.5 — muvozanatli", 2.0, 10.0),
        "claude-haiku-5-5": ("Claude Haiku 5.5 — eng arzon", 0.10, 0.50),
    },
    "gemini": {
        "gemini-4-hydrogen": ("Gemini 4 Hydrogen", 1.50, 7.50),
        "gemini-3.8-flash": ("Gemini 3.8 Flash", 0.75, 3.75),
        "gemini-3.5-flash-lite": ("Gemini 3.5 Flash-Lite", 0.30, 2.50),
        "gemini-3.1-flash-lite": ("Gemini 3.1 Flash-Lite — eng arzon", 0.25, 1.50),
        "gemini-4-argon": ("Gemini 4 Argon", 2.0, 10.0),
    },
}
DEFAULTS = {
    "provider": "anthropic",
    "anthropic": {"main": settings.ai_model, "light": settings.ai_model},
    "gemini": {"main": "gemini-3.8-flash", "light": "gemini-3.5-flash-lite"},
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

_client: anthropic.AsyncAnthropic | None = None
_client_key = ""


class LLMError(Exception):
    pass


def price(model: str) -> tuple[float, float] | None:
    for models in MODELS.values():
        if model in models:
            return models[model][1], models[model][2]
    return None


async def config() -> dict:
    """{provider, anthropic: {main, light}, gemini: {...}, anthropic_key}. Admin kiritgan Claude kaliti xotiraga ham
    yuklanadi (settings.anthropic_key) — javobda faqat ichki ishlatish uchun, admin panelga yuborilmaydi."""
    from .config import RUNTIME
    v = await store.get(KEY) or {}
    RUNTIME["anthropic_key"] = v.get("anthropic_key", "")
    out = {"provider": v.get("provider", DEFAULTS["provider"]), "anthropic_key": v.get("anthropic_key", "")}
    for p in MODELS:
        cur = v.get(p) or {}
        out[p] = {t: cur.get(t) if cur.get(t) in MODELS[p] else DEFAULTS[p][t] for t in ("main", "light")}
    return out


async def save(provider: str | None, models: dict, anthropic_key: str | None = None) -> dict:
    """anthropic_key: None — o'zgarmaydi, "" — o'chiriladi (.env dagisi qoladi)."""
    cfg = await config()
    if anthropic_key is not None:
        cfg["anthropic_key"] = anthropic_key
    if provider in PROVIDERS:
        cfg["provider"] = provider
    for p, tiers in (models or {}).items():
        for t, m in (tiers or {}).items():
            if p in MODELS and t in ("main", "light") and m in MODELS[p]:
                cfg[p][t] = m
    await store.put(KEY, cfg)
    await config()  # yangi kalit darhol ishlasin
    return cfg


async def active(tier: str) -> tuple[str, str]:
    """(xizmat, model). Tanlangan xizmatning kaliti yo'q bo'lsa — kaliti bor ikkinchisi."""
    cfg = await config()
    p = cfg["provider"]
    if p == "gemini" and not settings.gemini_key:
        p = "anthropic"
    elif p == "anthropic" and not settings.anthropic_key and settings.gemini_key:
        p = "gemini"
    return p, cfg[p][tier]


async def generate(tier: str, system: str, prompt: str, max_tokens: int, effort: str = "medium",
                   schema: dict | None = None, provider: str | None = None, model: str | None = None,
                   image: tuple[bytes, str] | None = None):
    """Matn (schema bo'lsa — JSON matn) va usage (input_tokens, output_tokens, model).
    image=(baytlar, mime) — rasm yoki PDF (masalan, to'lov cheki) so'rovga qo'shiladi.
    Xizmat vaqtincha javob bermasa (band, 5xx, bo'sh yoki uzilgan javob, tarmoq) — bir marta qayta so'raladi; baribir
    o'xshamasa va ikkinchi xizmatning kaliti bo'lsa — zaxira sifatida o'sha xizmatga yuboriladi. Admin aniq xizmat va
    modelni ko'rsatgan sinov so'rovida zaxira ishlatilmaydi."""
    explicit = bool(provider and model)
    if not explicit:
        provider, model = await active(tier)
    args = (system, prompt, max_tokens, effort, schema, image)
    try:
        return await _call(provider, model, *args)
    except Exception as e:  # noqa: BLE001 — sababi pastda xabarga yoziladi
        first = e
    if _transient(first):
        await asyncio.sleep(RETRY_WAIT)
        try:
            return await _call(provider, model, *args)
        except Exception as e:  # noqa: BLE001
            first = e
    if explicit:  # admin sinovi — zaxira ham, ogohlantirish hisobi ham yo'q
        raise first if isinstance(first, LLMError) else LLMError(short_error(first)) from first
    spare = await _spare(provider, tier)
    if spare:
        log.warning("%s %s javob bermadi (%s) — zaxira: %s %s", provider, model, short_error(first), *spare)
        try:
            out = await _call(*spare, *args)
        except Exception as e:  # noqa: BLE001
            _problem(provider, model, first, rescued=False)
            raise LLMError(f"{short_error(first)}; zaxira {spare[0]}: {short_error(e)}") from e
        _problem(provider, model, first, rescued=True)
        return out
    _problem(provider, model, first, rescued=False)
    if isinstance(first, LLMError):
        raise first
    raise LLMError(short_error(first)) from first


RETRY_WAIT = 2.0
# Asosiy xizmat javob bermagan so'rovlar (adminga ogohlantirish uchun, app/songflow.py): (vaqt UTC, xizmat, model, sabab,
# zaxira yozib berdimi). Faqat xotirada — qayta ishga tushganda tozalanadi; oxirgi soat yetarli.
PROBLEMS: deque = deque(maxlen=500)


def _problem(provider: str, model: str, e: BaseException, rescued: bool) -> None:
    from .db import utcnow
    PROBLEMS.append((utcnow(), provider, model, short_error(e), rescued))
_TRANSIENT = re.compile(r"gemini (408|429|5\d\d)|^empty:|^bad_json|timeout|overload|rate.?limit|internal server|connection|529|503|502|500",
                        re.I)


def short_error(e: BaseException) -> str:
    """Panel va statistikada ko'rinadigan qisqa sabab (kalitlar va uzun belgilar ketma-ketligisiz)."""
    text = str(e) if isinstance(e, LLMError) else f"{type(e).__name__}: {e}"
    return re.sub(r"[A-Za-z0-9_\-]{28,}", "…", " ".join(text.split()))[:160]


def _transient(e: BaseException) -> bool:
    if isinstance(e, (asyncio.TimeoutError, aiohttp.ClientError, anthropic.APIConnectionError, anthropic.RateLimitError,
                      anthropic.InternalServerError)):
        return True
    return bool(_TRANSIENT.search(str(e)))


async def _spare(provider: str, tier: str) -> tuple[str, str] | None:
    """Ikkinchi xizmat (kaliti bo'lsa) va uning shu daraja uchun modeli."""
    other = "anthropic" if provider == "gemini" else "gemini"
    if not (settings.anthropic_key if other == "anthropic" else settings.gemini_key):
        return None
    return other, (await config())[other][tier]


async def _call(provider, model, system, prompt, max_tokens, effort, schema, image):
    if provider == "gemini":
        return await _gemini(model, system, prompt, max_tokens, effort, schema, image)
    return await _anthropic(model, system, prompt, max_tokens, effort, schema, image)


def _b64(data: bytes) -> str:
    import base64
    return base64.standard_b64encode(data).decode()


# ---------------------------------------------------------------- Anthropic

def _anthropic_client() -> anthropic.AsyncAnthropic:
    global _client, _client_key
    if _client is None or _client_key != settings.anthropic_key:  # admin kalitni almashtirsa — yangi mijoz
        _client_key = settings.anthropic_key
        _client = anthropic.AsyncAnthropic(api_key=_client_key or None)
    return _client


async def _anthropic(model, system, prompt, max_tokens, effort, schema, image=None):
    output_config = {"effort": effort}
    if schema:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    args = dict(model=model, max_tokens=max_tokens, output_config=output_config, system=system,
                messages=[{"role": "user", "content": prompt}])
    if image:
        data, mime = image
        kind = "document" if mime == "application/pdf" else "image"
        args["messages"] = [{"role": "user", "content": [
            {"type": kind, "source": {"type": "base64", "media_type": mime, "data": _b64(data)}},
            {"type": "text", "text": prompt}]}]
    if model != "claude-haiku-5-5":  # Haiku 5.5 da server tomonidagi zaxira model yo'q
        args.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        resp = await _anthropic_client().beta.messages.create(**args)
    else:
        resp = await _anthropic_client().messages.create(**args)
    if resp.stop_reason == "refusal":
        raise LLMError("refusal")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    u = resp.usage
    tin = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
    return text, SimpleNamespace(input_tokens=tin, output_tokens=u.output_tokens or 0, model=getattr(resp, "model", model) or model)


# ---------------------------------------------------------------- Google Gemini (generateContent)

async def _gemini(model, system, prompt, max_tokens, effort, schema, image=None):
    key = settings.gemini_key
    if not key:
        raise LLMError("Gemini kaliti kiritilmagan")
    # Gemini'da o'ylash tokenlari ham shu chegaraga kiradi — javob uzilib qolmasligi uchun zaxira beramiz
    # (pul faqat haqiqatan ishlatilgan token uchun olinadi)
    gen = {"maxOutputTokens": min(65536, max(max_tokens * 4, 16000)),
           "thinkingConfig": {"thinkingLevel": effort if effort in ("low", "medium", "high") else "medium"}}
    if schema:
        gen["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}
    parts = [{"text": prompt}]
    if image:
        parts.insert(0, {"inline_data": {"mime_type": image[1], "data": _b64(image[0])}})
    body = {"system_instruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as http:
        async with http.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                             json=body) as r:
            raw = await r.text()
            if r.status != 200:
                log.warning("Gemini %s %s: %s", model, r.status, raw[:1500])
                raise LLMError(f"gemini {r.status}")
    data = json.loads(raw)
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    um = data.get("usageMetadata") or {}
    usage = SimpleNamespace(input_tokens=int(um.get("promptTokenCount") or 0),
                            output_tokens=int(um.get("candidatesTokenCount") or 0) + int(um.get("thoughtsTokenCount") or 0),
                            model=model)
    finish = cand.get("finishReason")
    if not text:
        log.warning("Gemini bo'sh javob (%s): %s", finish, raw[:800])
        raise LLMError(f"empty:{finish}")
    if schema:
        if text.startswith("```"):  # ba'zan JSON ```json ... ``` ichida keladi
            text = text.strip("`").removeprefix("json").strip()
        try:
            json.loads(text)
        except ValueError:
            log.warning("Gemini JSON to'liq emas (%s, %s token): %s", finish, usage.output_tokens, text[-300:])
            raise LLMError(f"bad_json:{finish}")
    return text, usage
