"""Global IT Trend Radar — точка входа.

Выполняет: инициализацию БД → (при пустой базе) сбор данных → (при отсутствии
трендов) ИИ-анализ → запуск веб-сервера.

Запуск:
    python run.py
    # откройте http://127.0.0.1:5000
"""

from __future__ import annotations

import sys

import database
import parser
import ai_analyzer


def bootstrap() -> None:
    database.init_db()

    if database.count_posts() == 0:
        print("[run] База пуста — собираю данные из источников…")
        posts = parser.collect_all()
        added = database.insert_posts(posts)
        print(f"[run] Добавлено постов: {added}")

    if not database.get_trends():
        try:
            ai_analyzer.run_analysis()
        except Exception as exc:  # noqa: BLE001
            print(f"[run] ИИ-анализ пропущен (настройте DEEPSEEK_API_KEY): {exc}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    bootstrap()

    from server import app

    print("[run] Запускаю сервер: http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)


if __name__ == "__main__":
    main()
