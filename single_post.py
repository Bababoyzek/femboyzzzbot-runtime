"""
Femboyzzzbot — самодостаточный постер (один файл, только стандартная библиотека).

Режимы:
    BOT_TOKEN=123:ABC CHAT_ID=-100123 python3 single_post.py            # один арт в канал
    BOT_TOKEN=123:ABC CHAT_ID=-100123 python3 single_post.py --dry-run  # скачать и показать
    BOT_TOKEN=123:ABC python3 single_post.py --listen 60                # слушать фразу-триггер

Источники: Danbooru (основной) + Safebooru (запасной).
Отсекается: AI-арт, скриншоты, фото, косплей, переводы, рейтинги вне ALLOWED_RATINGS.
Взвешенный отбор: ~P18 доля постов из 18+ (q,e), остальное s/g.
Дедуп: журнал публикаций читается из САМОГО канала (t.me/s/<канал>) — повторы
исключаются даже после перезапуска песочницы; сверяются id поста и md5 файла.
Дневной пост идемпотентен: если сегодня он уже был — бот молчит.

Режимы:
    ... python3 single_post.py --daily   # дневной пост (не постит, если сегодня уже был)
    ... python3 single_post.py --check   # только диагностика журнала канала
"""
from __future__ import annotations

import argparse
import hashlib
import html
import http.client
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

SCRIPT_VERSION = "2026-12-11-r16"  # маркер: видно в логе, что загружена свежая версия
TOKEN_RE = re.compile(r"^[0-9]+:[A-Za-z0-9_-]{20,}$")
TOKEN_IN_TEXT = re.compile(r"[0-9]{5,}:[A-Za-z0-9_-]{20,}")
INVISIBLE = re.compile(r"[\s\u00a0\u200b-\u200f\u2060\ufeff]+")


def _clean_secret(raw: str, extract_token: bool = False) -> str:
    """Приводит значение секрета к виду, который понимает Telegram.

    В GitHub Secret при вставке часто попадают пробелы, перевод строки,
    невидимые символы (zero-width space) или даже имя переменной целиком
    ("BOT_TOKEN=123:ABC"). Такой мусор Telegram не узнаёт и отвечает 404,
    поэтому вычищаем всё лишнее и отрезаем хвост после последнего '='
    (в самом токене '=' не бывает).
    """
    val = INVISIBLE.sub("", raw or "")
    if "=" in val:
        val = val.rsplit("=", 1)[-1]
    # Частая ошибка вставки: токен в кавычках или с префиксом "bot"
    # (как в URL). Ни то ни другое в самом токене не встречается.
    val = val.strip("\"'\u2018\u2019\u201c\u201d")
    if val[:3].lower() == "bot" and val[3:4].isdigit():
        val = val[3:]
    if extract_token:
        # В секрете может лежать не сам токен, а строка-обёртка (например
        # "Secret not available: 123456:AAH-..."). Достаём из неё последний
        # кусок, похожий на настоящий токен Telegram.
        found = TOKEN_IN_TEXT.findall(val)
        if found:
            val = found[-1]
    return val


def _token_diag(token: str) -> None:
    """Диагностика битого секрета — без вывода самого токена."""
    weird = sorted({f"U+{ord(c):04X}" for c in token
                    if not (c.isalnum() or c in "_-:")})
    print(f"BOT_TOKEN diag: len={len(token)} starts_with={token[:5]!r} "
          f"has_colon={':' in token} unusual_chars={weird}", file=sys.stderr)


def _brake(reason: str) -> None:
    """Останавливает цепочку Actions, если секрет битый.

    Последний шаг workflow вызывает сам себя в конце КАЖДОГО прогона, поэтому
    при мгновенном падении шагов получается бесконечный цикл (тысячи прогонов
    в сутки). Спим дольше таймаута job'а (15 минут) — тогда job будет убит
    по таймауту, шаг «запустить следующий прогон» не выполнится, и цепочка
    встанет до починки секрета.
    """
    if os.getenv("GITHUB_ACTIONS") != "true":
        return
    print(f"braking the chain: {reason} (sleep 1200s > job timeout)", file=sys.stderr)
    time.sleep(1200)
UA = {"User-Agent": "femboyzzzbot/1.0 (telegram anime art poster)"}
API = "https://api.telegram.org"

AI_TAGS = {
    "ai_generated", "ai_art", "ai_artwork", "ai_illustration", "ai-generated",
    "stable_diffusion", "novelai", "midjourney", "comfyui", "waifu_diffusion",
    "pixai", "counterfeit", "generated_art", "dalle", "t2i", "pixiv_ai",
}
EXPLICIT_TAGS = {
    "sex", "cum", "cum_on_body", "penis", "vagina", "pussy", "nude", "nudity",
    "nsfw", "explicit", "uncensored", "spread_legs", "blowjob", "anal",
    "pornographic", "ejaculation", "creampie", "gangbang", "rape",
}
JUNK_TAGS = {
    "screenshot", "commentary", "commentary_request", "english_commentary",
    "photo", "photograph", "cosplay", "translated", "ads", "advertisement",
    "photo_cropped", "twitter", "social_media", "partially_cropped", "scan",
    "comic", "comix", "western", "manga_page", "doujinshi", "advertising",
}
DRAWN = {"femboy", "androgynous", "male_focus", "1boy"}
RATING_BADGE = {"s": "SFW", "g": "SFW", "q": "18+", "e": "18+"}
CAPTION_TAGS = {
    "femboy", "androgynous", "male_focus", "1boy", "long_hair", "short_hair",
    "blonde_hair", "pink_hair", "blue_hair", "purple_hair", "silver_hair",
    "twintails", "bob_cut", "hime_cut", "crossdressing", "milky_lolita",
    "maid", "bunny_girl", "cat_ears", "glasses", "sailor_uniform",
    "school_uniform", "idol", "vocaloid", "original", "twirl", "ribbon",
    "blouse", "skirt", "collar", "hair_ribbon", "beret", "camisole",
}
TRIGGERS = ["ну пожалуйста", "пожалуйста", "ещё раз", "еще раз",
            "давай ещё", "давай еще", "кидай", "продолжай"]
ADULT_RATINGS = {"q", "e"}
POST_ID_RE = re.compile(r"danbooru[.]donmai[.]us/posts/(\d+)")

# --- журнал публикаций: сам канал как источник правды -------------------------
PREVIEW_PAGES = 3          # страниц истории канала (по 20 сообщений) = 60 последних постов
JOURNAL_OK = True          # доступен ли журнал канала (без него дедуп слепнет)
DAILY_MARK = "d=1"         # метка дневного поста в ссылке «Источник» (читателю не видна)
MD5_LIMIT = 10             # сколько последних постов сверяем по md5 файла
MOSCOW = timezone(timedelta(hours=3))
BOORU_HOSTS = {"safebooru": "safebooru.org", "gelbooru": "gelbooru.com"}
BOT_ID = os.getenv("BOT_ID", "8921022887")   # id бота: его посты отличаем от чужих
SRC_PATTERNS = (
    ("danbooru", re.compile(r"danbooru[.]donmai[.]us/posts/(\d+)")),
    ("safebooru", re.compile(r"safebooru[.]org/index[.]php\?page=post&s=view&id=(\d+)")),
    ("gelbooru", re.compile(r"gelbooru[.]com/index[.]php\?page=post&s=view&id=(\d+)")),
    ("pixiv", re.compile(r"pixiv[.]net/(?:[a-z]{2}/)?artworks/(\d+)")),
)

# --- Pixiv: свежий человеческий арт прямо с площадки ---------------------------
PIXIV_TAGS = ["femboy", "男の娘", "女装", "crossdressing", "メス男子",
              "伪娘", "女体化", "sissy", "trap", "メスお兄さん", "otokonoko"]
PIXIV_FEMBOY_HINTS = ("femboy", "男の娘", "女装", "メス男子", "伪娘", "crossdressing",
                      "sissy", "trap", "女体化", "otokonoko", "androgynous",
                      "shota", "メス", "にわか", "furry")
PIXIV_AI_HINTS = ("ai", "ai生成", "aiイラスト", "ai_art", "ai作品", "ai作成",
                  "stable_diffusion", "midjourney", "novelai", "niji", "生成ai",
                  "illustra", "chatgpt", "berger")
PIXIV_JUNK = ("screenshot", "comic", "comix", "manga", "doujin", "同人誌",
              "写真", "自撮り", "漫画", "ロゴ")
PIXIV_MINOR = ("shota", "shotacon", "loli", "lolicon", "ペディ", "ちんぽち")
PIXIV_AI_OK = 1          # aiType: 1 = подтверждённо НЕ AI, 2 = AI-assisted, 0 = неизвестно
PIXIV_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://www.pixiv.net/",
            "Accept": "application/json, text/plain, */*"}
JST = timezone(timedelta(hours=9))

_SALT = ""             # соль для выбора (триггерные посты не должны совпадать с дневным)
_EXCLUDE_IDS: set[str] = set()   # ключи "source:id" уже опубликованных артов
_EXCLUDE_MD5: set[str] = set()    # md5 файлов, которые уже публиковали


def get(url: str, timeout: int = 40, retries: int = 3,
       headers: dict | None = None) -> bytes:
    last = None
    hdr = dict(UA)
    hdr.update(headers or {})
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (i + 1))
                continue
            raise
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


def norm_rating(rating) -> str:
    r = (rating or "s").lower()
    return {"safe": "s", "general": "g", "questionable": "q", "explicit": "e"}.get(r, r)


def clean(tags: list[str], rating, allowed: set[str], allow_explicit: bool) -> bool:
    low = {t.lower() for t in tags}
    if norm_rating(rating) not in allowed:
        return False
    if low & AI_TAGS or low & JUNK_TAGS:
        return False
    if any(t.startswith("ai_") or t.startswith("ai-") for t in low):
        return False
    if not allow_explicit and (low & EXPLICIT_TAGS):
        return False
    return bool(low & DRAWN)


def danbooru(allowed: set[str], allow_explicit: bool, pages: int = 2) -> list[dict]:
    out, seen = [], set()
    for page in range(1, pages + 1):
        url = "https://danbooru.donmai.us/posts.json?" + urllib.parse.urlencode(
            {"tags": "femboy", "limit": 200, "page": page})
        try:
            posts = json.loads(get(url).decode("utf-8", "ignore"))
        except Exception:
            break
        if not isinstance(posts, list):
            break
        for p in posts:
            pid = str(p.get("id"))
            if pid in seen:
                continue
            seen.add(pid)
            tags = [t for t in re.split(r"[\s,]+", p.get("tag_string") or "") if t]
            if not clean(tags, p.get("rating"), allowed, allow_explicit):
                continue
            file_url = p.get("file_url") or ""
            if not file_url.startswith("http"):
                file_url = "https://cdn.donmai.us/" + p["file_path"] if p.get("file_path") else ""
            if not file_url.startswith("http"):
                continue
            size = int(p.get("file_size") or 0)
            large = p.get("large_file_url") or ""
            preview = p.get("preview_file_url") or ""
            if size > 9_000_000 and not large and not preview:
                continue
            out.append({
                "id": pid, "source": "danbooru", "tags": tags,
                "artist": p.get("artist") or "", "origin": p.get("source") or "",
                "rating": norm_rating(p.get("rating")), "file_url": file_url,
                "large_file_url": large, "preview_file_url": preview, "file_size": size,
                "page_url": f"https://danbooru.donmai.us/posts/{p['id']}",
            })
        time.sleep(0.4)
    return out


def safebooru(allowed: set[str], allow_explicit: bool) -> list[dict]:
    url = "https://safebooru.org/index.php?" + urllib.parse.urlencode({
        "page": "dapi", "s": "post", "q": "index",
        "tags": "femboy", "json": "1", "limit": 120})
    try:
        posts = json.loads(get(url).decode("utf-8", "ignore"))
    except Exception:
        return []
    if not isinstance(posts, list):
        return []
    out = []
    for p in posts:
        tags = [t for t in re.split(r"[\s,]+", p.get("tags") or "") if t]
        if not clean(tags, p.get("rating"), allowed, allow_explicit):
            continue
        file_url = p.get("file_url") or p.get("sample_url") or ""
        if not file_url.startswith("http"):
            continue
        out.append({
            "id": str(p.get("id")), "source": "safebooru", "tags": tags,
            "artist": p.get("artist") or "", "origin": p.get("source") or "",
            "rating": norm_rating(p.get("rating")), "file_url": file_url,
            "large_file_url": "",
            "preview_file_url": p.get("sample_url") or "",   # 700px — запасной вариант
            "file_size": int(p.get("file_size") or 0),
            "page_url": f"https://safebooru.org/index.php?page=post&s=view&id={p.get('id')}",
        })
    return out


def resolve_artist(post: dict) -> str:
    if post.get("artist"):
        return str(post["artist"]).replace("_", " ")
    try:
        page = get(post["page_url"], timeout=25, retries=2).decode("utf-8", "ignore")
    except Exception:
        return ""
    block = re.search(r'<ul class="artist-tag-list">(.*?)</ul>', page, re.S)
    if block:
        names = re.findall(r'data-tag-name="([^"]+)"', block.group(1))
        if names:
            return names[0].replace("_", " ")
    block = re.search(r"Artist</h3>(.*?)</ul>", page, re.S | re.I)
    if block:
        names = [n.strip() for n in re.findall(r">([^<>]{2,40})</a>", block.group(1)) if n.strip()]
        if names:
            return names[0].replace("_", " ")
    return ""


def resolve_meta(post: dict) -> tuple[str, list[tuple[str, str]]]:
    """Автор и персонажи поста одним запросом к странице.

    Возвращает (автор, [(имя_персонажа, ссылка_на_wiki), ...]).
    """
    artist = (post.get("artist") or "").replace("_", " ")
    characters: list[tuple[str, str]] = []
    try:
        page = get(post["page_url"], timeout=25, retries=2).decode("utf-8", "ignore")
    except Exception:
        return artist, characters
    if not artist:
        block = re.search(r'<ul class="artist-tag-list">(.*?)</ul>', page, re.S)
        if block:
            names = re.findall(r'data-tag-name="([^"]+)"', block.group(1))
            if names:
                artist = names[0].replace("_", " ")
    block = re.search(r'<ul class="character-tag-list">(.*?)</ul>', page, re.S)
    if block:
        for n in re.findall(r'data-tag-name="([^"]+)"', block.group(1)):
            characters.append((n.replace("_", " ").title(),
                               "https://danbooru.donmai.us/wiki_pages/" + n))
    return artist, characters


def resolve_all(post: dict) -> tuple[str, list[tuple[str, str]]]:
    """Автор + персонажи для любого источника."""
    if post.get("source") == "pixiv":
        return resolve_pixiv(post)
    if post.get("source") in BOORU_HOSTS:
        artist, characters = resolve_booru_meta(post)
        if not artist and post.get("artist"):
            artist = str(post["artist"]).replace("_", " ")
        return artist, characters
    return resolve_meta(post)


def pixiv_json(url: str, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers=PIXIV_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def pixiv_stamp(iso: str) -> str:
    """Путь картинок Pixiv: YYYY/MM/DD/HH/MM/SS (по времени Японии)."""
    try:
        d = datetime.fromisoformat(iso).astimezone(JST)
    except Exception:
        return ""
    return (f"{d.year}/{d.month:02d}/{d.day:02d}/"
            f"{d.hour:02d}/{d.minute:02d}/{d.second:02d}")


def pixiv_head_size(url: str):
    """Размер файла по HEAD — нужен, чтобы не упереться в лимит Telegram (10 МБ)."""
    try:
        req = urllib.request.Request(url, headers=PIXIV_UA, method="HEAD")
        with urllib.request.urlopen(req, timeout=15) as r:
            cl = r.headers.get("Content-Length")
            return int(cl) if cl else None
    except Exception:
        return None


def pixiv_url_variants(stamp: str, iid: str) -> list[str]:
    """Все возможные ссылки на файл Pixiv — от оригинала к уменьшенным."""
    if not stamp:
        return []
    out = []
    for ext in (".jpg", ".png"):
        out.append(f"https://i.pximg.net/img-original/img/{stamp}/{iid}_p0{ext}")
        out.append(f"https://i.pximg.net/img-regular/img/{stamp}/{iid}_p0{ext}")
    out.append(f"https://i.pximg.net/c/540x540_70/img-master/img/{stamp}/{iid}_p0.jpg")
    return out


def pixiv_image_url(stamp: str, iid: str) -> str:
    """Оригинал с Pixiv (или уменьшенный вариант), если он влезает в 10 МБ."""
    if not stamp:
        return ""
    fallback = ""
    for url in pixiv_url_variants(stamp, iid):
        if "/img-master/" in url:
            continue
        size = pixiv_head_size(url)
        if size is None:
            continue
        if size <= 9_200_000:
            return url
        fallback = fallback or url
    master = f"https://i.pximg.net/c/540x540_70/img-master/img/{stamp}/{iid}_p0.jpg"
    return fallback or master


def pixiv_item(it: dict) -> dict | None:
    """Пункт выдачи Pixiv -> кандидат в общем формате (или None, если не подходит)."""
    iid = str(it.get("id") or "")
    if not iid:
        return None
    if it.get("aiType") != PIXIV_AI_OK:
        return None                      # AI-assisted или «не определено» — пропускаем
    if it.get("xRestrict"):
        return None                      # 18+ без аккаунта недоступны
    tags = [str(t) for t in (it.get("tags") or [])]
    low = [t.lower() for t in tags]
    if not any(h in t for t in low for h in PIXIV_FEMBOY_HINTS):
        return None
    if any(a in t for t in low for a in PIXIV_AI_HINTS):
        return None
    if any(j in t for t in low for j in PIXIV_JUNK):
        return None
    if any(m in t for t in low for m in PIXIV_MINOR):
        return None          # персонажи-несовершеннолетние — мимо
    return {
        "id": iid, "source": "pixiv", "tags": tags,
        "artist": it.get("userName") or "",
        "artist_url": (f"https://www.pixiv.net/users/{it.get('userId')}"
                       if it.get("userId") else ""),
        "origin": "", "rating": "s",
        "page_url": f"https://www.pixiv.net/artworks/{iid}",
        "stamp": pixiv_stamp(it.get("createDate") or ""),
        "create_date": it.get("createDate") or "",
    }


def pixiv_pool() -> list[dict]:
    """Пул работ с Pixiv: «топ» по фембой-тегам, только aiType=1 (не AI)."""
    def top(tag: str) -> list[dict]:
        url = ("https://www.pixiv.net/ajax/search/top/"
               + urllib.parse.quote(tag) + "?mode=safe&p=1&lang=en")
        try:
            body = (pixiv_json(url).get("body") or {})
        except Exception as e:  # noqa: BLE001
            print(f"pixiv top {tag}: {e}", file=sys.stderr)
            return []
        return ((body.get("illust") or {}).get("data") or [])

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            lists = list(ex.map(top, PIXIV_TAGS))
    except Exception:
        lists = [top(t) for t in PIXIV_TAGS]
    out: list[dict] = []
    seen: set[str] = set()
    for data in lists:
        for it in data:
            c = pixiv_item(it)
            if c and c["id"] not in seen:
                seen.add(c["id"])
                out.append(c)
    return out


def resolve_pixiv(post: dict) -> tuple[str, list[tuple[str, str]]]:
    """Автор и теги с Pixiv (с английским переводом, если площадка его знает)."""
    iid = post.get("id", "")
    body: dict = {}
    try:
        body = (pixiv_json(f"https://www.pixiv.net/ajax/illust/{iid}?full=1&lang=en")
                .get("body") or {})
    except Exception as e:  # noqa: BLE001
        print(f"pixiv illust {iid}: {e}", file=sys.stderr)
    raw = (body.get("tags") or {}).get("tags") or []
    labels: list[str] = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        name = t.get("romaji") or t.get("tag") or ""
        tr = ((t.get("translation") or {}).get("en") or "")
        label = tr or name
        if label and label.lower() not in [x.lower() for x in labels]:
            labels.append(label)
    if labels:
        post["tags_display"] = labels[:12]
    artist = body.get("userName") or post.get("artist") or ""
    if not post.get("artist_url") and body.get("userId"):
        post["artist_url"] = f"https://www.pixiv.net/users/{body['userId']}"
    # НЕ обновляем stamp из деталей: там секунды обрезаны до 00, и ссылка ломается.
    # Точное время (с секундами) приходит из «топа» и ведёт в оригинал файла.
    if post.get("stamp"):
        url = pixiv_image_url(post["stamp"], iid)
        if url:
            post["large_file_url"] = url
            post["origin"] = url
        post["url_variants"] = pixiv_url_variants(post["stamp"], iid)
    return artist, []


def resolve_booru_meta(post: dict) -> tuple[str, list[tuple[str, str]]]:
    """Автор и персонажи для booru-источников по типам тегов (1 = artist, 4 = character)."""
    host = BOORU_HOSTS.get(post.get("source", ""))
    if not host:
        return "", []
    tags = [t for t in post.get("tags", []) if t and not t.isdigit()][:30]
    if not tags:
        return "", []

    def lookup(tag: str):
        url = ("https://" + host + "/index.php?" + urllib.parse.urlencode(
            {"page": "dapi", "s": "tag", "q": "index", "name": tag}))
        try:
            xml = get(url, timeout=15, retries=1).decode("utf-8", "ignore")
        except Exception:
            return None
        m = re.search(r'<tag type="(\d+)"[^>]*name="' + re.escape(tag) + r'"', xml)
        if not m:
            m = re.search(r'name="' + re.escape(tag) + r'"[^>]*type="(\d+)"', xml)
        return (tag, m.group(1)) if m else None

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = [r for r in ex.map(lookup, tags) if r]
    except Exception:
        results = []
    artist = ""
    characters: list[tuple[str, str]] = []
    for tag, ttype in results:
        if ttype == "1" and not artist:
            artist = tag.replace("_", " ")
        elif ttype == "4":
            characters.append((tag.replace("_", " ").title(),
                               f"https://{host}/index.php?page=wiki&s=index&tag={tag}"))
    return artist, characters


def clickable_origin(url: str) -> str:
    """i.pximg.net отдаёт 403 без Referer pixiv — вместо файла ведём на страницу работы."""
    m = re.search(r"i[.]pximg[.]net/.+?/(\d+)_p\d+\.\w+$", url or "")
    if m:
        return f"https://www.pixiv.net/artworks/{m.group(1)}"
    return url


def build_caption(post: dict, artist: str, characters=None, daily: bool = False) -> str:
    seen, tags = set(), []
    if post.get("source") == "pixiv":
        # у Pixiv теги свои (с переводом, если площадка его знает)
        for t in (post.get("tags_display") or post.get("tags") or [])[:10]:
            label = str(t).replace("_", " ")
            if label and label.lower() not in seen:
                seen.add(label.lower())
                tags.append(label)
    else:
        for t in post["tags"]:
            low = t.lower()
            if low in CAPTION_TAGS and low not in seen:
                seen.add(low)
                tags.append(low.replace("_", " "))
    lines = []
    if not artist and post.get("source") != "pixiv":
        # у части буровских постов тега artist просто нет — не молчим, а честно
        # называем источник, чтобы подпись не осталась без автора
        artist = "неизвестный автор"
    if artist:
        au = post.get("artist_url") or ""
        if au:
            lines.append(f"\U0001F3A8 <a href=\"{au}\"><b>{html.escape(artist)}</b></a>")
        else:
            lines.append(f"\U0001F3A8 <b>{html.escape(artist)}</b>")
    if characters:
        plate = " · ".join(
            f'<a href="{url}"><b>{html.escape(name)}</b></a>' for name, url in characters)
        lines.append(f"\U0001F3AD {plate}")
    badge = RATING_BADGE.get(post.get("rating", "s"))
    if badge:
        lines.append(f"<i>{badge}</i>")
    if tags:
        lines.append(" · ".join(tags[:10]))
    is_pixiv = post.get("source") == "pixiv"
    origin = post.get("origin") or ""
    if not origin.startswith("http"):
        origin = post["page_url"]
    src_url = post["page_url"]
    if daily:
        # невидимая метка дневного поста — по ней бот понимает, что день уже закрыт
        src_url = src_url + ("&" if "?" in src_url else "?") + DAILY_MARK
    if is_pixiv:
        # на Pixiv оригинал и источник — одна и та же страница работы
        lines.append(f"\U0001F517 <a href=\"{src_url}\">Оригинал</a>")
    else:
        lines.append(f"\U0001F517 <a href=\"{clickable_origin(origin)}\">Оригинал</a>")
        lines.append(f"\U0001F5BC <a href=\"{src_url}\">Источник</a>")
    return "\n".join(lines)


def choose_url(post: dict) -> str:
    """Лучший вариант файла: 850px > оригинал (если < 9 МБ) > превью."""
    if post.get("large_file_url"):
        return post["large_file_url"]
    size = int(post.get("file_size") or 0)
    if post.get("file_url") and (size == 0 or size <= 9_000_000):
        return post["file_url"]
    if post.get("preview_file_url"):
        return post["preview_file_url"]
    return post.get("file_url") or ""


def send_photo(token: str, chat_id, path: str, caption: str) -> dict:
    boundary = "----femboyzzzbotboundary9d2c"
    buf = bytearray()
    for k, v in {"chat_id": str(chat_id), "caption": caption, "parse_mode": "HTML"}.items():
        buf += f"--{boundary}\r\n".encode()
        buf += f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
        buf += f"{v}\r\n".encode()
    with open(path, "rb") as f:
        content = f.read()
    buf += f"--{boundary}\r\n".encode()
    buf += (f'Content-Disposition: form-data; name="photo"; filename="{os.path.basename(path)}"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n").encode()
    buf += content + b"\r\n"
    buf += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{API}/bot{token}/sendPhoto", data=bytes(buf), method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        raise RuntimeError(f"sendPhoto failed [{e.code}]: {raw[:300]}") from e
    if not data.get("ok"):
        raise RuntimeError(f"sendPhoto failed: {data.get('description')}")
    return data.get("result", {})


def get_updates(token: str, offset=None, timeout: int = 20) -> list[dict]:
    params = {"timeout": timeout,
              "allowed_updates": json.dumps(["message", "channel_post", "my_chat_member"])}
    if offset is not None:
        params["offset"] = offset
    url = f"{API}/bot{token}/getUpdates?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout + 15) as r:
            return json.loads(r.read().decode("utf-8", "ignore")).get("result") or []
    except urllib.error.HTTPError as e:
        if e.code == 409:
            # другой getUpdates в этот момент уже висит (например, задача-триггер)
            raise RuntimeError("getUpdates conflict: another request is running") from e
        raise


def confirm(token: str, offset: int) -> None:
    """Помечает обновления прочитанными — иначе одна и та же фраза
    срабатывает снова на каждом запуске (и постит ту же картинку)."""
    if offset is None:
        return
    for attempt in range(3):
        try:
            get_updates(token, offset, timeout=0)
            return
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                print(f"confirm failed: {e}", file=sys.stderr)
            time.sleep(2 + attempt)


def _is_own_post(update: dict) -> bool:
    """Апдейт с постом, который сделал сам бот (его не надо подтверждать)."""
    msg = update.get("channel_post") or {}
    if not msg:
        return False
    frm = msg.get("from") or {}
    return str(frm.get("id") or "") == str(BOT_ID)


def published_ids(token: str) -> set[str]:
    """Ключи "source:id" артов, которые бот уже опубликовал — подстраховка.

    ВАЖНО: Telegram не возвращает боту его собственные посты в канале, поэтому
    этот слой на практике пустой. Основной журнал — история самого канала
    (см. channel_history): она живёт в канале и переживает перезапуск.
    """
    ids: set[str] = set()
    updates: list[dict] = []
    for attempt in range(3):
        try:
            updates = get_updates(token, -20, timeout=0)
            break
        except Exception as e:  # noqa: BLE001 — 409: параллельный getUpdates
            if attempt == 2:
                print(f"live journal unavailable: {e}", file=sys.stderr)
            time.sleep(1.5 * (attempt + 1))
    for u in updates:
        msg = u.get("channel_post") or u.get("message") or {}
        cap = msg.get("caption") or msg.get("text") or ""
        ids |= keys_from_hrefs(re.findall(r'href="([^"]+)"', cap))
    return ids


# --- журнал публикаций: читаем историю самого канала --------------------------

def _unescape(s: str) -> str:
    """t.me экранирует амперсанд дважды (&amp;amp;) — снимаем оба слоя."""
    return html.unescape(html.unescape(s))


def keys_from_hrefs(hrefs) -> set[str]:
    """Ссылки из подписи/превью -> ключи "source:id" уже опубликованных постов."""
    out: set[str] = set()
    for h in hrefs or []:
        h = _unescape(h)
        for src, rx in SRC_PATTERNS:
            m = rx.search(h)
            if m:
                out.add(f"{src}:{m.group(1)}")
    return out


def is_daily_href(href: str) -> bool:
    """Метка дневного поста в ссылке «Источник»."""
    return bool(re.search(r"[?&]d=1(?:&|$)", _unescape(href)))


def chat_username(token: str, chat_id) -> str:
    """@username канала — по нему читается публичная история сообщений."""
    try:
        raw = get(f"{API}/bot{token}/getChat?chat_id={chat_id}", timeout=20, retries=2)
        res = (json.loads(raw.decode("utf-8", "ignore")) or {}).get("result") or {}
    except Exception as e:  # noqa: BLE001
        print(f"getChat failed: {e}", file=sys.stderr)
        return ""
    return (res.get("username") or "").lstrip("@")


def parse_preview(raw: str) -> list[dict]:
    """Страница t.me/s/<канал> -> список сообщений {id, dt, text, hrefs}."""
    msgs: list[dict] = []
    for chunk in raw.split("tgme_widget_message_wrap")[1:]:
        mid = re.search(r'data-post="[^/]+/(\d+)"', chunk)
        if not mid:
            continue
        dt = re.search(r'<time datetime="([^"]+)"', chunk)
        body = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
                         chunk, re.S)
        inner = body.group(1) if body else ""
        plain = re.sub(r"<[^>]+>", " ", inner)
        msgs.append({
            "id": int(mid.group(1)),
            "dt": dt.group(1) if dt else "",
            "text": " ".join(_unescape(plain).split()),
            "hrefs": re.findall(r'href="([^"]+)"', inner),
        })
    return msgs


def channel_history(token: str, chat_id, pages: int = PREVIEW_PAGES) -> list[dict]:
    """Последние сообщения канала — журнал того, что бот уже опубликовал.

    Не зависит ни от файлов, ни от памяти песочницы: история живёт в самом канале,
    поэтому повторы исключаются даже после перезапуска/переезда рантайма.
    """
    global JOURNAL_OK
    username = chat_username(token, chat_id)
    if not username:
        print("channel username unknown — journal unavailable", file=sys.stderr)
        JOURNAL_OK = False
        return []
    JOURNAL_OK = True
    out: list[dict] = []
    before = None
    for _ in range(max(1, pages)):
        url = f"https://t.me/s/{username}"
        if before:
            url += f"?before={before}"
        try:
            raw = get(url, timeout=25, retries=2).decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            print(f"preview fetch failed: {e}", file=sys.stderr)
            break
        msgs = parse_preview(raw)
        if not msgs:
            break
        out.extend(msgs)
        before = min(m["id"] for m in msgs)
    return out


def history_state(history: list[dict]) -> dict:
    """Что уже опубликовано: id постов, дневные посты, все арт-посты."""
    keys: set[str] = set()
    daily_ids: set[int] = set()
    art_ids: set[int] = set()
    for m in history:
        ks = keys_from_hrefs(m["hrefs"])
        if not ks:
            continue
        art_ids.add(m["id"])
        keys |= ks
        if any(is_daily_href(h) for h in m["hrefs"]):
            daily_ids.add(m["id"])
    return {"keys": keys, "daily_ids": daily_ids, "art_ids": art_ids}


def msk_now() -> datetime:
    return datetime.now(timezone.utc).astimezone(MOSCOW)


def to_msk(dt_str: str):
    try:
        d = datetime.fromisoformat(dt_str)
    except Exception:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(MOSCOW)


def daily_needed(history: list[dict], state: dict, now: datetime) -> tuple[bool, str]:
    """Был ли сегодня дневной пост — иначе получится два поста в день."""
    today = now.strftime("%Y-%m-%d")
    for m in history:
        if m["id"] in state["daily_ids"]:
            t = to_msk(m["dt"])
            if t and t.strftime("%Y-%m-%d") == today:
                return False, (f"daily post already published today "
                               f"(msg {m['id']}, {t:%H:%M} MSK)")
    # ВАЖНО: дневной слот закрывает ТОЛЬКО метка d=1 в ссылке «Источник».
    # Раньше здесь стоял запасной фильтр «любой арт-пост сегодня между 07:00 и
    # 10:59 МСК считается дневным» — из-за него ответ на фразу-триггер
    # (например, в 09:44 МСК) занимал слот дневного поста, и дневной пост
    # не выходил вовсе. Ответы на фразу метки не несут — слот остаётся открытым.
    return True, ""


def file_md5(post: dict) -> str:
    """md5 файла-оригинала: у danbooru он есть прямо в URL, у booru — в dapi."""
    src = post.get("source", "")
    if src in BOORU_HOSTS:
        try:
            u = ("https://" + BOORU_HOSTS[src] + "/index.php?" + urllib.parse.urlencode(
                {"page": "dapi", "s": "post", "q": "index", "id": post.get("id")}))
            xml = get(u, timeout=15, retries=1).decode("utf-8", "ignore")
            m = re.search(r'md5="([0-9a-f]{32})"', xml)
            return m.group(1) if m else ""
        except Exception:
            return ""
    m = re.search(r"([0-9a-f]{32})", post.get("file_url") or "")
    return m.group(1) if m else ""


def published_md5s(exclude: set[str], limit: int = MD5_LIMIT) -> set[str]:
    """md5 уже опубликованных файлов — ловит ту же картинку под другим id."""
    dan = sorted((int(k.split(":")[1]) for k in exclude if k.startswith("danbooru:")),
                 reverse=True)[:limit]
    saf = sorted((int(k.split(":")[1]) for k in exclude if k.startswith("safebooru:")),
                 reverse=True)[:limit]
    out: set[str] = set()

    def d_md5(pid: int):
        try:
            j = json.loads(get(f"https://danbooru.donmai.us/posts/{pid}.json",
                               timeout=15, retries=1).decode("utf-8", "ignore"))
            return j.get("md5") or ""
        except Exception:
            return ""

    def s_md5(pid: int):
        try:
            u = ("https://safebooru.org/index.php?" + urllib.parse.urlencode(
                {"page": "dapi", "s": "post", "q": "index", "id": pid}))
            xml = get(u, timeout=15, retries=1).decode("utf-8", "ignore")
            m = re.search(r'md5="([0-9a-f]{32})"', xml)
            return m.group(1) if m else ""
        except Exception:
            return ""

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            for md5 in ex.map(d_md5, dan):
                if md5:
                    out.add(md5)
            for md5 in ex.map(s_md5, saf):
                if md5:
                    out.add(md5)
    except Exception:
        pass
    return out


def discover_channel(token: str):
    """Ищет канал, в котором бот админ: my_chat_member или сообщение канала."""
    try:
        updates = get_updates(token, None, timeout=0)
    except Exception:
        return None
    for u in updates:
        chat = None
        if "my_chat_member" in u:
            chat = u["my_chat_member"].get("chat")
        else:
            chat = (u.get("message") or u.get("channel_post") or {}).get("chat")
        if chat and chat.get("type") == "channel":
            print(f"channel discovered: {chat.get('title')} ({chat['id']})", file=sys.stderr)
            return chat["id"]
    return None


def pick_post(allowed: set[str], allow_explicit: bool) -> dict:
    """Взвешенный отбор: ~P18 доля постов из 18+ (q,e), остальное s/g.
    Уже опубликованные арты исключаются."""
    pool = (danbooru(allowed, allow_explicit)
            + safebooru(allowed, allow_explicit)
            + pixiv_pool())
    if not pool:
        raise RuntimeError("no candidates from sources")
    good = [p for p in pool
            if p.get("large_file_url") or int(p.get("file_size") or 0) <= 9_000_000]
    candidates = good or pool
    if _EXCLUDE_MD5:
        # тот же файл под другим id — выкидываем сразу, до скачивания
        uniq = [p for p in candidates
                if not file_md5(p) or file_md5(p) not in _EXCLUDE_MD5]
        if uniq:
            candidates = uniq
    if _EXCLUDE_IDS:
        fresh = [p for p in candidates if f"{p['source']}:{p['id']}" not in _EXCLUDE_IDS]
        if not fresh:
            print("warning: every candidate is already published", file=sys.stderr)
        candidates = fresh or candidates
    candidates.sort(key=lambda p: (p["source"], int(p["id"]) if p["id"].isdigit() else 0))
    adult = [p for p in candidates if p.get("rating") in ADULT_RATINGS]
    sfw = [p for p in candidates if p.get("rating") not in ADULT_RATINGS]
    p18 = float(os.getenv("P18", "0.10") or 0.10)
    seed = datetime.now().strftime("%Y%m%d")
    rnd = random.Random(f"{seed}:{_SALT}:{len(candidates)}")
    if adult and sfw:
        tier = adult if rnd.random() < p18 else sfw
    else:
        tier = adult or sfw
    if not tier:
        tier = candidates
    # доля работ с Pixiv внутри SFW-ветки
    share = float(os.getenv("PIXIV_SHARE", "0.35") or 0.35)
    px = [p for p in tier if p.get("source") == "pixiv"]
    rest = [p for p in tier if p.get("source") != "pixiv"]
    if px and rest:
        tier = px if rnd.random() < share else rest
    return rnd.choice(tier)


def download_art(post: dict) -> tuple[str, int, str]:
    url = choose_url(post)
    # CDN Pixiv отдаёт 403 без Referer на pixiv.net
    hdr = PIXIV_UA if post.get("source") == "pixiv" else None
    data = get(url, timeout=90, retries=3, headers=hdr)
    if post.get("source") == "pixiv" and post.get("url_variants"):
        # первая ссылка могла оказаться битой (секунды в пути) — пробуем запасные
        for alt in post["url_variants"]:
            if alt == url:
                continue
            try:
                data = get(alt, timeout=90, retries=1, headers=hdr)
                url = alt
                break
            except Exception as e:  # noqa: BLE001
                print(f"pixiv fallback failed {alt[:70]}: {e}", file=sys.stderr)
    if len(data) > 9_500_000 and post.get("preview_file_url"):
        url = post["preview_file_url"]
        data = get(url, timeout=60, retries=2, headers=hdr)
    path = os.path.join("/tmp", f"femboyzz_{post['source']}_{post['id']}.jpg")
    with open(path, "wb") as f:
        f.write(data)
    return path, len(data), url


def post_art(token: str, chat_id, allowed: set[str], allow_explicit: bool,
             dry_run: bool = False, daily: bool = False, force: bool = False) -> str:
    global _EXCLUDE_IDS
    history = channel_history(token, chat_id)
    state = history_state(history)
    if not JOURNAL_OK:
        # Журнал недоступен (например, битый токен не даёт резолвить канал).
        # Публиковать нельзя: дедуп ослепнет и бот начнёт повторять картинки.
        return ("error: journal unavailable — posting refused to avoid duplicates; "
                "check the BOT_TOKEN secret")
    exclude = set(state["keys"]) | published_ids(token)
    print(f"journal: {len(state['keys'])} published ids, "
          f"{len(state['art_ids'])} art posts in channel", file=sys.stderr)
    if daily and not force:
        now = msk_now()
        if now.hour < 9:
            return f"skip: too early for the daily slot ({now:%H:%M} MSK)"
        needed, why = daily_needed(history, state, now)
        if not needed:
            return f"skip: {why}"
    _EXCLUDE_IDS = exclude
    md5s = published_md5s(exclude)
    print(f"md5 check: {len(md5s)} published files", file=sys.stderr)
    post = None
    artist = characters = caption = None
    path = size = url = None
    result = None
    errors: list[str] = []
    _slot_checked = False
    for _ in range(8):
        post = pick_post(allowed, allow_explicit)
        md5 = file_md5(post)
        if md5 and md5 in md5s:
            print(f"same file already published (md5 {md5[:8]}) — taking another",
                  file=sys.stderr)
            _EXCLUDE_IDS.add(f"{post['source']}:{post['id']}")
            _EXCLUDE_MD5.update(md5s)   # выкидываем из пула все файлы-дубли разом
            continue
        try:
            artist, characters = resolve_all(post)
            caption = build_caption(post, artist, characters, daily=daily)
            path, size, url = download_art(post)
            if size > 9_800_000:
                raise RuntimeError(f"file too big for Telegram: {size} bytes")
        except Exception as e:  # noqa: BLE001 — 404 у битой ссылки, сеть и т.п.
            errors.append(f"{post.get('source')}:{post.get('id')} -> {e}")
            print(f"candidate failed ({post.get('source')}:{post.get('id')}): {e}",
                  file=sys.stderr)
            _EXCLUDE_IDS.add(f"{post['source']}:{post['id']}")
            continue
        if post.get("source") == "pixiv":
            with open(path, "rb") as f:
                h = hashlib.md5(f.read()).hexdigest()
            if h in md5s:
                print(f"same file already published (md5 {h[:8]}) — taking another",
                      file=sys.stderr)
                try:
                    os.remove(path)
                except OSError:
                    pass
                _EXCLUDE_IDS.add(f"{post['source']}:{post['id']}")
                _EXCLUDE_MD5.update(md5s)
                continue
        if dry_run:
            try:
                os.remove(path)
            except OSError:
                pass
            return (f"dry-run: post={post['source']}:{post['id']} rating={post['rating']} "
                    f"artist={artist or '-'} bytes={size} url={url}\n{caption}")
        if daily and not force and not _slot_checked:
            # Гонка дневного слота: дневная задача и сторож могут стартовать в одну
            # минуту, оба видят «сегодня ещё не постили» — и публикуют одно и то же
            # (так 10.12 дневной пост ушёл дважды). Перед самой отправкой ждём
            # немного и перепроверяем журнал канала.
            _slot_checked = True
            time.sleep(random.uniform(5.0, 40.0))
            try:
                again = channel_history(token, chat_id)
                st2 = history_state(again)
                needed2, why2 = daily_needed(again, st2, msk_now())
                if not needed2:
                    return f"skip: {why2}"
            except Exception as e:  # noqa: BLE001
                print(f"slot recheck failed: {e}", file=sys.stderr)
        try:
            result = send_photo(token, chat_id, path, caption)
        except RuntimeError as e:
            if "chat not found" in str(e) or "CHAT_ADMIN_REQUIRED" in str(e):
                found = discover_channel(token)
                if found and found != chat_id:
                    print(f"retry with discovered channel {found}", file=sys.stderr)
                    result = send_photo(token, found, path, caption)
                else:
                    raise
            else:
                # отправка не удалась (файл не прошёл лимит и т.п.) — берём другого кандидата
                errors.append(f"{post['source']}:{post['id']} -> send failed: {e}")
                print(f"send failed ({post['source']}:{post['id']}): {e}", file=sys.stderr)
                try:
                    os.remove(path)
                except OSError:
                    pass
                _EXCLUDE_IDS.add(f"{post['source']}:{post['id']}")
                result = None
                continue
        break
    if result is None:
        raise RuntimeError("no candidate could be published: " + " | ".join(errors[-3:]))
    try:
        os.remove(path)
    except OSError:
        pass
    return (f"ok: id={post['id']} source={post['source']} rating={post['rating']} "
            f"artist={artist or '-'} message_id={result.get('message_id')}\n{caption}")


def listen(token: str, chat_id, seconds: int, allowed: set[str], allow_explicit: bool) -> str:
    """Слушает фразу-триггер и постит арт, если она встретилась."""
    global _SALT
    deadline = time.time() + seconds
    offset = None
    while True:
        left = deadline - time.time()
        if left <= 0:
            break
        # long-poll не должен перескакивать дедлайн: иначе процесс убивается
        # по таймауту и вердикт теряется
        poll = max(1, min(20, int(left)))
        try:
            updates = get_updates(token, offset, timeout=poll)
        except Exception as e:  # noqa: BLE001
            print(f"getUpdates error: {e}", file=sys.stderr)
            time.sleep(5)
            continue
        if updates:
            for u in updates:
                if "my_chat_member" in u:
                    chat = u["my_chat_member"].get("chat", {})
                    if chat.get("type") == "channel":
                        chat_id = chat["id"]
                        print(f"channel detected: {chat.get('title')} ({chat_id})",
                              file=sys.stderr)
                    continue
                msg = u.get("message") or u.get("channel_post") or {}
                if _is_own_post(u):
                    continue      # свои посты не могут завести триггер
                chat = msg.get("chat", {})
                if chat.get("type") == "channel" and not chat_id:
                    chat_id = chat["id"]
                text = (msg.get("text") or "").lower()
                for phrase in TRIGGERS:
                    if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text):
                        if not chat_id:
                            print("trigger seen, but channel id is unknown",
                                  file=sys.stderr)
                            return "skip: no channel id"
                        print(f"trigger: {phrase!r}", file=sys.stderr)
                        _SALT = str(int(time.time()))  # чтобы триггерный арт ≠ дневной
                        try:
                            result = post_art(token, chat_id, allowed, allow_explicit)
                        except Exception as e:  # noqa: BLE001
                            # Фразу НЕ подтверждаем — она останется в очереди и
                            # следующий прогон её повторит. Иначе ошибка сети
                            # съедала бы просьбу пользователя навсегда.
                            print(f"post failed, trigger kept for retry: {e}",
                                  file=sys.stderr)
                            return f"error: {e}"
                        # успех — теперь подтверждаем всё прочитанное
                        confirm(token, updates[-1]["update_id"] + 1)
                        return result
            # ни одна фраза не сработала — подтверждаем прочитанное, чтобы не крутить
            # по кругу (свои посты Telegram всё равно не возвращает)
            confirm(token, updates[-1]["update_id"] + 1)
        time.sleep(1)
    return "timeout: no trigger"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--listen", type=int, default=0,
                    help="сколько секунд слушать фразу-триггер")
    ap.add_argument("--daily", action="store_true",
                    help="дневной пост: молчит, если сегодня он уже был")
    ap.add_argument("--check", action="store_true",
                    help="только диагностика журнала канала")
    ap.add_argument("--force", action="store_true",
                    help="постить даже если дневной пост за день уже был")
    args = ap.parse_args()

    # Токен/CHAT_ID могут прийти с мусором (пробел, перевод строки, имя
    # переменной) — из GitHub Secret, например. Любой такой символ ломает URL
    # Telegram, поэтому чистим значение целиком (см. _clean_secret).
    token = _clean_secret(os.getenv("BOT_TOKEN", ""), extract_token=True)
    chat_id = _clean_secret(os.getenv("CHAT_ID", "")) or None
    allowed = {r.strip().lower() for r in os.getenv("ALLOWED_RATINGS", "s,g,q,e").split(",") if r.strip()}
    allow_explicit = os.getenv("ALLOW_EXPLICIT", "1") not in ("0", "false", "no")
    if not token:
        print("BOT_TOKEN is not set", file=sys.stderr)
        _brake("BOT_TOKEN is empty")
        return 1
    if not TOKEN_RE.match(token):
        print("BOT_TOKEN looks malformed (expected '123456789:AAH-...'); "
              "check the value of the repository secret BOT_TOKEN", file=sys.stderr)
        _token_diag(token)
        _brake("BOT_TOKEN is malformed")
        return 1
    print(f"script version: {SCRIPT_VERSION}", file=sys.stderr)

    try:
        if args.listen:
            print(listen(token, chat_id, args.listen, allowed, allow_explicit))
            return 0
        if not chat_id and not args.dry_run:
            print("CHAT_ID is not set", file=sys.stderr)
            return 1
        if args.check:
            history = channel_history(token, chat_id)
            state = history_state(history)
            needed, why = daily_needed(history, state, msk_now())
            print(f"journal: {len(state['keys'])} published ids, "
                  f"{len(state['art_ids'])} art posts")
            print("daily: needed" if needed else f"daily: not needed ({why})")
            return 0
        if args.daily:
            # В workflow за этим шагом идёт шаг с фразой-триггером. Сбой дневного
            # поста не должен валить всю job, поэтому печатаем ошибку и выходим с 0.
            try:
                print(post_art(token, chat_id, allowed, allow_explicit,
                               daily=True, force=args.force))
            except Exception as e:  # noqa: BLE001
                print(f"error: {e}")
            return 0
        print(post_art(token, chat_id, allowed, allow_explicit,
                       dry_run=args.dry_run, daily=args.daily, force=args.force))
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
