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

Последние прогоны: `472 passed, 2 skipped` (pytest, PR #200), `267 passed`
(`node --test ./*.test.mjs` в telegram-control), `463 passed, 2 skipped` (unittest
discover) — после PR #199.

---

## 2. Текущее состояние ветки

Ветка `feature/dzen-rss-body-and-nine-article-orders` от `origin/main` (`4fffbe0`),
коммит `42f6df1`, PR #200 открыт, все CI-проверки зелёные. PR ждёт решения владельца
о слиянии. Локальная ветка `fix/windows-portability-and-archive-index` — та самая,
что смержена как PR #199.

---

## 3. Направления текущего этапа — выполнены (PR #200)

Ветка `feature/dzen-rss-body-and-nine-article-orders`, коммит `42f6df1`.
PR: https://github.com/kaokshi/kaokshi.github.io/pull/200 (все CI-проверки зелёные).

### 3.1 Перенос изображений в Дзен

- **Было:** владелец получал только `article-v4.html` с картинками в base64. Пакет
  `delivery/dzen-upload.zip` создавался, но не доставлялся, поэтому запасной путь
  «загрузите JPEG кнопкой редактора» из `src/editorial_package.py` был недоступен.
- **Стало:** `src/editorial_dzen_transfer.py` — тот же файл предлагает свои JPEG для
  скачивания (`<section id="images">`, нумерация `00.jpg`…`07.jpg`, первый — обложка),
  плюс кнопка «Скопировать только текст». Решение владельца «one self-contained file
  per article» (PR #198) сохранено — отдельный второй файл не добавляется.

### 3.2 Копирование и RSS

- «Скопировать всю статью» захватывает весь `<main>` со всеми картинками одним
  действием — проверено тестом `tests/test_editorial_dzen_transfer.py`.
- **Новый модуль `src/editorial_rss_body.py`:** тело RSS-ленты строится из того же
  проверенного Word-пакета, что получает владелец, поэтому фид и доставленный файл
  не могут разойтись. Все иллюстрации inline на своих местах.
- `src/editorial_zen_executor.py` (`document()`) сохраняет `delivery/rss-article.json`
  с телом и списком файлов.
- `src/build.py` (`read_posts`) — fail-closed: статья, в теле которой нет всех
  `image_files`, не попадает в фид.

### 3.3 Связка моделей

- **Дефект исправлен:** `src/editorial_claudy.py` — `ROUTER_TEXT` был устаревшим
  захардкоженным списком; закреплённая в конфиге `google/gemini-3.5-flash` (роль draft)
  не имела маршрута и падала с `provider_route_unconfigured`. Теперь список выводится
  из `src/editorial_routerai.py::TEXT_CANDIDATES`.
- `telegram-control/model_cutover.py` и `telegram-control/model-cutover.mjs` читают
  набор моделей из `config/zen_core.json` (Python) и из того же файла (Worker) вместо
  собственных копий — переключение не может разойтись с конфигурацией владельца.

### 3.4 Девять статей в сутки

- **Дефект исправлен:** заказ допускает 9 статей, но `pilot_scope`, проверка
  подтверждённого заказа в `production_runner.py`, `layout_repair.py` и
  `editorial_zen_chat_resume.py` отвергали всё свыше трёх на канал — подтверждённый
  заказ на 9 статей нельзя было запустить. Все четыре места расширены до 9.
- `production_runner.py` — проверка заказа теперь `1 <= n <= 9` и `sum <= 9`.
- Проверено сквозным прогоном: заказ 9 → область 9 → 9 доставок, повторный запуск
  не отправляет ничего.
- Пропускная способность достаточна: 9 статей × 7 стадий = 63 стадии,
  `dispatch_cycle` обрабатывает до 18 за проход (нужно 4 прохода),
  `PILOT_AUTO_PASSES = 40`, `PILOT_MINUTES = 150`.
- Бюджет: `main_daily_rub` 300, `reserve_daily_rub` 50, `rolling_30_day_cap_rub` 9000.
  Фактическая стоимость 9 статей по расчётным сценариям проекта (72–176 ₽ за статью)
  **превышает дневной лимит 300 ₽** — это вопрос владельца, а не дефект кода.
  Порядок: 3 статьи на канал (текущая нагрузка) или поднятие лимита.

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
