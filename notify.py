"""
Одноразовый скрипт: проверяет графики и шлёт уведомления в Telegram, если что-то изменилось.
Запускается GitHub Actions каждые 10 минут. Состояние хранится в state.json.

Переменные окружения:
  BOT_TOKEN  - токен бота от @BotFather
  SUBS_JSON  - список подписчиков, например:
               [{"chat_id": 111, "region": "zp", "group": "3.2"}]
"""
import json
import os
import re
import sys
from dataclasses import dataclass
from typing import Dict

import requests
from bs4 import BeautifulSoup

TOKEN = os.environ["BOT_TOKEN"]
SUBS = json.loads(os.environ["SUBS_JSON"])
STATE_FILE = "state.json"
UA = "Mozilla/5.0 (compatible; OutageBot/1.0)"


@dataclass
class Snapshot:
    title: str
    date_key: str
    groups: Dict[str, str]


def _norm(s: str) -> str:
    s = re.sub(r"[\u2010-\u2015\u2212-]+", "–", s)
    s = re.sub(r"\s*–\s*", " – ", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_zp(html: str) -> Snapshot:
    soup = BeautifulSoup(html, "html.parser")
    section = soup.select_one("section.achive-outage") or soup
    article = section.find("article")  # самый верхний = самый свежий
    if article is None:
        raise ValueError("не нашёл <article> с графиком, возможно сайт изменился")
    h2 = article.find("h2")
    title = h2.get_text(" ", strip=True) if h2 else "график"
    body = article.find("div", class_="content") or article
    text = body.get_text("\n", strip=True)

    groups = {}
    for line in text.splitlines():
        m = re.match(r"^(\d\.\d):\s*(.+)$", line.strip())
        if m:
            groups[m.group(1)] = _norm(m.group(2))
    if not groups:
        raise ValueError("в статье нет строк вида '3.2: 02:30 – 07:30, ...'")

    m = re.search(r"\bНА\s+(\d{1,2}\s+[^\s(]+)", title, re.IGNORECASE)
    date_key = m.group(1).lower() if m else title
    return Snapshot(title, date_key, groups)


def fetch_zp() -> Snapshot:
    r = requests.get("https://www.zoe.com.ua/outage/", headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    return parse_zp(r.text)


def fetch_kyiv() -> Snapshot:
    # TODO: источник для Киева (Yasno/ДТЭК) ещё не подключён
    raise NotImplementedError("Киев ещё не подключён")


REGIONS = {
    "zp": ("Запоріжжя (ЗОЕ)", fetch_zp),
    "kyiv": ("Київ (ДТЕК)", fetch_kyiv),
}


def send(chat_id, text) -> bool:
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id": chat_id, "text": text},
        timeout=30,
    )
    if not r.ok:
        print(f"send to {chat_id} failed: {r.status_code} {r.text}")
    return r.ok


def main() -> int:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}

    # группируем подписчиков: (регион, очередь) -> [chat_id, ...]
    targets: Dict[tuple, list] = {}
    for s in SUBS:
        targets.setdefault((s["region"], str(s["group"])), []).append(s["chat_id"])

    snaps: Dict[str, Snapshot] = {}
    errors = 0

    for (region, group), chats in targets.items():
        if region not in REGIONS:
            print(f"неизвестный регион {region}, пропускаю")
            continue
        name, fetch = REGIONS[region]
        if region not in snaps:
            try:
                snaps[region] = fetch()
            except NotImplementedError:
                snaps[region] = None
                print(f"{name}: пока не подключён, пропускаю")
            except Exception as e:
                snaps[region] = None
                errors += 1
                print(f"{name}: ошибка загрузки: {e!r}")
        snap = snaps[region]
        if snap is None:
            continue

        new = snap.groups.get(group)
        if new is None:
            print(f"{name}: очереди {group} нет в графике")
            continue

        key = f"{region}|{group}"
        old = state.get(key)
        if old is None:
            text = (f"✅ Подключено: {name}, очередь {group}\n{snap.title}\n\n"
                    f"Света не будет:\n{new}\n\nДальше напишу, если график изменится.")
        elif old["date_key"] == snap.date_key and old["value"] == new:
            continue  # для этой очереди ничего не поменялось
        else:
            head = (f"Новый график на {snap.date_key}" if old["date_key"] != snap.date_key
                    else f"График на {snap.date_key} изменился")
            text = (f"🔔 {head}\n{name}, очередь {group}\n\nСвета не будет:\n{new}\n\n"
                    f"Было ({old['date_key']}):\n{old['value']}")

        ok_any = False
        for chat in chats:
            ok_any |= send(chat, text)
        if ok_any:
            state[key] = {"date_key": snap.date_key, "value": new}
        else:
            errors += 1  # никому не доставили, попробуем в следующий раз

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
