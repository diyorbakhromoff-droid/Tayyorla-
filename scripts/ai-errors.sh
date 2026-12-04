#!/usr/bin/env bash
# AI (she'r, matn) xatolari — oxirgi 24 soat: bash /opt/tayyorla/scripts/ai-errors.sh
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR" || exit 1
echo "== AI xizmati xatolari (oxirgi 24 soat, eng yangi 30 ta)"
docker compose logs --no-color --since 24h app 2>&1 \
  | grep -E "Gemini|javob bermadi|matnini (qayta )?yozib bo'lmadi|LLMError|AIError|anthropic\.|RateLimit|Overloaded" \
  | grep -vE "^\s*$" | cut -c1-400 | tail -n 30
echo
echo "== Soni"
docker compose logs --no-color --since 24h app 2>&1 | grep -c "matnini yozib bo'lmadi\|matnini qayta yozib bo'lmadi"
