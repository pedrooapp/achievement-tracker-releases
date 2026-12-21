"""Atualiza o feed de avisos (unobtainable_warnings.json) a partir de comandos num canal do Discord.

Roda no GitHub Actions do repositório PÚBLICO de releases (.github/workflows/discord-warnings-sync.yml),
disparado pelo Worker logo depois de cada comando de barra (e por agendamento, como reserva):
  1. lê as mensagens novas do canal de administração (bot com permissão de leitura);
  2. aceita só mensagens de administradores (IDs de usuário e/ou cargo);
  3. aplica os comandos no feed e reage com ✅ (ou ❌ + resposta explicando o erro);
  4. grava o feed e o estado (última mensagem lida); o workflow faz commit no repositório público.

Modelo do feed (version 3), por jogo (appid) e por conquista (apiname):
  - obtainability da conquista: unobtainable | possibly_obtainable | broken_but_obtainable
    (o app marca o jogo como "conquistas quebradas" sozinho e notifica quem ainda não tem a conquista);
  - all_achievements: obtenção/tags/nota que valem para TODAS as conquistas do jogo (alvo `all`);
  - shutdown_info do jogo com data: antes = aviso de desligamento; na data = desligado. As
    conquistas que quebram seguem achievement_scope: none | specific (target_achievements) | all.
    Notifica quem não tem 100%;
  - tags da conquista (mp_required, dlc_required, unavailable, developer_required, date_sensitive
    ou qualquer outra; `shutdown` não é tag): só informativas, nunca notificam.

Alvos de conquista: um apiname, vários separados por `;` (ACH_1;ACH_2) ou `all`.

Comandos (uma por mensagem; linhas "en:" / "pt:" opcionais logo abaixo):

  !ach <appid> <ACH|ACH_1;ACH_2|all> [obtenção|none] [tags=a,b] [add=a,b] [del=a,b]
  en: nota em inglês
  pt: nota em português

  !shutdown <appid> <AAAA-MM-DD|now|remove> [scope=texto] [achievements=none|all|ACH_1;ACH_2]
  en: resumo do shutdown / pt: resumo do shutdown

  !removeshutdown <appid>      tira o shutdown do jogo
  !game <appid> [obtainability=…] + en:/pt:      SÓ COMPATIBILIDADE (fora da ajuda e sem comando
                                                  de barra): use `!ach <appid> all <obtenção>`;
                                                  o resumo do jogo o app escreve sozinho
  !remove <appid>              remove o jogo inteiro
  !remove <appid> <ACH|ACH_1;ACH_2|all>   remove só essas conquistas (all = a marcação de todas)
  !show <appid>                responde com o que está publicado para o jogo
  !tag add <chave>             nome de uma tag (linhas en:/pt:); tags novas também são criadas
                               sozinhas ao serem usadas em !ach
  !tag remove <chave>          apaga o nome de uma tag (só se nenhuma conquista usar)
  !tags                        lista as tags
  !set create <id> tag=franchise|developer|others apps=400,620 name_en=… [name_pt=…] [name_es=…]
       [desc_en=…] [desc_pt=…] [desc_es=…] [color=sky] [order=N]     cria um Set Oficial
  !set edit <id> [os mesmos campos]   muda só o que vier (apps= troca a lista inteira)
  !set addgames <id> apps=…  ·  !set removegames <id> apps=…  ·  !set delete <id>
  !set list  ·  !set show <id>
  !badge create name_en=… [name_pt=…] [name_es=…] [desc_en=…] [desc_pt=…] [desc_es=…] [order=N]
       image_url=<anexo do Discord>   cria uma badge do Perfil (o bot numera em ordem de criação;
                                      a imagem é baixada, validada e gravada em badges/)
  !badge edit <id> [os mesmos campos]  ·  !badge give <id> steam_id=7656119…  ·  !badge remove <id> steam_id=…
  !badge delete <id>  ·  !badge list  ·  !badge show <id>
  !help                        lista os comandos

Comandos antigos continuam aceitos (ex.: `!ach <appid> <API> unobtainable_100|partial_broken|
<tag>`, `!ach … shutdown=yes`, `!game <appid> servers_shutdown shutdown=AAAA-MM-DD`). O feed também
guarda os campos dos formatos anteriores (v2: `shutdown`, `obtainability` do jogo; v1: `status`,
`type`, `shutdown_info.is_shutdown/shutdown_date/scope`) para versões antigas do app.

Comandos de barra (/ach, /shutdown, /game…) são respondidos na hora por um Cloudflare Worker,
que posta a confirmação no canal num bloco ```text com o comando equivalente; este script
aplica esse bloco como se fosse um comando de texto (autor = quem usou o comando de barra).
Toda mudança num jogo sobe a `revision` dele.

Sem dependências externas (só a biblioteca padrão do Python 3.10+).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

FEED_VERSION = 3
OBTAINABILITY = ("unobtainable", "possibly_obtainable", "broken_but_obtainable")
BUILTIN_TAGS = ("mp_required", "dlc_required", "unavailable", "developer_required", "date_sensitive")
# Tipos do formato antigo.
LEGACY_OBTAINABILITY = {"unobtainable_100": "unobtainable", "partial_broken": "broken_but_obtainable"}
TAG_KEY = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
# Nome de conquista: pode ter espaços internos; sem `;` (separador), `|`, `"` ou `=`.
API_NAME = re.compile(r'^[^;|"=]{1,100}$')
API = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://github.com/pedrooapp/achievement-tracker-releases, 1.0)"
MAX_REPLY = 1900
# SteamID64 de conta individual: 17 dígitos começando por 7656119.
STEAM_ID64 = re.compile(r"^7656119\d{10}$")
# Contas que veem o modo de marcação de conquistas no app (feed `allowed_flaggers`).
FLAGGER_ADD = ("allowflagger", "addflagger")
FLAGGER_REMOVE = ("removeflagger", "delflagger")
FLAGGER_LIST = ("listflaggers", "flaggers")
# Sets Oficiais (feed `official_sets`): tag, cor e número (vira `official:<n>` no app). O bot
# numera os Sets em ordem de criação.
SET_TAGS = ("franchise", "developer", "others")
SET_COLORS = ("emerald", "amber", "violet", "sky", "rose", "orange")
SET_ID = re.compile(r"^[1-9][0-9]{0,5}$")
SET_ACTIONS = ("create", "edit", "addgames", "removegames", "refresh", "delete", "list", "show")
STORE_APPDETAILS_API = "https://store.steampowered.com/api/appdetails"
SET_TEXT_KEYS = ("name_en", "name_pt", "name_es", "desc_en", "desc_pt", "desc_es")
MAX_SET_GAMES = 300
# Badges do Perfil (feed `badges`): criadas e atribuídas só por admins. A imagem vem como anexo do
# Discord, é validada e gravada em badges/<arquivo> (o app a lê de raw.githubusercontent.com).
BADGE_ACTIONS = ("create", "edit", "give", "remove", "delete", "list", "show")
BADGE_TEXT_KEYS = ("name_en", "name_pt", "name_es", "desc_en", "desc_pt", "desc_es")
BADGE_MAX_IMAGE_BYTES = 256 * 1024
BADGE_IMAGE_HOSTS = ("cdn.discordapp.com", "media.discordapp.net")
BADGE_FILE = re.compile(r"^[A-Za-z0-9_-]+\.(png|webp|jpg|gif)$")
# Os Sets Oficiais que o app trazia embutidos: entram no feed no primeiro !set, para não sumirem.
BUILTIN_SETS = {
    "1": {
        "tag": "developer", "color": "orange", "order": 1, "app_ids": [400, 620, 220, 550],
        "name_en": "Valve Classics", "name_pt": "Clássicos da Valve", "name_es": "Clásicos de Valve",
        "description_en": "Portals, zombies and physics: the foundation of a lot that came after.",
        "description_pt": "Portais, zumbis e física: a base de muita coisa que veio depois.",
        "description_es": "Portales, zombis y física: la base de mucho de lo que vino después.",
    },
    "2": {
        "tag": "others", "color": "violet", "order": 2, "app_ids": [367520, 1057090, 774361, 588650],
        "name_en": "Essential Metroidvanias", "name_pt": "Metroidvanias Essenciais", "name_es": "Metroidvanias esenciales",
        "description_en": "Interconnected maps, abilities that open paths and memorable bosses.",
        "description_pt": "Mapas interligados, habilidades que abrem caminhos e chefes memoráveis.",
        "description_es": "Mapas interconectados, habilidades que abren caminos y jefes memorables.",
    },
    "3": {
        "tag": "others", "color": "rose", "order": 3, "app_ids": [1145360, 646570, 632360, 311690],
        "name_en": "Roguelike Royalty", "name_pt": "Roguelikes de Respeito", "name_es": "La realeza roguelike",
        "description_en": "Every run is different; the achievements demand mastering the system.",
        "description_pt": "Cada tentativa é diferente; as conquistas exigem dominar o sistema.",
        "description_es": "Cada partida es distinta; los logros exigen dominar el sistema.",
    },
    "4": {
        "tag": "others", "color": "sky", "order": 4, "app_ids": [504230, 268910, 40800],
        "name_en": "Precision Platformers", "name_pt": "Plataforma de Precisão", "name_es": "Plataformas de precisión",
        "description_en": "For those who enjoy dying a thousand times until they nail it.",
        "description_pt": "Para quem gosta de morrer mil vezes até acertar.",
        "description_es": "Para quienes disfrutan morir mil veces hasta clavarlo.",
    },
    "5": {
        "tag": "others", "color": "emerald", "order": 5, "app_ids": [413150, 1135690, 1055540],
        "name_en": "Cozy Completionist", "name_pt": "Aconchegantes", "name_es": "Completista relajado",
        "description_en": "Relaxed achievements to finish at your own pace.",
        "description_pt": "Conquistas tranquilas para fechar no seu ritmo.",
        "description_es": "Logros tranquilos para terminar a tu ritmo.",
    },
}

HELP = """**Achievement Helper — warnings commands**
Targets: one API name, several with `;` (`ACH_1;ACH_2`) or `all`.
`!ach <appid> <targets> [unobtainable|possibly_obtainable|broken_but_obtainable|none] [tags=a,b] [add=a,b] [del=a,b]` + lines `en: …` / `pt: …` (note)
`!clearwarning <appid> <targets>` (or `apiname=…`): clears the obtainability (= `none`; tags and note stay)
`!cleartags <appid> <targets>` (or `apiname=…`): removes every tag from those achievements, with their date / DLC (obtainability and note stay)
`!ach <appid> <targets> date=YYYY-MM-DD [frequency=once|yearly]`: date_sensitive — the day it can be unlocked, once or every year (adds the tag; `date=none` removes the date)
`!ach <appid> <targets> dlc_app_id=<DLC AppID>`: dlc_required — which DLC the achievements need; the name comes from Steam, which must list it as a DLC of this game (adds the tag; `dlc_app_id=none` removes it)
`!ach <appid> <targets> group="Ice Level" [group_type=base|dlc|update] [group_order=N]`: puts the achievements in a named block of the list in the app (like SteamHunters' Base Game / DLC / Title Update sections; `group=none` sends them back to the base game; it never counts as a warning)
`!shutdown <appid> <YYYY-MM-DD|now|remove> [scope=text] [achievements=none|all|ACH_1;ACH_2]` + lines `en:` / `pt:` (shutdown summary)
`!removeshutdown <appid>`
`!depot download_depot <appid> <depot> <manifest> <targets> [label="…"]`: adds achievements to a depot (a game can have several) · `!depot <appid> <depot> unlink <targets>` · `!depot <appid> <depot> remove`
`!remove <appid>` · `!remove <appid> <targets>` · `!show <appid>` · `!help`
`!tag add <key>` + lines `en: Name` / `pt: Nome` · `!tag remove <key>` · `!tags`
`!allowflagger <SteamID64>` · `!removeflagger <SteamID64>` · `!listflaggers`: Steam accounts that see the achievement flagging mode in the app (it only builds commands; publishing still needs this channel)
`!badge create name_en=… [name_pt=…] [name_es=…] [desc_en=…] [desc_pt=…] [desc_es=…] [order=N] image_url=<Discord attachment>` (the bot numbers badges in creation order; images: png/webp/jpg/gif, up to 256 KB) · `!badge edit <n> …` · `!badge give|remove <n> steam_id=<SteamID64>` · `!badge delete <n>` · `!badge list` · `!badge show <n>`: Profile badges, created and given only by admins
`!set create tag=franchise|developer|others apps=400,620 name_en=… [name_pt=…] [name_es=…] [desc_en=…] [desc_pt=…] [desc_es=…] [cover=<AppID>] [color=sky] [order=N]` (the bot numbers Sets in creation order) · `!set edit <n> …` (only what you pass; `apps=` replaces the list; `cover=none` = random cover) · `!set addgames|removegames <n> apps=…` · `!set refresh <n>` (re-reads game names and achievement counts from Steam) · `!set delete <n>` · `!set list` · `!set show <n>`: Official Sets in the app
Obtainability notifies players who don't have the achievement · clearing it (`none`, `!clearwarning`, `!remove`, `!removeshutdown`) tells them they can unlock it now · a `date=` day notifies players who don't have the achievement when it arrives · shutdown notifies players below 100% · tags never notify.
Tags: """ + ", ".join(BUILTIN_TAGS) + " + any new key (`!tags`)"


class CommandError(Exception):
    """Erro para mostrar ao admin no Discord."""


@dataclass
class Command:
    name: str
    args: list[str]
    options: dict[str, str] = field(default_factory=dict)
    en: str = ""
    pt: str = ""


# ---------------------------------------------------------------- leitura do comando


# Parâmetros nomeados que o parser reconhece. O valor vai até o próximo parâmetro conhecido, um
# "|" ou o fim da linha — então listas de conquistas podem ter espaços DENTRO de cada nome
# (`apiname=Pedro Approbato;Outra Conquista`).
LIST_KEYS = ("apiname", "target", "shutdown_ach", "achievements")
KNOWN_KEYS = LIST_KEYS + (
    "obtainability", "tags", "add", "del", "remove", "date", "frequency", "dlc_app_id", "dlc_name", "scope", "shutdown", "en", "pt", "breaks100",
    # grupos/quebras da lista de conquistas
    "group", "group_name", "group_type", "group_order",
    # !set
    "tag", "apps", "cover", "color", "order", *SET_TEXT_KEYS,
    # !badge
    "image_url", "steam_id",
    # !depot
    "label", "branch", "manifest",
)
_KEY_RE = re.compile(r"(?:^|(?<=\s))(" + "|".join(KNOWN_KEYS) + r")=", re.I)
# Nomes alternativos dos comandos.
ALIASES = {"setwarning": "ach", "setshutdown": "shutdown"}
# Comandos que marcam conquistas como corrigidas (limpa a obtenção; o app avisa "FIXED").
FIX_COMMANDS = ("clearwarning", "fix", "fixed")
# Comandos que tiram TODAS as tags das conquistas (e a data/DLC que dependiam delas).
CLEAR_TAGS_COMMANDS = ("cleartags", "clear_tags", "notags")


def _split_unquoted(text: str, sep: str) -> list[str]:
    """Divide por `sep`, ignorando o que estiver entre aspas."""
    parts, buf, quoted = [], [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if ch == sep and not quoted:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        v = v[1:-1]
    if len(v) >= 2 and v[0] == "[" and v[-1] == "]":  # tags=[mp_required, dlc_required]
        v = v[1:-1]
    return v.strip()


def _named_options(text: str) -> tuple[str, dict[str, str]]:
    """Texto antes do 1º parâmetro conhecido (posicionais) + {parâmetro: valor}.

    `chave=` dentro de aspas faz parte do valor (`desc_en="a en=b"`)."""
    quoted, inside = False, []
    for ch in text:
        inside.append(quoted)
        if ch == '"':
            quoted = not quoted
    matches = [m for m in _KEY_RE.finditer(text) if not inside[m.start()]]
    options: dict[str, str] = {}
    for n, m in enumerate(matches):
        end = matches[n + 1].start() if n + 1 < len(matches) else len(text)
        options[m.group(1).lower()] = _unquote(text[m.end():end])
    return (text[: matches[0].start()] if matches else text), options


def parse_command(content: str) -> Command | None:
    """Mensagem → comando. `None` se não for um comando (conversa normal no canal).

    Formatos aceitos (podem ser misturados):
      !ach 219150 ACH_1;ACH_2 unobtainable add=mp_required          (posicional, nomes sem espaço)
      !ach 219150 apiname=Pedro Approbato ; Outra Conquista obtainability=unobtainable tags=[mp_required]
      !setshutdown 219150 date=2026-12-31 shutdown_ach=Pedro Approbato;Outra Conquista | en="…" | pt="…"
    Linhas `en:` / `pt:` logo abaixo também valem.
    """
    lines = [ln.strip() for ln in content.strip().splitlines()]
    if not lines or not lines[0].startswith("!"):
        return None
    segments = _split_unquoted(lines[0][1:], "|")
    head = segments[0].strip()
    if not head:
        return None
    name_part = head.split(None, 1)
    name = ALIASES.get(name_part[0].lower(), name_part[0].lower())
    rest = name_part[1] if len(name_part) > 1 else ""
    positional, options = _named_options(rest)
    if name in FIX_COMMANDS:
        # !clearwarning <appid> apiname=ACH_1;ACH_2 = !ach <appid> <alvos> obtainability=fixed
        name = "ach"
        options["obtainability"] = "fixed"
    elif name in CLEAR_TAGS_COMMANDS:
        # !cleartags <appid> apiname=ACH_1;ACH_2 = !ach <appid> <alvos> tags= (lista vazia)
        name = "ach"
        options["tags"] = ""
    for seg in segments[1:]:  # | en="…" | pt="…"
        options.update(_named_options(" " + seg.strip())[1])

    # Posicionais: "A ; B" vira "A;B"; key=value desconhecido continua valendo como opção.
    args: list[str] = []
    for token in re.sub(r"\s*;\s*", ";", positional).split():
        if "=" in token and not token.startswith("="):
            k, v = token.split("=", 1)
            options.setdefault(k.lower(), _unquote(v))
        else:
            args.append(token)

    # Nomes alternativos dos parâmetros → forma interna.
    target = options.pop("apiname", None) or options.pop("target", None)
    if "shutdown_ach" in options:
        options["achievements"] = options.pop("shutdown_ach")
    if name in ("ach", "remove") and target is not None and args:
        args.insert(1, target)  # !ach <appid> <alvos> [obtenção]
    if name == "depot" and args and args[0].lower() == "download_depot":
        # Linha do console da Steam colada inteira: `download_depot <appid> <depot> [manifest]`.
        args = args[1:]
        if len(args) >= 3 and args[2].isdigit():
            options.setdefault("manifest", args.pop(2))
    if name == "depot" and target is not None and len(args) >= 2:
        args.insert(2, target)  # !depot <appid> <depot_id> <alvos>
    if name == "shutdown" and len(args) == 1 and options.get("date"):
        args.append(options.pop("date"))

    cmd = Command(name=name, args=args, options=options)
    cmd.en = options.pop("en", "")
    cmd.pt = options.pop("pt", "")
    for ln in lines[1:]:
        low = ln.lower()
        if low.startswith("en:"):
            cmd.en = ln[3:].strip()
        elif low.startswith("pt:"):
            cmd.pt = ln[3:].strip()
    return cmd


def _app_id(text: str) -> str:
    if not text.isdigit() or int(text) <= 0:
        raise CommandError(f"`{text}` is not a Steam AppID (numbers only).")
    return str(int(text))


def _yes(text: str) -> bool:
    if text.lower() in ("yes", "y", "true", "1", "sim", "s"):
        return True
    if text.lower() in ("no", "n", "false", "0", "nao", "não"):
        return False
    raise CommandError(f"`{text}` should be yes or no.")


def _steam_id64(args: list[str]) -> str:
    if len(args) != 1:
        raise CommandError("Usage: `!allowflagger <SteamID64>` (17 digits, e.g. 76561198000000000)")
    sid = args[0].strip()
    if not STEAM_ID64.match(sid):
        raise CommandError(f"`{sid}` is not a SteamID64 (17 digits starting with 7656119).")
    return sid


def _date(text: str) -> str:
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as e:
        raise CommandError(f"`{text}` is not a date in YYYY-MM-DD format.") from e


def split_targets(text: str) -> list[str]:
    """`" Pedro Approbato ; ACH_2 ; Pedro Approbato "` → `["Pedro Approbato", "ACH_2"]`.

    Separa SÓ por `;` e apara só as pontas de cada nome (espaços internos ficam)."""
    out: list[str] = []
    for part in (text or "").split(";"):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _targets(text: str, allow_none: bool = False) -> str | list[str]:
    """Alvo de conquistas: `"all"`, `"none"` (se permitido) ou a lista de apinames."""
    low = (text or "").strip().lower()
    if low == "all":
        return "all"
    if allow_none and low in ("none", ""):
        return "none"
    names = split_targets(text)
    if not names:
        raise CommandError("Give at least one achievement API name (several with `;`, e.g. `ACH_1;ACH_2`) or `all`.")
    for name in names:
        if not API_NAME.match(name):
            raise CommandError(f"`{name}` is not a valid API name (it can't contain `;`, `|`, `\"` or `=`).")
    return names


def _obtainability(text: str) -> str | None:
    """`none` → None; valor antigo é traduzido; senão tem de ser uma das 3 categorias."""
    low = text.lower()
    if low in ("none", "clear", "-", "fixed"):
        return None
    low = LEGACY_OBTAINABILITY.get(low, low)
    if low not in OBTAINABILITY:
        raise CommandError(f"Unknown obtainability `{text}`. Use one of: {', '.join(OBTAINABILITY)}, `fixed` or `none`.")
    return low


def _tag_key(text: str) -> str:
    key = text.strip().lower().replace("-", "_").replace(" ", "_")
    if key in OBTAINABILITY or key in LEGACY_OBTAINABILITY or key in ("servers_shutdown", "shutdown", "shut_down"):
        raise CommandError(f"`{key}` is not a tag. Use obtainability (`unobtainable`…) or `!shutdown` instead.")
    if not TAG_KEY.match(key):
        raise CommandError(f"Tag `{text}`: use lowercase letters, numbers and `_` (2–32 chars), starting with a letter. Ex.: `mp_required`.")
    return key


def _tag_list(text: str) -> list[str]:
    out: list[str] = []
    for part in text.split(","):
        if part.strip():
            key = _tag_key(part)
            if key not in out:
                out.append(key)
    return out


def _uses_tag(feed: dict, key: str) -> list[str]:
    used = []
    for app_id, game in feed.get("games", {}).items():
        marks = list(game.get("achievements", {}).values()) + [game.get("all_achievements") or {}]
        if any(key in a.get("tags", []) for a in marks):
            used.append(app_id)
    return used


def _ensure_tag(feed: dict, key: str) -> None:
    """Tag nova usada numa conquista: cria o nome a partir da chave (dá para mudar com !tag add)."""
    if key in BUILTIN_TAGS:
        return
    tag = feed.setdefault("tags", {}).setdefault(key, {})
    tag.setdefault("label_en", key.replace("_", " ").capitalize())
    tag.setdefault("label_pt", "")
    tag["breaks_100"] = False


# ---------------------------------------------------------------- modelo novo ↔ formatos antigos


def _touch(game: dict) -> None:
    game["revision"] = int(game.get("revision", 0)) + 1


def migrate(feed: dict) -> bool:
    """Feed v1/v2 → v3. Devolve True se mudou. Não sobe revisões (ninguém é notificado de novo)."""
    version = int(feed.get("version", 1))
    if version >= FEED_VERSION:
        return False
    for game in feed.get("games", {}).values():
        achievements = game.setdefault("achievements", {})
        if version < 2:
            status = game.get("status")
            info = game.get("shutdown_info") or {}
            if status == "servers_shutdown" or info.get("is_shutdown"):
                game["shutdown"] = {"date": info.get("shutdown_date"), "scope": info.get("scope")}
            for ach in achievements.values():
                kind = ach.get("type", "")
                tags = [t for t in ach.get("tags", []) if t not in ("broken", "unobtainable", "shutdown")]
                if kind in LEGACY_OBTAINABILITY:
                    ach["obtainability"] = LEGACY_OBTAINABILITY[kind]
                elif kind == "servers_shutdown":
                    ach["shutdown"] = True
                elif kind and kind not in tags:
                    tags.insert(0, kind)
                ach["tags"] = tags
            if status in LEGACY_OBTAINABILITY and not any(a.get("obtainability") for a in achievements.values()):
                game["obtainability"] = LEGACY_OBTAINABILITY[status]
        # v2 → v3
        old = game.pop("shutdown", None)
        if old is not None:
            targets = sorted(api for api, a in achievements.items() if a.get("shutdown"))
            game["shutdown_info"] = {
                "is_shutdown": True,
                "shutdown_date": old.get("date"),
                "scope": old.get("scope"),
                "achievement_scope": "specific" if targets else "none",
                "target_achievements": targets,
                "summary_en": "",
                "summary_pt": "",
            }
        else:
            game.pop("shutdown_info", None)
        whole = game.pop("obtainability", None)
        if whole:
            game["all_achievements"] = {"obtainability": whole, "tags": [], "note_en": "", "note_pt": ""}
        for api in list(achievements):
            ach = achievements[api]
            ach.pop("shutdown", None)
            ach["tags"] = [_tag_key(t) for t in ach.get("tags", []) if TAG_KEY.match(t.lower()) and t.lower() not in ("shutdown",)]
            for t in ach["tags"]:
                _ensure_tag(feed, t)
            ach.setdefault("note_en", "")
            ach.setdefault("note_pt", "")
            if not (ach.get("obtainability") or ach["tags"] or ach["note_en"] or ach["note_pt"]):
                del achievements[api]
        _write_legacy(game)
    for tag in feed.get("tags", {}).values():
        tag["breaks_100"] = False  # tags não notificam
    feed["version"] = FEED_VERSION
    return True


def _write_legacy(game: dict) -> None:
    """Campos dos formatos anteriores, derivados do v3, para versões antigas do app continuarem mostrando."""
    achievements = game.setdefault("achievements", {})
    info = game.get("shutdown_info")
    targets = info.get("target_achievements", []) if info and info.get("achievement_scope") == "specific" else []
    whole = (game.get("all_achievements") or {}).get("obtainability")
    # v2 (app v0.2.14/15): shutdown {date, scope}, obtainability do jogo, conquista com shutdown=true.
    if info:
        game["shutdown"] = {"date": info.get("shutdown_date"), "scope": info.get("scope")}
    else:
        game.pop("shutdown", None)
    # App v0.2.14/15 não conhece o escopo `all`: shutdown já ocorrido (sem data) em todas as
    # conquistas aparece lá como o jogo inteiro inatingível.
    v2_whole = whole or ("unobtainable" if info and info.get("achievement_scope") == "all" and not info.get("shutdown_date") else None)
    if v2_whole:
        game["obtainability"] = v2_whole
    else:
        game.pop("obtainability", None)
    for api, ach in achievements.items():
        if api in targets:
            ach["shutdown"] = True
        else:
            ach.pop("shutdown", None)
    # v1 (app até v0.2.13): type da conquista, status do jogo (shutdown_info já tem is_shutdown/shutdown_date/scope).
    for api, ach in achievements.items():
        o = ach.get("obtainability")
        if o == "unobtainable":
            ach["type"] = "unobtainable_100"
        elif o in ("possibly_obtainable", "broken_but_obtainable"):
            ach["type"] = "partial_broken"
        elif api in targets:
            ach["type"] = "servers_shutdown"
        else:
            ach["type"] = (ach.get("tags") or [""])[0]
    kinds = [a["type"] for a in achievements.values()]
    if info:
        game["status"] = "servers_shutdown"
    elif whole == "unobtainable" or "unobtainable_100" in kinds:
        game["status"] = "unobtainable_100"
    elif whole or "partial_broken" in kinds:
        game["status"] = "partial_broken"
    else:
        status = next((k for k in kinds if k in ("mp_required", "dlc_required")), None) or next((k for k in kinds if k), None)
        if status:
            game["status"] = status
        else:
            game.pop("status", None)


def _game(games: dict, app_id: str) -> dict:
    game = games.setdefault(app_id, {"revision": 0, "summary_en": "", "summary_pt": "", "achievements": {}})
    game.setdefault("achievements", {})
    game.setdefault("summary_en", "")
    game.setdefault("summary_pt", "")
    return game


GROUP_TYPES = ("base", "dlc", "update")
GROUP_NAME_MAX = 60


def _apply_group(game: dict, apis: list[str], options: dict) -> bool:
    """`group=` / `group_type=` / `group_order=`: grupo (quebra) de cada conquista na lista do app.

    Fica em `game["achievement_groups"]`, separado das marcações: agrupar nunca é um aviso.
    Devolve True se mexeu em alguma coisa."""
    keys = ("group", "group_name", "group_type", "group_order")
    if not any(k in options for k in keys):
        return False
    raw_name = options.get("group", options.get("group_name"))
    name = None
    if raw_name is not None:
        name = " ".join(raw_name.replace('"', "'").replace("|", "/").split())
        if name.lower() in ("none", "clear", "-", ""):
            groups = game.get("achievement_groups", {})
            for api in apis:
                groups.pop(api, None)
            if not groups:
                game.pop("achievement_groups", None)
            return True
        if len(name) > GROUP_NAME_MAX:
            raise CommandError(f"`group=`: at most {GROUP_NAME_MAX} characters.")
    kind = None
    if "group_type" in options:
        kind = options["group_type"].strip().lower()
        if kind not in GROUP_TYPES:
            raise CommandError("`group_type=` must be `base`, `dlc` or `update`.")
    order = None
    if "group_order" in options:
        raw = options["group_order"].strip()
        if raw.lower() in ("none", "clear", "-", ""):
            order = 0
        elif not raw.isdigit() or int(raw) > 9999:
            raise CommandError("`group_order=` is a whole number from 0 to 9999 (lower comes first).")
        else:
            order = int(raw)
    groups = game.get("achievement_groups", {})
    updated = {api: dict(groups.get(api) or {}) for api in apis}
    for api, g in updated.items():
        if name is None and not g.get("group_name"):
            raise CommandError('Give the group a name first: `group="Ice Level"`.')
        if name is not None:
            g["group_name"] = name
            g.setdefault("group_type", "update")
        if kind is not None:
            g["group_type"] = kind
        if order is not None:
            if order:
                g["group_order"] = order
            else:
                g.pop("group_order", None)
    groups.update(updated)  # só grava depois de validar todas as conquistas
    game["achievement_groups"] = groups
    return True


def _is_empty_mark(mark: dict) -> bool:
    return not (mark.get("obtainability") or mark.get("tags") or mark.get("note_en") or mark.get("note_pt") or mark.get("available_date"))


STORE_ITEMS_API = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
# Steam: tipo de item da loja 4 = DLC.
STORE_TYPE_DLC = 4
_dlc_cache: dict[int, dict] = {}


def _steam_store_item(app_id: int) -> dict:
    """Item da loja pública da Steam (sem chave). Erro de rede vira CommandError: sem checar, não grava."""
    if app_id in _dlc_cache:
        return _dlc_cache[app_id]
    query = {
        "ids": [{"appid": app_id}],
        "context": {"language": "english", "country_code": "US"},
    }
    url = STORE_ITEMS_API + "?" + urllib.parse.urlencode({"input_json": json.dumps(query)})
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=15) as resp:
                items = json.load(resp).get("response", {}).get("store_items") or []
            item = next((i for i in items if i.get("id") == app_id), {})
            _dlc_cache[app_id] = item
            return item
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            last = e
            time.sleep(1 + attempt)
    raise CommandError(f"Couldn't reach Steam to check DLC `{app_id}` ({last}). Nothing was changed; try again.")


def steam_dlc_name(dlc_app_id: int, game_app_id: str) -> str:
    """Nome oficial da DLC na Steam, conferindo que o AppID existe, é DLC e é deste jogo."""
    item = _steam_store_item(dlc_app_id)
    name = (item.get("name") or "").strip()
    if item.get("success") != 1 or not name:
        raise CommandError(f"Steam doesn't know an app `{dlc_app_id}`. Check the DLC's AppID (the number in its store page URL).")
    parent = (item.get("related_items") or {}).get("parent_appid")
    if item.get("type") != STORE_TYPE_DLC or not parent:
        raise CommandError(f"`{dlc_app_id}` is “{name}” on Steam, which isn't a DLC. Use the DLC's own AppID.")
    if str(parent) != str(game_app_id):
        raise CommandError(f"`{dlc_app_id}` (“{name}”) is a DLC of app `{parent}`, not of `{game_app_id}`.")
    return name


def _apply_mark(feed: dict, mark: dict, cmd: Command, kind: str | None) -> None:
    """Obtenção / tags / nota numa marcação (uma conquista ou `all_achievements`)."""
    tags: list[str] = list(mark.get("tags", []))
    if kind is not None:
        if kind in ("none", "clear", "-", "fixed") or kind in OBTAINABILITY or kind in LEGACY_OBTAINABILITY:
            o = _obtainability(kind)
            if o:
                mark["obtainability"] = o
            else:
                mark["obtainability"] = None
        else:  # formato antigo: o "tipo" era uma tag (mp_required, dlc_required, tag nova…)
            key = _tag_key(kind)
            if key not in tags:
                tags.append(key)
    if "obtainability" in cmd.options:
        mark["obtainability"] = _obtainability(cmd.options["obtainability"])
    if "tags" in cmd.options:
        tags = _tag_list(cmd.options["tags"])
    for key in _tag_list(cmd.options.get("add", "")):
        if key not in tags:
            tags.append(key)
    removing = _tag_list(cmd.options.get("del", "")) + _tag_list(cmd.options.get("remove", ""))
    # date_sensitive: `date=AAAA-MM-DD` marca o dia em que a conquista pode ser obtida (o app avisa
    # quem não a tem quando o dia chega) e põe a tag; `date=none` tira a data.
    if "date" in cmd.options:
        when = cmd.options["date"].strip().lower()
        if when in ("none", "clear", "-", ""):
            mark.pop("available_date", None)
        else:
            mark["available_date"] = _date(cmd.options["date"].strip())
            if "date_sensitive" not in tags:
                tags.append("date_sensitive")
    # Frequência da data: once (padrão, uma vez só) ou yearly (todo ano no mesmo dia).
    if "frequency" in cmd.options:
        freq = cmd.options["frequency"].strip().lower()
        if freq not in ("once", "yearly", "annual", "annually"):
            raise CommandError(f"Unknown frequency `{freq}`. Use `once` or `yearly`.")
        if not mark.get("available_date"):
            raise CommandError("Set the day too: `date=YYYY-MM-DD frequency=yearly`.")
        if freq == "once":
            mark.pop("date_frequency", None)
        else:
            mark["date_frequency"] = "yearly"
    if not mark.get("available_date"):
        mark.pop("date_frequency", None)
    if "date_sensitive" in removing:
        mark.pop("available_date", None)
        mark.pop("date_frequency", None)
    # dlc_required: `dlc_app_id=<AppID da DLC>` diz qual DLC a conquista exige e põe a tag
    # (classificatória: não notifica). O nome vem da Steam, que precisa confirmar que o AppID é
    # uma DLC DESTE jogo — nada é gravado sem essa checagem. `dlc_name=` é ignorado.
    # `dlc_app_id=none` tira a DLC.
    if "dlc_app_id" in cmd.options:
        raw = cmd.options["dlc_app_id"].strip()
        if raw.lower() in ("none", "clear", "-", ""):
            mark.pop("dlc_app_id", None)
            mark.pop("dlc_name", None)
        else:
            if not raw.isdigit() or not 0 < int(raw) <= 0xFFFFFFFF:
                raise CommandError(f"`dlc_app_id={raw}`: use the DLC's Steam AppID (a positive whole number).")
            dlc = int(raw)
            name = steam_dlc_name(dlc, _app_id(cmd.args[0]))  # checa antes de mexer na marcação
            mark["dlc_app_id"] = dlc
            mark["dlc_name"] = name
            if "dlc_required" not in tags:
                tags.append("dlc_required")
    if "dlc_required" in removing:
        mark.pop("dlc_app_id", None)
        mark.pop("dlc_name", None)
    mark["tags"] = [t for t in tags if t not in removing]
    # Data e DLC só existem junto da tag (date_sensitive / dlc_required).
    if "date_sensitive" not in mark["tags"]:
        mark.pop("available_date", None)
        mark.pop("date_frequency", None)
    if "dlc_required" not in mark["tags"]:
        mark.pop("dlc_app_id", None)
        mark.pop("dlc_name", None)
    for t in mark["tags"]:
        _ensure_tag(feed, t)
    if not mark.get("obtainability"):
        mark.pop("obtainability", None)
    if cmd.en:
        mark["note_en"] = cmd.en
    if cmd.pt:
        mark["note_pt"] = cmd.pt
    mark.setdefault("note_en", "")
    mark.setdefault("note_pt", "")


def _set_shutdown_targets(game: dict, scope: str | list[str]) -> None:
    info = game["shutdown_info"]
    if scope == "all":
        info["achievement_scope"], info["target_achievements"] = "all", []
    elif scope == "none" or not scope:
        info["achievement_scope"], info["target_achievements"] = "none", []
    else:
        info["achievement_scope"], info["target_achievements"] = "specific", list(scope)


def is_empty_game(game: dict) -> bool:
    """Jogo sem shutdown, sem marcação de todas as conquistas, sem conquistas e sem resumo."""
    return not (
        game.get("shutdown_info")
        or game.get("all_achievements")
        or game.get("achievements")
        or game.get("achievement_groups")
        or game.get("summary_en")
        or game.get("summary_pt")
        or game.get("depots")
    )


def prune_empty_games(feed: dict) -> list[str]:
    """Tira do feed os jogos que ficaram sem nada (ex.: depois de !removeshutdown)."""
    games = feed.get("games", {})
    empty = [app_id for app_id, game in games.items() if is_empty_game(game)]
    for app_id in empty:
        del games[app_id]
    return empty


def apply_command(feed: dict, cmd: Command, now: int) -> str | None:
    """Aplica no feed (tudo ou nada). Devolve um texto para responder (ex.: !show) ou None."""
    work = json.loads(json.dumps(feed))
    migrate(work)
    BADGE_FILE_OPS.clear()
    answer = _apply(work, cmd, now)
    feed.clear()
    feed.update(work)
    return answer


def _apply(feed: dict, cmd: Command, now: int) -> str | None:
    games: dict = feed.setdefault("games", {})

    if cmd.name == "help":
        return HELP

    if cmd.name == "show":
        if len(cmd.args) != 1:
            raise CommandError("Usage: `!show <appid>`")
        app_id = _app_id(cmd.args[0])
        if app_id not in games:
            return f"No warning published for `{app_id}`."
        shown = json.loads(json.dumps(games[app_id]))
        # Sem os campos dos formatos antigos (só existem para versões antigas do app).
        for k in ("status", "shutdown", "obtainability"):
            shown.pop(k, None)
        if shown.get("shutdown_info"):
            shown["shutdown_info"].pop("is_shutdown", None)
        for a in shown.get("achievements", {}).values():
            a.pop("type", None)
            a.pop("shutdown", None)
        text = json.dumps(shown, ensure_ascii=False, indent=2)
        if len(text) > MAX_REPLY - 20:
            text = text[: MAX_REPLY - 40] + "\n…"
        return f"```json\n{text}\n```"

    if cmd.name == "ach":
        if len(cmd.args) not in (2, 3):
            raise CommandError(
                "Usage: `!ach <appid> <ACH|ACH_1;ACH_2|all> [unobtainable|possibly_obtainable|broken_but_obtainable|none] [tags=a,b] [add=a,b] [del=a,b]` + `en:` / `pt:` lines"
            )
        app_id, targets = _app_id(cmd.args[0]), _targets(cmd.args[1])
        kind = cmd.args[2].lower() if len(cmd.args) == 3 else None
        game = _game(games, app_id)
        if targets == "all":
            if kind == "servers_shutdown" or "shutdown" in cmd.options:
                raise CommandError(f"For every achievement use `!shutdown {app_id} <date|now> achievements=all`.")
            mark = game.get("all_achievements") or {}
            _apply_mark(feed, mark, cmd, kind)
            if _is_empty_mark(mark):
                game.pop("all_achievements", None)
            else:
                game["all_achievements"] = mark
        else:
            link: bool | None = None
            if kind == "servers_shutdown":  # formato antigo
                link, kind = True, None
            if "shutdown" in cmd.options:  # formato antigo: vincula ao shutdown do jogo
                link = _yes(cmd.options["shutdown"])
            for api in targets:
                mark = game["achievements"].setdefault(api, {})
                _apply_mark(feed, mark, cmd, kind)
                if _is_empty_mark(mark):
                    del game["achievements"][api]
            _apply_group(game, targets, cmd.options)
            if link is not None:
                info = game.get("shutdown_info")
                if not info:
                    raise CommandError(f"`{app_id}` has no shutdown. Set it first: `!shutdown {app_id} <date|now> achievements={';'.join(targets)}`.")
                current = info.get("target_achievements", []) if info.get("achievement_scope") == "specific" else []
                if info.get("achievement_scope") == "all":
                    if not link:
                        raise CommandError("This shutdown affects every achievement. Change it with `!shutdown … achievements=…`.")
                else:
                    new = [a for a in current if a not in targets] + (targets if link else [])
                    _set_shutdown_targets(game, new or "none")
        _write_legacy(game)
        _touch(game)

    elif cmd.name in ("shutdown", "removeshutdown"):
        removing = cmd.name == "removeshutdown"
        if (removing and len(cmd.args) != 1) or (not removing and len(cmd.args) != 2):
            raise CommandError(
                "Usage: `!shutdown <appid> <YYYY-MM-DD|now|remove> [scope=text] [achievements=none|all|ACH_1;ACH_2]` + `en:` / `pt:` lines, or `!removeshutdown <appid>`"
            )
        app_id = _app_id(cmd.args[0])
        when = "remove" if removing else cmd.args[1].lower()
        if when in ("remove", "none", "clear", "off"):
            if app_id not in games or not games[app_id].get("shutdown_info"):
                raise CommandError(f"`{app_id}` has no shutdown.")
            game = games[app_id]
            del game["shutdown_info"]
        else:
            game = _game(games, app_id)
            info = game.get("shutdown_info") or {"achievement_scope": "none", "target_achievements": [], "summary_en": "", "summary_pt": "", "scope": None}
            info["is_shutdown"] = True
            info["shutdown_date"] = None if when in ("now", "already", "yes") else _date(cmd.args[1])
            if "scope" in cmd.options:
                info["scope"] = cmd.options["scope"] or None
            game["shutdown_info"] = info
            if "achievements" in cmd.options:
                _set_shutdown_targets(game, _targets(cmd.options["achievements"], allow_none=True))
            info.setdefault("achievement_scope", "none")
            info.setdefault("target_achievements", [])
            if cmd.en:
                info["summary_en"] = cmd.en
            if cmd.pt:
                info["summary_pt"] = cmd.pt
            info.setdefault("summary_en", "")
            info.setdefault("summary_pt", "")
        _write_legacy(game)
        _touch(game)

    elif cmd.name == "game":
        if len(cmd.args) not in (1, 2):
            raise CommandError("Usage: `!game <appid> [obtainability=…|none]` + `en:` / `pt:` lines (game summary)")
        app_id = _app_id(cmd.args[0])
        game = _game(games, app_id)
        whole: str | None | bool = False  # False = sem mudança
        if len(cmd.args) == 2:  # formato antigo: !game <appid> <status>
            status = cmd.args[1].lower()
            if status == "servers_shutdown":
                info = game.get("shutdown_info") or {"achievement_scope": "none", "target_achievements": [], "summary_en": "", "summary_pt": "", "scope": None}
                info["is_shutdown"] = True
                info["shutdown_date"] = _date(cmd.options["shutdown"]) if "shutdown" in cmd.options else info.get("shutdown_date")
                if cmd.options.get("scope"):
                    info["scope"] = cmd.options["scope"]
                game["shutdown_info"] = info
            elif status in LEGACY_OBTAINABILITY or status in OBTAINABILITY:
                whole = _obtainability(status)
            else:
                raise CommandError(
                    f"`{status}` is a tag: tags go on achievements (`!ach {app_id} <API_NAME|all> add={status}`). "
                    "For the whole game use `obtainability=` or `!shutdown`."
                )
        if "obtainability" in cmd.options:
            whole = _obtainability(cmd.options["obtainability"])
        if whole is not False:
            mark = game.get("all_achievements") or {}
            if whole:
                mark["obtainability"] = whole
            else:
                mark.pop("obtainability", None)
            mark.setdefault("tags", [])
            mark.setdefault("note_en", "")
            mark.setdefault("note_pt", "")
            if _is_empty_mark(mark):
                game.pop("all_achievements", None)
            else:
                game["all_achievements"] = mark
        if cmd.en:
            game["summary_en"] = cmd.en
        if cmd.pt:
            game["summary_pt"] = cmd.pt
        _write_legacy(game)
        _touch(game)

    elif cmd.name == "remove":
        if len(cmd.args) not in (1, 2):
            raise CommandError("Usage: `!remove <appid>` or `!remove <appid> <ACH|ACH_1;ACH_2|all>`")
        app_id = _app_id(cmd.args[0])
        if app_id not in games:
            raise CommandError(f"`{app_id}` has no published warning.")
        if len(cmd.args) == 1:
            del games[app_id]
        else:
            game = games[app_id]
            targets = _targets(cmd.args[1])
            if targets == "all":
                if not game.get("all_achievements"):
                    raise CommandError(f"`{app_id}` has no mark for all achievements.")
                del game["all_achievements"]
            else:
                achievements = game.get("achievements", {})
                missing = [a for a in targets if a not in achievements]
                if len(missing) == len(targets):
                    raise CommandError(f"{', '.join(f'`{a}`' for a in missing)} has no warning in `{app_id}`.")
                for api in targets:
                    achievements.pop(api, None)
            _write_legacy(game)
            _touch(game)

    elif cmd.name == "set":
        answer = _apply_set(feed, cmd)
        if cmd.args[0].lower() not in ("list", "show"):  # list/show: nada muda
            feed["updated_at"] = now
            feed["version"] = FEED_VERSION
        return answer

    elif cmd.name == "badge":
        answer = _apply_badge(feed, cmd)
        if cmd.args[0].lower() not in ("list", "show"):
            feed["updated_at"] = now
            feed["version"] = FEED_VERSION
        return answer

    elif cmd.name in FLAGGER_LIST:
        flaggers = feed.get("allowed_flaggers", [])
        if not flaggers:
            return "No SteamID64 is allowed to flag achievements in the app yet. Use `!allowflagger <SteamID64>`."
        return f"**Allowed flaggers** ({len(flaggers)})\n" + "\n".join(f"`{sid}`" for sid in flaggers)

    elif cmd.name in FLAGGER_ADD or cmd.name in FLAGGER_REMOVE:
        sid = _steam_id64(cmd.args)
        flaggers = list(feed.get("allowed_flaggers", []))
        if cmd.name in FLAGGER_ADD:
            if sid in flaggers:
                return f"`{sid}` is already allowed."
            flaggers.append(sid)
        else:
            if sid not in flaggers:
                raise CommandError(f"`{sid}` is not in the list (`!listflaggers`).")
            flaggers.remove(sid)
        # Ordem fixa: o arquivo só muda quando a lista muda.
        feed["allowed_flaggers"] = sorted(flaggers)

    elif cmd.name == "tags":
        tags = feed.get("tags", {})
        lines = [f"`{k}` (built-in)" for k in BUILTIN_TAGS]
        for key in sorted(tags):
            if key in BUILTIN_TAGS:
                continue
            t = tags[key]
            lines.append(f"`{key}` — {t.get('label_en') or key} / {t.get('label_pt') or '—'}")
        return "**Tags** (never notify)\n" + "\n".join(lines)

    elif cmd.name == "tag":
        if len(cmd.args) != 2 or cmd.args[0].lower() not in ("add", "remove"):
            raise CommandError("Usage: `!tag add <key>` + `en:` / `pt:` lines, or `!tag remove <key>`")
        action, key = cmd.args[0].lower(), _tag_key(cmd.args[1])
        if key in BUILTIN_TAGS:
            raise CommandError(f"`{key}` is a built-in tag: its name is already translated in the app.")
        tags = feed.setdefault("tags", {})
        if action == "remove":
            if key not in tags:
                raise CommandError(f"Tag `{key}` doesn't exist.")
            used = _uses_tag(feed, key)
            if used:
                raise CommandError(f"Tag `{key}` is still used in: {', '.join(used[:10])}. Change those first.")
            del tags[key]
        else:
            _ensure_tag(feed, key)
            tag = tags[key]
            if cmd.en:
                tag["label_en"] = cmd.en
            if cmd.pt:
                tag["label_pt"] = cmd.pt
            # Jogos que já usam a tag passam a mostrar o nome novo: sobe a revisão deles.
            for app_id in _uses_tag(feed, key):
                _touch(feed["games"][app_id])

    elif cmd.name == "depot":
        _apply_depot(games, cmd)

    else:
        raise CommandError(f"Unknown command `!{cmd.name}`. Type `!help`.")

    prune_empty_games(feed)
    feed["updated_at"] = now
    feed["version"] = FEED_VERSION
    return None


# ---------------------------------------------------------------- depots


DEPOT_LABEL_MAX = 60
DEPOT_BRANCH_MAX = 40
MAX_DEPOTS_PER_GAME = 50


def _depot_id(text: str) -> str:
    """Número da depot: só dígitos, de 1 a 4294967295."""
    t = (text or "").strip()
    if not re.fullmatch(r"\d{1,10}", t) or not 0 < int(t) <= 4_294_967_295:
        raise CommandError(f"`{t}` is not a valid depot number (digits only).")
    return str(int(t))


def _manifest_id(text: str) -> str:
    """Manifest da depot (`download_depot <app> <depot> <manifest>`): 1 a 20 dígitos, cabe em u64.
    Guardado como texto (número grande demais para JavaScript)."""
    t = (text or "").strip()
    if not re.fullmatch(r"\d{1,20}", t) or not 0 < int(t) <= 18_446_744_073_709_551_615:
        raise CommandError(f"`{t}` is not a valid manifest number (digits only).")
    return str(int(t))


def _one_line(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit].strip()


MAX_ACHIEVEMENTS_PER_DEPOT = 500
DEPOT_ACTIONS = ("add", "unlink", "remove", "replace")


def _apply_depot(games: dict, cmd: Command) -> None:
    """Depots de um jogo (um jogo pode ter várias; uma conquista pode estar em várias).

    `!depot <appid> <depot> <alvos> [manifest=…] [label=…] [branch=…]`  ACRESCENTA as conquistas à depot
    `!depot <appid> <depot> unlink <alvos>`                              tira só essas conquistas da depot
    `!depot <appid> <depot> replace <alvos>`                             troca a lista inteira
    `!depot <appid> <depot> remove`                                      tira a depot do jogo
    Também aceita a linha do console colada: `!depot download_depot <appid> <depot> <manifest> …`."""
    usage = (
        'Usage: `!depot download_depot <appid> <depot> <manifest> <ACH|ACH_1;ACH_2> [label="…"]` (adds) · '
        "`!depot <appid> <depot> unlink <ACH…>` · `!depot <appid> <depot> remove`"
    )
    if len(cmd.args) < 2:
        raise CommandError(usage)
    rest = cmd.args[2:]
    actions = [a.lower() for a in rest if a.lower() in DEPOT_ACTIONS]
    rest = [a for a in rest if a.lower() not in DEPOT_ACTIONS]
    if len(actions) > 1 or len(rest) > 1:
        raise CommandError(usage)
    action = actions[0] if actions else "add"
    app_id, depot_id = _app_id(cmd.args[0]), _depot_id(cmd.args[1])
    depots_now = (games.get(app_id) or {}).get("depots") or {}

    if action in ("remove", "unlink") and depot_id not in depots_now:
        raise CommandError(f"Depot `{depot_id}` is not linked in `{app_id}`.")
    if action == "remove":
        if rest:
            raise CommandError("`remove` takes the whole depot off the game. To take only some achievements off, use `unlink`.")
        game = games[app_id]
        del depots_now[depot_id]
        if not depots_now:
            game.pop("depots", None)
        _touch(game)
        return
    if not rest:
        raise CommandError(usage)
    targets = _targets(rest[0])
    if targets == "all":
        raise CommandError("List the achievements (several with `;`).")

    if action == "unlink":
        game = games[app_id]
        entry = depots_now[depot_id]
        drop = set(targets)
        entry["achievements"] = [a for a in entry.get("achievements", []) if a not in drop]
        if not entry["achievements"]:
            del depots_now[depot_id]
            if not depots_now:
                game.pop("depots", None)
        _touch(game)
        return

    game = _game(games, app_id)
    depots = game.setdefault("depots", {})
    if depot_id not in depots and len(depots) >= MAX_DEPOTS_PER_GAME:
        raise CommandError(f"`{app_id}` already has {MAX_DEPOTS_PER_GAME} depots linked.")
    current = depots.get(depot_id, {})
    if "manifest" in cmd.options:
        manifest = _manifest_id(cmd.options["manifest"]) if cmd.options["manifest"].strip() not in ("", "none") else ""
    else:
        manifest = current.get("manifest", "")
    # Padrão: acrescenta (as conquistas que já estavam na depot continuam). `replace` troca a lista.
    achievements = [] if action == "replace" else list(current.get("achievements", []))
    for a in targets:
        if a not in achievements:
            achievements.append(a)
    if len(achievements) > MAX_ACHIEVEMENTS_PER_DEPOT:
        raise CommandError(f"A depot can have at most {MAX_ACHIEVEMENTS_PER_DEPOT} achievements.")
    entry = {
        "label": _one_line(cmd.options["label"], DEPOT_LABEL_MAX) if "label" in cmd.options else current.get("label", ""),
        "branch": _one_line(cmd.options["branch"], DEPOT_BRANCH_MAX) if "branch" in cmd.options else current.get("branch", ""),
        "achievements": achievements,
    }
    if manifest:
        entry["manifest"] = manifest
    depots[depot_id] = entry
    # Ordem fixa (por número): o arquivo só muda quando o conteúdo muda.
    game["depots"] = {k: depots[k] for k in sorted(depots, key=int)}
    _touch(game)


# ---------------------------------------------------------------- Sets Oficiais


def _set_id(text: str) -> str:
    """Número do Set (`3` ou `#3`)."""
    v = text.strip().lstrip("#")
    if not SET_ID.match(v):
        raise CommandError(f"`{text.strip()}` is not a set number. Use the number from `!set list`, e.g. `!set edit 3 …`.")
    return str(int(v))


def _set_apps(text: str) -> list[int]:
    """\"400, 620;220 400\" → [400, 620, 220] (ordem mantida, sem repetidos)."""
    out: list[int] = []
    for part in re.split(r"[\s,;]+", text.strip()):
        if not part:
            continue
        if not part.isdigit() or int(part) <= 0 or int(part) > 4294967295:
            raise CommandError(f"`{part}` is not a Steam AppID.")
        if int(part) not in out:
            out.append(int(part))
    if not out:
        raise CommandError("`apps`: give at least one AppID (e.g. `apps=400,620`).")
    return out


def _renumber_sets(sets: dict) -> dict:
    """IDs antigos (texto, ex. `valve-classics`) → números em ordem de criação (ordem atual)."""
    if all(SET_ID.match(k) for k in sets):
        return sets
    ordered = sorted(sets.items(), key=lambda kv: (kv[1].get("order", 0),))
    return {str(i): v for i, (_, v) in enumerate(ordered, 1)}


def _official_sets(feed: dict) -> dict:
    """Bloco `official_sets` do feed; no primeiro uso já vem com os Sets que o app trazia embutidos.
    IDs de texto antigos viram números."""
    if "official_sets" not in feed:
        feed["official_sets"] = json.loads(json.dumps(BUILTIN_SETS))
    feed["official_sets"] = _renumber_sets(feed["official_sets"])
    return feed["official_sets"]


def _next_set_id(sets: dict) -> str:
    return str(max((int(k) for k in sets if k.isdigit()), default=0) + 1)


def _store_app_info(app_id: int) -> dict | None:
    """Nome, total de conquistas e capa na loja da Steam (sem chave). None = não deu para ler agora."""
    url = STORE_APPDETAILS_API + "?" + urllib.parse.urlencode({"appids": app_id, "filters": "basic,achievements", "l": "english", "cc": "US"})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            entry = (json.load(resp) or {}).get(str(app_id)) or {}
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        print(f"appdetails {app_id}: {e}", file=sys.stderr)
        return None
    data = entry.get("data") or {}
    if not entry.get("success") or not data.get("name"):
        return None
    info = {"name": str(data["name"]).strip(), "achievements": int((data.get("achievements") or {}).get("total") or 0)}
    # Capa: jogos novos só têm a arte num caminho com hash, que o app não adivinha.
    header = str(data.get("header_image") or "").strip()
    if header.startswith("https://"):
        info["header"] = header
    return info


def _fill_apps_info(current: dict, refresh: bool = False) -> int:
    """Nome e total de conquistas de cada jogo do Set (o app mostra jogos que o usuário não tem).
    Busca só os que faltam (ou todos, com `refresh`); falha de rede não impede o comando."""
    info = {k: v for k, v in (current.get("apps_info") or {}).items() if int(k) in current.get("app_ids", [])}
    missing = 0
    for app_id in current.get("app_ids", []):
        # Dados antigos sem a capa também são buscados de novo.
        if str(app_id) in info and "header" in info[str(app_id)] and not refresh:
            continue
        got = _store_app_info(app_id)
        if got is None:
            missing += str(app_id) not in info
            continue
        info[str(app_id)] = got
    current["apps_info"] = info
    return missing


def _set_fields(cmd: Command, current: dict) -> None:
    """Aplica os campos do comando no set (só os que vieram)."""
    o = cmd.options
    if "tag" in o:
        tag = o["tag"].strip().lower()
        if tag not in SET_TAGS:
            raise CommandError(f"`tag` must be one of: {', '.join(SET_TAGS)}.")
        current["tag"] = tag
    if "color" in o:
        color = o["color"].strip().lower()
        if color not in SET_COLORS:
            raise CommandError(f"`color` must be one of: {', '.join(SET_COLORS)}.")
        current["color"] = color
    if "order" in o:
        try:
            current["order"] = int(o["order"].strip())
        except ValueError:
            raise CommandError("`order` must be a whole number.") from None
    if "apps" in o:
        current["app_ids"] = _set_apps(o["apps"])
    if "cover" in o:
        cover = o["cover"].strip().lower()
        if cover in ("none", "random", "-", ""):
            current.pop("cover", None)
        else:
            current["cover"] = _set_apps(cover)[0]
    for key in SET_TEXT_KEYS:
        if key in o:
            value = re.sub(r"\s+", " ", o[key]).strip()
            if len(value) > (60 if key.startswith("name") else 200):
                raise CommandError(f"`{key}` is too long ({'60' if key.startswith('name') else '200'} characters max).")
            current[key.replace("desc_", "description_")] = value


def _set_line(set_id: str, s: dict) -> str:
    cover = f" · cover {s['cover']}" if s.get("cover") else ""
    return f"`#{set_id}` [{s.get('tag', 'others')}] {s.get('name_en') or set_id} — {len(s.get('app_ids', []))} games{cover}"


def _apply_set(feed: dict, cmd: Command) -> str | None:
    usage = "Usage: `!set create tag=… apps=… name_en=…`, `!set edit|addgames|removegames|refresh|delete|show <number> …` or `!set list` (`!help`)."
    if not cmd.args or cmd.args[0].lower() not in SET_ACTIONS:
        raise CommandError(usage)
    action = cmd.args[0].lower()
    if action == "list":
        sets = feed.get("official_sets")
        if sets is None:
            return "No Official Sets published yet: the app shows its built-in ones. The first `!set` command publishes them so they can be edited."
        if not sets:
            return "No Official Sets."
        ordered = sorted(sets.items(), key=lambda kv: (kv[1].get("order", 0), int(kv[0]) if kv[0].isdigit() else 0, kv[0]))
        return f"**Official Sets** ({len(sets)})\n" + "\n".join(_set_line(k, v) for k, v in ordered)

    if action == "create":
        if len(cmd.args) != 1:
            raise CommandError("`!set create` doesn't take a number: the bot numbers Sets in creation order. Use `!set create tag=… apps=… name_en=…`.")
        sets = _official_sets(feed)
        set_id = _next_set_id(sets)
        current = {"tag": "", "color": "sky", "order": max((v.get("order", 0) for v in sets.values()), default=0) + 1, "app_ids": []}
        _set_fields(cmd, current)
        missing = [k for k, ok in (("tag", current["tag"]), ("apps", current["app_ids"]), ("name_en", current.get("name_en"))) if not ok]
        if missing:
            raise CommandError(f"`!set create` needs {', '.join(f'`{m}`' for m in missing)}.")
        if len(current["app_ids"]) > MAX_SET_GAMES:
            raise CommandError(f"An Official Set can have up to {MAX_SET_GAMES} games.")
        unread = _fill_apps_info(current)
        sets[set_id] = current
        return _set_saved(f"Official Set **#{set_id}** created: {current['name_en']}.", unread)

    if len(cmd.args) != 2:
        raise CommandError(usage)
    set_id = _set_id(cmd.args[1])
    if action == "show":
        current = _renumber_sets(feed.get("official_sets") or {}).get(set_id)
        if current is None:
            raise CommandError(f"Official Set `#{set_id}` doesn't exist (`!set list`).")
        return "```json\n" + json.dumps({set_id: current}, ensure_ascii=False, indent=2)[: MAX_REPLY - 20] + "\n```"

    sets = _official_sets(feed)
    if set_id not in sets:
        raise CommandError(f"Official Set `#{set_id}` doesn't exist (`!set list`).")
    current = sets[set_id]
    if action == "delete":
        del sets[set_id]
        return f"Official Set **#{set_id}** deleted."
    if action == "edit":
        if not cmd.options:
            raise CommandError("Nothing to change: pass `tag=`, `apps=`, `cover=`, `name_en=`, `desc_en=`, `color=`, `order=`…")
        _set_fields(cmd, current)
        if not current.get("name_en"):
            raise CommandError("`name_en` can't be empty.")
    elif action in ("addgames", "removegames"):
        apps = _set_apps(cmd.options.get("apps", ""))
        ids = current.setdefault("app_ids", [])
        if action == "addgames":
            ids.extend(a for a in apps if a not in ids)
        else:
            gone = [a for a in apps if a in ids]
            if not gone:
                raise CommandError(f"None of those games are in `#{set_id}`.")
            current["app_ids"] = [a for a in ids if a not in apps]
            if not current["app_ids"]:
                raise CommandError(f"`#{set_id}` can't be left without games. Use `!set delete {set_id}` instead.")
    if len(current.get("app_ids", [])) > MAX_SET_GAMES:
        raise CommandError(f"An Official Set can have up to {MAX_SET_GAMES} games.")
    unread = _fill_apps_info(current, refresh=action == "refresh")
    return _set_saved(f"Official Set **#{set_id}** updated.", unread)


def _set_saved(text: str, unread: int) -> str:
    if unread:
        text += f" Steam didn't answer for {unread} game(s): their name and achievement count will be read on the next `!set` change (or `!set refresh`)."
    return text


# ---------------------------------------------------------------- Badges do Perfil

# Gravações/remoções em badges/ pedidas pelo último comando aplicado: ("write", nome, bytes) ou
# ("delete", nome). Só valem se o comando deu certo; quem chama (run) as executa depois.
BADGE_FILE_OPS: list[tuple] = []


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _badge_image_type(data: bytes) -> str | None:
    """Tipo real pelo conteúdo (não pelo nome): png | jpg | gif | webp."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _check_badge_url(url: str) -> None:
    """Só anexos do CDN do Discord (https, sem porta nem usuário): nunca outro endereço."""
    try:
        parts = urllib.parse.urlsplit(url)
        bad = parts.scheme != "https" or parts.hostname not in BADGE_IMAGE_HOSTS or parts.port or parts.username or parts.password
    except ValueError:
        bad = True
    if bad:
        raise CommandError("`image_url` must be an image attached in Discord (cdn.discordapp.com).")


def _fetch_badge_image(url: str) -> bytes:
    """Baixa o anexo do Discord (só https dos hosts do CDN, sem redirecionar, no máximo 256 KB)."""
    _check_badge_url(url)
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=20) as resp:
            data = resp.read(BADGE_MAX_IMAGE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise CommandError(f"Couldn't download the image ({e}). Attachment links expire: run the command again with the image.") from None
    return data


def _badge_image(url: str) -> tuple[bytes, str]:
    """Imagem validada → (bytes, extensão)."""
    _check_badge_url(url)
    data = _fetch_badge_image(url)
    if len(data) > BADGE_MAX_IMAGE_BYTES:
        raise CommandError(f"The image is too big (max {BADGE_MAX_IMAGE_BYTES // 1024} KB).")
    kind = _badge_image_type(data)
    if kind is None:
        raise CommandError("The image must be a real png, webp, jpg or gif file.")
    return data, kind


def _badge_id(text: str) -> str:
    v = text.strip().lstrip("#")
    if not SET_ID.match(v):
        raise CommandError(f"`{text.strip()}` is not a badge number. Use the number from `!badge list`.")
    return str(int(v))


def _badge_steam_ids(text: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"[\s,;]+", text.strip()):
        if not part:
            continue
        if not STEAM_ID64.match(part):
            raise CommandError(f"`{part}` is not a SteamID64 (17 digits starting with 7656119).")
        if part not in out:
            out.append(part)
    if not out:
        raise CommandError("`steam_id`: give a SteamID64 (17 digits starting with 7656119).")
    return out


def _badge_fields(cmd: Command, current: dict) -> None:
    o = cmd.options
    if "order" in o:
        try:
            current["order"] = int(o["order"].strip())
        except ValueError:
            raise CommandError("`order` must be a whole number.") from None
    for key in BADGE_TEXT_KEYS:
        if key in o:
            value = re.sub(r"\s+", " ", o[key]).strip()
            limit = 40 if key.startswith("name") else 200
            if len(value) > limit:
                raise CommandError(f"`{key}` is too long ({limit} characters max).")
            current[key.replace("desc_", "description_")] = value


def _set_badge_image(badge_id: str, current: dict, url: str) -> None:
    data, kind = _badge_image(url)
    name = f"badge-{badge_id}-{hashlib.sha256(data).hexdigest()[:8]}.{kind}"
    old = current.get("image")
    if old and old != name and BADGE_FILE.match(old):
        BADGE_FILE_OPS.append(("delete", old))
    BADGE_FILE_OPS.append(("write", name, data))
    current["image"] = name  # nome novo a cada imagem: o cache do GitHub não mostra a antiga


def _badge_line(badge_id: str, b: dict) -> str:
    return f"`#{badge_id}` {b.get('name_en') or badge_id} — {len(b.get('steam_ids', []))} players · order {b.get('order', 0)}"


def _apply_badge(feed: dict, cmd: Command) -> str | None:
    usage = "Usage: `!badge create name_en=… image_url=…`, `!badge edit|give|remove|delete|show <number> …` or `!badge list` (`!help`)."
    if not cmd.args or cmd.args[0].lower() not in BADGE_ACTIONS:
        raise CommandError(usage)
    action = cmd.args[0].lower()
    badges: dict = feed.get("badges") or {}
    if action == "list":
        if not badges:
            return "No badges yet. Create one with `/badge create`."
        ordered = sorted(badges.items(), key=lambda kv: (kv[1].get("order", 0), int(kv[0]) if kv[0].isdigit() else 0, kv[0]))
        return f"**Badges** ({len(badges)})\n" + "\n".join(_badge_line(k, v) for k, v in ordered)

    if action == "create":
        if len(cmd.args) != 1:
            raise CommandError("`!badge create` doesn't take a number: the bot numbers badges in creation order.")
        badge_id = str(max((int(k) for k in badges if k.isdigit()), default=0) + 1)
        current = {f: "" for f in ("name_en", "name_pt", "name_es", "description_en", "description_pt", "description_es")}
        current["order"] = max((b.get("order", 0) for b in badges.values()), default=0) + 1
        _badge_fields(cmd, current)
        if not current["name_en"]:
            raise CommandError("`!badge create` needs `name_en`.")
        if not cmd.options.get("image_url"):
            raise CommandError("`!badge create` needs an image (attach it to `/badge create`).")
        _set_badge_image(badge_id, current, cmd.options["image_url"])
        current["steam_ids"] = []
        feed["badges"] = {**badges, badge_id: current}
        return f"Badge **#{badge_id}** created: {current['name_en']}."

    if len(cmd.args) != 2:
        raise CommandError(usage)
    badge_id = _badge_id(cmd.args[1])
    if action == "show":
        if badge_id not in badges:
            raise CommandError(f"Badge `#{badge_id}` doesn't exist (`!badge list`).")
        return "```json\n" + json.dumps({badge_id: badges[badge_id]}, ensure_ascii=False, indent=2)[: MAX_REPLY - 20] + "\n```"
    if badge_id not in badges:
        raise CommandError(f"Badge `#{badge_id}` doesn't exist (`!badge list`).")
    current = badges[badge_id]
    if action == "delete":
        if current.get("image") and BADGE_FILE.match(current["image"]):
            BADGE_FILE_OPS.append(("delete", current["image"]))
        del badges[badge_id]
        return f"Badge **#{badge_id}** deleted (and taken from its {len(current.get('steam_ids', []))} players)."
    if action in ("give", "remove"):
        ids = current.setdefault("steam_ids", [])
        wanted = _badge_steam_ids(cmd.options.get("steam_id", ""))
        if action == "give":
            new = [s for s in wanted if s not in ids]
            if not new:
                raise CommandError(f"Already given: {', '.join(f'`{s}`' for s in wanted)}.")
            ids.extend(new)
            return f"Badge **#{badge_id}** given to {', '.join(f'`{s}`' for s in new)}."
        gone = [s for s in wanted if s in ids]
        if not gone:
            raise CommandError(f"{', '.join(f'`{s}`' for s in wanted)} doesn't have badge `#{badge_id}`.")
        current["steam_ids"] = [s for s in ids if s not in gone]
        return f"Badge **#{badge_id}** removed from {', '.join(f'`{s}`' for s in gone)}."
    # edit
    if not cmd.options:
        raise CommandError("Nothing to change: pass a name, a description, `order=` or a new image.")
    _badge_fields(cmd, current)
    if not current.get("name_en"):
        raise CommandError("`name_en` can't be empty.")
    if cmd.options.get("image_url"):
        _set_badge_image(badge_id, current, cmd.options["image_url"])
    return f"Badge **#{badge_id}** updated."


# ---------------------------------------------------------------- Discord


class Discord:
    def __init__(self, token: str):
        self.token = token

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            API + path,
            data=data,
            method=method,
            headers={"Authorization": f"Bot {self.token}", "User-Agent": USER_AGENT, "Content-Type": "application/json"},
        )
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code == 429:  # limite de requisições: espera o que o Discord pedir
                    retry = json.loads(e.read() or b"{}").get("retry_after", 2)
                    time.sleep(float(retry) + 0.5)
                    continue
                raise
        raise RuntimeError(f"Discord rate limit on {path}")

    def messages_after(self, channel: str, after: str | None) -> list[dict]:
        query = {"limit": "100"}
        if after:
            query["after"] = after
        msgs = self.request("GET", f"/channels/{channel}/messages?{urllib.parse.urlencode(query)}") or []
        return sorted(msgs, key=lambda m: int(m["id"]))  # mais antigas primeiro

    def member_roles(self, guild: str, user: str) -> list[str]:
        try:
            return (self.request("GET", f"/guilds/{guild}/members/{user}") or {}).get("roles", [])
        except urllib.error.HTTPError:
            return []

    def react(self, channel: str, message: str, emoji: str) -> None:
        try:
            self.request("PUT", f"/channels/{channel}/messages/{message}/reactions/{urllib.parse.quote(emoji)}/@me")
        except urllib.error.HTTPError as e:
            print(f"::warning::could not react: {e}")

    def reply(self, channel: str, message: str, text: str) -> None:
        self.request(
            "POST",
            f"/channels/{channel}/messages",
            {"content": text[:MAX_REPLY], "message_reference": {"message_id": message}, "allowed_mentions": {"parse": []}},
        )


WORKER_BLOCK = re.compile(r"```text\n(.*?)\n```", re.S)


def worker_command(msg: dict, app_id: str | None) -> tuple[Command, str] | None:
    """Resposta do Worker a um comando de barra → (comando, id de quem usou o comando).

    Só vale para mensagens do PRÓPRIO bot criadas por uma interação, com o bloco ```text."""
    if not app_id or msg.get("author", {}).get("id") != app_id:
        return None
    meta = msg.get("interaction_metadata") or msg.get("interaction") or {}
    user_id = (meta.get("user") or {}).get("id")
    match = WORKER_BLOCK.search(msg.get("content", ""))
    if not user_id or not match:
        return None
    cmd = parse_command(match.group(1))
    return (cmd, user_id) if cmd else None


def is_admin_id(discord: Discord, user_id: str, guild: str | None, admin_users: set[str], admin_role: str | None) -> bool:
    if user_id in admin_users:
        return True
    if admin_role and guild:
        return admin_role in discord.member_roles(guild, user_id)
    return False


def is_admin(discord: Discord, msg: dict, guild: str | None, admin_users: set[str], admin_role: str | None) -> bool:
    author = msg.get("author", {})
    if author.get("bot"):
        return False
    return is_admin_id(discord, author.get("id", ""), guild, admin_users, admin_role)


def run() -> int:
    env = os.environ
    token, channel = env.get("DISCORD_BOT_TOKEN", ""), env.get("DISCORD_CHANNEL_ID", "")
    if not token or not channel:
        print("::warning::DISCORD_BOT_TOKEN / DISCORD_CHANNEL_ID not set — nothing to do.")
        return 0
    admin_users = set(re.split(r"[\s,;]+", env.get("DISCORD_ADMIN_USER_IDS", "").strip())) - {""}
    admin_role = env.get("DISCORD_ADMIN_ROLE_ID", "").strip() or None
    if not admin_users and not admin_role:
        print("::error::Set DISCORD_ADMIN_USER_IDS and/or DISCORD_ADMIN_ROLE_ID: without admins every command would be refused.")
        return 1
    app_id = env.get("DISCORD_APPLICATION_ID", "").strip() or None
    feed_path = Path(env.get("FEED_PATH", "unobtainable_warnings.json"))
    state_path = Path(env.get("STATE_PATH", "discord_sync_state.json"))

    feed = json.loads(feed_path.read_text(encoding="utf8")) if feed_path.exists() else {"version": FEED_VERSION, "updated_at": 0, "games": {}}
    changed_by_migration = migrate(feed)
    state = json.loads(state_path.read_text(encoding="utf8")) if state_path.exists() else {}
    discord = Discord(token)
    guild = (discord.request("GET", f"/channels/{channel}") or {}).get("guild_id")

    last = state.get("last_message_id")
    changed = changed_by_migration
    # Só grava o estado quando houve comando (evita um commit a cada mensagem de conversa).
    processed_any = False
    file_ops: list[tuple] = []
    while True:
        batch = discord.messages_after(channel, last)
        if not batch:
            break
        for msg in batch:
            last = msg["id"]
            from_worker = worker_command(msg, app_id)
            if from_worker:
                cmd, invoker = from_worker
                allowed = is_admin_id(discord, invoker, guild, admin_users, admin_role)
                who = f"<@{invoker}> via slash command"
            else:
                cmd = parse_command(msg.get("content", ""))
                if cmd is None:
                    continue  # conversa normal: não precisa gravar estado por ela
                allowed = is_admin(discord, msg, guild, admin_users, admin_role)
                who = msg.get("author", {}).get("username")
            processed_any = True
            if not allowed:
                discord.react(channel, msg["id"], "⛔")
                continue
            try:
                # Aplica numa cópia: um comando com erro nunca deixa o feed pela metade.
                trial = json.loads(json.dumps(feed))
                answer = apply_command(trial, cmd, int(time.time()))
                changed |= json.dumps(trial, sort_keys=True) != json.dumps(feed, sort_keys=True)
                feed = trial
                file_ops.extend(BADGE_FILE_OPS)
                discord.react(channel, msg["id"], "✅")
                if answer:
                    discord.reply(channel, msg["id"], answer)
                print(f"applied !{cmd.name} {' '.join(cmd.args)} from {who}")
            except CommandError as e:
                discord.react(channel, msg["id"], "❌")
                discord.reply(channel, msg["id"], f"❌ {e}")
        if len(batch) < 100:
            break

    if file_ops:
        badges_dir = feed_path.resolve().parent / "badges"
        for op in file_ops:
            if not BADGE_FILE.match(op[1]):
                continue
            if op[0] == "write":
                badges_dir.mkdir(exist_ok=True)
                (badges_dir / op[1]).write_bytes(op[2])
            else:
                (badges_dir / op[1]).unlink(missing_ok=True)
    if changed:
        feed_path.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    if processed_any and last != state.get("last_message_id"):
        state["last_message_id"] = last
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf8")
    print(f"feed changed: {changed}; last message: {last}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
