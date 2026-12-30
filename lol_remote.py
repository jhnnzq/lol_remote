#!/usr/bin/env python3
"""
LoL Remote — controla o cliente do League of Legends pelo celular.

Fala com a LCU API (API local que o cliente do LoL expõe em 127.0.0.1)
e serve uma página web pro celular na rede Wi-Fi de casa.

Uso:  python lol_remote.py
"""
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from functools import wraps
from pathlib import Path
from urllib.parse import quote

import psutil
import requests
import urllib3
from flask import Flask, Response, abort, jsonify, request, send_file

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BASE = Path(__file__).resolve().parent
PORT = int(os.environ.get("LOLREMOTE_PORT", 5055))
CONFIG_FILE = BASE / "lol_remote_config.json"
POOL_FILE = BASE / "lol_remote_pool.json"
PLAN_FILE = BASE / "lol_remote_plan.json"
ELO_FILE = BASE / "lol_remote_elo.json"
NTFY_URL = "https://ntfy.sh/"

LOCKFILE_PATHS = [
    r"C:\Riot Games\League of Legends\lockfile",
    r"D:\Riot Games\League of Legends\lockfile",
    "/Applications/League of Legends.app/Contents/LoL/lockfile",
]
RIOT_INSTALLS_JSON = r"C:\ProgramData\Riot Games\RiotClientInstalls.json"
RIOT_CLIENT_PATHS = [
    r"C:\Riot Games\Riot Client\RiotClientServices.exe",
    r"D:\Riot Games\Riot Client\RiotClientServices.exe",
]

QUEUES = {
    420: "Ranqueada Solo/Duo",
    440: "Ranqueada Flex",
    400: "Normal (Escolha Alternada)",
    480: "Partida Rápida",
    450: "ARAM",
    2400: "ARAM: Desordem",
    1700: "Arena",
}
QUEUE_ORDER = [420, 440, 400, 480, 450, 2400, 1700, 490, 900, 1900]
READY_CHECK_SECONDS = 12
REMOTE_PREFIX = "LoL Remote"


# --------------------------------------------------------------------------- #
# Config (token de acesso + auto-accept), salvo entre execuções
# --------------------------------------------------------------------------- #
def load_config():
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("token", secrets.token_urlsafe(6))
    cfg.setdefault("auto_accept", False)
    save_config(cfg)
    return cfg


def save_config(cfg):
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except OSError:
        pass


CFG = load_config()


def save_json(path, data):
    tmp = path.with_suffix(".tmp")  # grava ao lado e troca: nunca deixa o arquivo pela metade
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# Cliente da LCU API
# --------------------------------------------------------------------------- #
class NotConnected(Exception):
    pass


class LCU:
    def __init__(self):
        self.port = None
        self.token = None
        self.session = requests.Session()
        self.session.verify = False  # certificado autoassinado da Riot
        self.lock = threading.Lock()
        self.cache = {}

    def _discover(self):
        lockfiles = []
        for p in psutil.process_iter(["name"]):
            try:
                name = (p.info["name"] or "").lower()
                if name in ("leagueclientux.exe", "leagueclientux"):
                    args = " ".join(p.cmdline())
                    port = re.search(r"--app-port=(\d+)", args)
                    tok = re.search(r"--remoting-auth-token=([\w\-]+)", args)
                    if port and tok:
                        return port.group(1), tok.group(1)
                elif name in ("leagueclient.exe", "leagueclient"):
                    lockfiles.append(Path(p.exe()).parent / "lockfile")
            except (psutil.Error, OSError):
                continue
        for path in lockfiles + [Path(x) for x in LOCKFILE_PATHS]:
            try:
                parts = path.read_text().split(":")
                return parts[2], parts[3]
            except (OSError, IndexError):
                continue
        return None

    def connect(self):
        with self.lock:
            found = self._discover()
            if not found:
                self.port = None
                return False
            if found != (self.port, self.token):
                self.port, self.token = found
                self.cache.clear()
            return True

    def request(self, method, path, **kw):
        if not self.port and not self.connect():
            raise NotConnected()
        for attempt in (0, 1):
            try:
                r = self.session.request(
                    method,
                    f"https://127.0.0.1:{self.port}{path}",
                    auth=("riot", self.token),
                    timeout=6,
                    **kw,
                )
            except requests.RequestException:
                self.port = None
                if attempt == 0 and self.connect():
                    continue
                raise NotConnected()
            if r.status_code == 401 and attempt == 0 and self.connect():
                continue
            return r

    def get(self, path):
        r = self.request("GET", path)
        if not r.ok or not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return None

    def static(self, key, path):
        if key not in self.cache:
            data = self.get(path)
            if not data:
                return []
            self.cache[key] = data
        return self.cache[key]

    def champions(self):
        if "champ_map" not in self.cache:
            data = self.static("champs", "/lol-game-data/assets/v1/champion-summary.json")
            if not data:
                return {}
            self.cache["champ_map"] = {c["id"]: c for c in data if c.get("id", -1) > 0}
        return self.cache["champ_map"]


lcu = LCU()
img_cache = {}


# --------------------------------------------------------------------------- #
# Dados estáticos (campeões, feitiços, runas) — mandados pro celular uma vez só
# --------------------------------------------------------------------------- #
def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def static_bundle():
    if "bundle" in lcu.cache:
        return lcu.cache["bundle"]
    champs = lcu.champions()
    spells = lcu.static("spells", "/lol-game-data/assets/v1/summoner-spells.json")
    styles = lcu.static("styles", "/lol-perks/v1/styles")
    perks = lcu.static("perks", "/lol-perks/v1/perks")
    if not champs or not spells or not styles or not perks:
        return None
    lanes = lcu.get("/lol-perks/v1/recommended-champion-positions") or {}  # opcional: sem isso, só não separa por rota
    bundle = {
        "version": lcu.get("/lol-patch/v1/game-version") or "",
        "champions": sorted(
            ({"id": c["id"], "name": c["name"], "alias": c.get("alias", ""),
              "lanes": (lanes.get(str(c["id"])) or {}).get("recommendedPositions") or []} for c in champs.values()),
            key=lambda c: c["name"],
        ),
        "spells": [
            {"id": s["id"], "name": s["name"], "icon": s.get("iconPath", ""), "modes": s.get("gameModes") or []}
            for s in spells if s.get("id", 0) > 0
        ],
        "styles": [
            {
                "id": s["id"], "name": s.get("name", ""), "icon": s.get("iconPath", ""),
                "allowedSubStyles": s.get("allowedSubStyles") or [],
                "slots": [{"type": sl.get("type", ""), "perks": sl.get("perks") or []} for sl in s.get("slots", [])],
            }
            for s in styles
        ],
        "perks": {
            str(p["id"]): {"name": p.get("name", ""), "icon": p.get("iconPath", ""),
                           "desc": strip_html(p.get("shortDesc") or p.get("longDesc"))}
            for p in perks
        },
    }
    lcu.cache["bundle"] = bundle
    return bundle


# --------------------------------------------------------------------------- #
# Montagem do estado pro celular
# --------------------------------------------------------------------------- #
_stable = {}


def stable(key, value, tol=1500):
    """Evita que um timer calculado fique 'tremendo' entre leituras."""
    old = _stable.get(key)
    if old is not None and abs(old - value) < tol:
        return old
    _stable[key] = value
    return value


def flat_actions(session):
    return [a for group in session.get("actions", []) for a in group
            if a.get("type") in ("pick", "ban")]


def my_action(session):
    """Ação atual do jogador: a que está em andamento, ou o pick pendente (pra intenção/hover)."""
    me = session.get("localPlayerCellId")
    pending = [a for a in flat_actions(session) if a.get("actorCellId") == me and not a.get("completed")]
    # no planejamento o cliente já marca o ban como "em andamento", mas a hora é de declarar o campeão
    if (session.get("timer") or {}).get("phase") == "PLANNING":
        pending = [a for a in pending if a.get("type") == "pick"]
    current = next((a for a in pending if a.get("isInProgress")), None)
    if current:
        return current
    return next((a for a in pending if a.get("type") == "pick"), None)


def cs_cached(key, path, ttl=1.5):
    """Lista da seleção, rebuscada a cada `ttl` s (na ARAM: Desordem ela muda
    no meio da seleção, quando aparecem as 3 opções)."""
    hit = lcu.cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    # o cliente pode mandar só [-1] ("Nenhum"); lista vazia = sem filtro, o celular mostra todos
    data = [x for x in lcu.get(path) or [] if x > 0]
    lcu.cache[key] = (time.time(), data)
    return data


def timed(path, ttl):
    """GET guardado por `ttl` segundos, pra não encher o cliente de pedidos."""
    key = "t_" + path
    hit = lcu.cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    data = lcu.get(path)
    lcu.cache[key] = (time.time(), data)
    return data


def forget(path):
    lcu.cache.pop("t_" + path, None)


OFFER_KEY = re.compile(r"(offer|choice|option|candidate|selectable|draftable)", re.I)


def find_offer(*objs):
    """Procura na sessão uma lista curta de campeões oferecidos (ex.: as 3 cartas
    da ARAM: Desordem). Os nomes dos campos não são documentados, então busca
    por nomes parecidos com 'choices', 'offers', 'options'..."""
    def ids_of(v):
        if not isinstance(v, list) or not 0 < len(v) <= 8:
            return None
        out = []
        for x in v:
            if isinstance(x, int) and x > 0:
                out.append(x)
            elif isinstance(x, dict) and isinstance(x.get("championId"), int) and x["championId"] > 0:
                out.append(x["championId"])
            else:
                return None
        return out

    def walk(o, depth=0):
        if depth > 3 or not isinstance(o, dict):
            return None
        for k, v in o.items():
            if OFFER_KEY.search(k):
                ids = ids_of(v)
                if ids:
                    return ids
            if isinstance(v, dict):
                r = walk(v, depth + 1)
                if r:
                    return r
        return None

    for o in objs:
        r = walk(o)
        if r:
            return r
    return []


# trocas com aliados: tipo -> (campo na sessão, trecho da URL)
SWAPS = {
    "position": ("positionSwaps", "position-swaps"),
    "champion": ("trades", "champion-swaps"),
    "order": ("pickOrderSwaps", "pick-order-swaps"),
}


# ---- skins e chromas do campeão escolhido ----
SKINS = "/lol-champ-select/v1/skin-carousel-skins"


def my_skins(cid):
    """Só o que a conta pode usar. Chromas (e formas) vêm dentro de cada skin."""
    def usable(x):
        return x.get("id") and x.get("unlocked") and not x.get("disabled")

    out = []
    for k in timed(SKINS, 1.5) or []:
        if k.get("championId") != cid or not usable(k):
            continue
        out.append({
            "id": k["id"], "name": k.get("name") or "",
            "img": k.get("tilePath") or k.get("splashPath") or "",
            "kids": [{"id": c["id"], "name": c.get("shortName") or c.get("name") or "",
                      "colors": [x for x in c.get("colors") or [] if re.fullmatch(r"#[0-9a-fA-F]{6}", str(x))][:2],
                      "img": c.get("chromaPreviewPath") or c.get("tilePath") or ""}
                     for c in k.get("childSkins") or [] if usable(c) and c["id"] != k["id"]],
        })
    return out


def build_champ_select():
    s = lcu.get("/lol-champ-select/v1/session")
    if not s:
        return None
    gid = s.get("gameId") or 0
    me_cell = s.get("localPlayerCellId")
    acts = flat_actions(s)
    picks_done = [a for a in acts if a["type"] == "pick" and a.get("completed")]
    locked_cells = {a["actorCellId"] for a in picks_done}
    ally_order = list(dict.fromkeys(a.get("actorCellId") for a in acts if a["type"] == "pick" and a.get("isAllyAction")))
    # ARAM: campeão sorteado, sem ação de escolha; quem já tem campeão conta como definido
    pick_cells = {a.get("actorCellId") for a in acts if a["type"] == "pick"}
    locked_cells |= {m.get("cellId") for m in s.get("myTeam", []) + s.get("theirTeam", [])
                     if m.get("championId") and m.get("cellId") not in pick_cells}

    def member(m):
        cid = m.get("championId") or m.get("championPickIntent") or 0
        return {
            "cell": m.get("cellId"),
            "championId": cid,
            "locked": m.get("cellId") in locked_cells,
            "position": (m.get("assignedPosition") or "").upper(),
            "me": m.get("cellId") == me_cell,
            "order": ally_order.index(m.get("cellId")) + 1 if m.get("cellId") in ally_order else 0,
        }

    bans_ally = [a["championId"] for a in acts if a["type"] == "ban" and a.get("completed")
                 and a.get("isAllyAction") and a.get("championId")]
    bans_enemy = [a["championId"] for a in acts if a["type"] == "ban" and a.get("completed")
                  and not a.get("isAllyAction") and a.get("championId")]
    if not bans_ally and not bans_enemy:
        b = s.get("bans") or {}
        bans_ally = [x for x in b.get("myTeamBans", []) if x]
        bans_enemy = [x for x in b.get("theirTeamBans", []) if x]
    unavailable = sorted(set(bans_ally + bans_enemy + [a["championId"] for a in picks_done if a.get("championId")]))

    # de quem é a vez agora (pra mostrar "fase de banimento", "inimigos escolhendo" etc.)
    in_prog = [a for a in acts if a.get("isInProgress") and not a.get("completed")]
    turn = None
    if in_prog:
        turn = {
            "type": in_prog[0]["type"],
            "mine": any(a.get("actorCellId") == me_cell for a in in_prog),
            "ally": any(a.get("isAllyAction") for a in in_prog),
        }

    me = next((m for m in s.get("myTeam", []) if m.get("cellId") == me_cell), {})
    act = my_action(s)
    timer = s.get("timer") or {}
    now_ms = int(time.time() * 1000)
    ends_at = 0
    if not timer.get("isInfinite"):
        ends_at = (timer.get("internalNowInEpochMs") or now_ms) + int(timer.get("adjustedTimeLeftInPhase") or 0)

    mode_key = f"cs_mode_{gid}"
    if mode_key not in lcu.cache:
        gf = lcu.get("/lol-gameflow/v1/session") or {}
        q = (gf.get("gameData") or {}).get("queue") or {}
        lcu.cache[mode_key] = (q.get("gameMode") or "CLASSIC", q.get("mapId") or 11)
    game_mode, map_id = lcu.cache[mode_key]
    pickable = cs_cached(f"cs_pick_{gid}", "/lol-champ-select/v1/pickable-champion-ids")

    return {
        "myTeam": [member(m) for m in s.get("myTeam", [])],
        "theirTeam": [member(m) for m in s.get("theirTeam", [])],
        "swaps": [{"kind": kind, "id": x.get("id"), "cell": x.get("cellId"), "state": x.get("state")}
                  for kind, (field, _) in SWAPS.items() for x in s.get(field) or []],
        "bans": {"ally": bans_ally, "enemy": bans_enemy},
        "unavailable": unavailable,
        "timer": {"phase": timer.get("phase", ""), "endsAt": ends_at},
        "turn": turn,
        "myBanPending": any(a.get("actorCellId") == me_cell and a["type"] == "ban" and not a.get("completed")
                            for a in acts),
        "action": None if not act else {
            "id": act["id"], "type": act["type"], "inProgress": bool(act.get("isInProgress")),
            "championId": act.get("championId") or 0,
        },
        "me": {
            "championId": me.get("championId") or me.get("championPickIntent") or 0,
            "locked": me_cell in locked_cells,
            "spell1": me.get("spell1Id") or 0,
            "spell2": me.get("spell2Id") or 0,
            "position": (me.get("assignedPosition") or "").upper(),
            "skin": me.get("selectedSkinId") or 0,
        },
        "skins": my_skins(me["championId"]) if me.get("championId") else [],
        "pickable": pickable,
        "offer": find_offer(s, me) or (pickable if map_id == 12 and 0 < len(pickable) <= 8 else []),
        "bannable": cs_cached(f"cs_ban_{gid}", "/lol-champ-select/v1/bannable-champion-ids", ttl=5)
        if any(a["type"] == "ban" for a in acts) else [],
        "bench": [b.get("championId") for b in s.get("benchChampions", []) if b.get("championId")]
        if s.get("benchEnabled") else [],
        "rerolls": s.get("rerollsRemaining") or 0,
        "gameMode": game_mode,
        "mapId": map_id,
    }


def available_queues():
    """Filas JOGÁVEIS agora (inclui modos rotativos tipo ARAM: Desordem, URF, Arena),
    com o nome que o próprio cliente usa. Atualiza a cada 5 min."""
    hit = lcu.cache.get("queues")
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    out = []
    for q in lcu.get("/lol-game-queues/v1/queues") or []:
        if q.get("queueAvailability") != "Available" or q.get("category") != "PvP":
            continue
        # o cliente também manda filas escondidas (testes, tutoriais, Clash); TFT o app não controla
        if not q.get("isVisible", True) or q.get("isCustom") or q.get("gameMode") in ("TUTORIAL", "PRACTICETOOL", "TFT"):
            continue
        name = (q.get("description") or q.get("name") or q.get("shortName") or "").strip()
        out.append({"id": q["id"], "name": name or QUEUES.get(q["id"]) or f"Fila {q['id']}",
                    "mode": q.get("gameMode", "")})
    rank = {qid: i for i, qid in enumerate(QUEUE_ORDER)}
    out.sort(key=lambda q: (rank.get(q["id"], 999), q["name"]))
    if not out:  # cliente não respondeu: usa a lista fixa
        out = [{"id": k, "name": v, "mode": ""} for k, v in QUEUES.items()]
        lcu.cache["queues"] = (time.time() - 280, out)  # tenta de novo em ~20 s
    else:
        lcu.cache["queues"] = (time.time(), out)
    return out


# Punição de fila. O cliente só conta depois que alguém tenta procurar, e some com o aviso
# quando a pessoa clica em OK no PC; por isso o horário de liberação fica guardado aqui.
_penalties = {}  # (summonerId, motivo) -> {"left", "endsAt", "me", "name"}


def read_penalties(lobby, phase):
    now = int(time.time() * 1000)
    seen = set()
    names = {m.get("summonerId"): m.get("gameName") or m.get("summonerName") or "?"
             for m in lobby.get("members", [])}
    if phase in ("Lobby", "Matchmaking"):
        s = lcu.get("/lol-lobby/v2/lobby/matchmaking/search-state") or {}
        low = s.get("lowPriorityData") or {}
        found = [(e.get("penalizedSummonerId"), e.get("errorType") or "", e.get("penaltyTimeRemaining"))
                 for e in s.get("errors") or []]
        found += [(sid, "LOW_PRIORITY", low.get("penaltyTimeRemaining"))
                  for sid in low.get("penalizedSummonerIds") or []]
        me = (lobby.get("localMember") or {}).get("summonerId")
        for sid, kind, left in found:
            if not left or left <= 0:
                continue
            key = (sid, kind)
            seen.add(key)
            old = _penalties.get(key)
            if old and old["left"] == left:
                continue  # o cliente repete o mesmo número: vale a hora em que ele apareceu
            ends = now + int(left * 1000)
            if old and abs(old["endsAt"] - ends) < 1500:
                ends = old["endsAt"]
            _penalties[key] = {"left": left, "endsAt": ends, "me": sid == me, "name": names.get(sid, "")}
    out = []
    for key, p in list(_penalties.items()):
        sid, kind = key
        is_low = kind == "LOW_PRIORITY"
        if p["endsAt"] <= now:
            if key not in seen:
                del _penalties[key]
            continue
        if phase == "Matchmaking" and not is_low or phase != "Matchmaking" and is_low:
            del _penalties[key]  # já entrou na fila / já saiu dela
            continue
        if phase == "Lobby" and sid not in names and key not in seen:
            del _penalties[key]  # quem foi punido saiu do grupo
            continue
        if phase != "None" or p["me"]:
            out.append({"kind": kind, "name": p["name"], "me": p["me"], "endsAt": p["endsAt"]})
    return sorted(out, key=lambda p: -p["endsAt"])


# ---- convites ----
INVITES = "/lol-lobby/v2/received-invitations"
FRIENDS = "/lol-chat/v1/friends"


def queue_name(qid):
    return next((q["name"] for q in available_queues() if q["id"] == qid), None) or QUEUES.get(qid, f"Fila {qid}")


def person(p):
    return p.get("gameName") or p.get("riotIdGameName") or p.get("summonerName") or p.get("name") or ""


def friend_name(sid=None, puuid=None):
    for f in timed(FRIENDS, 5) or []:
        if (sid and f.get("summonerId") == sid) or (puuid and f.get("puuid") == puuid):
            return person(f)
    return ""


def read_invites():
    return [{
        "id": i["invitationId"],
        "name": i.get("fromSummonerName") or friend_name(i.get("fromSummonerId"), i.get("fromPuuid")) or "Alguém",
        "queueName": queue_name((i.get("gameConfig") or {}).get("queueId")),
        "can": i.get("canAcceptInvitation", True),
    } for i in timed(INVITES, 1) or []
        if i.get("invitationId") and i.get("state") == "Pending" and not i.get("isSelfInvite")]


# ---- chat do lobby, da seleção e do fim de jogo ----
CONVERSATIONS = "/lol-chat/v1/conversations"
CHAT_ROOMS = {"Lobby": ("customGame", "teamBuilder"), "Matchmaking": ("customGame", "teamBuilder"),
              "ReadyCheck": ("customGame", "teamBuilder"), "ChampSelect": ("championSelect",),
              "PreEndOfGame": ("postGame",), "EndOfGame": ("postGame",)}


def chat_room(phase):
    kinds = CHAT_ROOMS.get(phase)
    if not kinds:
        return None
    return next((c for c in timed(CONVERSATIONS, 1) or [] if c.get("type") in kinds and c.get("id")), None)


def messages_path(room):
    return f"{CONVERSATIONS}/{quote(room['id'], safe='')}/messages"


def build_chat(phase, lobby):
    room = chat_room(phase)
    if not room:
        return None
    me = timed("/lol-chat/v1/me", 30) or {}
    mine = {me.get("summonerId"), me.get("puuid"), me.get("id")}
    names, cells = {}, {}
    if phase == "ChampSelect":
        # o LoL pode esconder os nomes na seleção: aqui vai só o assento, e o celular mostra rota e campeão
        s = lcu.get("/lol-champ-select/v1/session") or {}
        for m in s.get("myTeam", []):
            for k in ("summonerId", "puuid", "obfuscatedSummonerId", "obfuscatedPuuid"):
                if m.get(k):
                    cells[m[k]] = m.get("cellId")
                    if m.get("cellId") == s.get("localPlayerCellId"):
                        mine.add(m[k])
    elif phase in ("PreEndOfGame", "EndOfGame"):
        for t in (timed(EOG, 3) or {}).get("teams") or []:
            for p in t.get("players") or []:
                names.update({p.get("summonerId"): person(p), p.get("puuid"): person(p)})
    else:
        for m in lobby.get("members", []):
            names.update({m.get("summonerId"): person(m), m.get("puuid"): person(m)})
    mine -= {None, 0, ""}
    out = []
    for i, x in enumerate(timed(messages_path(room), 0.7) or []):
        if x.get("type") not in ("chat", "groupchat") or not x.get("body"):
            continue
        who = [w for w in (x.get("fromSummonerId"), x.get("fromPuuid"), x.get("fromObfuscatedSummonerId"),
                           x.get("fromObfuscatedPuuid"), x.get("fromId")) if w]
        out.append({
            "id": x.get("id") or f"{x.get('timestamp')}-{i}", "text": x["body"], "me": any(w in mine for w in who),
            "name": next((names[w] for w in who if names.get(w)), "") if phase != "ChampSelect" else "",
            "cell": next((cells[w] for w in who if w in cells), None),
        })
    return {"room": room["type"], "messages": out[-60:]}


# ---- mensagens privadas com amigos ----
dm_read = {}  # amigo -> quantas não lidas do cliente já foram vistas no celular


def friends_by_id():
    return {f["id"]: f for f in timed(FRIENDS, 5) or [] if f.get("id")}


def dm_unread(c):
    n = 0 if c.get("isMuted") else c.get("unreadMessageCount") or 0
    seen = dm_read[c["id"]] = min(dm_read.get(c["id"], 0), n)  # leu no PC: a conta do cliente volta a zero
    return n - seen


def dm_rooms():
    known = friends_by_id()
    return [c for c in timed(CONVERSATIONS, 1) or [] if c.get("type") == "chat" and c.get("id") in known]


def build_dms():
    new = [(c, dm_unread(c)) for c in dm_rooms()]
    new = sorted((x for x in new if x[1]), key=lambda x: (x[0].get("lastMessage") or {}).get("timestamp") or "")
    last = new[-1][0]["id"] if new else ""
    return {"unread": sum(n for _, n in new), "id": last, "from": person(friends_by_id()[last]) if last else ""}


# ---- placar: ao vivo, fim de jogo e histórico, todos no mesmo formato ----
EOG = "/lol-end-of-game/v1/eog-stats-block"
BALLOT = "/lol-honor-v2/v1/ballot"
LIVE_URL = "https://127.0.0.1:2999/liveclientdata/allgamedata"


def item_icons(ids):
    if "item_map" not in lcu.cache:
        data = lcu.static("items", "/lol-game-data/assets/v1/items.json")
        if not data:
            return []
        lcu.cache["item_map"] = {x["id"]: x.get("iconPath") for x in data if x.get("iconPath")}
        lcu.cache.pop("items", None)
    icons = lcu.cache["item_map"]
    return [icons[i] for i in ids if i in icons]


def make_team(players, win, mine):
    return {"win": win, "mine": mine, "players": players, "kills": sum(p["k"] for p in players)}


def board_eog(d):
    teams = []
    for t in d.get("teams") or []:
        rows = []
        for p in t.get("players") or []:
            x = p.get("stats") or {}
            rows.append({
                "name": person(p), "champ": p.get("championId") or 0, "level": p.get("level") or x.get("LEVEL") or 0,
                "k": x.get("CHAMPIONS_KILLED") or 0, "d": x.get("NUM_DEATHS") or 0, "a": x.get("ASSISTS") or 0,
                "cs": (x.get("MINIONS_KILLED") or 0) + (x.get("NEUTRAL_MINIONS_KILLED") or 0),
                "gold": x.get("GOLD_EARNED") or 0, "dmg": x.get("TOTAL_DAMAGE_DEALT_TO_CHAMPIONS") or 0,
                "vision": x.get("VISION_SCORE") or 0, "items": item_icons(p.get("items") or []),
                "me": bool(p.get("isLocalPlayer")),
            })
        teams.append(make_team(rows, bool(t.get("isWinningTeam")), bool(t.get("isPlayerTeam"))))
    if not teams:
        return None
    teams.sort(key=lambda t: not t["mine"])
    return {"id": d.get("gameId") or 0, "length": d.get("gameLength") or 0, "teams": teams,
            "win": next((t["win"] for t in teams if t["mine"]), None)}


def board_history(g):
    who = {i.get("participantId"): i.get("player") or {} for i in g.get("participantIdentities") or []}
    me = timed("/lol-summoner/v1/current-summoner", 60) or {}
    people = g.get("participants") or []
    teams = {}
    for p in people:
        x, pl = p.get("stats") or {}, who.get(p.get("participantId")) or {}
        mine = len(people) == 1 or bool(
            (pl.get("puuid") and pl.get("puuid") == me.get("puuid"))
            or (pl.get("summonerId") and pl.get("summonerId") == me.get("summonerId")))
        teams.setdefault(p.get("teamId"), []).append((bool(x.get("win")), {
            "name": person(pl), "champ": p.get("championId") or 0, "level": x.get("champLevel") or 0,
            "k": x.get("kills") or 0, "d": x.get("deaths") or 0, "a": x.get("assists") or 0,
            "cs": (x.get("totalMinionsKilled") or 0) + (x.get("neutralMinionsKilled") or 0),
            "gold": x.get("goldEarned") or 0, "dmg": x.get("totalDamageDealtToChampions") or 0,
            "vision": x.get("visionScore") or 0,
            "items": item_icons([x.get(f"item{n}") for n in range(7)]), "me": mine,
        }))
    out = [make_team([r for _, r in rows], rows[0][0], any(r["me"] for _, r in rows)) for rows in teams.values()]
    out.sort(key=lambda t: not t["mine"])
    return {"id": g.get("gameId") or 0, "length": g.get("gameDuration") or 0, "teams": out,
            "at": g.get("gameCreation") or 0, "queueName": queue_name(g.get("queueId")),
            "win": next((t["win"] for t in out if t["mine"]), None)}


def board_live():
    """Placar da partida em andamento, pela API oficial do jogo (porta 2999)."""
    hit = lcu.cache.get("t_live")
    if hit and time.time() - hit[0] < 2.5:
        return hit[1]
    data = None
    try:
        r = lcu.session.get(LIVE_URL, timeout=1)
        data = parse_live(r.json()) if r.ok else None
    except (requests.RequestException, ValueError):
        pass  # ainda na tela de carregamento
    lcu.cache["t_live"] = (time.time(), data)
    return data


def parse_live(d):
    if "alias_map" not in lcu.cache:
        champs = lcu.champions()
        if champs:
            lcu.cache["alias_map"] = {c.get("alias", "").lower(): i for i, c in sorted(champs.items(), reverse=True)}
    alias = lcu.cache.get("alias_map") or {}
    me = d.get("activePlayer") or {}
    my_id = me.get("riotId") or me.get("summonerName")
    rows, my_team = {}, None
    for p in d.get("allPlayers") or []:
        x = p.get("scores") or {}
        is_me = bool(my_id) and my_id in (p.get("riotId"), p.get("summonerName"))
        if is_me:
            my_team = p.get("team")
        rows.setdefault(p.get("team"), []).append({
            "name": person(p), "champ": alias.get(str(p.get("rawChampionName") or "").split("_")[-1].lower(), 0),
            "champName": p.get("championName") or "", "level": p.get("level") or 0,
            "k": x.get("kills") or 0, "d": x.get("deaths") or 0, "a": x.get("assists") or 0,
            "cs": x.get("creepScore") or 0, "items": item_icons([i.get("itemID") for i in p.get("items") or []]),
            "dead": bool(p.get("isDead")), "me": is_me,
        })
    if not rows:
        return None
    teams = sorted((make_team(v, None, k == my_team) for k, v in rows.items()), key=lambda t: not t["mine"])
    started = int((time.time() - ((d.get("gameData") or {}).get("gameTime") or 0)) * 1000)
    return {"teams": teams, "startedAt": stable("live", started, 3000)}


def read_ballot():
    b = timed(BALLOT, 1) or {}
    done = {h.get("recipientPuuid") for h in b.get("honoredPlayers") or []}
    votes = (b.get("votePool") or {}).get("votes") or 0
    people = [{"puuid": p["puuid"], "name": person(p), "champ": p.get("championId") or 0,
               "ally": ally, "done": p["puuid"] in done}
              for field, ally in (("eligibleAllies", True), ("eligibleOpponents", False))
              for p in b.get(field) or [] if p.get("puuid")]
    return {"left": max(0, votes - len(done)), "votes": votes, "players": people} if people and votes else None


# ---- elo, com o ganho ou a perda da última ranqueada ----
RANKED = "/lol-ranked/v1/current-ranked-stats"
RANKED_QUEUES = {"RANKED_SOLO_5x5": "Solo/Duo", "RANKED_FLEX_SR": "Flex"}
TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"]


def elo_points(q):
    """Transforma liga + divisão + PDL num número só, pra subir ou cair de divisão não bagunçar a conta."""
    tier = q.get("tier")
    if tier not in TIERS:
        return None
    i, lp = TIERS.index(tier), q.get("leaguePoints") or 0
    if i >= 7:  # do Mestre pra cima não tem divisão
        return 2800 + lp
    div = {"IV": 0, "III": 1, "II": 2, "I": 3}.get(q.get("division"))
    return None if div is None else i * 400 + div * 100 + lp


def elo_step(old, points, games, now):
    """Compara com o que estava guardado. O PDL pode chegar um pouco depois da vitória."""
    new = {"points": points, "games": games, "delta": None, "count": 0, "at": 0}
    if not old or points is None or old.get("points") is None or games < old["games"]:
        return new
    if games > old["games"]:
        return {**new, "delta": points - old["points"], "count": games - old["games"], "at": now}
    new.update(delta=old["delta"], count=old["count"], at=old["at"])
    if points != old["points"] and old["delta"] is not None and now - old["at"] < 120:
        new["delta"] = old["delta"] + points - old["points"]
    return new


def read_elo():
    if "elo_saved" not in lcu.cache:
        try:
            saved = json.loads(ELO_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        lcu.cache["elo_saved"] = saved if isinstance(saved, dict) else {}
    stats = timed(RANKED, 10) or {}
    me = (timed("/lol-summoner/v1/current-summoner", 30) or {}).get("puuid")
    if not me or not stats.get("queues"):
        return []
    mine = lcu.cache["elo_saved"].get(me) or {}
    out, now_saved = [], dict(mine)
    for q in stats["queues"]:
        kind = q.get("queueType")
        if kind not in RANKED_QUEUES:
            continue
        wins, losses = q.get("wins") or 0, q.get("losses") or 0
        x = now_saved[kind] = elo_step(mine.get(kind), elo_points(q), wins + losses, int(time.time()))
        out.append({"name": RANKED_QUEUES[kind], "tier": q.get("tier") if q.get("tier") in TIERS else "",
                    "div": q.get("division") if q.get("division") in ("I", "II", "III", "IV") else "",
                    "lp": q.get("leaguePoints") or 0, "wins": wins, "losses": losses,
                    "left": q.get("provisionalGamesRemaining") or 0, "delta": x["delta"], "count": x["count"]})
    if now_saved != mine:
        lcu.cache["elo_saved"][me] = now_saved
        try:
            save_json(ELO_FILE, lcu.cache["elo_saved"])
        except OSError:
            pass
    return sorted(out, key=lambda q: q["name"] != "Solo/Duo")


# ---- pedidos de amizade ----
REQUESTS = "/lol-chat/v2/friend-requests"


def read_requests():
    return [{"id": r["puuid"], "name": person(r) or "Alguém"} for r in timed(REQUESTS, 3) or []
            if r.get("direction") == "in" and r.get("puuid")]


# ---- avisos com o celular bloqueado (ntfy) ----
# Só sai daqui um texto fixo: nunca nome, mensagem, link ou token.
last_here = [0.0]   # última vez que a página estava aberta na tela do celular
pushed = {}         # tipo de aviso -> o que já foi avisado


def push(text):
    r = requests.post(NTFY_URL, timeout=8, json={
        "topic": CFG["ntfy_topic"], "title": "LoL", "message": text, "priority": 5})
    r.raise_for_status()


def push_later(text):
    def run():
        try:
            push(text)
        except requests.RequestException as e:
            print("[aviso] não consegui enviar:", type(e).__name__)
    threading.Thread(target=run, daemon=True).start()


def check_push(st):
    """Avisa uma vez por acontecimento. Com a página aberta na tela, espera: se o celular bloquear, avisa."""
    now = {}
    rc = st.get("readyCheck") or {}
    if st.get("phase") == "ReadyCheck" and rc.get("response") in (None, "None"):
        now["match"] = (1, "Partida encontrada, aceitando sozinho" if CFG["auto_accept"] else "Partida encontrada! Aceite no app")
    act = (st.get("champSelect") or {}).get("action") or {}
    if act.get("inProgress"):
        now["turn"] = ((act.get("id"), act.get("type")), "Sua vez de banir" if act.get("type") == "ban" else "Sua vez de escolher")
    unread = (st.get("dms") or {}).get("unread") or 0
    if unread:
        now["dm"] = (unread, "Você recebeu uma mensagem")
    here = time.time() - last_here[0] < 8
    for kind in list(pushed):
        if kind not in now:
            del pushed[kind]
    for kind, (key, text) in now.items():
        old = pushed.get(kind)
        if old == key:
            continue
        if kind == "dm" and (here or old is not None and key < old):
            pushed[kind] = key  # já viu na tela, ou leu uma parte
            continue
        if not CFG.get("ntfy_on"):
            pushed[kind] = key  # ligar depois não dispara aviso velho
        elif not here:
            pushed[kind] = key
            push_later(text)


def build_state():
    phase = lcu.get("/lol-gameflow/v1/gameflow-phase") or "None"
    st = {"connected": True, "phase": phase, "autoAccept": CFG["auto_accept"]}
    now_ms = int(time.time() * 1000)
    if phase in ("None", "Lobby"):
        st["queues"] = available_queues()
    lobby = {}

    if phase in ("Lobby", "Matchmaking", "ReadyCheck"):
        lobby = lcu.get("/lol-lobby/v2/lobby") or {}
        gc = lobby.get("gameConfig") or {}
        lm = lobby.get("localMember") or {}
        qid = gc.get("queueId")
        st["lobby"] = {
            "queueId": qid,
            "queueName": next((q["name"] for q in available_queues() if q["id"] == qid), None)
            or QUEUES.get(qid, f"Fila {qid}"),
            "showPositions": bool(gc.get("showPositionSelector")),
            "first": lm.get("firstPositionPreference") or "",
            "second": lm.get("secondPositionPreference") or "",
            "isLeader": lm.get("isLeader", True),
            "canInvite": lm.get("allowedInviteOthers", True),
            "invited": [i.get("toSummonerName") or friend_name(i.get("toSummonerId"), i.get("toPuuid")) or "?"
                        for i in lobby.get("invitations") or [] if i.get("state") == "Pending"],
            "members": [
                {"name": m.get("gameName") or m.get("summonerName") or "?", "leader": bool(m.get("isLeader")),
                 "id": m.get("summonerId") or 0, "me": bool(m.get("summonerId")) and m.get("summonerId") == lm.get("summonerId")}
                for m in lobby.get("members", [])
            ],
            "canKick": bool(lm.get("isLeader")) and lm.get("allowedKickOthers", True),
        }

    if phase in ("None", "Lobby", "Matchmaking"):
        st["penalties"] = read_penalties(lobby, phase)

    if phase in ("Matchmaking", "ReadyCheck"):
        s = lcu.get("/lol-matchmaking/v1/search") or {}
        rc = s.get("readyCheck") or {}
        st["search"] = {
            "startedAt": stable("queue", now_ms - int((s.get("timeInQueue") or 0) * 1000)),
            "estimated": s.get("estimatedQueueTime", 0),
        }
        st["readyCheck"] = {
            "state": rc.get("state"),
            "response": rc.get("playerResponse"),
            "endsAt": stable("ready", now_ms + int((READY_CHECK_SECONDS - (rc.get("timer") or 0)) * 1000)),
        }

    if phase in ("None", "Lobby", "Matchmaking", "PreEndOfGame", "EndOfGame"):
        st["invites"] = read_invites()
        st["requests"] = read_requests()
    if phase in ("None", "Lobby", "EndOfGame"):
        st["elo"] = read_elo()
    if phase in ("PreEndOfGame", "EndOfGame"):
        st["end"] = {"board": board_eog(timed(EOG, 3) or {}), "honor": read_ballot() if phase == "PreEndOfGame" else None}
    if phase == "InProgress":
        st["live"] = board_live()
    st["chat"] = build_chat(phase, lobby)
    st["dms"] = build_dms()

    if phase == "ChampSelect":
        st["champSelect"] = build_champ_select()
    else:
        for k in [k for k in list(lcu.cache) if k.startswith("cs_")]:
            lcu.cache.pop(k, None)

    return st


# --------------------------------------------------------------------------- #
# Leitor em segundo plano: mantém o estado pronto e avisa o celular na hora
# --------------------------------------------------------------------------- #
STATE = {"v": 0, "data": None, "json": None}
state_cond = threading.Condition()
poke_evt = threading.Event()
last_client = [0.0]


def poke():
    poke_evt.set()


def publish(st):
    s = json.dumps(st, sort_keys=True)
    with state_cond:
        if s != STATE["json"]:
            STATE.update(v=STATE["v"] + 1, data=st, json=s)
            state_cond.notify_all()


def prefetch_static():
    try:
        static_bundle()
    except Exception as e:  # noqa: BLE001
        print("[static] erro:", e)
    finally:
        lcu.cache.pop("_prefetching", None)


def poller():
    while True:
        delay = 2.0
        try:
            st = build_state()
            publish(st)
            # auto-accept
            rc = st.get("readyCheck") or {}
            if CFG["auto_accept"] and st["phase"] == "ReadyCheck" and rc.get("response") == "None":
                lcu.request("POST", "/lol-matchmaking/v1/ready-check/accept")
                print("[auto-accept] partida aceita")
                delay = 0.2
            check_push(st)
            # baixa campeões/runas em segundo plano assim que o cliente abre
            if "bundle" not in lcu.cache and "_prefetching" not in lcu.cache:
                lcu.cache["_prefetching"] = True
                threading.Thread(target=prefetch_static, daemon=True).start()
            active = time.time() - last_client[0] < 60
            delay = min(delay, 0.35 if active else 1.0)
        except NotConnected:
            publish({"connected": False, "autoAccept": CFG["auto_accept"]})
            delay = 3.0
        except Exception as e:  # nunca deixa a thread morrer
            print("[poller] erro:", e)
        poke_evt.wait(delay)
        poke_evt.clear()


# --------------------------------------------------------------------------- #
# Servidor web
# --------------------------------------------------------------------------- #
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)


def need_token(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        tok = request.headers.get("X-Token") or request.args.get("t")
        if tok != CFG["token"]:
            return jsonify(ok=False, error="token inválido"), 401
        last_client[0] = time.time()
        return fn(*a, **kw)
    return wrapper


@app.errorhandler(NotConnected)
def _not_connected(_):
    return jsonify(connected=False, ok=False, error="Cliente do LoL não encontrado"), 503


@app.after_request
def _after(resp):
    if request.method == "POST":
        poke()  # atualiza o estado logo depois de qualquer ação
    return resp


def result(r):
    if r.ok:
        return jsonify(ok=True)
    try:
        body_ = r.json()
        msg = body_.get("message") if isinstance(body_, dict) else str(body_)
    except ValueError:
        msg = r.text
    return jsonify(ok=False, error=msg or f"HTTP {r.status_code}"), 400


def fail(msg):
    return jsonify(ok=False, error=msg), 400


def body():
    return request.get_json(silent=True) or {}


def with_now(data):
    return {**(data or {}), "serverNow": int(time.time() * 1000)}


@app.get("/")
def index():
    return send_file(BASE / "web" / "index.html")


@app.get("/demo.js")
def demo_js():
    return send_file(BASE / "web" / "demo.js", mimetype="text/javascript")


@app.get("/demo.json")
def demo_json():
    return send_file(BASE / "web" / "demo.json")


@app.get("/img")
@need_token
def img():
    p = request.args.get("p", "")
    if not p.startswith("/lol-game-data/assets/") or ".." in p:
        abort(400)
    if p not in img_cache:
        r = lcu.request("GET", p)
        if not r.ok:
            abort(404)
        img_cache[p] = (r.content, r.headers.get("Content-Type", "image/png"))
    data, ctype = img_cache[p]
    return Response(data, mimetype=ctype, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/state")
@need_token
def api_state():
    data = STATE["data"]
    if data is None:
        try:
            data = build_state()
        except NotConnected:
            data = {"connected": False, "autoAccept": CFG["auto_accept"]}
    return jsonify(with_now(data))


@app.get("/api/events")
@need_token
def api_events():
    """Server-Sent Events: o celular recebe cada mudança na hora, sem ficar perguntando."""
    def gen():
        seen = -1
        while True:
            with state_cond:
                if STATE["v"] == seen or STATE["data"] is None:
                    state_cond.wait(15)
                payload = None
                if STATE["v"] != seen and STATE["data"] is not None:
                    seen = STATE["v"]
                    payload = STATE["data"]
            last_client[0] = time.time()
            if payload is None:
                yield "event: ping\ndata: 1\n\n"
            else:
                yield f"data: {json.dumps(with_now(payload))}\n\n"

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/static")
@need_token
def api_static():
    b = static_bundle()
    if not b:
        return fail("Cliente ainda carregando, tente de novo")
    return jsonify(b)


@app.post("/api/launch")
@need_token
def api_launch():
    exe = None
    try:
        data = json.loads(Path(RIOT_INSTALLS_JSON).read_text(encoding="utf-8"))
        exe = data.get("rc_default") or data.get("rc_live")
    except (OSError, ValueError):
        pass
    candidates = [exe] + RIOT_CLIENT_PATHS if exe else RIOT_CLIENT_PATHS
    for path in candidates:
        if path and Path(path).exists():
            subprocess.Popen([path, "--launch-product=league_of_legends", "--launch-patchline=live"])
            return jsonify(ok=True)
    return fail("Não achei o Riot Client. Ajuste RIOT_CLIENT_PATHS no lol_remote.py.")


@app.post("/api/autoaccept")
@need_token
def api_autoaccept():
    CFG["auto_accept"] = bool(body().get("enabled"))
    save_config(CFG)
    return jsonify(ok=True, enabled=CFG["auto_accept"])


# ---- avisos no celular ----
@app.get("/api/here")
@need_token
def api_here():
    last_here[0] = time.time()
    return jsonify(ok=True)


@app.get("/api/notify")
@need_token
def api_notify():
    return jsonify(ok=True, on=bool(CFG.get("ntfy_on")), topic=CFG.get("ntfy_topic") or "")


@app.post("/api/notify")
@need_token
def api_notify_set():
    on = body().get("on")
    if type(on) is not bool:
        return fail("Opção inválida")
    if on and not CFG.get("ntfy_topic"):
        CFG["ntfy_topic"] = "lol-" + secrets.token_urlsafe(16)  # o canal é público pra quem souber o nome
    CFG["ntfy_on"] = on
    save_config(CFG)
    return api_notify()


@app.post("/api/notify/test")
@need_token
def api_notify_test():
    if not CFG.get("ntfy_on"):
        return fail("Ligue os avisos primeiro")
    try:
        push("Teste: os avisos estão funcionando")
    except requests.RequestException:
        return fail("Não consegui falar com o ntfy. Confira a internet do PC.")
    return jsonify(ok=True)


# ---- grupo ----
@app.post("/api/member")
@need_token
def api_member():
    """Passa a liderança ou remove alguém do lobby. Só o líder pode."""
    b = body()
    sid, action = b.get("id"), b.get("action")
    if type(sid) is not int or action not in ("promote", "kick"):
        return fail("Pedido inválido")
    lobby = lcu.get("/lol-lobby/v2/lobby") or {}
    me = lobby.get("localMember") or {}
    if not me.get("isLeader"):
        return fail("Só o líder do grupo pode fazer isso")
    if sid == me.get("summonerId") or not any(m.get("summonerId") == sid for m in lobby.get("members", [])):
        return fail("Essa pessoa não está mais no grupo")
    return result(lcu.request("POST", f"/lol-lobby/v2/lobby/members/{sid}/{action}"))


@app.post("/api/request")
@need_token
def api_request():
    """Aceita ou recusa um pedido de amizade."""
    b = body()
    if not any(r.get("puuid") == b.get("id") and r.get("direction") == "in" for r in lcu.get(REQUESTS) or []):
        return fail("Esse pedido não existe mais")
    path = f"{REQUESTS}/{quote(str(b['id']), safe='')}"
    r = lcu.request("PUT", path, json={"direction": "both"}) if b.get("accept") else lcu.request("DELETE", path)
    forget(REQUESTS)
    forget(FRIENDS)
    return result(r)


# ---- lobby / fila ----
@app.post("/api/lobby")
@need_token
def api_lobby():
    q = int(body().get("queueId", 420))
    return result(lcu.request("POST", "/lol-lobby/v2/lobby", json={"queueId": q}))


@app.post("/api/lobby/leave")
@need_token
def api_lobby_leave():
    return result(lcu.request("DELETE", "/lol-lobby/v2/lobby"))


@app.post("/api/positions")
@need_token
def api_positions():
    b = body()
    first, second = b.get("first", "FILL"), b.get("second", "FILL")
    if first == "FILL":
        second = "UNSELECTED"
    return result(lcu.request(
        "PUT", "/lol-lobby/v2/lobby/members/localMember/position-preferences",
        json={"firstPreference": first, "secondPreference": second},
    ))


@app.post("/api/queue/start")
@need_token
def api_queue_start():
    r = lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
    if not r.ok and "GATEKEEPER" in r.text:
        return fail("O LoL bloqueou a fila por um tempo")
    return result(r)


@app.post("/api/queue/stop")
@need_token
def api_queue_stop():
    return result(lcu.request("DELETE", "/lol-lobby/v2/lobby/matchmaking/search"))


@app.post("/api/accept")
@need_token
def api_accept():
    return result(lcu.request("POST", "/lol-matchmaking/v1/ready-check/accept"))


@app.post("/api/decline")
@need_token
def api_decline():
    return result(lcu.request("POST", "/lol-matchmaking/v1/ready-check/decline"))


@app.post("/api/playagain")
@need_token
def api_playagain():
    return result(lcu.request("POST", "/lol-lobby/v2/play-again"))


@app.post("/api/reconnect")
@need_token
def api_reconnect():
    return result(lcu.request("POST", "/lol-gameflow/v1/reconnect"))


# ---- seleção de campeões ----
def action_done(action_id, tries=12, wait=0.15):
    """Espera o cliente mostrar a ação concluída. O HTTP responde 204 mesmo quando a Riot recusa."""
    for _ in range(tries):
        s = lcu.get("/lol-champ-select/v1/session")
        a = next((a for a in flat_actions(s) if a.get("id") == action_id), None) if s else None
        if a is None or a.get("completed"):  # sem a ação: a seleção já andou
            return True
        time.sleep(wait)
    return False


@app.post("/api/champ")
@need_token
def api_champ():
    b = body()
    cid = int(b.get("championId", 0))
    lock = bool(b.get("lock"))
    s = lcu.get("/lol-champ-select/v1/session")
    if not s:
        return fail("Não está na seleção de campeões")
    act = my_action(s)
    if not act:
        return fail("Nada pra escolher agora")
    if lock and not act.get("isInProgress"):
        return fail("Ainda não é a sua vez")
    path = f"/lol-champ-select/v1/session/actions/{act['id']}"
    if not lock:
        return result(lcu.request("PATCH", path, json={"championId": cid}))
    # campeão + completed num pedido só, como o cliente faz. O endpoint /complete manda
    # championId 0 pra Riot, que recusa sem avisar.
    r = lcu.request("PATCH", path, json={"championId": cid, "completed": True})
    if r.ok and not action_done(act["id"]):
        return fail("O LoL não confirmou. Tente de novo.")
    return result(r)


SWAP_NEEDS = {"request": "AVAILABLE", "cancel": "SENT", "accept": "RECEIVED", "decline": "RECEIVED"}


@app.post("/api/swap")
@need_token
def api_swap():
    """Pede, cancela, aceita ou recusa uma troca de rota, campeão ou ordem com um aliado."""
    b = body()
    kind, action, sid, cell = b.get("kind"), b.get("action"), b.get("id"), b.get("cell")
    if kind not in SWAPS or action not in SWAP_NEEDS or type(sid) is not int or type(cell) is not int:
        return fail("Troca inválida")
    field, url = SWAPS[kind]

    def state():
        s = lcu.get("/lol-champ-select/v1/session") or {}
        # os ids são reaproveitados depois de uma troca: confere id E aliado
        return next((x.get("state") for x in s.get(field) or [] if x.get("id") == sid and x.get("cellId") == cell), None)

    before = state()
    if before != SWAP_NEEDS[action]:
        return fail("Essa troca não está mais disponível")
    r = lcu.request("POST", f"/lol-champ-select/v1/session/{url}/{sid}/{action}")
    if not r.ok:
        return result(r)
    for _ in range(12):  # o 204 não garante nada: espera o estado mudar
        if state() != before:
            return jsonify(ok=True)
        time.sleep(0.15)
    return fail("O LoL não confirmou. Tente de novo.")


@app.post("/api/skin")
@need_token
def api_skin():
    sid = body().get("skinId")
    me = lcu.get("/lol-champ-select/v1/session/my-selection") or {}
    mine = my_skins(me.get("championId") or 0)
    if sid not in {x["id"] for k in mine for x in [k, *k["kids"]]}:
        return fail("Essa skin não está disponível agora")
    r = lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection", json={"selectedSkinId": sid})
    if not r.ok:
        return result(r)
    for _ in range(10):
        if (lcu.get("/lol-champ-select/v1/session/my-selection") or {}).get("selectedSkinId") == sid:
            return jsonify(ok=True)
        time.sleep(0.15)
    return fail("O LoL não confirmou a skin. Tente de novo.")


@app.get("/api/friends")
@need_token
def api_friends():
    """Amigos que estão com o LoL aberto agora."""
    lobby = lcu.get("/lol-lobby/v2/lobby") or {}
    inside = {m.get("summonerId") for m in lobby.get("members", [])}
    invited = {i.get("toSummonerId") for i in lobby.get("invitations") or [] if i.get("state") == "Pending"}
    out = []
    for f in lcu.get(FRIENDS) or []:
        sid = f.get("summonerId")
        if not sid or f.get("product") != "league_of_legends" or f.get("availability") in ("offline", "mobile"):
            continue
        out.append({"id": sid, "name": person(f), "away": f.get("availability") == "away",
                    "status": (f.get("lol") or {}).get("gameStatus") or "",
                    "in": sid in inside, "invited": sid in invited})
    return jsonify(friends=sorted(out, key=lambda f: (f["status"] not in ("", "outOfGame"), f["name"].lower())))


@app.post("/api/invite")
@need_token
def api_invite():
    sid = body().get("id")
    if not isinstance(sid, int) or not any(f.get("summonerId") == sid for f in lcu.get(FRIENDS) or []):
        return fail("Não achei esse amigo")
    return result(lcu.request("POST", "/lol-lobby/v2/lobby/invitations", json=[{"toSummonerId": sid}]))


@app.post("/api/invite/answer")
@need_token
def api_invite_answer():
    b = body()
    if not any(i.get("invitationId") == b.get("id") and i.get("state") == "Pending" for i in lcu.get(INVITES) or []):
        return fail("Esse convite não vale mais")
    verb = "accept" if b.get("accept") else "decline"
    r = lcu.request("POST", f"{INVITES}/{quote(str(b['id']), safe='')}/{verb}")
    forget(INVITES)
    return result(r)


@app.post("/api/chat")
@need_token
def api_chat():
    text = str(body().get("text") or "").strip()[:500]
    if not text:
        return fail("Escreva alguma coisa")
    room = chat_room(lcu.get("/lol-gameflow/v1/gameflow-phase"))
    if not room:
        return fail("O chat não está aberto agora")
    me = timed("/lol-chat/v1/me", 30) or {}
    r = lcu.request("POST", messages_path(room), json={
        "type": "chat", "body": text, "fromId": me.get("id"), "fromSummonerId": me.get("summonerId"),
        "isHistorical": False, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
    })
    forget(messages_path(room))
    if not r.ok:
        return fail("O LoL não deixou enviar. Se a conta está com o chat restrito, dá só pra ler.")
    return jsonify(ok=True)


@app.get("/api/dms")
@need_token
def api_dms():
    """Todos os amigos, nos mesmos grupos e na mesma ordem do cliente."""
    rooms = {c["id"]: c for c in dm_rooms()}
    out = []
    for fid, f in friends_by_id().items():
        room = rooms.get(fid) or {}
        last = room.get("lastMessage") or {}
        chat = last.get("type") in ("chat", "groupchat")
        out.append({
            "id": fid, "name": person(f) or "?", "on": f.get("availability") or "offline",
            "lol": f.get("product") == "league_of_legends", "status": (f.get("lol") or {}).get("gameStatus") or "",
            "unread": dm_unread(room) if room else 0, "last": (last.get("body") or "")[:80] if chat else "",
            "group": f.get("displayGroupId") or 0, "icon": f.get("icon") if (f.get("icon") or -1) >= 0 else 29,
        })
    order = {"chat": 0, "dnd": 0, "away": 1, "mobile": 2}
    out.sort(key=lambda f: (order.get(f["on"], 3), f["name"].lower()))
    groups = {g.get("id"): g for g in timed("/lol-chat/v1/friend-groups", 5) or []}
    for f in out:
        if f["group"] not in groups:
            f["group"] = 0
            groups.setdefault(0, {"id": 0, "name": "**Default"})
    return jsonify(friends=out, groups=[
        {"id": g["id"], "name": "Geral" if g.get("name") == "**Default" else g.get("name") or "Grupo"}
        for g in sorted(groups.values(), key=lambda g: -(g.get("priority") or 0))])


@app.get("/api/dm")
@need_token
def api_dm():
    """Mensagens com um amigo. Abrir aqui conta como lida no celular; no PC o aviso continua."""
    fid = request.args.get("id", "")
    if fid not in friends_by_id():
        return fail("Não achei esse amigo")
    room = next((c for c in dm_rooms() if c["id"] == fid), None)
    if not room:
        return jsonify(messages=[])
    me = (timed("/lol-chat/v1/me", 30) or {}).get("id")
    msgs = timed(messages_path(room), 0.7) or []
    if room.get("unreadMessageCount") and not room.get("isMuted"):
        dm_read[fid] = room["unreadMessageCount"]
        poke()
    return jsonify(messages=[
        {"id": m.get("id") or f"{m.get('timestamp')}-{i}", "text": m["body"], "me": m.get("fromId") == me,
         "at": m.get("timestamp") or ""}
        for i, m in enumerate(msgs) if m.get("type") in ("chat", "groupchat") and m.get("body")][-100:])


@app.post("/api/dm")
@need_token
def api_dm_send():
    b = body()
    fid, text = b.get("id"), str(b.get("text") or "").strip()[:500]
    if not text:
        return fail("Escreva alguma coisa")
    if not isinstance(fid, str) or fid not in friends_by_id():
        return fail("Não achei esse amigo")

    def is_open():
        return any(c.get("id") == fid for c in lcu.get(CONVERSATIONS) or [])

    if not is_open():  # primeira mensagem: abre a conversa antes, como o cliente faz
        r = lcu.request("POST", CONVERSATIONS, json={"id": fid, "type": "chat"})
        if not r.ok:
            return fail("O LoL não deixou abrir a conversa com essa pessoa")
        for _ in range(12):
            if is_open():
                break
            time.sleep(0.15)
        else:
            return fail("O LoL não abriu a conversa. Tente de novo.")
    path = messages_path({"id": fid})
    me = timed("/lol-chat/v1/me", 30) or {}
    r = lcu.request("POST", path, json={
        "type": "chat", "body": text, "fromId": me.get("id"), "fromSummonerId": me.get("summonerId"),
        "isHistorical": False, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
    })
    forget(path)
    forget(CONVERSATIONS)
    if not r.ok:
        return fail("O LoL não deixou enviar. Se a conta está com o chat restrito, dá só pra ler.")
    return jsonify(ok=True)


@app.post("/api/honor")
@need_token
def api_honor():
    forget(BALLOT)
    b = read_ballot()
    who = body().get("puuid")
    p = next((x for x in b["players"] if x["puuid"] == who), None) if b else None
    if not p:
        return fail("A votação de honra já fechou")
    if p["done"]:
        return fail("Você já honrou essa pessoa")
    if not b["left"]:
        return fail("Seus votos acabaram")
    r = lcu.request("POST", "/lol-honor/v1/honor", json={"recipientPuuid": who, "honorType": "HEART"})
    forget(BALLOT)
    if r.ok and b["left"] == 1:  # último voto: fecha a votação, como o cliente faz
        lcu.request("POST", "/lol-honor/v1/ballot")
    return result(r)


@app.get("/api/history")
@need_token
def api_history():
    d = timed("/lol-match-history/v1/products/lol/current-summoner/matches?begIndex=0&endIndex=9", 20) or {}
    games = [board_history(g) for g in (d.get("games") or {}).get("games") or []]
    return jsonify(games=sorted(games, key=lambda g: -g["at"])[:10])


@app.get("/api/game")
@need_token
def api_game():
    gid = request.args.get("id", "")
    if not gid.isdigit():
        return fail("Partida inválida")
    g = lcu.get(f"/lol-match-history/v1/games/{gid}")
    return jsonify(board_history(g)) if g else fail("O LoL não mandou os dados dessa partida")


@app.post("/api/debug")
@need_token
def api_debug():
    """Salva o que o cliente está mandando agora, pra diagnosticar modos novos."""
    paths = [
        "/lol-gameflow/v1/gameflow-phase",
        "/lol-gameflow/v1/session",
        "/lol-champ-select/v1/session",
        "/lol-champ-select/v1/pickable-champion-ids",
        "/lol-champ-select/v1/bannable-champion-ids",
        "/lol-champ-select/v1/current-champion",
        "/lol-champ-select/v1/session/my-selection",
        SKINS, EOG, BALLOT,
        "/lol-champ-select/v1/all-grid-champions",
    ]
    dump = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "state": STATE["data"]}
    for p in paths:
        try:
            r = lcu.request("GET", p)
            try:
                dump[p] = {"status": r.status_code, "body": r.json()}
            except ValueError:
                dump[p] = {"status": r.status_code, "body": r.text[:2000]}
        except NotConnected:
            dump[p] = "não conectado"
    grid = (dump.get("/lol-champ-select/v1/all-grid-champions") or {}).get("body")
    if isinstance(grid, list):  # lista grande: guarda só quem não está bloqueado
        dump["/lol-champ-select/v1/all-grid-champions"]["body"] = [
            g for g in grid if isinstance(g, dict) and not g.get("disabled")
        ][:60]
    out = BASE / "lol_remote_debug.json"
    out.write_text(json.dumps(dump, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[debug] diagnóstico salvo em {out}")
    return jsonify(ok=True, path=str(out))


@app.post("/api/bench")
@need_token
def api_bench():
    cid = int(body().get("championId", 0))
    return result(lcu.request("POST", f"/lol-champ-select/v1/session/bench/swap/{cid}"))


@app.post("/api/reroll")
@need_token
def api_reroll():
    return result(lcu.request("POST", "/lol-champ-select/v1/session/my-selection/reroll"))


@app.post("/api/spells")
@need_token
def api_set_spells():
    b = body()
    return result(lcu.request(
        "PATCH", "/lol-champ-select/v1/session/my-selection",
        json={"spell1Id": int(b["spell1Id"]), "spell2Id": int(b["spell2Id"])},
    ))


# ---- pool (seus mains), guardada em lol_remote_pool.json ----
pool_lock = threading.Lock()


def load_pool():
    """IDs dos campeões da pool, na ordem em que foram adicionados. ValueError se o arquivo estiver estragado."""
    try:
        data = json.loads(POOL_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    ids = data.get("champions") if isinstance(data, dict) else None
    if not isinstance(ids, list) or not all(type(x) is int for x in ids):
        raise ValueError("formato inválido")
    return ids


def save_pool(ids):
    tmp = POOL_FILE.with_suffix(".tmp")  # grava ao lado e troca: nunca deixa o arquivo pela metade
    tmp.write_text(json.dumps({"champions": ids}, indent=2), encoding="utf-8")
    os.replace(tmp, POOL_FILE)


@app.get("/api/pool")
@need_token
def api_pool():
    try:
        return jsonify(ok=True, champions=load_pool())
    except (OSError, ValueError):
        return fail(f"Não consegui ler {POOL_FILE.name}")


@app.post("/api/pool")
@need_token
def api_pool_set():
    b = body()
    cid, add = b.get("championId"), b.get("add")
    if type(cid) is not int or cid <= 0 or type(add) is not bool:
        return fail("Campeão inválido")
    with pool_lock:
        try:
            ids = [x for x in load_pool() if x != cid or add]
            if add and cid not in ids:
                ids.append(cid)
            save_pool(ids)
        except (OSError, ValueError):
            return fail(f"Não consegui gravar {POOL_FILE.name}")
    return jsonify(ok=True, champions=ids)


# ---- plano de bans e picks por rota, guardado em lol_remote_plan.json ----
PLAN_LANES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
PLAN_MAX = 6


def load_plan():
    try:
        data = json.loads(PLAN_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("formato inválido")
    plan = {}
    for lane in PLAN_LANES:
        row = data.get(lane) or {}
        plan[lane] = {k: [x for x in row.get(k) or [] if type(x) is int][:PLAN_MAX] for k in ("ban", "pick")}
    return plan


@app.get("/api/plan")
@need_token
def api_plan():
    try:
        return jsonify(ok=True, plan=load_plan())
    except (OSError, ValueError, AttributeError, TypeError):
        return fail(f"Não consegui ler {PLAN_FILE.name}")


@app.post("/api/plan")
@need_token
def api_plan_set():
    b = body()
    lane, kind, cid, add = b.get("lane"), b.get("kind"), b.get("championId"), b.get("add")
    if lane not in PLAN_LANES or kind not in ("ban", "pick") or type(cid) is not int or cid <= 0 or type(add) is not bool:
        return fail("Campeão inválido")
    with pool_lock:
        try:
            plan = load_plan()
            ids = [x for x in plan[lane][kind] if x != cid]
            if add:
                if len(ids) >= PLAN_MAX:
                    return fail(f"Cabem até {PLAN_MAX} campeões. Tire um antes.")
                ids.append(cid)
            plan[lane][kind] = ids
            save_json(PLAN_FILE, plan)
        except (OSError, ValueError, AttributeError, TypeError):
            return fail(f"Não consegui gravar {PLAN_FILE.name}")
    return jsonify(ok=True, plan=plan)


# ---- runas ----
@app.get("/api/runes")
@need_token
def api_runes():
    pages = lcu.get("/lol-perks/v1/pages") or []
    return jsonify([
        {
            "id": p["id"], "name": p.get("name", "?"), "current": bool(p.get("current")),
            "editable": bool(p.get("isEditable")),
            "primaryStyleId": p.get("primaryStyleId") or 0, "subStyleId": p.get("subStyleId") or 0,
            "selectedPerkIds": p.get("selectedPerkIds") or [],
        }
        for p in pages if not p.get("isTemporary")
    ])


@app.post("/api/runes/select")
@need_token
def api_runes_select():
    pid = int(body().get("id", 0))
    return result(lcu.request("PUT", "/lol-perks/v1/currentpage", json=pid))


def clean_page(b, default_name):
    ids = [int(x) for x in b.get("selectedPerkIds") or []]
    if len(ids) != 9 or not all(ids):
        raise ValueError("Página incompleta: escolha todas as runas e fragmentos")
    return {
        "name": (str(b.get("name") or "").strip() or default_name)[:25],
        "primaryStyleId": int(b["primaryStyleId"]),
        "subStyleId": int(b["subStyleId"]),
        "selectedPerkIds": ids,
        "current": True,
    }


def overwrite_page(old, page):
    r = lcu.request("PUT", f"/lol-perks/v1/pages/{old['id']}", json={**old, **page})
    if r.ok:
        lcu.request("PUT", "/lol-perks/v1/currentpage", json=old["id"])
    return r


def save_page(page, page_id=None, prefer_overwrite=False):
    """Salva numa página editável existente, ou cria uma nova; sem espaço,
    reaproveita a página 'LoL Remote' — nunca apaga páginas suas."""
    pages = lcu.get("/lol-perks/v1/pages") or []
    if page_id:
        old = next((p for p in pages if p["id"] == page_id and p.get("isEditable")), None)
        if old:
            return result(overwrite_page(old, page))
    remote = next((p for p in pages if p.get("isEditable")
                   and str(p.get("name", "")).startswith(REMOTE_PREFIX)), None)
    if prefer_overwrite and remote:
        return result(overwrite_page(remote, page))
    r = lcu.request("POST", "/lol-perks/v1/pages", json=page)
    if r.ok:
        return jsonify(ok=True)
    if remote:
        return result(overwrite_page(remote, page))
    return fail("Sem espaço pra uma nova página de runas. Escolha uma página sua pra editar, "
                f"ou renomeie uma no cliente pra começar com '{REMOTE_PREFIX}'.")


@app.post("/api/runes/save")
@need_token
def api_runes_save():
    b = body()
    try:
        page = clean_page(b, REMOTE_PREFIX)
    except (ValueError, KeyError, TypeError) as e:
        return fail(str(e))
    return save_page(page, page_id=b.get("id"))


def recommended():
    """Páginas de runas que o próprio cliente recomenda pro campeão e rota atuais."""
    cs = build_champ_select()
    if not cs or not cs["me"]["championId"]:
        return None, "Escolha um campeão primeiro"
    cid = cs["me"]["championId"]
    pos = cs["me"]["position"] or "NONE"
    rec = None
    for p in dict.fromkeys([pos, pos.lower(), "NONE"]):
        rec = lcu.get(f"/lol-perks/v1/recommended-pages/champion/{cid}/position/{p}/map/{cs['mapId']}")
        if rec:
            break
    if not rec:
        return None, "O cliente não devolveu runas recomendadas pra esse campeão"
    name = f"{REMOTE_PREFIX} · {lcu.champions().get(cid, {}).get('name', '')}"[:25]
    return [{
        "name": name,
        "primaryStyleId": page["primaryPerkStyleId"],
        "subStyleId": page["secondaryPerkStyleId"],
        "selectedPerkIds": [x["id"] for x in page.get("perks", [])][:9],
    } for page in rec], None


@app.get("/api/runes/recommended")
@need_token
def api_runes_recommended_get():
    pages, err = recommended()
    return fail(err) if err else jsonify(ok=True, page=pages[0], pages=pages)


@app.post("/api/runes/recommended")
@need_token
def api_runes_recommended():
    """Aplica a página recomendada escolhida no celular (sem corpo: a primeira)."""
    rec = body()
    if not rec.get("selectedPerkIds"):
        pages, err = recommended()
        if err:
            return fail(err)
        rec = pages[0]
    try:
        page = clean_page(rec, REMOTE_PREFIX)
    except (ValueError, KeyError, TypeError) as e:
        return fail(str(e))
    return save_page(page, prefer_overwrite=True)


# --------------------------------------------------------------------------- #
def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    url = f"http://{lan_ip()}:{PORT}/?t={CFG['token']}"
    print("=" * 60)
    print(" LoL Remote rodando!")
    print(f" Abra no celular (mesmo Wi-Fi): {url}")
    print("=" * 60)
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
    except ImportError:
        print(" (instale 'qrcode' pra ver um QR code aqui)")
    print(" Status do LoL:", "conectado" if lcu.connect() else "cliente fechado (tudo bem, abre depois)")
    threading.Thread(target=poller, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, threaded=True)


if __name__ == "__main__":
    main()
