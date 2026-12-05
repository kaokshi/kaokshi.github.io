# Как добавить редакционный канал

Один реестр определяет каналы для всего проекта: Worker, Python-конвейер, сайт и сбор статистики
Дзена. Жанр канала задаёт редакционные правила, поэтому второй канал того же жанра наследует их
без второй правки кода.

## Шаги

1. **Реестр.** Добавьте запись в `config/editorial_channels.json`:

   ```json
   {"key": "history", "title": "Слезы истории", "studioTitle": "Слезы истории",
    "genre": "science", "enabled": true,
    "blurb": "Наука и история в деталях.", "accent": "#8ab4f8"}
   ```

   `key` — латинские буквы, цифры и подчёркивание, он используется в путях хранилища и в
   идентификаторах статей. `genre` — один из `science`, `legends`, `cinema`; новый жанр требует
   правок конвейера.

2. **Копия для Worker.** Добавьте ту же запись в `telegram-control/editorial-channels.mjs`.
   Тест `telegram-control/editorial-channels.test.mjs` требует, чтобы оба файла совпадали
   дословно, иначе CI не пройдёт.

3. **Адрес канала.** Добавьте ссылку в `config/channel_subscription_urls.json`:

   ```json
   {"history": "https://dzen.ru/tearshistory"}
   ```

   Ссылка должна вести на `dzen.ru` или `www.dzen.ru` и не содержать query или якоря.

4. **Статистика.** Добавьте маршрут канала в секрет Actions `DZEN_STUDIO_ROUTES`:

   ```json
   {"history": "https://dzen.ru/profile/editor/id/<id>/publications-stat"}
   ```

   Затем зарегистрируйте вход канала один раз на доверенном компьютере с Chromium:

   ```
   node scripts/zen_studio_enroll.mjs enroll history
   ```

   Канал на своём аккаунте Яндекса хранит отдельную сессию (`vault:history`); канал на общем
   аккаунте использует сессию основного.

5. **Включение в производство.** Добавьте `key` в `production_channels` в `config/zen_core.json`
   и, если канал должен выходить сам, в `auto_release_active_channels` в `config/site.json`.
   По умолчанию новый канал только готовится, а не выпускается.

6. **Лимит заказа.** Один заказ остаётся ограничен девятью статьями. Если каналов станет больше
   трёх и заказ должен вмещать их все, поднимите предел в `src/editorial_zen_core.py`
   (`sum(counts) > 9`), в `telegram-control/production.mjs` и в промпте агента
   (`telegram-control/agent.mjs`).

## Что происходит с новым каналом

- Конвейер выбирает жанр канала и применяет его правила: научпоп работает с каталогом
  первоисточников, мистика — с авторскими иллюстрациями, кино — с проверенными кадрами.
- Сайт получает страницу канала, RSS-ленту и запись в sitemap.
- В Worker появляется канал в расписании, в проверке плана агента и в статистике Дзена.
- Новый канал не публикуется автоматически: `publication_enabled` остаётся `false`, а выпуск
  по-прежнему требует отдельной команды владельца.

## Проверка

```
python -m pytest tests/ -q
node --test telegram-control/*.test.mjs
```

Тесты должны показать новое имя канала в `test_editorial_zen_core`, в `studio-channels.test.mjs`
и в `editorial-channels.test.mjs`.
