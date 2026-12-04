"""AI matn yozuvchi: vaqtincha xatoda bir marta qayta so'rash, keyin ikkinchi xizmatga (zaxira) o'tish.

Ishga tushirish: python -m tests.test_llm_fallback
"""

import asyncio
import os
import tempfile

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/llm.db"
os.environ["BOT_TOKEN"] = "123456:TEST"

from types import SimpleNamespace  # noqa: E402

from app import llm  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import init_db  # noqa: E402


def scripted(name, results, calls):
    async def fake(model, *a):
        calls.append((name, model))
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r, SimpleNamespace(input_tokens=1, output_tokens=1, model=model)
    return fake


async def main() -> None:
    await init_db()
    await llm.save("gemini", {})
    settings.gemini_api_key, settings.anthropic_api_key = "g", "a"
    waits = []

    async def fake_sleep(sec):
        waits.append(sec)

    llm.asyncio.sleep = fake_sleep

    # Gemini band (503) ikki marta — bir marta kutib qayta so'raladi, keyin Claude javob beradi
    calls = []
    llm._gemini = scripted("gemini", [llm.LLMError("gemini 503"), llm.LLMError("gemini 503")], calls)
    llm._anthropic = scripted("anthropic", ["she'r"], calls)
    text, usage = await llm.generate("main", "s", "p", 100)
    assert text == "she'r" and [c[0] for c in calls] == ["gemini", "gemini", "anthropic"] and waits == [llm.RETRY_WAIT], (calls, waits)
    assert usage.model == calls[-1][1]  # xarajat haqiqiy javob bergan model bo'yicha yoziladi

    # vaqtincha xato, ikkinchi urinishda o'tdi — zaxiraga bormaydi
    calls[:], waits[:] = [], []
    llm._gemini = scripted("gemini", [llm.LLMError("empty:OTHER"), "ok"], calls)
    assert (await llm.generate("main", "s", "p", 100))[0] == "ok" and len(calls) == 2

    # qayta urinib bo'lmaydigan xato (400) — kutmasdan darhol zaxiraga
    calls[:], waits[:] = [], []
    llm._gemini = scripted("gemini", [llm.LLMError("gemini 400")], calls)
    llm._anthropic = scripted("anthropic", ["zaxira"], calls)
    assert (await llm.generate("main", "s", "p", 100))[0] == "zaxira" and not waits and len(calls) == 2

    # ikkalasi ham ishlamadi — ikkala sabab bitta xatoda
    llm._gemini = scripted("gemini", [llm.LLMError("gemini 400")], calls)
    llm._anthropic = scripted("anthropic", [RuntimeError("down")], calls)
    try:
        await llm.generate("main", "s", "p", 100)
        raise AssertionError
    except llm.LLMError as e:
        assert "gemini 400" in str(e) and "zaxira anthropic" in str(e) and "down" in str(e), str(e)

    # zaxira xizmatning kaliti yo'q — asl xato qaytadi
    settings.anthropic_api_key = ""
    llm._gemini = scripted("gemini", [llm.LLMError("gemini 400")], calls)
    try:
        await llm.generate("main", "s", "p", 100)
        raise AssertionError
    except llm.LLMError as e:
        assert str(e) == "gemini 400"

    # admin sinovi (aniq xizmat va model) — zaxiraga o'tmaydi
    settings.anthropic_api_key = "a"
    calls[:] = []
    llm._gemini = scripted("gemini", [llm.LLMError("gemini 400")], calls)
    try:
        await llm.generate("main", "s", "p", 100, provider="gemini", model="gemini-3.8-flash")
        raise AssertionError
    except llm.LLMError:
        assert [c[0] for c in calls] == ["gemini"]

    assert llm.short_error(RuntimeError("x" * 40 + " key")) == "RuntimeError: … key"
    print("test_llm_fallback: OK")


if __name__ == "__main__":
    asyncio.run(main())
