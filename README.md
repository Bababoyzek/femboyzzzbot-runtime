# Femboyzzzbot - runtime

Здесь рантайм бота: GitHub Actions крутит single_post.py без LLM-сессий
(лимит агентских сессий MCode обойти не позволяет).

* триггер-фраза ("ну пожалуйста" и т.п.) - окно прослушивания 240 с в каждом прогоне;
* дневной пост - в 09:00 МСК (догоняющий прогон в течение получаса);
* без повторов: источник правды - журнал самого канала (t.me/s/...), метка дневного поста d=1.

Код: single_post.py (sha256 ac7a655b...), источник правды - публичный gist
Bababoyzek/ec871a82198cee1a76bb5c7757611aa4 (femboyzzzbot.py), приватная копия -
Bababoyzek/femboyzzzbot.

## Что нужно сделать руками (1 шаг, ~30 секунд)

Workflow лежит в корне репозитория: **workflow.yml**. Его нужно положить в
**.github/workflows/main.yml** - каталог `.github/workflows/` закрыт для
GitHub-App, которым я работаю (403 Resource not accessible by integration),
поэтому это единственное действие, которое нельзя сделать автоматически.

1. Открыть raw-файл и скопировать всё:
   https://raw.githubusercontent.com/Bababoyzek/femboyzzzbot-runtime/main/workflow.yml
2. Открыть страницу правки файла:
   https://github.com/Bababoyzek/femboyzzzbot-runtime/edit/main/.github/workflows/main.yml
3. Выделить всё (Ctrl+A), вставить скопированное (Ctrl+V), прокрутить вниз,
   нажать **Commit changes**.

Коммит сам запустит первый прогон: в workflow есть триггер `on: push` по ветке main.

Секрет репозитория уже настроен: Settings -> Secrets and variables -> Actions ->
BOT_TOKEN (токен бота). CHAT_ID необязателен - по умолчанию -1002880139208.

## Как работает цепочка

Крон GitHub в этом репо забит (сработал 1 раз за сутки), поэтому workflow не
зависит от него: последний шаг вызывает сам себя через workflow_dispatch и
GITHUB_TOKEN с правом `actions: write`. Прогоны идут непрерывной цепочкой,
каждый - с окном прослушивания 240 с. Схема `schedule` оставлена как
страховка (раз в 6 часов), `on: push` - как запасной старт.

Проверка: Actions -> femboyzzzbot -> Runs. В логах видно "dispatch: 204".
