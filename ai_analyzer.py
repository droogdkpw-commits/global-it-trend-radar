"""Global IT Trend Radar — модуль ИИ-анализа.

Берёт заголовки из базы (всех источников), отправляет их пачками в DeepSeek API
и просит выделить ТОП-5 технологических трендов: к каждому — краткое резюме и
рекомендацию для бизнеса (ответ в JSON).

Настройка ключа:
  • переменная окружения DEEPSEEK_API_KEY, либо
  • файл `.env` рядом с проектом (см. .env.example).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import requests

import database

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-chat"

PROMPT_SYSTEM = (
    "Ты — аналитик технологических трендов и бизнес-консультант. "
    "Отвечай строго валидным JSON без пояснений и markdown."
)
PROMPT_TEMPLATE = (
    "Проанализируй эти заголовки. Выдели ТОП-5 ключевых технологических "
    "трендов. Для каждого напиши краткое резюме (1-2 предложения) и "
    "рекомендацию для бизнеса — как компании внедрить этот тренд (1-2 "
    "предложения). Верни JSON в формате:\n"
    '{"trends": [{"title": "Название тренда", "summary": "резюме", '
    '"recommendation": "как бизнесу внедрить"}]}\n\n'
    "Заголовки:\n"
)


def _load_env() -> None:
    """Загрузить .env, если он есть (без перезаписи существующих переменных)."""
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def get_api_key() -> str:
    _load_env()
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def _extract_json(text: str) -> dict:
    """Распарсить JSON из ответа модели (устойчиво к обёрткам и markdown)."""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


def analyze_headlines(headlines: list[str], batch_size: int = 60) -> list[dict]:
    """Отправить заголовки в DeepSeek и вернуть список трендов
    [{title, summary, recommendation}]."""
    api_key = get_api_key()
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY не задан — задайте ключ в .env или переменной окружения")

    model = os.environ.get("DEEPSEEK_MODEL", DEFAULT_MODEL)
    batches = [headlines[i : i + batch_size] for i in range(0, len(headlines), batch_size)]

    trends_by_title: dict[str, dict] = {}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    for batch in batches:
        numbered = "\n".join(f"- {t}" for t in batch)
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": PROMPT_SYSTEM},
                {"role": "user", "content": PROMPT_TEMPLATE + numbered},
            ],
            "temperature": 0.3,
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        resp = requests.post(DEEPSEEK_URL, headers=headers, json=payload, timeout=90)
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = _extract_json(content)
        for t in parsed.get("trends", []):
            title = (t.get("title") or "").strip()
            if not title:
                continue
            trends_by_title[title] = {
                "summary": (t.get("summary") or "").strip(),
                "recommendation": (t.get("recommendation") or "").strip(),
            }

    return [
        {"title": k, "summary": v["summary"], "recommendation": v["recommendation"]}
        for k, v in list(trends_by_title.items())[:5]
    ]


def run_analysis() -> list[dict]:
    """Полный цикл: заголовки (всех источников) из БД → DeepSeek → сохранить в БД."""
    titles = database.get_recent_titles_with_source(limit=150)
    if not titles:
        print("[ai] В базе нет заголовков — сначала запустите сбор данных")
        return []
    print(f"[ai] Отправляю {len(titles)} заголовков из всех источников в DeepSeek…")
    trends = analyze_headlines(titles)
    database.save_trends(trends)
    print(f"[ai] Сохранено трендов (с рекомендациями): {len(trends)}")
    return trends


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    database.init_db()
    try:
        trends = run_analysis()
        print(json.dumps(trends, ensure_ascii=False, indent=2))
    except Exception as exc:  # noqa: BLE001
        print(f"[ai] Ошибка анализа: {exc}", file=sys.stderr)
        sys.exit(1)
