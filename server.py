"""Global IT Trend Radar — веб-сервер (Flask, SaaS-уровень).

Отдаёт дашборд и JSON API:
  GET  /                — дашборд
  GET  /api/trends      — ТОП-5 трендов (с рекомендациями)
  GET  /api/posts       — самые горячие посты
  GET  /api/status      — счётчики + наличие ключей
  POST /api/refresh     — пересбор данных + перезапуск ИИ-анализа
  POST /api/chat        — чат с локальной LLM (OpenAI-совместимый API)
  GET  /api/export-pdf  — PDF-отчёт по текущим трендам
"""

from __future__ import annotations

import io
import os
import threading
import time
from datetime import datetime
from pathlib import Path

import requests

import ai_analyzer
import database
import parser

from flask import Flask, jsonify, render_template, request, send_file

app = Flask(__name__)


def _load_env() -> None:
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


_load_env()

# Создать таблицы при импорте — важно для gunicorn/Render (там __main__ не выполняется).
try:
    database.init_db()
except Exception as exc:  # noqa: BLE001
    print(f"[server] init_db error: {exc}")


# Фоновый автобутстрап: при первом запуске на свежем хостинге (пустая БД)
# собираем данные и запускаем ИИ-анализ, чтобы дашборд не был пустым.
_bootstrapped = threading.Event()


def _bootstrap_once() -> None:
    try:
        if database.count_posts() == 0:
            print("[server] БД пуста — фоновый сбор данных…")
            posts = parser.collect_all()
            database.insert_posts(posts)
        if not database.get_trends():
            try:
                ai_analyzer.run_analysis()
            except Exception as exc:  # noqa: BLE001
                print(f"[server] ИИ-анализ пропущен (нет ключа DeepSeek): {exc}")
    except Exception as exc:  # noqa: BLE001
        print(f"[server] bootstrap error: {exc}")


def _start_background_bootstrap() -> None:
    if _bootstrapped.is_set():
        return
    _bootstrapped.set()

    def _run() -> None:
        time.sleep(3)
        _bootstrap_once()

    threading.Thread(target=_run, daemon=True).start()


_start_background_bootstrap()


# ---------------------------------------------------------------------------
# Страницы и API
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/trends")
def api_trends():
    return jsonify(database.get_trends())


@app.route("/api/posts")
def api_posts():
    limit = request.args.get("limit", default=60, type=int)
    return jsonify(database.get_posts(limit=limit))


@app.route("/api/status")
def api_status():
    return jsonify(
        {
            "posts": database.count_posts(),
            "trends": len(database.get_trends()),
            "has_api_key": bool(ai_analyzer.get_api_key()),
            "local_llm_url": os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:1234/v1"),
        }
    )


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    result: dict = {"posts_added": 0, "trends": [], "errors": []}
    try:
        posts = parser.collect_all()
        result["posts_added"] = database.insert_posts(posts)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"Сбор данных: {exc}")
    try:
        result["trends"] = ai_analyzer.run_analysis()
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"ИИ-анализ: {exc}")
    return jsonify(result)


# ---------------------------------------------------------------------------
# Чат с LLM: сначала локальная LLM (OpenAI-совместимый API), затем fallback
# на DeepSeek (тоже OpenAI-совместимый) — чтобы чат работал и в облаке.
# ---------------------------------------------------------------------------

DEEPSEEK_CHAT_URL = "https://api.deepseek.com/chat/completions"
POLLINATIONS_URL = "https://text.pollinations.ai/openai"  # бесплатный публичный fallback (без ключа)


def _chat_local(messages: list[dict]) -> str:
    base = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:1234/v1").rstrip("/")
    model = os.environ.get("LOCAL_LLM_MODEL", "local-model")
    payload = {"model": model, "messages": messages, "temperature": 0.7}
    resp = requests.post(f"{base}/chat/completions", json=payload, timeout=120)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def _chat_deepseek(messages: list[dict]) -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY не задан")
    model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
    payload = {"model": model, "messages": messages, "temperature": 0.7}
    resp = requests.post(
        DEEPSEEK_CHAT_URL,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=90,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def _chat_pollinations(messages: list[dict]) -> str:
    """Бесплатный публичный OpenAI-совместимый API (без ключа) — fallback."""
    payload = {"model": "openai", "messages": messages, "max_tokens": 800}
    resp = requests.post(POLLINATIONS_URL, json=payload, timeout=60)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def chat_reply(messages: list[dict]) -> tuple[str, str]:
    """Вернуть (ответ, провайдер). Цепочка: local → DeepSeek → бесплатный public."""
    errors: list[str] = []
    try:
        return _chat_local(messages), "local"
    except Exception as exc:  # noqa: BLE001
        errors.append(f"local: {exc}")
    try:
        return _chat_deepseek(messages), "deepseek"
    except Exception as exc:  # noqa: BLE001
        errors.append(f"deepseek: {exc}")
    try:
        return _chat_pollinations(messages), "free"
    except Exception as exc:  # noqa: BLE001
        errors.append(f"free: {exc}")
    raise RuntimeError(" | ".join(errors))


@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(silent=True) or {}
    messages = data.get("messages") or []
    if not messages:
        return jsonify({"error": "Пустой запрос"}), 400
    try:
        reply, provider = chat_reply(messages)
        return jsonify({"reply": reply, "provider": provider})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"LLM недоступна: {exc}"}), 503


# ---------------------------------------------------------------------------
# Экспорт в PDF (reportlab, с поддержкой кириллицы)
# ---------------------------------------------------------------------------

def _register_unicode_font() -> str:
    """Найти и зарегистрировать TTF-шрифт с кириллицей. Возвращает имя шрифта."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = [
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("Uni", path))
                return "Uni"
            except Exception:  # noqa: BLE001
                continue
    return "Helvetica"  # фолбэк без кириллицы


@app.route("/api/export-pdf")
def api_export_pdf():
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    font = _register_unicode_font()
    trends = database.get_trends()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
        title="Global IT Trend Radar — Отчёт",
    )

    h1 = ParagraphStyle("h1", fontName=font, fontSize=20, leading=24, spaceAfter=4, textColor="#0b1220")
    sub = ParagraphStyle("sub", fontName=font, fontSize=10, leading=14, spaceAfter=16, textColor="#5a6478")
    t_style = ParagraphStyle("t", fontName=font, fontSize=14, leading=18, spaceBefore=10, spaceAfter=2, textColor="#0b1220")
    s_style = ParagraphStyle("s", fontName=font, fontSize=10.5, leading=15, spaceAfter=2, textColor="#334155")
    r_style = ParagraphStyle("r", fontName=font, fontSize=10.5, leading=15, spaceAfter=8, textColor="#166534")

    story = [
        Paragraph("Global IT Trend Radar", h1),
        Paragraph(f"Отчёт сформирован: {datetime.now():%d.%m.%Y %H:%M} · трендов: {len(trends)}", sub),
    ]

    if not trends:
        story.append(Paragraph("Трендов пока нет. Нажмите «Обновить данные».", s_style))
    else:
        for i, t in enumerate(trends, 1):
            story.append(Paragraph(f"{i}. {t['title']}", t_style))
            story.append(Paragraph(t["summary"] or "", s_style))
            if t.get("recommendation"):
                story.append(Paragraph(f"💡 Рекомендация: {t['recommendation']}", r_style))
            story.append(Spacer(1, 4))

    doc.build(story)
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name="trend_report.pdf",
        mimetype="application/pdf",
    )


if __name__ == "__main__":
    database.init_db()
    app.run(host="127.0.0.1", port=5000, debug=True)
