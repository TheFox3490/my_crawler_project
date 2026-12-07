# my_crawler_project — агент по постмортемам инцидентов

LLM-агент, который отвечает на вопросы об outage-ах и операционных сбоях по базе публичных постмортемов
(~250 документов: Cloudflare, AWS, GitHub, Google Cloud, Slack, …). Агент ищет по базе сам: формулирует
запросы, читает нужные разделы документов, сверяет детали вопроса с текстом и честно говорит, когда
прямого прецедента в базе нет.

Части проекта:

- **pipeline** — сбор корпуса: списки постмортемов → страницы → markdown → метаданные (LLM) → индекс в Qdrant;
- **search** — гибридный поиск (dense + BM25, по summary и по фрагментам полного текста) с реранкером;
- **agent** — LangGraph-агент поверх поиска и HTTP-сервис с входом по паролю, стримингом и лимитами расходов;
- **frontend** — веб-интерфейс чата (React): ход работы агента в реальном времени, ответ, источники;
- **eval** — наборы вопросов и скрипты замеров поиска и агента;
- **reader** — отдельный «локальный Jina»: URL → чистый markdown без LLM.

## Архитектура

```mermaid
flowchart LR
    subgraph pipeline [pipeline: сбор корпуса]
        S[seeds.py<br/>списки постмортемов] --> R[read.py<br/>reader: страница → markdown]
        R --> E[enrich.py<br/>LLM: релевантность + метаданные]
        E --> N[normalize.py<br/>компании, технологии]
        N --> B[build_index.py + chunk.py<br/>dense-векторы документов и фрагментов]
        B --> SP[add_sparse.py<br/>+ BM25]
    end
    SP --> Q[(Qdrant<br/>incident_documents_v4<br/>incident_chunks_v4)]
    UI[frontend<br/>React SPA] -->|/api, SSE| API
    subgraph service [agents/incident_agent]
        API[Flask API<br/>login, SSE, лимиты] --> A[LangGraph-агент<br/>DeepSeek V4.1]
        A -->|search_incidents| H[гибридные кандидаты<br/>→ Voyage rerank-2.5]
        A -->|read_incident| Q
        H --> Q
        A --> DB[(SQLite<br/>диалоги, артефакты,<br/>пользователи, расходы)]
    end
```

## Быстрый старт

```bash
uv sync
cp .env.example .env            # заполнить OPENAI_*, AGENT_SECRET_KEY
docker compose up -d qdrant     # Qdrant 1.17 на 127.0.0.1:6333
```

Индекс: либо собрать его из `data/` (раздел «Сборка базы»), либо, если есть локальная копия Qdrant
(`qdrant_local_data/`), перенести её на сервер:

```bash
uv run python -m pipeline.migrate_qdrant
```

Пользователь и запуск:

```bash
uv run python -m agents.incident_agent.auth add-user alice      # спросит пароль
uv run python -m agents.incident_agent.serve --host 127.0.0.1   # HTTP API на 127.0.0.1:8000
uv run python -m agents.incident_agent.run_agent                # или диалог в терминале
```

Веб-интерфейс — раздел «Веб-интерфейс».

## Структура репозитория

| Путь | Что там |
|---|---|
| `agents/incident_agent/` | агент и сервис: `agent.py` (сборка), `tools.py`, `prompts.py`, `middleware.py` (проверка ссылок), `chat_model.py` (возврат рассуждений модели), `flask_app.py`, `streaming.py`, `artifacts.py`, `auth.py`, `spend.py` |
| `search/` | `hybrid_search.py` (кандидаты из 4 списков, RRF), `reranked_search.py` (+ реранкер, метки совпадения), `rerank.py`, `qdrant_search_api.py` (клиент, фильтры, эмбеддинги), `multi_search.py` (для старых замеров) |
| `pipeline/` | этапы сбора корпуса и индексации, `migrate_qdrant.py` |
| `data/` | `seeds.jsonl`, `docs/<id>/` (markdown, метаданные), `normalization.json`, `qdrant_ready_v2.jsonl` (датасет индекса), `chunks_v3.jsonl`, `legacy/` (данные старого пайплайна, нужные новому) |
| `eval/` | `questions.jsonl` (192 вопроса), подмножества, скрипты замеров, `results/` |
| `experiments/` | пробы: сохраняет ли провайдер/LangChain рассуждения модели |
| `frontend/` | веб-интерфейс: `src/api/` (клиент, SSE), `src/chat/` (ход агента, разговор), `src/layout/` (вход, боковая панель) |
| `reader/` | локальный reader (URL / HTML / PDF → markdown) |
| `docker-compose.yml` | Qdrant |

Старый пайплайн (этапы `1_…8_*.py`, viewers, промежуточные файлы, диаграммы старой архитектуры)
удалён из рабочего дерева; он доступен по тегу `legacy-v1`.

## Агент

Инструменты:

- `search_incidents(query, company?)` — топ-5 инцидентов. У каждого лучший фрагмент текста (номер
  чанка, раздел) и метка реранкера: `strong` / `possible` / `weak`. Если даже лучший результат ниже
  калиброванного порога, инструмент прямо пишет, что совпадения, вероятно, нет;
- `read_incident(point_id, chunks?)` — сводка документа, список его разделов по номерам чанков и полный
  текст выбранных чанков (до 4 за вызов);
- `research_update(...)` — видимая самопроверка гипотезы; по умолчанию **выключен**: на гибридном поиске
  с реранкером он не меняет качество, но добавляет ~40% токенов (`build_agent(research_updates=True)`).

Ограничения и защиты:

- бюджет на ход: 8 поисков, 12 чтений (`AGENT_SEARCH_BUDGET`, `AGENT_READ_BUDGET`; `ToolCallLimitMiddleware`).
  Вызов сверх бюджета не выполняется: модель получает «Tool call limit exceeded» и отвечает по найденному.
  Бюджет поиска назван в системном промпте, чтобы модель планировала запросы под него. Одинаковый поиск
  дважды не выполняется;
- проверка ссылок: финальный ответ с URL, которого не вернул ни один инструмент, один раз отправляется
  модели на исправление (`middleware.py`);
- правила промпта: детали вопроса сверяются с текстом документа; если ни один инцидент не совпадает со
  всеми деталями, ответ начинается с этого, затем — к какому инциденту относится каждая деталь.

Модель — `OPENAI_MODEL` (в примере `deepseek/deepseek-v4.1-flash-1017`) через OpenAI-совместимый endpoint.
`ChatOpenAI` теряет рассуждения модели в обе стороны; `chat_model.py` сохраняет их и отправляет обратно
в поле `OPENAI_REASONING_ECHO_FIELD` (на routerai для DeepSeek работает только `reasoning_content`;
проверка — `experiments/reasoning_echo_probe.py`). Температура 0.0: рекомендованная 1.0 в замере дала то же
качество при большем числе шагов и цене.

## Поиск

`search/reranked_search.py`:

1. **кандидаты** (`hybrid_search.py`): объединение топ-20 четырёх списков — dense по документам (5 именованных
   векторов: full / summary / symptoms / cause / fix), dense по фрагментам, BM25 по документам, BM25 по
   фрагментам; у каждого документа запоминается лучший фрагмент;
2. **реранк**: Voyage rerank-2.5 по «заголовок + summary + лучший фрагмент» для топ-20 по RRF;
3. **метка**: оценка реранкера ≥ 0.70 → `strong` (порог разделяет вопросы с ответом и без, AUC 0.999).

Фрагменты (`pipeline/chunk.py`) режутся по структуре markdown: абзацы, блоки кода и таблицы целиком,
800–2400 символов, к эмбеддингу добавляется шапка «заголовок — компания (дата), раздел».

## Сборка базы

```bash
uv run python -m pipeline.seeds          # data/seeds.jsonl из списков постмортемов
uv run python -m pipeline.read           # страницы → data/docs/<id>/content.md (reader; Wayback и сохранённый HTML как запасные источники)
uv run python -m pipeline.enrich         # LLM: релевантность и метаданные → enrich.json
uv run python -m pipeline.normalize      # канонические названия компаний и технологий
uv run python -m pipeline.build_index    # документы → incident_documents_v3 (dense)
uv run python -m pipeline.chunk          # фрагменты → incident_chunks_v3 (dense)
uv run python -m pipeline.add_sparse     # v3 → v4 с BM25: то, по чему ищет агент
```

Платные шаги — `enrich`, `normalize` и эмбеддинги; `read --from-saved` переизвлекает текст из сохранённых
страниц без сети. Wayback с этой машины доступен только через SOCKS-туннель (`--wayback-proxy`).

## HTTP API

| Метод | Что делает |
|---|---|
| `POST /api/login` `{username, password}` · `POST /api/logout` · `GET /api/me` | вход (сессионная cookie), выход, текущий пользователь и его лимиты |
| `POST /api/chat` `{message, thread_id?}` | один ход: ответ, вызовы инструментов, артефакт, стоимость |
| `POST /api/chat/stream` | тот же ход как Server-Sent Events: `reasoning`, `token`, `tool_start` / `tool_end`, `retry`, `done` |
| `GET /api/threads` · `/api/threads/<id>/messages` · `/api/threads/<id>/artifacts` · `/api/artifacts/<id>` | диалоги и артефакты пользователя |
| `GET /api/sources/<point_id>` | сохранённый Markdown постмортема из Qdrant и адрес оригинала |

- **Состояние**: диалоги (LangGraph checkpoints), артефакты, пользователи и расходы — в SQLite
  (`AGENT_DB_PATH`, по умолчанию `data/agent.sqlite`), переживают перезапуск.
- **Артефакт** собирает сервис после каждого ответа, без LLM: текст ответа, источники (название, компания,
  дата — из результатов инструментов), что агент нашёл и прочитал, токены и стоимость.
- **Доступ**: всё, кроме `/api/health` и `/api/login`, требует входа (cookie HttpOnly / SameSite=Lax или HTTP
  Basic). Регистрации нет, пользователей заводит администратор (`auth add-user | passwd | delete-user |
  list-users`), пароли — scrypt-хэши. Пользователь берётся только из входа, чужой диалог — 404. После 10
  неудачных входов с адреса за 15 минут — 429.
- **Лимиты** на пользователя в сутки (UTC): `AGENT_DAILY_LIMIT_RUB=30`, `AGENT_DAILY_QUESTIONS=30`, сверх —
  429. Стоимость хода = вызовы модели (фактическое списание из ответа провайдера, для любой модели) +
  реранкер (токены × цена из `/models` провайдера). Отчёт: `uv run python -m agents.incident_agent.auth spend`.
- **Публичный доступ**: HTTPS через reverse proxy или туннель, `AGENT_COOKIE_SECURE=true`,
  `AGENT_PROXY_HOPS=1`, production WSGI-сервер (например, `waitress`) вместо `flask run`.

## Веб-интерфейс

`frontend/`: Vite + React 19 + TypeScript, Tailwind CSS 4 и shadcn/ui (Radix), TanStack Query для данных API,
React Router (`/` — новый разговор, `/c/<id>` — сохранённый), react-markdown для ответа.

- **Стриминг**: `/api/chat/stream` принимает POST, поэтому вместо `EventSource` — `fetch` и `eventsource-parser`.
  События складываются в состояние хода (`src/chat/turn.ts`, тесты — `turn.test.ts`): рассуждения модели,
  текст между вызовами инструментов и сами вызовы показываются в «Ходе работы», ответ — по токенам.
- Ходы в процессе хранятся вне компонентов (`src/chat/liveTurns.ts`): ответ дописывается, даже если открыть
  другой разговор; после `done` разговор перечитывается с сервера, и ход показывается уже из истории.
- Под ответом — источники из артефакта и стоимость хода, в боковой панели — разговоры и дневные лимиты.

Разработка (Vite проксирует `/api` на API, так что cookie входа работает без CORS):

```bash
uv run python -m agents.incident_agent.serve --host 127.0.0.1 --port 8000
cd frontend && npm install && npm run dev       # http://127.0.0.1:5173
npm test && npm run lint && npm run build       # тесты, oxlint, сборка в frontend/dist
```

В образе фронт собирается отдельной стадией `Dockerfile`, Flask отдаёт сборку (`FRONTEND_DIST`): `/assets/*`
с долгим кэшем, `index.html` — без кэша, неизвестные `/api/*` — 404 в JSON.

## Развёртывание (postmortems.fieldxr.ru)

Стек `deploy/docker-compose.yml`: Qdrant + API (`Dockerfile`: сборка фронта, только зависимости сервиса,
waitress, BM25-модель внутри образа). API и веб-интерфейс слушают `127.0.0.1:8101` (один origin: cookie входа
без CORS), HTTPS и домен — системный nginx (`deploy/postmortems.fieldxr.ru.conf`).

На сервере в `~/projects/postmortems` (код без `data/`, `eval/`, `reader/`; секреты — в `deploy/.env`, права 600):

```bash
# с рабочей машины: код сервиса
tar -czf src.tgz --exclude=node_modules --exclude=dist Dockerfile .dockerignore pyproject.toml uv.lock .python-version README.md agents search pipeline deploy frontend
scp src.tgz srv:projects/postmortems/ && ssh srv "cd ~/projects/postmortems && tar -xzf src.tgz && rm src.tgz"

# на сервере: deploy/.env — OPENAI_*, QDRANT_COLLECTION/QDRANT_CHUNK_COLLECTION, AGENT_SECRET_KEY (свой), AGENT_DAILY_*
docker compose -f deploy/docker-compose.yml up -d --build

# индекс (один раз): Qdrant сервера доступен только с хоста, грузим через SSH-туннель
ssh -N -L 16333:127.0.0.1:6340 srv &
uv run python -m pipeline.migrate_qdrant --url http://127.0.0.1:16333 --batch 32 --recreate

# nginx и сертификат (sudo)
sudo cp deploy/postmortems.fieldxr.ru.conf /etc/nginx/sites-available/   # сначала только server на :80 — до выпуска сертификата
sudo ln -s /etc/nginx/sites-available/postmortems.fieldxr.ru.conf /etc/nginx/sites-enabled/   # как у остальных сайтов srv
sudo certbot certonly --webroot -w /var/www/html -d postmortems.fieldxr.ru
sudo nginx -t && sudo systemctl reload nginx

# пользователи
docker compose -f deploy/docker-compose.yml exec api python -m agents.incident_agent.auth add-user <name>
```

Обновление: снова скопировать код и `docker compose -f deploy/docker-compose.yml up -d --build`; диалоги,
пользователи и индекс лежат в volume и не теряются.

## Eval

`eval/questions.jsonl` — 192 вопроса: по полным текстам и по summary, вопросы пользователя, вопросы без
ответа в базе (1С, SAP), ловушки с похожими инцидентами (`source: claude_decoys`). Правильные документы
сравниваются по каноническому URL.

```bash
uv run python -m eval.run_retrieval_eval                                   # поиск без реранкера
uv run python -m eval.run_rerank_eval2                                     # кандидаты + реранкеры
uv run python -m eval.run_agent_eval --models deepseek/deepseek-v4.1-flash # агент, eval/agent_subset.json
uv run python -m eval.run_agent_eval --subset eval/decoy_subset.json       # агент на ловушках
uv run python -m eval.rejudge eval/results/agent_<stamp>.jsonl             # второй судья + арбитр
```

`run_agent_eval` поддерживает варианты агента (`--variants echo=…,ru=on|off,temp=…`), повторы
(`--ids`, `--repeats`), считает реальную стоимость (модель + реранкер) и пишет рассуждения в трассу.
Судья во время прогона — Claude Haiku 5.5, арбитр по спорным оценкам — Claude Sonnet 5.5.

Результаты (октябрь 2026, DeepSeek V4.1 Flash):

| Замер | Результат |
|---|---|
| поиск: гибридные кандидаты + Voyage rerank-2.5, 145 вопросов | hit@1 0.99, MRR 0.99 |
| агент, 40 вопросов | 0.98 (39 из 40 correct), 7.8 вызова инструментов, ~0.9 ₽ на вопрос |
| агент, 31 ловушка | 29 correct, 2 partial |
| агент, 10 составных вопросов без ответа (детали из двух инцидентов) | 8 correct, 2 partial |

## Конфигурация (`.env`)

| Переменная | Назначение |
|---|---|
| `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_EMBEDDING_MODEL` | OpenAI-совместимый провайдер, модель агента, эмбеддинги (bge-m3) |
| `OPENAI_REASONING_ECHO_FIELD` | поле, в котором рассуждения модели возвращаются ей (`none` — выключить) |
| `QDRANT_LOCAL_MODE`, `QDRANT_URL`, `QDRANT_LOCAL_PATH` | сервер Qdrant (основной) или local mode (запасной: один процесс, без параллельности) |
| `QDRANT_COLLECTION`, `QDRANT_CHUNK_COLLECTION` | `incident_documents_v4`, `incident_chunks_v4` |
| `AGENT_DB_PATH` | SQLite сервиса |
| `AGENT_SECRET_KEY` | подпись cookie (обязательно для HTTP API) |
| `AGENT_COOKIE_SECURE`, `AGENT_PROXY_HOPS` | для работы за HTTPS / reverse proxy |
| `AGENT_DAILY_LIMIT_RUB`, `AGENT_DAILY_QUESTIONS` | дневные лимиты на пользователя |
| `AGENT_SEARCH_BUDGET`, `AGENT_READ_BUDGET` | вызовы поиска и чтения на один вопрос (8 и 12) |

## Local reader (`reader/`)

Локальный аналог r.jina.ai: URL → чистый markdown + метаданные, детерминированно, без LLM. Используется
этапом `pipeline/read.py`, но не зависит от сидов и `data/`.

```python
from reader import read_url

r = read_url("https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/")
r["markdown"], r["title"], r["date"], r["author"], r["final_url"], r["engine_used"], r["validation"]
# engine="auto" | "static" | "browser", target_selector="article", remove_selector=".ads", keep_links=True
```

Для многих URL — `async with Reader() as reader: await reader.read(url)` (общий HTTP-клиент и браузер).
`Reader(proxy="socks5://127.0.0.1:1081")` — прокси и для HTTP, и для браузера. `read(url, include_raw=True)`
дополнительно отдаёт скачанную страницу (`raw`: html или байты pdf, статус, итоговый URL): её можно сохранить и
позже прогнать через `read_html` без повторной загрузки — результат тот же.

Уже есть HTML (сохранённая страница, вывод краулера) или PDF — `read_html`, без сети и браузера:

```python
from reader import read_html

r = read_html(open("raw.html", "rb").read(), url="https://example.com/post")  # str или bytes; PDF по сигнатуре
# url необязателен, но включает правила доменов; кодировка байтов определяется сама (header/meta/детект)
```

```bash
python -m reader https://ru.wikipedia.org/wiki/Нейронная_сеть          # markdown в формате r.jina.ai
python -m reader <url> --json --engine browser --target-selector "main"
python -m reader --html-file raw.html https://example.com/post             # готовый HTML/PDF, без сети
python -m reader serve --port 8787                                      # GET http://127.0.0.1:8787/r/<url>
```

Сервис: `GET /r/<url>` → `text/markdown` (Title / URL Source / Published Time / Markdown Content), с
`Accept: application/json` — весь результат. Готовую страницу можно прислать `POST /r/<url>` (тело — HTML/PDF
как есть) или `POST /r/` с JSON `{"url", "html"}`, как у r.jina.ai. Опции заголовками: `X-Engine`,
`X-Target-Selector`, `X-Remove-Selector`, `X-Keep-Links`, `X-No-Cache`. Код 422, если страница не прошла валидацию.

Как работает `engine="auto"`:

1. статический GET (httpx); на 403/406/419 — повтор с честным User-Agent (так отвечает, например, HN);
2. браузер (Crawl4AI / Playwright: network idle, прокрутка для lazy-load, удаление cookie-баннеров), если
   статика не прошла валидацию (мало текста, bot wall, 403/429/503, пустой ответ) **или** выглядит
   недорендеренной: пустой `#root`/`#app`, `__NEXT_DATA__`, `<noscript>`-предупреждение, мало текста на
   объём разметки, сильное расхождение precision/recall у trafilatura (случай googleblog.blogspot.com, где
   статика — лента в сайдбаре); в сомнительном случае рендерятся оба и берётся вариант с большим текстом;
3. CAPTCHA / bot protection не обходятся: страница возвращается с `validation.ok = false` и причиной.

Извлечение: правила доменов (`reader/rules.py`, декоратор `@rule`: Google Cloud/Workspace status, Hacker
News), общая чистка HTML (layout-таблицы → div, MediaWiki: ссылки «править», сноски, navbox; метки
«реклама»; `<p class="h2">` → заголовок), trafilatura в default-режиме с переходом в recall, если default
< 0.8 × recall; контейнер с основным текстом переименовывается в `<article>`, если это не теряет текст
(иначе trafilatura выкидывает заголовки); жирная строка → `###`; PDF — текстовый слой pypdf; для
приложений из одних `<div>` (React Native Web) — текстовый fallback. Кэш скачанных страниц —
`.reader_cache/` (или `$READER_CACHE_DIR`).

Проверка качества:

```bash
python -m reader.bench --docs-dir <path>/data/docs     # те же сохранённые страницы, что у пайплайна
python -m reader.bench --baseline-dir <path>/data/docs # живая загрузка всех 156 URL
python -m reader.suite                                 # 32 разнотипные страницы, структурные проверки
python -m reader.test_decode && python -m reader.test_read_html   # офлайн-тесты: кодировки, read_html
```

`reader.bench` сравнивает с LLM-markdown старого пайплайна (`data/legacy/danluu_llm_markdown.jsonl`,
156 страниц) по мешкам слов `[a-z]{4,}`: coverage — доля эталона, extra — лишний текст:

| | median coverage | docs < 0.8 | mean extra |
|---|---|---|---|
| старое извлечение пайплайна (сохранённые страницы) | 0.9675 | 4 | 0.0739 |
| `reader`, те же сохранённые страницы | 0.9693 | 3 | 0.0730 |
| 104 живых сайта: старое извлечение (http / browser) | 0.9667 | 4 | 0.0948 |
| 104 живых сайта: `reader`, живая загрузка (`engine="auto"`) | 0.9686 | 3 | 0.0941 |

Остальные 52 страницы пайплайн взял из Wayback или старого краула (сайты мертвы или переехали); у reader нет
архивного fallback, поэтому на всех 156 при живой загрузке: median 0.9474, 37 документов < 0.8.
Ни на одной из 104 живых страниц reader не хуже старого извлечения больше чем на 0.05; 43 из 156 ушли в браузер.

`reader.suite`: Википедия (ru/en, таблицы), 3dnews / overclockers / Хабр / iXBT / Коммерсант / Лента,
блоги и постмортемы, документация (Python, MDN, Kubernetes, Read the Docs), GitHub, Stack Overflow
(ожидаемо — bot wall), Hacker News, status-страницы, SPA (Bluesky, Figma, react.dev), PDF (arXiv, AAIB).
