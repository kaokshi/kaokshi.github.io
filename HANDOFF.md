# HANDOFF — ZEN-AI editorial pipeline

Дата: 2026-12-02. Репозиторий: `E:\ZEN-AI`, remote `kaokshi/kaokshi.github.io`.
Ветка на момент записи: `fix/windows-portability-and-archive-index` (локально на 1 коммит позади
`origin/main` — тот же PR, смержен под другим SHA). **Перед новой работой: `git fetch && git checkout main && git pull`.**

Секреты и API-ключи в этом файле отсутствуют. Все ключи берутся из GitHub Secrets
(`ROUTERAI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_OWNER_ID`, `EDITORIAL_PRIVATE_TOKEN`,
`EDITORIAL_STATE_KEY_HEX`, `EDITORIAL_REVIEW_PUBLIC_KEY`, `ZEN_CORE_INTAKE_SECRET`).

---

## 1. Выполненная работа (завершена, смержена)

PR #199 — «Fix cross-platform text hashes, release settings and duplicate-topic guard»
(https://github.com/kaokshi/kaokshi.github.io/pull/199, смержен 2026-12-01, SHA в main: `4fffbe0`).

Найдено и исправлено 5 дефектов:

1. **Платформенная зависимость хешей текста.** `core.autocrlf=true` → рабочая копия на Windows
   с CRLF, индекс в LF. Бенчмарк хранил SHA-256 LF-формы, поэтому `read_manifest()` падал
   с `article_replay_source_changed` на любой Windows-машине.
   → Новый модуль `src/editorial_text_hash.py` (`digest_text_file`, `digest_text_bytes`).
   → Подключён в `src/editorial_image_benchmark.py`, `src/editorial_export_docx_zip.py`,
     `src/editorial_export_manual_10.py`, `src/editorial_manual_10_qa.py`.
   → Добавлен `.gitattributes` (`* text=auto eol=lf` + список бинарных расширений).
   → 397 файлов рабочей копии переведены в LF **через Git** (`git checkout-index -f`), не своим
     скриптом — в прошлый раз самописный скрипт повредил 2 JPEG, заменив байты `0D 0A` внутри данных.
     Все бинарные файлы проверены побайтово: `git hash-object` vs `git rev-parse`, расхождений нет.
2. **`peak_rss_mib()` на Windows всегда возвращал `None`.** Не были заданы `argtypes`, дескриптор
   процесса обрезался до 32 бит, вызов молча проваливался. Плюс macOS: `ru_maxrss` в байтах,
   а не в килобайтах.
3. **Guard дубликатов тем пропускал покрытый сюжет.** В `src/editorial_no_repeat.py` ветка с
   «биолюминесценцией» была мёртвой — пропуск всё равно требовал слово «свет». Тема
   «Биолюминесценция в морском планктоне» проходила как новая, хотя это тема существующей
   `content/articles/science-02-svetyascheesya-more.json`.
4. **`config/site.json` не управлял релизом.** Ключи `auto_release_active_channels` и
   `auto_release_risk_threshold` были в конфиге с коммита `9e2d062`, но код их не читал —
   использовались константы в `src/editorial_auto_route.py`. Теперь конфиг — источник истины,
   при некорректном значении откат к консервативным значениям по умолчанию (область релиза
   не расширяется).
   → Блокер `aggregate_risk_above_20` переименован в `aggregate_risk_above_threshold`
     (имя содержало число, которое конфиг может менять).
   → `.github/workflows/editorial-auto-route.yml` больше не фильтрует каналы жёстким списком,
     а читает тот же конфиг; добавлен шаг, **валидящий** согласованность конфига и кода
     (расхождение → джоб падает).
5. **Тесты симлинков падали на Windows** с WinError 1314 вместо пропуска. Добавлен helper
   `make_symlink` в `tests/test_editorial_atomic_delivery.py` → честный `skipTest` с причиной.

Новые тесты: `tests/test_editorial_text_hash.py`, `tests/test_editorial_no_repeat.py`,
`tests/test_editorial_release_settings.py`.

### Проверка безопасности авто-релиза (подтверждено явно, не по умолчанию)

- `publication_enabled` остался `false`; `config/site.json` коммитом **не** изменён.
  Diff по `content/`, `config/`, `site/`, `editorial-release-evidence/` — пуст.
- Блокер `ai_auto_release_threshold_not_validated` добавляется **безусловно**: идеальная статья
  с нулевым риском и полными доказательствами всё равно уходит владельцу. Снижение порога
  через конфиг этот барьер не обходит (проверено прогоном `decide()`).
- Некорректный/пустой/неизвестный список каналов → откат к `legends`/`science`;
  порог вне 0–100 или `True` вместо числа → откат к 20.
- CI на PR: `safety` (actionlint + gitleaks), `regression`, `offline`, `offline-tests`,
  `real-pilot`, `restore` — все pass; `cpu-comparison` skipped (штатно).

### Как проверять

```powershell
python -m pytest tests -q
python -m unittest discover -s tests
cd telegram-control; node --test *.test.mjs
```

Последние прогоны: `463 passed, 2 skipped` (unittest discover), `400 passed` (pytest до rebase),
`2 passed` для `model-cutover.test.mjs`.

---

## 2. Текущие незакоммиченные изменения

**Рабочая копия чистая.** `git status --short` пуст. Все правки предыдущего этапа смержены в main.

---

## 3. Результаты тестов по трём текущим направлениям

Все проверки выполнены вручную, без изменения файлов. Дефекты **не исправлены** — только найдены
и обоснованы (см. раздел 4).

### 3.1 Перенос изображений в Дзен

Работают: `src/editorial_dzen_transfer.py` (`transfer_zip`, `single_article_html`),
`telegram-control/dzen_transfer_delivery.py`, `telegram-control/document_delivery.py`.

- **Порядок вёрстки сохраняется корректно.** `transfer_zip` читает уже готовый DOCX, собранный
  функцией `package()` в `src/editorial_package.py` (обложка → оглавление → вступление →
  жирный заголовок → картинка → текст). Проверено на синтетическом DOCX: последовательность блоков
  в `manifest.json` совпадает с DOCX.
- **ZIP-структура корректна:** `images/00..06.jpg`, `manifest.json`, `Перенос в Дзен.html`,
  `Статья для просмотра.docx`, `Текст.txt`. Все `src` в HTML присутствуют в архиве.
- **Дефект (главный по этому направлению):** владелец получает **только** `article-v4.html`
  (`telegram-control/dzen_transfer_delivery.py:60`, формат зафиксирован в
  `telegram-control/production_runner.py:377` как `telegramDocumentFormat: article-v4-html`).
  Это один самодостаточный файл, где картинки встроены как base64 data-URI (72 % объёма файла).
  Отдельные JPEG-файлы для загрузки кнопкой редактора **не доставляются**: пакет
  `delivery/dzen-upload.zip` создаётся в `src/editorial_zen_executor.py:605`, но
  `deliver_transfer_documents` / `deliver_single_articles` его не читают — ищут только
  `article.docx` + `manifest.json`.
  При этом сам проект в `src/editorial_package.py:344` пишет владельцу:
  «Если редактор не принимает встроенные картинки, вставьте текст из отдельного DOCX и загрузите
  JPEG кнопкой редактора» — но этот запасной путь (DOCX + JPEG + лицензии) владельцу **не
  передаётся**. Решение владельца «one self-contained file per Dzen article» (PR #198, `71f9fbd`)
  заменило доставку DOCX+ZIP на один HTML и убрало fallback.

### 3.2 Новая связка моделей

Текущая политика в `config/zen_core.json` → `future_order_models`:

```
plan: anthropic/claude-sonnet-5.5
draft: google/gemini-3.5-flash
edit: anthropic/claude-sonnet-5.5
visual_plan: anthropic/claude-sonnet-5.5
images: bytedance-seed/seedream-5-0-flash
```

Проверено и **корректно**:

- Набор ролей совпадает с `MODEL_ROLES = ("plan","draft","edit","visual_plan","images")`.
- `validate_editorial_settings()` принимает этот набор; запрет `draft == edit` не нарушен.
- Все модели есть в `WRITE_MODELS["/chat/completions"]` (`src/editorial_routerai.py`).
- `MeteredRouter` (`src/editorial_zen_executor.py:107`) корректно перекрывает `price`,
  `text_bound`, `request` и использует `self.models`, а не константу `MODELS` — закреплённые
  модели действительно применяются, а не только декларируются.
- Базовый `Spend.chat` использует `getattr(self, "models", MODELS).get(role)` — безопасен.
- Переключение роли `brain` → `visual_plan` в `MeteredRouter.chat` работает: `classify()` покрывает
  все реально используемые стадии (`image-NN-attempt-M-revised-brief` и т. п.).

### 3.3 Автономное производство 9 статей в сутки

- **Заказ на 9 статей валиден и доходит до Core:** `validateJob` (`telegram-control/production.mjs:19`)
  допускает суммарно ≤ 9 и ≤ 10 на канал; `validate_plan` (`src/editorial_zen_core.py:109`)
  допускает `sum(counts) <= 9`. Это документированный предел
  (`docs/ZEN_CORE_ROUTERAI.md`: «всего до девяти статей на задание»).
- **Доставка выдерживает 9 статей:** регулярные выражения `([1-9])` в
  `telegram-control/dzen_transfer_delivery.py:31` и `telegram-control/document_delivery.py:39`
  пропускают номера 1–9 (проверено перебором).
- **Пропускная способность:** статья проходит 7 стадий (`STAGES`), т.е. 9 статей = 63 стадии.
  `dispatch_cycle` (`telegram-control/production_runner.py:98`) обрабатывает до 18 статей за проход,
  `PILOT_PER_CYCLE = 6`, `PILOT_MINUTES = 150`, `PILOT_AUTO_PASSES = 40`.
- **Планировщик создаёт по 1 статье на слот** (`telegram-control/core.mjs:103`:
  `items:[{channel:slot.channel,count:1}]`), максимум 30 слотов в сутки
  (`validateSchedule`, `core.mjs:34`).
- **Решение владельца:** «по две статьи на канал» = 6 статей (AGENTS.md, `docs/ZEN_CONTROL_THREE_CHANNELS.md`,
  `docs/EDITORIAL_AUTOMATION.md:49`). Коммит `d7f8118` — «any confirmed order of up to two
  articles per channel may run as a pilot». То есть 9 — технический предел заказа,
  а текущая рабочая нагрузка — 6.

---

## 4. Оставшиеся задачи (следующий этап)

### 4.1 Перенос изображений в Дзен — вернуть запасной путь

**Суть:** при недоступности встроенных картинок в редакторе Дзена у владельца нет ни DOCX,
ни отдельных JPEG, ни файлов с правами — только один HTML с base64.

**Что делать (предлагаемый путь, требует решения владельца):**
- Доставлять вместе с `article-v4.html` ещё и пакет с отдельными JPEG (или сам ZIP
  `dzen-upload.zip`, уже собираемый в `src/editorial_zen_executor.py:605`), либо
- Включить в `article-v4.html` ссылки на файлы рядом (относительные `images/NN.jpg`) рядом
  с блоком «Сохранить JPEG» — как это уже делает `transfer_zip` в
  `src/editorial_dzen_transfer.py` (строка с `Сохранить JPEG`), чтобы был явный путь загрузки.
- **Внимание:** решение владельца «one self-contained file per article» (PR #198) надо не
  отменять молча — вынести вопрос владельцу.

**Ключевые файлы:**
- `src/editorial_dzen_transfer.py` — `transfer_zip` (стр. 15), `single_article_html` (стр. 137)
- `telegram-control/dzen_transfer_delivery.py` — `deliver_transfer_documents` (стр. 24),
  `deliver_single_articles` (стр. 70), `main` (стр. 73)
- `telegram-control/document_delivery.py` — `send_document` (стр. 13), `deliver_documents` (стр. 32)
- `src/editorial_package.py` — `dzen_upload_zip` (стр. 304), `dzen_clipboard_html` (стр. 251)
- `src/editorial_zen_executor.py` — `document` (стр. 580), создание `dzen-upload.zip` (стр. 605)
- `telegram-control/layout_repair.py` — `repair_zip` (стр. 102-133), уже чинит `dzen-upload.zip`
- Тесты: `tests/test_editorial_dzen_transfer.py`

### 4.2 Связка моделей

Отдельных дефектов в применении связки не найдено. Что требует внимания при следующем изменении
моделей:

- `telegram-control/model_cutover.py:37-47` — функция `prior_policy(target, req)` содержит
  **захардкоженный** набор моделей. После коммита `68cc5b4` (#195) конфиг изменился
  (`edit`: deepseek → sonnet), и ветка `zen-core/model-editor-cutover-v1` теперь ожидает
  `edit: anthropic/claude-sonnet-5.5`, а возвращает `{**target, "edit": "deepseek/..."}`.
  Ветка `zen-core/model-cutover-v1` (стр. 45) требует `target["edit"] == deepseek/...` и потому
  **не применима** к текущему конфигу. Тесты `telegram-control/model-cutover.test.mjs`
  используют старый набор и **не покрывают** текущий конфиг.
  → При следующем переключении обновить `prior_policy` и добавить тест, сверяющий
    `prior_policy` с `config/zen_core.json`.

**Ключевые файлы:**
- `config/zen_core.json` — `future_order_models`
- `telegram-control/model_cutover.py` — `prior_policy` (стр. 37), `apply_editor` (стр. 50)
- `src/editorial_zen_core.py` — `validate_editorial_settings` (стр. 53), `settings_canonical` (стр. 47)
- `src/editorial_zen_executor.py` — `MeteredRouter.__init__` (стр. 109), `chat` (стр. 175)
- `src/editorial_routerai.py` — `MODELS` (стр. 13), `TEXT_CANDIDATES` (стр. 21), `WRITE_MODELS` (стр. 30)
- `telegram-control/model-settings.mjs` — `CANDIDATE_MODELS` (стр. 11), `ROLES` (стр. 21)
- `telegram-control/production.mjs` — `STAGES` (стр. 3) с моделями по умолчанию

### 4.3 Производство 9 статей в сутки

**Наблюдения, требующие решения владельца (не дефекты кода):**

- Область пилота ограничена регулярным выражением `[1-3]` в 5 местах:
  `telegram-control/production_runner.py:160` (`pilot_scope`),
  `telegram-control/layout_repair.py:97`,
  `src/editorial_zen_chat_resume.py:75`,
  `.github/workflows/zen-core-intake-runner.yml:78`,
  плюс `pilot_scope` дополнительно ограничивает список 9 именами (`len(names) > 9`).
  План допускает до 9 на канал — ограничение пилота уже штатное, но при заказе
  «9 в сутки» его придётся расширять осознанно.
- Режим `manual` / `semi_autonomous` требует явного intent владельца на стадии `images` и `package`
  (`src/editorial_zen_dispatch.py:27-38`) — для 9 статей это 9 intent'ов на канал.
- `execution_enabled` в `config/zen_core.json` остаётся `false`; включается только через
  `ZEN_CORE_PRODUCTION_ENABLED=true` и `private_executor_available` (`src/editorial_zen_core.py:125`).

**Ключевые файлы:**
- `src/editorial_zen_core.py` — `validate_plan` (стр. 91), `articles` (стр. 219), `budget` (стр. 410)
- `src/editorial_zen_dispatch.py` — `select_stage` (стр. 8), `dispatch_one` (стр. 39)
- `telegram-control/production_runner.py` — `dispatch_cycle` (стр. 81), `dispatch_passes` (стр. 234),
  `pilot_scope` (стр. 153), константы (стр. 76-78), `main` (стр. ~340)
- `telegram-control/production.mjs` — `validateJob` (стр. 15), `STAGES` (стр. 3)
- `telegram-control/core.mjs` — `slots` (стр. 37), `validateSchedule` (стр. 26), `alarm` (стр. 92)
- `.github/workflows/zen-core-intake-runner.yml` — расписание `7,22,37,52 * * * *`

---

## 5. Постоянные ограничения проекта (не нарушать)

Из `AGENTS.md`:

- **Не публиковать.** `publication_enabled=false`, `release_hold`, `publication_authorized` —
  не трогать без явной команды владельца. Успешная проверка ≠ разрешение публикации.
- **Запрет авторского контента.** Не писать, не переписывать и не предлагать тексты статей,
  заголовки, планы, подписи к изображениям. Разрешены только: код, prompts-as-code с общими
  правилами качества, конфигурация, тесты с явно синтетическими фикстурами, инфраструктура,
  фактические отчёты о статусе. Тесты не должны имитировать создание настоящих статей.
- **Вёрстка (заказ владельца от 23.11.2026):** заголовок → оглавление → сильнейшая обложка →
  короткое вступление → для каждого раздела: **жирный заголовок → сразу подходящая картинка →
  текст**. 6–7 разделов, 7–8 различных изображений, ровно одна обложка плюс по одной на раздел.
  Пустые абзацы-разделители и текстовые пробелы запрещены. Неполная вёрстка = блокирующий дефект.
- **Длина (policy v2, с 29.11.2026):** 4000–6000 символов без пробелов, до 6500 только при
  непустом `length_exception_reason`. Заказы, созданные до 29.11.2026, остаются на v1
  (3000–6000, до 7000) — не переписывать. `lengthPolicy` закрепляется в заказе при подаче.
- **Индекс Model A** — среднее арифметическое трёх классификаторов 0–100; флаг ревью строго >80.
  Это не процент ИИ-авторства. Никогда не заявлять, что детектор доказывает происхождение,
  и не оптимизировать текст под обход классификаторов.
- **Ревизии:** до 5 ревизий редакционного агента, затем не более 2 через подключённый транспорт
  ChatGPT. Каждая попытка — реальное изменение текста, неизменяемый SHA-256, задокументированная
  содержательная проблема, полный свежий набор проверок.
- **Кино:** для кадров обязательны происхождение и проверка изображения; в приватном пакете права
  записываются как `not_checked`.
- **Самопроизводство** (`config/agent_learning.json`) — обратная связь, а не фоновое переобучение:
  не менять автоматически веса, порог >80, циклы ревизий и политики публикации.

---

## 6. Карта репозитория (кратко)

```
src/                          Python-конвейер
  editorial_length.py          политики длины v1/v2, check_length / check_html_length
  editorial_layout.py          проверка вёрстки (обложка + по картинке на раздел)
  editorial_review.py          канонический текст, structural_checks, правила жанров
  editorial_package.py         сборка DOCX/HTML/MD + dzen_upload_zip + dzen_clipboard_html
  editorial_dzen_transfer.py   transfer_zip / single_article_html (перенос в Дзен)
  editorial_ai_check.py        4 диагностических детектора, порог ревью >80
  editorial_agent_v1.py        маршрутизация ревизий и эскалация
  editorial_auto_route.py      риск-скоринг и решение о релизе (читает config/site.json)
  editorial_auto_release.py    применение подтверждённого авто-релиза
  editorial_zen_core.py        SQLite-ядро: заказы, стадии, бюджет, модели
  editorial_zen_dispatch.py    выбор следующей стадии, intent'ы владельца
  editorial_zen_executor.py    исполнение стадий, MeteredRouter, закреплённые модели
  editorial_zen_cloud.py       CloudCore, GitHubStore (private storage)
  editorial_memory.py          write/read_json/digest, PrivateGit
  editorial_text_hash.py       канонический хеш текста (CRLF/LF-независимый)
  build.py                     сборка сайта и RSS, publication_enabled=false
telegram-control/             Node/Worker + Python-скрипты доставки владельцу
  core.mjs                     планировщик слотов, ZEN CORE
  production.mjs               STAGES, validateJob (≤9 статей)
  model-settings.mjs           каталог моделей владельца
  model_cutover.py             одобренное переключение моделей (prior_policy — хардкод!)
  dzen_transfer_delivery.py    доставка файлов в Telegram владельцу
  document_delivery.py         отправка DOCX/архива в Telegram
  production_runner.py         циклы исполнения, область пилота, доставка
config/
  site.json                    publication_enabled=false, auto_release_*
  zen_core.json                future_order_models, бюджет, execution_enabled=false
  ai_revision_policy.json      пороги ревизий
  agent_learning.json          политика самопроизводства
.github/workflows/             40+ workflow; ключевые: editorial-repo-guardrails (actionlint+gitleaks),
                              editorial-auto-route, publish.yml, zen-core-intake-runner
tests/                         67 файлов, unittest-совместимые (pytest тоже работает)
```

## 7. Проверка перед коммитом (обязательно)

```powershell
python -m pytest tests -q
python -m unittest discover -s tests
cd telegram-control; node --test *.test.mjs; cd ..
python -m compileall -q src/
```

Перед коммитом: `git diff --stat`, убедиться, что в коммите нет `content/`, `config/site.json`,
`editorial-release-evidence/` и флагов публикации. Для PR — базовая ветка `main`,
ветка с префиксом пользователя, один коммит на исправление, проверки CI зелёные.

Изменения правил релизного контура (авто-релиз, модели, публикация) требуют отдельного
подтверждения владельца и не должны попадать в общий PR без его слов.
