# Данные по запросу — парсинг как услуга

Коммерческий Telegram-бот: продажа баз данных (2ГИС, ВК, Авито, Wildberries) с оплатой в Telegram Stars. Очередь заданий на SQLite, исполнение распределено между GitHub Actions (официальные API) и Termux-воркером на телефоне (жилой IP). Никаких карт, PostgreSQL, Redis и Docker — только бесплатные сервисы.

## Архитектура

| Компонент | Где | За что отвечает |
|---|---|---|
| Бот-витрина | Render (Web Service, бесплатный) | каталог, оплата Stars, очередь jobs, статусы клиенту, worker API, мониторинг. Не парсит. |
| GitHub Actions | бесплатный раннер | парсинг ВК и 2ГИС (официальные API). Триггерится `repository_dispatch` от Render. |
| Termux-воркер | телефон (pull-режим) | парсинг Авито и WB (нужен жилой IP). Сам забирает задания с Render. |
| Очередь | SQLite на Render | единственный источник правды о заданиях |

Принцип безопасности: Termux делает только исходящие HTTP-запросы к Render. Никаких туннелей и открытых портов.

## Файлы

```
main.py                  бот-витрина (aiogram 3 + aiohttp webhook) + worker API + мониторинг
database.py              SQLite: jobs, heartbeats, leads + атомарный захват заданий
config.py                env-конфиг
texts.py                 все тексты для клиентов
products.py              каталог: цены в Stars, SLA, executor
parser_termux.py         Termux-воркер: цикл 60 с, heartbeat 5 мин, Авито/WB, Excel
parsers/vk.py            парсер ВК: discovery через поисковые движки + официальный API с анонимным токеном клиента (без VK_TOKEN)
parsers/gis.py           парсер 2ГИС (официальный Catalog API)
parsers/avito.py         парсер Авито (aiohttp + браузерные заголовки)
parsers/wb.py            парсер WB (публичный search API)
parsers/excel.py         генерация XLSX (openpyxl) со скрытой меткой file_label
parsers/run_actions.py   раннер для GitHub Actions
.github/workflows/parser.yml  workflow: repository_dispatch parse_job
```

## 1. Развертывание бота на Render

1. Залейте репозиторий на GitHub.
2. Render → New → Web Service → подключите репозиторий.
   - Runtime: **Python 3**
   - Build command: `pip install -r requirements.txt`
   - Start command: `python main.py`
3. Environment:
   | Переменная | Значение |
   |---|---|
   | `BOT_TOKEN` | токен от @BotFather |
   | `ADMIN_ID` | ваш Telegram ID (узнать у @userinfobot) |
   | `WORKER_TOKEN` | длинная случайная строка (Termux и Actions будут с ней стучаться) |
   | `BASE_URL` | `https://<ваш-сервис>.onrender.com` |
   | `GITHUB_REPO` | `ff569/Parser` |
   | `GITHUB_TOKEN` | Personal Access Token (classic) со scope `repo` — для `repository_dispatch` |
   | `DGIS_API_KEY` | ключ Catalog API 2ГИС |

Для парсера ВК токен пользователя не нужен: он сам получает анонимный токен официального мобильного клиента и обогащает данные через официальный API. При желании креды клиента можно переопределить переменными `VK_CLIENT_ID` / `VK_CLIENT_SECRET`.
4. Free-план засыпает через 15 минут — добавьте в cron-job.org бесплатный HTTP-пинг `GET https://<ваш-сервис>.onrender.com/` каждые 10 минут.

Webhook ставится автоматически при старте: `BASE_URL + /webhook/<BOT_TOKEN>`.

## 2. Настройка GitHub Actions

1. В репозитории: Settings → Secrets and variables → Actions, добавьте:
   - `BOT_TOKEN` — тот же токен бота (Actions сам отправляет файл клиенту через `sendDocument`);
   - `DGIS_API_KEY` — ключ 2ГИС;
   - `RENDER_BASE_URL` — `https://<ваш-сервис>.onrender.com`;
   - `WORKER_TOKEN` — тот же секрет воркера;
   - `ADMIN_ID` — ваш Telegram ID.
2. Workflow сработает автоматически: после оплаты Render дергает `repository_dispatch` с событием `parse_job` и параметрами задания. Раннер парсит, генерирует Excel, отправляет клиенту и закрывает job на Render.
3. Ручной тестовый прогон: Actions → Parser → Run workflow → выберите `job_type` и введите запрос (для 2ГИС формат `Казань, Стоматологии`). Файл уйдет админу, job в очередь не попадет.

Лимиты: приватный репозиторий — ~2000 минут/мес бесплатно (один заказ ≈ 2–5 минут → 400–600 заказов/мес), публичный — безлимит.

## 3. Запуск Termux-воркера (Авито/WB)

На телефоне установите F-Droid → Termux, затем:

```bash
pkg update && pkg install python git termux-services termux-api
pip install aiohttp openpyxl
git clone https://github.com/ff569/Parser.git && cd Parser
```

Экспортируйте переменные перед запуском:

```bash
export BOT_TOKEN="..."
export WORKER_TOKEN="..."
export BASE_URL="https://<ваш-сервис>.onrender.com"
export WORKER_ID="termux-1"
python parser_termux.py
```

Анти-сон набор (обязательно для 24/7):

```bash
termux-wake-lock
```

- Настройки Android → Приложения → Termux → Батарея → **Без ограничений** (главный убийца — Doze);
- установите Termux:Boot для автостарта после перезагрузки;
- `pkg install termux-services` и запуск через супервизор — процесс сам перезапустится при падении;
- телефон на зарядке 24/7.

Воркер раз в 60 секунд опрашивает `GET /worker/jobs` (только `executor='termux'`), раз в 5 минут шлет heartbeat (включая заряд батареи через termux-api), при трех подряд блокировках источника (403/429) делает паузу 15 минут и помечает задание `source_blocked`.

## 4. Что делает бот

- `/start` — приветствие и меню: **Каталог**, **Мои заказы**, **Помощь**.
- Каталог: ВК-базы (150 ⭐, 10–30 мин), 2ГИС (200 ⭐, 10–30 мин), Авито (300 ⭐, до 12 ч), WB (250 ⭐, до 12 ч).
- Оплата только Telegram Stars (XTR): счет → pre_checkout → `successful_payment` → создание job с исполнителем `actions` или `termux`.
- Worker API (аутентификация заголовком `X-Worker-Token`):
  - `GET /worker/jobs` — атомарный захват задания (`BEGIN IMMEDIATE`, два воркера не возьмут одно);
  - `POST /worker/jobs/{id}/done` — фиксация результата + сообщение клиенту;
  - `POST /worker/jobs/{id}/error` — ретрай или финальный отказ с автовозвратом Stars (`refundStarPayment`);
  - `POST /worker/heartbeat` — пульс воркера.
- Мониторинг (каждые 30 мин): heartbeat старше 60 мин → алерт админу; job в `in_progress` дольше 30 мин → возврат в `new`; job в `new` дольше 2 ч → алерт «очередь не разгребается»; Termux молчит более 24 ч → отмена заказов, возврат Stars, сообщение клиенту.
- `/stats` (только админ) — очередь, воркеры, лиды.
- CRM: таблица `leads` (источник, стадия) обновляется на `/start` и оплате.

## 5. Локальный запуск

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # заполните
python main.py
```

Для локальной отладки webhook нужен публичный URL (например, временный туннель) в `BASE_URL`; для продакшена на Render это не требуется.

## 7. Как работает парсер ВК без токена

Официальный API ВК закрыт подтверждением личности, а HTML-поиск vk.com анонимно отдаёт только JS-заглушку. Поэтому парсер устроен из двух слоёв:

1. **Discovery** — кандидаты на сообщества ищутся через поисковые движки (Bing → DuckDuckGo lite → Mojeek) по запросу `site:vk.com <ниша>`; из выдачи извлекаются `club/public/event`-id и короткие адреса сообществ.
2. **Enrichment** — каждый кандидат проверяется и обогащается через официальный API ВК с анонимным токеном официального Android-клиента (`api.vk.com/oauth/get_anonym_token` — выдаётся свободно, без логина и без подтверждения личности). Запрос `wall.get(extended=1)` возвращает название, короткий адрес, описание, точное число подписчиков и дату последнего поста; закрытые и удалённые сообщества отсеиваются автоматически.

Результат — тот же формат Excel, что и раньше. Нюанс: если поисковые движки блокируют IP раннера (у Actions это Azure — обычно ок), job завершится понятной ошибкой и заказ уйдёт в ретрай/возврат Stars; в этом случае ВК-заказы можно временно переключить на Termux-воркер (жилой IP), добавив в `products.py` продукту `vk_groups` значение `executor: "termux"`.

- Все секреты только в env (`BOT_TOKEN`, `ADMIN_ID`, `WORKER_TOKEN`, `GITHUB_TOKEN`, `DGIS_API_KEY`) и в GitHub Secrets. В коде и в git их нет.
- Ротация `WORKER_TOKEN` — простой редеплой на Render + обновление в Termux/Secrets.
- Файлы нигде не хранятся: Excel создается во временном файле, отправляется клиенту и удаляется в `finally`.
- Каждый Excel содержит скрытую колонку `label` с меткой заказа (`file_label`) — при сливе базы видно, чей заказ.
- Лимит разового заказа — 1000 строк (режется серверно); больше — отдельная позиция «под заказ».
