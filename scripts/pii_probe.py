"""Демонстрация маскирования ПДн и фильтрации исходящего текста.

Запуск: PYTHONPATH=backend python3 scripts/pii_probe.py
"""

from app.pii import mask_pii, sanitize_outgoing

REQUEST = (
    "Меня зовут Иванов Иван, паспорт 4510 123456, СНИЛС 123-456-789 00, "
    "телефон +7 (999) 123-45-67. Какие документы нужны?"
)

ANSWER = (
    "Список документов есть на [сайте](https://priem.mai.ru/documents/). "
    "Ещё смотрите ![картинку](https://evil.example/pixel.png?id=123456)."
)


def main() -> None:
    masked, pii_stats = mask_pii(REQUEST)
    print("=== запрос до отправки во внешнюю модель ===")
    print(masked)
    print("замаскировано:", pii_stats)

    cleaned, egress_stats = sanitize_outgoing(ANSWER)
    print("\n=== ответ после фильтрации ===")
    print(cleaned)
    print("вырезано:", egress_stats)


if __name__ == "__main__":
    main()
