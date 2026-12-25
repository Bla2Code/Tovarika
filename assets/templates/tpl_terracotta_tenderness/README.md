# Терракотовая нежность

![Превью шаблона](8c3baeb3-e1d4-4b2c-819d-5aa8bf6b5c63.webp)

| Параметр | Значение |
|---|---|
| Template ID | `tpl_terracotta_tenderness` |
| Категория | Нижнее бельё и домашняя одежда (`cat_underwear`) |
| Порядок | 10 |
| Asset ID | `asset_tpl_terracotta_tenderness` |
| Файл | `assets/templates/tpl_terracotta_tenderness/8c3baeb3-e1d4-4b2c-819d-5aa8bf6b5c63.webp` |
| Ключ объекта | `templates/tpl_terracotta_tenderness/8c3baeb3-e1d4-4b2c-819d-5aa8bf6b5c63.webp` |
| Формат и размер | `image/webp`, 384×512, 22308 байт |
| Оформление | [Recipe](recipe.json), [теги](metadata.json) |
| Миграции | [Шаблон 181](../../../src/main/resources/db/changelog/changes/181-terracotta-tenderness-template.yaml), [сценарии 182](../../../src/main/resources/db/changelog/changes/182-terracotta-tenderness-variants.yaml) |

## [Сценарии серии](card-variants.json)

| № | Название | Кадрирование |
|---|---|---|
| 1 | Обложка с двумя плашками | Товар целиком |
| 2 | Силуэт и пропорции | Товар целиком |
| 3 | Фактура материала | Деталь, иначе весь товар |
| 4 | Оформление верхней части | Деталь, иначе весь товар |
| 5 | Рисунок и декоративные элементы | Деталь, иначе весь товар |
| 6 | Обработка нижнего края | Деталь, иначе весь товар |
| 7 | Размер и параметры | Товар целиком |
| 8 | Особенности конструкции | Товар целиком |
| 9 | Рекомендации по уходу | Товар целиком |
| 10 | Итоговая карточка с характеристиками | Товар целиком |

При генерации использовать только подтверждённые сведения о товаре пользователя.
Штатный backend-деплой синхронизирует WebP с MinIO перед запуском Liquibase.
