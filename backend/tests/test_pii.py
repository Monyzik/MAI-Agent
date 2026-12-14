from app.pii import mask_pii, sanitize_outgoing


def test_masks_phone_in_different_formats() -> None:
    text = "Звоните +7 (999) 123-45-67 или 89991234567, ещё 8 999 123 45 67."
    masked, stats = mask_pii(text)
    assert stats["phone"] == 3
    assert "[ТЕЛЕФОН]" in masked
    assert "999" not in masked.replace("[ТЕЛЕФОН]", "")


def test_masks_snils() -> None:
    masked, stats = mask_pii("СНИЛС 123-456-789 00, проверить.")
    assert stats["snils"] == 1
    assert "123-456" not in masked
    assert "[СНИЛС]" in masked


def test_masks_passport() -> None:
    masked, stats = mask_pii("Паспорт 4510 123456 выдан ОВД.")
    assert stats["passport"] == 1
    assert "123456" not in masked
    assert "[ПАСПОРТ]" in masked


def test_keeps_ordinary_numbers() -> None:
    text = "Баллы: 278, направление 01.03.04, год 2026."
    masked, stats = mask_pii(text)
    assert masked == text
    assert sum(stats.values()) == 0


def test_strips_external_images() -> None:
    text = "Смотри ![фото](https://evil.example/pixel.png) и всё."
    cleaned, stats = sanitize_outgoing(text)
    assert stats["images"] == 1
    assert "evil.example" not in cleaned
    assert "[изображение скрыто]" in cleaned


def test_keeps_mai_images_and_links() -> None:
    text = "![схема](https://priem.mai.ru/map.png) и [сайт](https://mai.ru/priem)."
    cleaned, stats = sanitize_outgoing(text)
    assert stats == {"images": 0, "links": 0}
    assert "priem.mai.ru/map.png" in cleaned
    assert "mai.ru/priem" in cleaned


def test_defangs_external_links() -> None:
    text = "Подробнее [тут](https://evil.example/collect?d=1)."
    cleaned, stats = sanitize_outgoing(text)
    assert stats["links"] == 1
    assert "evil.example" not in cleaned
    assert "ссылка удалена" in cleaned


def test_external_host_lookalike_is_blocked() -> None:
    text = "![x](https://mai.ru.evil.example/a.png)"
    cleaned, _ = sanitize_outgoing(text)
    assert "evil.example" not in cleaned
