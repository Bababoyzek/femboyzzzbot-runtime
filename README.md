# Femboyzzzbot - runtime

Здесь живёт рантайм бота: GitHub Actions крутит single_post.py без LLM-сессий
(лимит агентских сессий в MCode это обойти не позволяет).

* триггер-фраза ("ну пожалуйста" и т.п.) - каждые 5 минут, окно прослушивания 240 с;
* дневной пост - в 09:00 МСК (плюс догоняющий прогон в течение 5 минут).

Источник правды - публичный gist Bababoyzek/ec871a82198cee1a76bb5c7757611aa4
(файл femboyzzzbot.py); приватная копия - Bababoyzek/femboyzzzbot.

## Что нужно доделать (2 минуты, руками)

1. Секрет: Settings -> Secrets and variables -> Actions -> New repository secret
   -> имя BOT_TOKEN, значение = токен @Femboyzzzbot (в коде его быть не должно).
   -> (опционально) CHAT_ID = -1002880139208.
2. Workflow: Actions -> New workflow -> New workflow -> вставить YAML ниже в файл
   .github/workflows/main.yml и закоммитить.

```yaml
name: femboyzzzbot

# Runtime без LLM-сессий: платформа MCode молча гасит cron-задачи, Actions — нет.
on:
  schedule:
    - cron: "*/5 * * * *"
  workflow_dispatch:

permissions:
  contents: read

concurrency:
  group: femboyzzzbot
  cancel-in-progress: false

jobs:
  bot:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - name: Дневной пост (идемпотентно)
        run: python3 single_post.py --daily
        env:
          BOT_TOKEN: ${{ secrets.BOT_TOKEN }}
          CHAT_ID: ${{ secrets.CHAT_ID || '-1002880139208' }}
          ALLOWED_RATINGS: "s,g,q,e"
          ALLOW_EXPLICIT: "1"
          P18: "0.10"
          PIXIV_SHARE: "0.35"
      - name: Фраза-триггер
        run: python3 single_post.py --listen 240
        env:
          BOT_TOKEN: ${{ secrets.BOT_TOKEN }}
          CHAT_ID: ${{ secrets.CHAT_ID || '-1002880139208' }}
          ALLOWED_RATINGS: "s,g,q,e"
          ALLOW_EXPLICIT: "1"
          P18: "0.10"
          PIXIV_SHARE: "0.35"
```

После коммита workflow запустится по расписанию */5 * * * * - вкладка Actions.
Дубликатов с MCode-задачами не будет: дедуп идёт по истории самого канала.
