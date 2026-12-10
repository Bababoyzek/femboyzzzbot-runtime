# Femboyzzzbot - runtime

Здесь рантайм бота: GitHub Actions крутит single_post.py без LLM-сессий
(лимит агентских сессий в MCode это обойти не позволяет).

* триггер-фраза ("ну пожалуйста" и т.п.) - окно прослушивания 240 с в каждом прогоне;
* дневной пост - в 09:00 МСК (плюс догоняющий прогон в течение получаса).

Источник правды - публичный gist Bababoyzek/ec871a82198cee1a76bb5c7757611aa4
(файл femboyzzzbot.py); приватная копия - Bababoyzek/femboyzzzbot.

## Настройка (2 шага, руками)

1. Секрет: Settings -> Secrets and variables -> Actions -> New repository secret:
   имя BOT_TOKEN, значение = токен бота (без пробелов и переводов строк).
2. Workflow: Actions -> New workflow -> New workflow -> вставить YAML из файла
   workflow.yml (он лежит в корне этого репозитория) как .github/workflows/main.yml
   и закоммитить. Либо: открыть .github/workflows/main.yml -> кнопка правки ->
   вставить то же содержимое -> Commit changes.

Про запуск: крон GitHub бывает забит (в этом репо он сработал один раз за сутки),
поэтому workflow вызывает сам себя: последний шаг делает workflow_dispatch через
GITHUB_TOKEN с правом actions: write. То есть цепочка не зависит от крона.
Для старта можно один раз нажать Actions -> Run workflow -> Run workflow.
