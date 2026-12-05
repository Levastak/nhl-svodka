#!/usr/bin/env python3
"""Сбор данных для «Сводки НХЛ» — запускается в GitHub Actions.

Режимы:
  am — утренний сбор (11:15 по Кирову): результаты ночи, таблица, статистика, составы и травмы,
       расписание, стартовые вратари, командная статистика, MoneyPuck, кэфы, оценка журнала.
  pm — предматчевый (23:20 по Кирову): подтверждённые вратари, травмы команд вечера, поздняя линия.

Скрипт только собирает данные. Тексты (превью, три звезды, колонка, разборы, новости, прогнозы)
пишет Claude поверх этих файлов; текстовые поля из прошлого data.json скрипт сохраняет.
Ключ The Odds API берётся из переменной окружения ODDS_API_KEY и никуда не пишется.
"""
import csv, io, json, os, re, sys, time, unicodedata, urllib.error, urllib.request
import datetime as dt
from zoneinfo import ZoneInfo
from game_day import score_status
from texts import refresh_daily

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")
SEASON_ID = "20262027"
MP_SEASON = "2026"
ET = ZoneInfo("America/New_York")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"

TEAMS = {  # аббревиатура: (полное имя, слаг DailyFaceoff, дивизион)
    "ANA": ("Anaheim Ducks", "anaheim-ducks"), "BOS": ("Boston Bruins", "boston-bruins"),
    "BUF": ("Buffalo Sabres", "buffalo-sabres"), "CGY": ("Calgary Flames", "calgary-flames"),
    "CAR": ("Carolina Hurricanes", "carolina-hurricanes"), "CHI": ("Chicago Blackhawks", "chicago-blackhawks"),
    "COL": ("Colorado Avalanche", "colorado-avalanche"), "CBJ": ("Columbus Blue Jackets", "columbus-blue-jackets"),
    "DAL": ("Dallas Stars", "dallas-stars"), "DET": ("Detroit Red Wings", "detroit-red-wings"),
    "EDM": ("Edmonton Oilers", "edmonton-oilers"), "FLA": ("Florida Panthers", "florida-panthers"),
    "LAK": ("Los Angeles Kings", "los-angeles-kings"), "MIN": ("Minnesota Wild", "minnesota-wild"),
    "MTL": ("Montreal Canadiens", "montreal-canadiens"), "NSH": ("Nashville Predators", "nashville-predators"),
    "NJD": ("New Jersey Devils", "new-jersey-devils"), "NYI": ("New York Islanders", "new-york-islanders"),
    "NYR": ("New York Rangers", "new-york-rangers"), "OTT": ("Ottawa Senators", "ottawa-senators"),
    "PHI": ("Philadelphia Flyers", "philadelphia-flyers"), "PIT": ("Pittsburgh Penguins", "pittsburgh-penguins"),
    "SJS": ("San Jose Sharks", "san-jose-sharks"), "SEA": ("Seattle Kraken", "seattle-kraken"),
    "STL": ("St. Louis Blues", "st-louis-blues"), "TBL": ("Tampa Bay Lightning", "tampa-bay-lightning"),
    "TOR": ("Toronto Maple Leafs", "toronto-maple-leafs"), "UTA": ("Utah Mammoth", "utah-mammoth"),
    "VAN": ("Vancouver Canucks", "vancouver-canucks"), "VGK": ("Vegas Golden Knights", "vegas-golden-knights"),
    "WSH": ("Washington Capitals", "washington-capitals"), "WPG": ("Winnipeg Jets", "winnipeg-jets"),
}
MP_CODES = {"L.A": "LAK", "N.J": "NJD", "S.J": "SJS", "T.B": "TBL"}
INJ = {"ir": "IR", "ltir": "LTIR", "out": "Out", "dtd": "DTD", "day-to-day": "DTD"}

LOG = {"ok": [], "fail": []}


def norm(s):
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", s.lower())


NAME2ABBR = {norm(v[0]): k for k, v in TEAMS.items()}
NAME2ABBR.update({norm("St Louis Blues"): "STL", norm("Utah Hockey Club"): "UTA", norm("Utah HC"): "UTA",
                  norm("Montréal Canadiens"): "MTL"})
SLUG2ABBR = {v[1]: k for k, v in TEAMS.items()}


def team_abbr(name):
    return NAME2ABBR.get(norm(name))


def get(url, kind="json", tries=3, label=None):
    label = label or url.split("?")[0]
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                hdr = dict(r.headers)
            txt = raw.decode("utf-8", "replace")
            if kind == "json":
                return json.loads(txt), hdr
            return txt, hdr
        except urllib.error.HTTPError as e:
            if e.code == 404:
                break
            time.sleep(3 * (i + 1))
        except Exception:
            time.sleep(3 * (i + 1))
    LOG["fail"].append(label)
    return None, {}


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t=None):
    return (t or now_utc()).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- архив результатов
def surname(full):
    s = str(full or "").strip()
    return s.split(". ", 1)[1] if ". " in s[:4] else s.split(" ")[-1]


def build_game(g):
    a, h = g["awayTeam"], g["homeTeam"]
    end = (g.get("gameOutcome") or {}).get("lastPeriodType") or (g.get("periodDescriptor") or {}).get("periodType") or "REG"
    goals, so = [], []
    for x in g.get("goals", []):
        per = (x.get("periodDescriptor") or {}).get("number") or x.get("period")
        ptype = (x.get("periodDescriptor") or {}).get("periodType")
        name = ((x.get("lastName") or {}).get("default")) or surname((x.get("name") or {}).get("default"))
        strength = x.get("strength") or "ev"
        if (x.get("goalModifier") or "") == "empty-net":
            strength = "en"
        ast = ",".join(((y.get("lastName") or {}).get("default")) or surname((y.get("name") or {}).get("default")) for y in x.get("assists", []))
        aid = ",".join(str(y.get("playerId") or "") for y in x.get("assists", []))
        # [фамилия, команда, тип, период, время, ассистенты, id автора, id ассистентов] — id различают однофамильцев (Ткачуки)
        row = [name, x.get("teamAbbrev") if isinstance(x.get("teamAbbrev"), str) else (x.get("teamAbbrev") or {}).get("default"),
               strength, per, x.get("timeInPeriod", ""), ast, x.get("playerId") or "", aid]
        (so if ptype == "SO" or per == 5 else goals).append(row)
    if end == "SO":
        win = a["abbrev"] if a["score"] > h["score"] else h["abbrev"]
        w = [x for x in so if x[1] == win]
        goals.append([(w[-1][0] if w else ""), win, "ev", 5, "00:00", "", (w[-1][6] if w else ""), ""])
    rec = dict(id=g["id"], date=g.get("gameDate"), away=a["abbrev"], home=h["abbrev"], **{"as": a["score"], "hs": h["score"]},
               end=end, sog=[a.get("sog"), h.get("sog")], goals=goals)
    if g.get("startTimeUTC"):
        now = now_utc()
        start = dt.datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00"))
        if dt.timedelta() <= now - start <= dt.timedelta(hours=5):
            rec["collected_at"] = iso(now)
            rec["goal_clips"] = {
                f"{(x.get('periodDescriptor') or {}).get('number') or x.get('period')}:{x.get('timeInPeriod')}": x["highlightClip"]
                for x in g.get("goals", []) if x.get("highlightClip")
            }
    if g.get("threeMinRecap"):
        rec["video"] = "https://www.nhl.com" + g["threeMinRecap"]
    if g.get("gameCenterLink"):
        rec["gc"] = "https://www.nhl.com" + g["gameCenterLink"]
    return rec


def game_extras(gid, rec, idname):
    """Командная статистика, три звезды и полная статистика игроков матча."""
    rr, _ = get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/right-rail", label=f"right-rail {gid}")
    if rr:
        st = {x["category"]: (x["awayValue"], x["homeValue"]) for x in rr.get("teamGameStats", [])}
        def pair(k, f=lambda v: v):
            v = st.get(k)
            return [f(v[0]), f(v[1])] if v else None
        stats = dict(sog=pair("sog"), pp=pair("powerPlay"), pim=pair("pim"), hits=pair("hits"),
                     fo=pair("faceoffWinningPctg", lambda v: round(float(v) * 100)), blk=pair("blockedShots"))
        rec["stats"] = {k: v for k, v in stats.items() if v is not None}
    land, _ = get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/landing", label=f"landing {gid}")
    if land:
        stars = (land.get("summary") or {}).get("threeStars") or []
        if stars:
            rec["stars"] = [f'{surname((s.get("name") or {}).get("default"))} ({s.get("teamAbbrev")})' for s in sorted(stars, key=lambda s: s.get("star", 9))]
    box, _ = get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/boxscore", label=f"boxscore {gid}")
    players = []
    if box:
        for side, key in (("away", "awayTeam"), ("home", "homeTeam")):
            team = rec[side]
            grp = (box.get("playerByGameStats") or {}).get(key) or {}
            for pos in ("forwards", "defense"):
                for p in grp.get(pos, []):
                    players.append(dict(name=idname.get(p.get("playerId")) or (p.get("name") or {}).get("default"), team=team,
                                        pos=p.get("position"), g=p.get("goals", 0), a=p.get("assists", 0), pm=p.get("plusMinus", 0),
                                        sog=p.get("sog", 0), hits=p.get("hits", 0), blk=p.get("blockedShots", 0), pim=p.get("pim", 0),
                                        toi=p.get("toi"), give=p.get("giveaways", 0), take=p.get("takeaways", 0)))
            for p in grp.get("goalies", []):
                if not p.get("shotsAgainst") and p.get("toi") in (None, "00:00"):
                    continue
                players.append(dict(name=idname.get(p.get("playerId")) or (p.get("name") or {}).get("default"), team=team, pos="G",
                                    saves=p.get("saves", 0), shots=p.get("shotsAgainst", 0), ga=p.get("goalsAgainst", 0),
                                    toi=p.get("toi"), starter=p.get("starter")))
    return players


def repair_protocols(data, archive, box, idname=None, refresh_ids=()):
    """An archived final can still be missing its player boxscore after an API failure."""
    day = data.get("results_date")
    if box.get("date") != day:
        box = dict(date=day, games=[])
    by_id = {g["id"]: g for g in box.get("games", [])}
    names = {int(str(path).rsplit("/", 1)[-1]): name for name, path in (data.get("heads") or {}).items()
             if str(path).rsplit("/", 1)[-1].isdigit()}
    names.update(idname or {})
    repaired = False
    for rec in archive.get("games", []):
        if rec.get("date") != day or ((by_id.get(rec["id"]) or {}).get("players") and rec["id"] not in refresh_ids):
            continue
        updated = dict(rec)
        players = game_extras(rec["id"], updated, names)
        if not players:
            LOG["fail"].append(f"протокол {rec['id']}: статистика игроков пока недоступна")
            continue
        rec.update(updated)
        by_id[rec["id"]] = dict(id=rec["id"], away=rec["away"], home=rec["home"],
                                score=f'{rec["as"]}:{rec["hs"]}', end=rec["end"],
                                stars=rec.get("stars", []), players=players)
        repaired = True
    box["games"] = list(by_id.values())
    return box, repaired


def update_archive(archive, yesterday, idname, data=None):
    have = {g["id"] for g in archive["games"]}
    last = max((g["date"] for g in archive["games"]), default=yesterday)
    d = dt.date.fromisoformat(last)
    end = dt.date.fromisoformat(yesterday)
    box = []
    while d <= end:
        day = d.isoformat()
        s, _ = get(f"https://api-web.nhle.com/v1/score/{day}", label=f"score {day}")
        status = score_status(day, s)
        if day == yesterday and status is not None and data is not None:
            data["results_status"] = status
        for g in (s or {}).get("games", []):
            if g.get("gameType") not in (2, 3) or g.get("gameState") not in ("OFF", "FINAL"):
                continue
            if g["id"] in have:
                continue
            rec = build_game(g)
            players = game_extras(g["id"], rec, idname)
            archive["games"].append(rec)
            have.add(g["id"])
            if day == yesterday:
                box.append(dict(id=rec["id"], away=rec["away"], home=rec["home"], score=f'{rec["as"]}:{rec["hs"]}', end=rec["end"],
                                stars=rec.get("stars", []), players=players))
        d += dt.timedelta(days=1)
    archive["games"].sort(key=lambda g: (g["date"], g["id"]))
    archive["updated"] = dt.date.today().isoformat()
    return box


# ---------------------------------------------------------------- таблица, статистика, ростеры
def standings():
    s, _ = get("https://api-web.nhle.com/v1/standings/now", label="standings")
    if not s:
        return None
    out = []
    for x in s.get("standings", []):
        out.append(dict(abbr=(x.get("teamAbbrev") or {}).get("default"), gp=x["gamesPlayed"], w=x["wins"], l=x["losses"],
                        otl=x["otLosses"], pts=x["points"], gf=x["goalFor"], ga=x["goalAgainst"],
                        l10=f'{x.get("l10Wins", 0)}-{x.get("l10Losses", 0)}-{x.get("l10OtLosses", 0)}',
                        streak=f'{x.get("streakCode", "")}{x.get("streakCount", "")}', div=x.get("divisionName"),
                        logo=x.get("teamLogo")))
    return out


def club_stats(teams=TEAMS):
    skaters, goalies, idname = [], [], {}
    for t in teams:
        c, _ = get(f"https://api-web.nhle.com/v1/club-stats/{t}/now", label=f"club-stats {t}")
        if not c:
            continue
        for p in c.get("skaters", []):
            nm = f'{p["firstName"]["default"]} {p["lastName"]["default"]}'
            idname[p["playerId"]] = nm
            skaters.append(dict(team=t, name=nm, pos=p.get("positionCode"), gp=p.get("gamesPlayed", 0), g=p.get("goals", 0),
                                a=p.get("assists", 0), pts=p.get("points", 0), pm=p.get("plusMinus", 0),
                                toi=round((p.get("avgTimeOnIcePerGame") or 0) / 60, 1), toi_s=int(round(p.get("avgTimeOnIcePerGame") or 0))))
        for p in c.get("goalies", []):
            nm = f'{p["firstName"]["default"]} {p["lastName"]["default"]}'
            idname[p["playerId"]] = nm
            goalies.append(dict(team=t, name=nm, gp=p.get("gamesPlayed", 0), w=p.get("wins", 0), l=p.get("losses", 0),
                                otl=p.get("overtimeLosses", 0), sv=round(p.get("savePercentage") or 0, 3),
                                gaa=round(p.get("goalsAgainstAverage") or 0, 2), so=p.get("shutouts", 0)))
    return skaters, goalies, idname


def refresh_player_stats(data, clubs=None):
    if clubs is None:
        skaters, goalies, idname = club_stats()
    else:
        skaters, goalies, idname = club_stats(sorted(clubs))
    if skaters:
        for field, fresh in (("skaters", skaters), ("goalies", goalies)):
            updated = {row["team"] for row in fresh}
            data[field] = [row for row in data.get(field, []) if row["team"] not in updated] + fresh
        data["leaders"] = leaders(data["skaters"])
    return idname


def teams_behind_archive(standings_rows, archive):
    played = {}
    for g in archive.get("games", []):
        if str(g["id"])[4:6] == "02":
            for team in (g["away"], g["home"]):
                played[team] = played.get(team, 0) + 1
    return {row["abbr"] for row in standings_rows if row["gp"] < played.get(row["abbr"], 0)}


def leaders(skaters):
    out = {}
    for k in ("points", "goals", "assists"):
        f = {"points": "pts", "goals": "g", "assists": "a"}[k]
        rows = sorted((s for s in skaters if s[f] > 0), key=lambda s: (-s[f], s["gp"], s["name"]))[:25]
        out[k] = [dict(name=s["name"], team=s["team"], pos=s["pos"], v=s[f]) for s in rows]
    return out


BIO = {}   # имя → [рост см, вес кг, дата рождения, страна (ISO-3)] — заполняет rosters()


def rosters():
    numbers, russians, seen, heads, ppos = {}, [], {}, {}, {}
    for t in TEAMS:
        r, _ = get(f"https://api-web.nhle.com/v1/roster/{t}/current", label=f"roster {t}")
        if not r:
            continue
        for grp in ("forwards", "defensemen", "goalies"):
            for p in r.get(grp, []):
                nm = f'{p["firstName"]["default"]} {p["lastName"]["default"]}'
                hs = str(p.get("headshot") or "")
                if "/mugs/nhl/" in hs:
                    heads[nm] = hs.split("/mugs/nhl/")[1].rsplit(".", 1)[0]
                BIO[nm] = [p.get("heightInCentimeters"), p.get("weightInKilograms"), p.get("birthDate"), p.get("birthCountry")]
                pc, sc = p.get("positionCode"), p.get("shootsCatches")
                ppos[nm] = {"L": "LW", "R": "RW", "C": "C", "G": "G"}.get(pc) or ("LD" if sc == "L" else "RD" if sc == "R" else "D")
                num, pos = p.get("sweaterNumber"), p.get("positionCode")
                if num is None:
                    continue
                if nm in seen and seen[nm] != (t, pos):
                    numbers[f"{nm}|{pos}"] = num
                    op = seen[nm]
                    numbers.setdefault(f"{nm}|{op[1]}", numbers.get(nm))
                else:
                    numbers[nm] = num
                seen[nm] = (t, pos)
                if p.get("birthCountry") == "RUS":
                    russians.append(dict(name=nm, team=t))
    return numbers, russians, heads, ppos


# ---------------------------------------------------------------- DailyFaceoff
def next_data(html):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
    return json.loads(m.group(1))["props"]["pageProps"] if m else None


def dfo_team(t):
    html, _ = get(f"https://www.dailyfaceoff.com/teams/{TEAMS[t][1]}/line-combinations", kind="text", label=f"dfo {t}")
    pp = next_data(html)
    if not pp or not pp.get("combinations"):
        if html is not None:
            LOG["fail"].append(f"dfo-parse {t}")
        return None
    c = pp["combinations"]
    by = {}
    for p in c.get("players", []):
        by.setdefault(p.get("groupIdentifier"), []).append(p)
    order = {"lw": 0, "c": 1, "rw": 2, "ld": 0, "rd": 1, "g1": 0, "g2": 1, "sk1": 0, "sk2": 1, "sk3": 2, "sk4": 3, "sk5": 4}
    def names(g):
        return [p["name"] for p in sorted(by.get(g, []), key=lambda p: order.get(p.get("positionIdentifier"), 9))]
    # Игрок стоит в составе DailyFaceoff в нескольких группах (звено, большинство 1/2, травмы) — по разу в каждой.
    # Одна запись на игрока, с самым строгим статусом: LTIR > IR > Out > DTD.
    sev = {"LTIR": 4, "IR": 3, "Out": 2, "DTD": 1}
    best = {}
    for p in c.get("players", []):
        st = (p.get("injuryStatus") or "").lower()
        status = INJ.get(st, st.upper()) if st else ("DTD" if p.get("gameTimeDecision") else None)
        if not status:
            continue
        k = (p.get("name") or "").strip().lower()
        if k not in best or sev.get(status, 0) > sev.get(best[k]["status"], 0):
            best[k] = dict(name=p["name"], status=status)
    inj = list(best.values())
    return dict(abbr=t, team=TEAMS[t][0], updated=c.get("updatedAt"),
                forwards=[names(f"f{i}") for i in range(1, 5) if by.get(f"f{i}")],
                defense=[names(f"d{i}") for i in range(1, 4) if by.get(f"d{i}")],
                goalies=names("g"), pp1=names("pp1"), pp2=names("pp2"), injuries=inj, extras=[],
                source=f'DailyFaceoff{(" / " + c["sourceName"]) if c.get("sourceName") else ""}')


def dfo_goalies(day):
    html, _ = get(f"https://www.dailyfaceoff.com/starting-goalies/{day}", kind="text", label=f"dfo-goalies {day}")
    pp = next_data(html)
    out = {}
    for g in (pp or {}).get("data", []) or []:
        for side in ("home", "away"):
            t = SLUG2ABBR.get(g.get(f"{side}TeamSlug")) or team_abbr(g.get(f"{side}TeamName"))
            nm = g.get(f"{side}GoalieName")
            if not t or not nm:
                continue
            strength = str(g.get(f"{side}NewsStrengthName") or "").lower()
            out[t] = (nm, "подтв." if strength.strip() == "confirmed" else "не подтв.")
    return out


# ---------------------------------------------------------------- статистика команд и MoneyPuck
def team_summary():
    s, _ = get(f"https://api.nhle.com/stats/rest/en/team/summary?cayenneExp=seasonId={SEASON_ID}%20and%20gameTypeId=2", label="team-summary")
    out = {}
    for x in (s or {}).get("data", []):
        t = team_abbr(x.get("teamFullName"))
        if not t:
            continue
        pct = lambda v: round((v or 0) * 100, 1)
        out[t] = dict(gp=x.get("gamesPlayed"), gf_pg=round(x.get("goalsForPerGame") or 0, 2), ga_pg=round(x.get("goalsAgainstPerGame") or 0, 2),
                      sf_pg=round(x.get("shotsForPerGame") or 0, 1), sa_pg=round(x.get("shotsAgainstPerGame") or 0, 1),
                      pp_pct=pct(x.get("powerPlayPct")), pk_pct=pct(x.get("penaltyKillPct")), fo_pct=pct(x.get("faceoffWinPct")))
    return out


def mp_csv(kind):
    txt, _ = get(f"https://moneypuck.com/moneypuck/playerData/seasonSummary/{MP_SEASON}/regular/{kind}.csv", kind="text", label=f"moneypuck {kind}")
    if not txt:
        return []
    return list(csv.DictReader(io.StringIO(txt)))


MP_BAD = []   # нечитаемые поля MoneyPuck за этот сбор — в лог, а не нулём в данные


def f(x, where=""):
    """Число из CSV MoneyPuck. Пусто или мусор → None (раньше 0.0, и ошибка выглядела как настоящий ноль)."""
    try:
        v = float(x)
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError
        return v
    except Exception:
        if where:
            MP_BAD.append(where)
        return None


def rnd(v, n=2):
    return None if v is None else round(v, n)


def num(v):
    return None if v is None else int(v)


def moneypuck():
    team_xg, goalie_xg, skater_xg = {}, {}, {}
    del MP_BAD[:]
    rows = mp_csv("teams")
    by = {}
    for r in rows:
        t = MP_CODES.get(r.get("team"), r.get("team"))
        by.setdefault(t, {})[r.get("situation")] = r
    for t, s in by.items():
        a, e = s.get("all"), s.get("5on5")
        if not a or t not in TEAMS:
            continue
        gp, xgf, xga = f(a.get("games_played"), f"{t} gp"), f(a.get("xGoalsFor"), f"{t} xgf"), f(a.get("xGoalsAgainst"), f"{t} xga")
        if gp is None or xgf is None or xga is None:
            continue   # без основы команда в team_xg не попадает; модель при <30 командах считает по голам и ставит метку
        xp = f(a.get("xGoalsPercentage"), f"{t} xg_pct")
        x = dict(gp=int(gp), xgf=round(xgf, 2), xga=round(xga, 2), xg_pct=None if xp is None else round(xp * 100, 1),
                 gf=num(f(a.get("goalsFor"), f"{t} gf")), ga=num(f(a.get("goalsAgainst"), f"{t} ga")),
                 ld_xgf=rnd(f(a.get("lowDangerxGoalsFor"), f"{t} ld_xgf")), ld_xga=rnd(f(a.get("lowDangerxGoalsAgainst"), f"{t} ld_xga")))
        if e:
            xp5 = f(e.get("xGoalsPercentage"), f"{t} xg_pct_5v5")
            x.update(xgf_5v5=rnd(f(e.get("xGoalsFor"), f"{t} xgf_5v5")), xga_5v5=rnd(f(e.get("xGoalsAgainst"), f"{t} xga_5v5")),
                     xg_pct_5v5=None if xp5 is None else round(xp5 * 100, 1),
                     cf_5v5=num(f(e.get("shotAttemptsFor"), f"{t} cf_5v5")), ca_5v5=num(f(e.get("shotAttemptsAgainst"), f"{t} ca_5v5")))
        team_xg[t] = x
    for r in mp_csv("goalies"):
        if r.get("situation") != "all":
            continue
        nm = r.get("name") or "?"
        gp, xga, ga = f(r.get("games_played"), f"вр {nm}"), f(r.get("xGoals"), f"вр {nm}"), f(r.get("goals"), f"вр {nm}")
        if None in (gp, xga, ga):
            continue
        goalie_xg[nm] = dict(team=MP_CODES.get(r["team"], r["team"]), gp=int(gp), xga=round(xga, 2), ga=int(ga))
    for r in mp_csv("skaters"):
        if r.get("situation") != "all":
            continue
        nm = r.get("name") or "?"
        gp, ixg = f(r.get("games_played"), f"ип {nm}"), f(r.get("I_F_xGoals"), f"ип {nm}")
        if None in (gp, ixg):
            continue
        skater_xg[nm] = dict(team=MP_CODES.get(r["team"], r["team"]), gp=int(gp), ixg=round(ixg, 2))
    if MP_BAD:
        print(f"MoneyPuck: нечитаемых полей {len(MP_BAD)}: {', '.join(MP_BAD[:12])}{' …' if len(MP_BAD) > 12 else ''}", file=sys.stderr)
    return team_xg, goalie_xg, skater_xg


# ---------------------------------------------------------------- кэфы
def odds_events():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        LOG["fail"].append("odds: нет ключа")
        return None, None
    t = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (f"https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/?apiKey={key}&regions=eu&markets=h2h,totals"
           f"&oddsFormat=decimal&dateFormat=iso&commenceTimeFrom={t}")
    ev, hdr = get(url, label="odds")
    rem = {k.lower(): v for k, v in hdr.items()}.get("x-requests-remaining")
    return ev, rem


def book_lines(ev):
    """Pinnacle (двухисходный, с ОТ), 1xBet и Марафон (трёхисходные, основное время)."""
    home, away = ev["home_team"], ev["away_team"]
    res = {}
    for b in ev.get("bookmakers", []):
        m = {mk["key"]: mk for mk in b.get("markets", [])}
        h2h = {o["name"]: o["price"] for o in (m.get("h2h") or {}).get("outcomes", [])}
        tot = {o["name"].lower(): o for o in (m.get("totals") or {}).get("outcomes", [])}
        x = {}
        if home in h2h and away in h2h:
            x.update(home=h2h[home], away=h2h[away])
            if "Draw" in h2h:
                x["draw"] = h2h["Draw"]
        if "over" in tot and "under" in tot:
            x.update(total=tot["over"].get("point"), over=tot["over"]["price"], under=tot["under"]["price"])
        if x:
            res[b["key"]] = x
    out = {}
    pin = res.get("pinnacle")
    if not pin or "draw" in pin:
        pin = next((res[k] for k in ("betonlineag", "matchbook", "williamhill", "betsson") if k in res and "draw" not in res[k]), None)
        src = next((k for k in ("betonlineag", "matchbook", "williamhill", "betsson") if k in res and "draw" not in res[k]), None)
    else:
        src = "Pinnacle"
    if pin:
        out["odds"] = dict(away=pin.get("away"), home=pin.get("home"), total=pin.get("total"), over=pin.get("over"),
                           under=pin.get("under"), source=src)
    if "onexbet" in res:
        o = res["onexbet"]
        out["odds_1x"] = {k: o.get(k) for k in ("home", "draw", "away", "total", "over", "under") if o.get(k) is not None}
    books = {k: res[k] for k in ("marathonbet",) if k in res}
    if books:
        out["books"] = books
    return out


def match_odds(events, games):
    """events → {game_id: {odds, odds_1x, books}} по командам и времени начала (±8 ч)."""
    res = {}
    for ev in events or []:
        a, h = team_abbr(ev.get("away_team")), team_abbr(ev.get("home_team"))
        try:
            ct = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
        except Exception:
            continue
        for g in games:
            if g["away"] == a and g["home"] == h:
                st = dt.datetime.fromisoformat(g["start"].replace("Z", "+00:00"))
                if abs((st - ct).total_seconds()) < 8 * 3600:
                    res[g["id"]] = book_lines(ev)
    return res


# ---------------------------------------------------------------- журнал (оценка результатов)
def grade_journal(journal, archive):
    by = {(g["date"], g["away"], g["home"]): g for g in archive["games"]}
    by2 = {(g["away"], g["home"]): g for g in archive["games"]}
    def find(date, a, h):
        return by.get((date, a, h)) or (by2.get((a, h)) if date is None else None)
    def sc(g):
        return f'{g["as"]}:{g["hs"]}' + (" ОТ" if g["end"] == "OT" else " Б" if g["end"] == "SO" else "")
    def win(leg, g):
        side = leg.get("side") or ("home" if leg.get("pick") == g["home"] else "away")
        return (g["hs"] > g["as"]) == (side == "home")
    for j in journal:
        if j.get("result") is not None:
            continue
        t = j.get("type")
        if t == "express":
            gs = [find(j["date"], l["away"], l["home"]) for l in j.get("legs", [])]
            if not gs or any(g is None for g in gs):
                continue
            j["result"] = "hit" if all(win(l, g) for l, g in zip(j["legs"], gs)) else "miss"
            j["score"] = "; ".join(sc(g) for g in gs)
            continue
        g = find(j.get("date"), j.get("away"), j.get("home"))
        if not g:
            continue
        j["score"] = sc(g)
        if t in ("win", "sure"):
            j["result"] = "hit" if win(j, g) else "miss"
        elif t == "total":
            tot = g["as"] + g["hs"]
            line = float(j.get("line"))
            side = j.get("side") or ("over" if "Б" in str(j.get("pick")) else "under")
            j["result"] = "void" if tot == line else ("hit" if (tot > line) == (side in ("over", "больше")) else "miss")


# ---------------------------------------------------------------- расписание
TEXT_KEYS = ("factors", "pick", "pick_side", "lean", "total_pick", "pick_am", "pick_side_am", "total_pick_am", "pick_changed",
             "goalie_changed")


def schedule(today):
    s, _ = get(f"https://api-web.nhle.com/v1/schedule/{today}", label="schedule")
    week = []
    for d in (s or {}).get("gameWeek", []):
        for g in d.get("games", []):
            if g.get("gameType") not in (2, 3):
                continue
            x = dict(date=d["date"], id=g["id"], away=g["awayTeam"]["abbrev"], home=g["homeTeam"]["abbrev"], start=g["startTimeUTC"])
            if g.get("neutralSite"):
                x["neutral"] = True
            week.append(x)
    return week


def run_model(frozen_ids=()):
    rc = os.system(f'python3 "{ROOT}/scripts/model.py" "{SITE}/archive.json" "{SITE}/data.json" "{ROOT}/scripts/prior.json" > "{SITE}/model.json.tmp"')
    if rc == 0 and os.path.getsize(f"{SITE}/model.json.tmp") > 100:
        if frozen_ids:
            current = load(f"{SITE}/model.json.tmp", None)
            if not isinstance(current, dict) or not isinstance(current.get("games"), list):
                LOG["fail"].append("model: некорректный результат")
                os.remove(f"{SITE}/model.json.tmp")
                return
            previous = load(f"{SITE}/model.json", {})
            old = {g["id"]: g for g in previous.get("games", [])}
            current["games"] = [old[g["id"]] if g["id"] in frozen_ids else g for g in current["games"]
                                if g["id"] not in frozen_ids or g["id"] in old]
            save(f"{SITE}/model.json.tmp", current)
        os.replace(f"{SITE}/model.json.tmp", f"{SITE}/model.json")
        LOG["ok"].append("model")
    else:
        LOG["fail"].append("model")
        try:
            os.remove(f"{SITE}/model.json.tmp")
        except OSError:
            pass


# ---------------------------------------------------------------- режимы
def am():
    data = load(f"{SITE}/data.json", {})
    archive = load(f"{SITE}/archive.json", {"season": "2026-27", "games": []})
    now_et = now_utc().astimezone(ET)
    today = now_et.date().isoformat()
    yesterday = (now_et.date() - dt.timedelta(days=1)).isoformat()

    idname = refresh_player_stats(data)
    if idname:
        LOG["ok"].append("club-stats")
    box = update_archive(archive, yesterday, idname, data)
    cur = load(f"{SITE}/box.json", {})
    if box and cur.get("date") == yesterday:   # часть матчей уже добавил ночной сбор
        ids = {b["id"] for b in box}
        box = [b for b in cur.get("games", []) if b["id"] not in ids] + box
    if not box and (cur.get("date") != yesterday or not cur.get("games")):
        for g in [g for g in archive["games"] if g["date"] == yesterday]:
            players = game_extras(g["id"], dict(g), idname)
            box.append(dict(id=g["id"], away=g["away"], home=g["home"], score=f'{g["as"]}:{g["hs"]}', end=g["end"],
                            stars=g.get("stars", []), players=players))
    if box or cur.get("date") != yesterday:
        save(f"{SITE}/box.json", dict(date=yesterday, games=box))
    LOG["ok"].append(f"archive +{len(box)}")
    data["results_date"] = yesterday
    official = data.get("results_status") or {}
    refresh_ids = {b["id"] for b in cur.get("games", [])} if (
        cur.get("date") == yesterday and official.get("date") == yesterday
        and set(official.get("scheduled_ids") or []) == set(official.get("finished_ids") or [])
    ) else set()
    protocols, repaired = repair_protocols(data, archive, load(f"{SITE}/box.json", {}), idname, refresh_ids)
    if repaired:
        save(f"{SITE}/box.json", protocols)
    refresh_daily(data, archive, protocols)

    st = standings()
    if st:
        data["standings"] = st
        LOG["ok"].append("standings")
    numbers, russians, heads, ppos = rosters()
    if len(numbers) > 500:
        data["numbers"], data["russians"] = numbers, russians
    if len(heads) > 500:
        data["heads"] = heads
    if len(ppos) > 500:
        data["ppos"] = ppos
        LOG["ok"].append("rosters")
    if len(BIO) > 500:
        data["bio"] = BIO

    teams = dict(data.get("teams") or {})
    for t in TEAMS:
        x = dfo_team(t)
        if x:
            teams[t] = x
        time.sleep(0.5)
    data["teams"] = teams

    ts = team_summary()
    if len(ts) >= 30:
        data["team_stats"], data["team_stats_updated"] = ts, iso()
        LOG["ok"].append("team-summary")
    txg, gxg, sxg = moneypuck()
    if len(txg) >= 30:
        data["team_xg"], data["team_xg_updated"] = txg, iso()
        LOG["ok"].append("moneypuck teams")
    if gxg:
        data["goalie_xg"] = gxg
    if sxg:
        data["skater_xg"] = sxg

    week = schedule(today)
    frozen_ids = set()
    if week:
        old_up = {u["id"]: u for u in data.get("upcoming", [])}
        days = sorted({w["date"] for w in week if w["date"] >= today})
        up_day = days[0] if days else today
        upcoming = []
        for w in week:
            if w["date"] != up_day:
                continue
            u = dict(w)
            for k in TEXT_KEYS:
                if k in (old_up.get(w["id"]) or {}):
                    u[k] = old_up[w["id"]][k]
            upcoming.append(u)
        gl = dfo_goalies(up_day)
        collected_at = now_utc()
        frozen_ids = {w["id"] for w in week if dt.datetime.fromisoformat(w["start"]) <= collected_at}
        for u in upcoming:
            if u["id"] in frozen_ids:
                old = old_up.get(u["id"]) or {}
                u.update({k: old[k] for k in ("goalies", "odds", "odds_am", "odds_1x", "books") if k in old})
            else:
                u["goalies"] = [f"{gl[t][0]} ({gl[t][1]})" if t in gl else "не объявлен" for t in (u["away"], u["home"])]
        data["week"], data["upcoming"], data["upcoming_date"] = week, upcoming, up_day
        LOG["ok"].append(f"schedule {len(week)}")

        ev, rem = odds_events()
        if ev is not None:
            m = match_odds(ev, week)
            for lst in (data["upcoming"], data["week"]):
                for g in lst:
                    if g["id"] in frozen_ids:
                        continue
                    for k in ("odds", "odds_1x", "books"):
                        g.pop(k, None)
                    g.update(m.get(g["id"], {}))
            data["odds_updated"] = data["week_odds_updated"] = iso()
            data["odds_remaining"] = rem
            LOG["ok"].append(f"odds {len(m)} матчей, осталось {rem}")

    grade_journal(data.get("journal", []), archive)
    data["generated"] = iso()
    data["fetch"] = dict(mode="am", t=iso(), ok=LOG["ok"], fail=LOG["fail"])
    save(f"{SITE}/archive.json", archive)
    save(f"{SITE}/data.json", data)
    run_model(frozen_ids)
    sure_signals(data)
    save(f"{SITE}/data.json", data)
    edge_run(yesterday)
    weekly_run()
    preview_data(data)
    try:
        import media
        media.highlights(get, data, archive, yesterday, LOG)
    except Exception as ex:
        LOG["fail"].append(f"highlights: {ex!r}"[:200])
    save(f"{SITE}/data.json", data)
    data["fetch"] = dict(mode="am", t=iso(), ok=LOG["ok"], fail=LOG["fail"])
    save(f"{SITE}/data.json", data)


def preview_data(data):
    """Предыстория матчей вечера для превью (сайт и Telegram): data.preview[id] из gamecenter НХЛ (landing + right-rail)."""
    def nm(x):
        f, l = (x.get("firstName") or {}).get("default", ""), (x.get("lastName") or {}).get("default", "")
        return f"{f} {l}".strip()
    out = {}
    for u in data.get("upcoming") or []:
        gid = u["id"]
        land, _ = get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/landing", label=f"preview {gid}")
        rail, _ = get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/right-rail", label=f"preview rail {gid}")
        if not land and not rail:
            continue
        p = {}
        mu = (land or {}).get("matchup") or {}
        lead = {}
        for c in (mu.get("skaterComparison") or {}).get("leaders") or []:
            lead[c.get("category")] = {side: dict(name=nm(c.get(f"{side}Leader") or {}), value=(c.get(f"{side}Leader") or {}).get("value"))
                                       for side in ("away", "home") if c.get(f"{side}Leader")}
        if lead:
            p["leaders_last5"] = lead
        gk = {}
        for side in ("away", "home"):
            g = ((mu.get("goalieComparison") or {}).get(f"{side}Team") or {})
            if g:
                gk[side] = dict(team=g.get("teamTotals"), goalies=[dict(name=nm(x), gp=x.get("gamesPlayed"), record=x.get("record"),
                                                                       gaa=x.get("gaa"), sv=x.get("savePctg"), so=x.get("shutouts"))
                                                                  for x in (g.get("leaders") or [])[:2]])
        if gk:
            p["goalies"] = gk
        r = rail or {}
        p["series"] = [dict(date=x.get("gameDate"), away=(x.get("awayTeam") or {}).get("abbrev"), home=(x.get("homeTeam") or {}).get("abbrev"),
                            away_score=(x.get("awayTeam") or {}).get("score"), home_score=(x.get("homeTeam") or {}).get("score"),
                            end=(x.get("gameOutcome") or {}).get("lastPeriodType"), state=x.get("gameState"))
                       for x in r.get("seasonSeries") or []]
        p["series_wins"] = r.get("seasonSeriesWins")
        l10 = r.get("last10Record") or {}
        p["last10"] = {side: dict(record=(l10.get(f"{side}Team") or {}).get("record"), streak=f"{(l10.get(f'{side}Team') or {}).get('streakType', '')}{(l10.get(f'{side}Team') or {}).get('streak', '')}")
                       for side in ("away", "home") if l10.get(f"{side}Team")}
        ts = r.get("teamSeasonStats") or {}
        p["team_stats"] = {side: ts.get(f"{side}Team") for side in ("away", "home") if ts.get(f"{side}Team")}
        gi = r.get("gameInfo") or {}
        p["coaches"] = {side: ((gi.get(f"{side}Team") or {}).get("headCoach") or {}).get("default") for side in ("away", "home")}
        out[str(gid)] = p
    if out:
        data["preview"] = out
        LOG["ok"].append(f"preview {len(out)}")


def weekly_run():
    """«Итоги недели»: цифры за 7 игровых дней → site/weekly.json (scripts/weekly.py). Без сети."""
    try:
        import weekly
        weekly.run(LOG, SITE, ROOT)
    except Exception as ex:
        LOG["fail"].append(f"weekly: {ex!r}"[:200])


def edge_run(night):
    """NHL EDGE → site/edge.json с находками дня (scripts/edge.py). Сбой не мешает остальному сбору."""
    try:
        import edge
        edge.run(get, LOG, SITE, ROOT, night)
    except Exception as ex:
        LOG["fail"].append(f"edge: {ex!r}"[:200])


def pm():
    data = load(f"{SITE}/data.json", {})
    lines = load(f"{SITE}/lines.json", {"games": []})
    now = now_utc()
    upcoming = data.get("upcoming", [])
    pending = [u for u in upcoming if dt.datetime.fromisoformat(u["start"].replace("Z", "+00:00")) > now]
    if not pending:
        LOG["ok"].append("pm: все матчи уже начались")
        return False
    gl = dfo_goalies(data.get("upcoming_date"))
    teams = dict(data.get("teams") or {})
    for t in sorted({t for u in pending for t in (u["away"], u["home"])}):
        x = dfo_team(t)
        if x:
            teams[t] = x
        time.sleep(0.5)
    data["teams"] = teams
    if not any(x.get("logo") for x in data.get("standings") or []):
        st = standings()
        if st:
            data["standings"] = st
    if not data.get("heads") or not data.get("ppos"):
        _, _, heads, ppos = rosters()
        if len(heads) > 500:
            data["heads"], data["ppos"] = heads, ppos

    ev, rem = odds_events()
    cutoff = now_utc()
    pending = [u for u in pending if dt.datetime.fromisoformat(u["start"]) > cutoff]
    if not pending:
        LOG["ok"].append("pm: матчи начались во время сбора")
        return False
    for u in pending:
        old = (u.get("goalies") or []) + ["не объявлен"] * 2
        old_names = [str(x).split(" (")[0] for x in old[:2]]
        new = [f"{gl[t][0]} ({gl[t][1]})" if t in gl else old[i] for i, t in enumerate((u["away"], u["home"]))]
        if [x.split(" (")[0] for x in new] != old_names and all(o and o != "не объявлен" for o in old_names):
            u["goalie_changed"] = True
        u["goalies"] = new
    if ev is not None:
        m = match_odds(ev, data.get("week", []))
        t = iso()
        by_id = {g["id"]: g for g in lines["games"]}
        for u in pending:
            new = m.get(u["id"])
            if not new or "odds" not in new:
                continue
            rec = by_id.get(u["id"]) or dict(id=u["id"], date=u.get("date"), away=u["away"], home=u["home"], start=u["start"])
            rec.setdefault("open", dict(u.get("odds") or {}, t=data.get("odds_updated")))
            rec["late"] = dict(new["odds"], t=t)
            rec.setdefault("pick_am", u.get("pick_side"))
            if u.get("total_pick"):
                rec.setdefault("total_pick_am", {k: u["total_pick"].get(k) for k in ("side", "line")})
            if u["id"] not in by_id:
                lines["games"].append(rec)
            u.setdefault("odds_am", u.get("odds"))
            u.update(new)
        up_ids = {u["id"] for u in data.get("upcoming", [])}
        for w in data.get("week", []):
            if w["id"] in up_ids or w["id"] not in m:
                continue
            for k in ("odds", "odds_1x", "books"):
                w.pop(k, None)
            w.update(m[w["id"]])
        lines["updated"] = t
        data["odds_updated"] = data["week_odds_updated"] = t
        data["odds_remaining"] = rem
        LOG["ok"].append(f"late odds {len(m)}, осталось {rem}")
    data["lines_updated"] = iso()
    data["fetch"] = dict(mode="pm", t=iso(), ok=LOG["ok"], fail=LOG["fail"])
    save(f"{SITE}/lines.json", lines)
    save(f"{SITE}/data.json", data)
    run_model({u["id"] for u in upcoming if u not in pending})
    auto_texts(data, evening=True)
    data["fetch"] = dict(mode="pm", t=iso(), ok=LOG["ok"], fail=LOG["fail"])
    save(f"{SITE}/data.json", data)
    return True


def sure_signals(data, evening=False):
    """Сигнал «уверенный фаворит» в журнал (scripts/texts.py → sure_journal): утром записать, вечером уточнить или снять."""
    try:
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import texts
        n = texts.sure_journal(data, load(f"{SITE}/model.json", {}), evening=evening)
        LOG["ok"].append(f"уверенный фаворит: {n}")
    except Exception as e:
        LOG["fail"].append(f"уверенный фаворит: {e}")


def auto_texts(data, evening=False):
    """Тексты без ИИ (scripts/texts.py): запасное утро, если тексты Claude не вышли; вечером — финальный прогноз."""
    try:
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import texts
        model = load(f"{SITE}/model.json", {})
        archive = load(f"{SITE}/archive.json", {"games": []})
        box = load(f"{SITE}/box.json", {})
        if texts.fallback(data, model, archive, box):
            save(f"{SITE}/archive.json", archive)
            LOG["ok"].append("запасные тексты")
        if evening:
            n, c = texts.final(data, model)
            LOG["ok"].append(f"финал: {n} матчей, изменений {c}")
    except Exception as e:
        LOG["fail"].append(f"тексты: {e}")


SNAP_KEYS = ("upcoming", "upcoming_date", "week", "standings", "skaters", "goalies", "teams", "team_stats", "team_xg",
             "goalie_xg", "skater_xg", "coach_changes", "odds_updated")


def snapshot(mode):
    """Снимок входных данных и прогнозов на момент сбора — для честной проверки вариантов модели на живом сезоне."""
    import gzip
    data = load(f"{SITE}/data.json", {})
    model = load(f"{SITE}/model.json", {})
    snap = dict(t=iso(), mode=mode, data={k: data.get(k) for k in SNAP_KEYS},
                model={k: model.get(k) for k in ("generated", "games", "horizon", "league")})
    os.makedirs(f"{ROOT}/history", exist_ok=True)
    day = now_utc().astimezone(ET).date().isoformat()
    with gzip.open(f"{ROOT}/history/{day}_{mode}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False, separators=(",", ":"))
    LOG["ok"].append("snapshot")


def news_images(data=None):
    """Главное фото статьи-источника (og:image) для новостей без картинки — показываем со ссылкой и подписью источника."""
    import html as _h
    own = data is None
    data = data if data is not None else load(f"{SITE}/data.json", {})
    n = 0
    for x in data.get("news") or []:
        if x.get("image") or not x.get("url"):
            continue
        page, _ = get(x["url"], kind="text", tries=2, label=f"og:image {x['url'][:60]}")
        if not page:
            continue
        m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*content=["\']([^"\']+)', page, re.I) or \
            re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)', page, re.I)
        if m:
            x["image"] = _h.unescape(m.group(1))
            x.setdefault("image_source", x.get("source"))
            n += 1
    if own and n:
        save(f"{SITE}/data.json", data)
    LOG["ok"].append(f"news images +{n}")
    return n


# ---------- история: данные НХЛ и свободные фото по запросу (trigger/hist) ----------
def hist():
    """Строки trigger/hist: «player <id>» — карьера игрока (api-web.nhle.com landing);
    «teams» — итоги всех команд по сезонам с 2005/06 (регулярка и плей-офф);
    «photos <запрос>» — свободные фото с Wikimedia Commons (лицензия и автор).
    Результат — site/hist/*.json для задачи «История»."""
    import urllib.parse
    os.makedirs(f"{SITE}/hist", exist_ok=True)
    try:
        lines = [l.strip() for l in open("trigger/hist", encoding="utf-8") if l.strip() and not l.startswith("#")]
    except Exception:
        lines = []
    for line in lines:
        kind, _, arg = line.partition(" ")
        arg = arg.strip()
        if kind == "player" and arg.isdigit():
            j, _ = get(f"https://api-web.nhle.com/v1/player/{arg}/landing")
            if j:
                save(f"{SITE}/hist/player-{arg}.json", j)
                LOG["ok"].append(f"hist player {arg}")
        elif kind == "teams":
            out = {}
            for gt in (2, 3):
                url = ("https://api.nhle.com/stats/rest/en/team/summary?isAggregate=false&isGame=false&limit=-1"
                       f"&cayenneExp=gameTypeId={gt}%20and%20seasonId%3E=20052006")
                j, _ = get(url)
                if j and j.get("data"):
                    out["regular" if gt == 2 else "playoffs"] = j["data"]
            if out:
                save(f"{SITE}/hist/teams.json", out)
                LOG["ok"].append("hist teams")
        elif kind == "url" and arg:
            name, _, url = arg.partition(" ")
            j, _ = get(url.strip())
            if j is not None:
                save(f"{SITE}/hist/raw-{re.sub(r'[^a-z0-9_-]+', '-', name.lower())}.json", j)
                LOG["ok"].append(f"hist url {name}")
        elif kind == "photos" and arg:
            q = urllib.parse.quote(arg)
            url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search"
                   f"&gsrsearch={q}&gsrnamespace=6&gsrlimit=20&prop=imageinfo&iiprop=url%7Cextmetadata%7Csize&iiurlwidth=1400")
            j, err = None, ""
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "NHL-STATS.RU/1.0 (https://levastak.github.io/nhl-svodka/; GitHub Levastak/nhl-svodka) python-urllib"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    j = json.loads(r.read().decode("utf-8", "replace"))
            except Exception as e:
                err = repr(e)[:200]
            res = []
            for pg in ((j or {}).get("query", {}).get("pages", {}) or {}).values():
                ii = (pg.get("imageinfo") or [{}])[0]
                md = ii.get("extmetadata", {})
                val = lambda k: re.sub("<[^>]+>", "", (md.get(k) or {}).get("value", "")).strip()
                lic = val("LicenseShortName")
                ok = bool(re.search(r"CC|Public domain|PD|GFDL", lic, re.I)) and ii.get("width", 0) >= 700 \
                    and bool(re.search(r"\.(jpe?g|png|webp|tiff?)$", ii.get("url", "").split("?")[0], re.I))
                res.append(dict(ok=ok, title=pg.get("title"), url=(ii.get("thumburl") or ii.get("url") or "").split("?")[0], page=(ii.get("descriptionurl") or "").split("?")[0],
                                author=val("Artist")[:120], license=lic, date=val("DateTimeOriginal")[:20],
                                desc=val("ImageDescription")[:200], w=ii.get("width"), h=ii.get("height")))
            res.sort(key=lambda x: (not x["ok"], -(x["w"] or 0)))
            slug = re.sub(r"[^a-z0-9]+", "-", arg.lower()).strip("-")
            npages = len(((j or {}).get("query", {}) or {}).get("pages", {}) or {})
            save(f"{SITE}/hist/photos-{slug}.json", dict(query=arg, found=npages, error=err, photos=res))
            LOG["ok"].append(f"hist photos {arg}: {len(res)}")


def night():
    """Ночной сбор (каждые 15 минут, пока идут матчи): если закончился новый матч —
    архив, протокол, таблица, статистика игроков и лидеры, журнал. Модель, кэфы и тексты не трогает.
    Возвращает True, если что-то изменилось."""
    data = load(f"{SITE}/data.json", {})
    archive = load(f"{SITE}/archive.json", {"season": "2026-27", "games": []})
    have = {g["id"] for g in archive["games"]}
    now_et = now_utc().astimezone(ET)
    old_status = data.get("results_status")
    statuses = {}
    new = []
    for d in (now_et.date() - dt.timedelta(days=1), now_et.date()):
        day = d.isoformat()
        sc, _ = get(f"https://api-web.nhle.com/v1/score/{day}", label=f"score {day}")
        status = score_status(day, sc)
        if status is not None:
            statuses[day] = status
        for g in (sc or {}).get("games", []):
            if g.get("gameType") in (2, 3) and g.get("gameState") in ("OFF", "FINAL") and g["id"] not in have:
                new.append((day, g))
    if not new:
        rd = data.get("results_date")
        if rd in statuses:
            data["results_status"] = statuses[rd]
        protocols, repaired = repair_protocols(data, archive, load(f"{SITE}/box.json", {}))
        if repaired:
            save(f"{SITE}/box.json", protocols)
            save(f"{SITE}/archive.json", archive)
        changed = refresh_daily(data, archive, protocols)
        lagging = teams_behind_archive(data.get("standings", []), archive)
        if lagging:
            st = standings()
            refreshed = lagging - teams_behind_archive(st or [], archive)
            if st and len(st) == len(data["standings"]) and refreshed:
                if refresh_player_stats(data, refreshed):
                    data["standings"] = st
                    changed = True
                    LOG["ok"].append(f"night: догнали таблицу и статистику {', '.join(sorted(refreshed))}")
        changed = changed or repaired or data.get("results_status") != old_status
        if changed:
            data["generated"] = iso()
            save(f"{SITE}/data.json", data)
        LOG["ok"].append("night: новых матчей нет")
        return changed
    idname = refresh_player_stats(data)
    slate = max(day for day, _ in new)
    cur = load(f"{SITE}/box.json", {})
    box = list(cur.get("games", [])) if cur.get("date") == slate else []
    for day, g in new:
        rec = build_game(g)
        players = game_extras(g["id"], rec, idname)
        archive["games"].append(rec)
        if day == slate:
            box = [b for b in box if b["id"] != rec["id"]] + [dict(id=rec["id"], away=rec["away"], home=rec["home"],
                   score=f'{rec["as"]}:{rec["hs"]}', end=rec["end"], stars=rec.get("stars", []), players=players)]
    archive["games"].sort(key=lambda g: (g["date"], g["id"]))
    data["results_date"] = slate
    if slate in statuses:
        data["results_status"] = statuses[slate]
    protocols, _ = repair_protocols(data, archive, dict(date=slate, games=box), idname)
    save(f"{SITE}/box.json", protocols)
    refresh_daily(data, archive, protocols)
    st = standings()
    if st:
        data["standings"] = st
    ts = team_summary()
    if len(ts) >= 30:
        data["team_stats"], data["team_stats_updated"] = ts, iso()
    grade_journal(data.get("journal", []), archive)
    data["generated"] = iso()
    data["night"] = dict(t=iso(), games=[g["id"] for _, g in new])
    save(f"{SITE}/archive.json", archive)
    save(f"{SITE}/data.json", data)
    LOG["ok"].append(f"night: +{len(new)} матчей")
    return True


# ---------- история клубов и карьеры игроков (раз в неделю: режим weekly) ----------
def team_history():
    """site/hist/franchises.json: по каждому клубу — все сезоны (очки, место, плей-офф), Кубки Стэнли и финалы."""
    fr, _ = get("https://api.nhle.com/stats/rest/en/franchise?sort=fullName&include=lastSeason.id&include=firstSeason.id")
    cup, _ = get("https://records.nhl.com/site/api/award-details?cayenneExp=trophyId=1&sort=seasonId&dir=DESC")
    cup = (cup or {}).get("data", []) if isinstance(cup, dict) else (cup or [])
    team_cups = [x for x in cup if x.get("playerId") is None]
    out = {}
    for f in (fr or {}).get("data", []):
        if f.get("lastSeason"):
            continue
        ab = team_abbr(f["fullName"])
        if not ab:
            continue
        rows, _ = get(f"https://records.nhl.com/site/api/franchise-season-results?cayenneExp=franchiseId={f['id']}&sort=seasonId&dir=DESC")
        rows = (rows or {}).get("data", []) if isinstance(rows, dict) else (rows or [])
        tids = {r.get("teamId") for r in rows}
        reg = {r["seasonId"]: r for r in rows if r.get("gameTypeId") == 2}
        po = {r["seasonId"]: r for r in rows if r.get("gameTypeId") == 3}
        seasons = []
        for sid in sorted(reg, reverse=True):
            r, q = reg[sid], po.get(sid) or {}
            seasons.append(dict(s=sid, team=r.get("teamName"), gp=r.get("gamesPlayed"), w=r.get("wins"), l=r.get("losses"),
                                otl=r.get("overtimeLosses"), t=r.get("ties"), pts=r.get("points"), gf=r.get("goals"), ga=r.get("goalsAgainst"),
                                div=r.get("divisionSequence"), divn=r.get("divisionName"), lg=r.get("leagueSequence"),
                                po=bool(r.get("inPlayoffs")), rd=q.get("playoffRound"), title=q.get("seriesTitle"), dec=q.get("decision"),
                                pw=q.get("wins"), pl=q.get("losses")))
        cups = sorted({x["seasonId"] for x in team_cups if x.get("status") == "WINNER" and x.get("teamId") in tids})
        finals = sorted({x["seasonId"] for x in team_cups if x.get("status") == "RUNNER_UP" and x.get("teamId") in tids})
        out[ab] = dict(franchise=f["id"], first=(f.get("firstSeason") or {}).get("id"), cups=cups, finals=finals, seasons=seasons[:30])
        time.sleep(0.3)
    if len(out) >= 30:
        save(f"{SITE}/hist/franchises.json", out)
        LOG["ok"].append(f"team history {len(out)}")
    return cup


def player_careers(cup_rows=None):
    """site/p/<id>.json по каждому игроку текущих составов: биография, сезоны, трофеи, драфт, Кубки Стэнли."""
    data = load(f"{SITE}/data.json", {})
    heads = data.get("heads") or {}
    cups = {}
    for x in cup_rows or []:
        if x.get("status") == "WINNER" and x.get("playerId"):
            cups.setdefault(x["playerId"], []).append(dict(s=x["seasonId"], team=x.get("fullName")))
    os.makedirs(f"{SITE}/p", exist_ok=True)
    n = 0
    for name, h in heads.items():
        pid = str(h).rsplit("/", 1)[-1]
        if not pid.isdigit():
            continue
        j, _ = get(f"https://api-web.nhle.com/v1/player/{pid}/landing", label=f"player {pid}")
        if not j:
            continue
        d = lambda v: (v or {}).get("default") if isinstance(v, dict) else v
        st = []
        for x in j.get("seasonTotals", []):
            st.append({k: v for k, v in dict(s=x.get("season"), lg=x.get("leagueAbbrev"), team=d(x.get("teamName")), gt=x.get("gameTypeId"),
                       gp=x.get("gamesPlayed"), g=x.get("goals"), a=x.get("assists"), pts=x.get("points"), pm=x.get("plusMinus"),
                       pim=x.get("pim"), w=x.get("wins"), l=x.get("losses"), otl=x.get("otLosses"), gaa=x.get("goalsAgainstAvg"),
                       sv=x.get("savePctg"), so=x.get("shutouts")).items() if v is not None})
        aw = [dict(t=d(a.get("trophy")), s=[x.get("seasonId") for x in a.get("seasons", [])]) for a in j.get("awards", []) or []]
        out = dict(id=int(pid), name=name, first=d(j.get("firstName")), last=d(j.get("lastName")), born=j.get("birthDate"),
                   city=d(j.get("birthCity")), country=j.get("birthCountry"), h=j.get("heightInCentimeters"), w=j.get("weightInKilograms"),
                   shoots=j.get("shootsCatches"), pos=j.get("position"), num=j.get("sweaterNumber"), draft=j.get("draftDetails"),
                   hof=j.get("inHHOF"), top100=j.get("inTop100AllTime"), hero=j.get("heroImage"), awards=aw,
                   cups=cups.get(int(pid), []), career=j.get("careerTotals"), seasons=st)
        save(f"{SITE}/p/{pid}.json", out)
        n += 1
        time.sleep(0.15)
    LOG["ok"].append(f"players {n}")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "am"
    if mode == "roster":
        d = load(f"{SITE}/data.json", {})
        numbers, russians, heads, ppos = rosters()
        if len(ppos) > 500:
            d["numbers"], d["russians"], d["heads"], d["ppos"] = numbers, russians, heads, ppos
        if len(BIO) > 500:
            d["bio"] = BIO
            save(f"{SITE}/data.json", d)
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "weekly":
        player_careers(team_history())
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "night":
        night()
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "hist":
        hist()
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "ids":
        # разово: дописать id игроков к голам архива (различать однофамильцев)
        arc = load(f"{SITE}/archive.json", {"games": []})
        byid = {g["id"]: g for g in arc["games"]}
        n = 0
        for day in sorted({g["date"] for g in arc["games"]}):
            sc, _ = get(f"https://api-web.nhle.com/v1/score/{day}", label=f"score {day}")
            for g in (sc or {}).get("games", []):
                if g["id"] in byid and g.get("goals"):
                    byid[g["id"]]["goals"] = build_game(g)["goals"]
                    n += 1
        save(f"{SITE}/archive.json", arc)
        LOG["ok"].append(f"ids: {n} матчей")
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "auto":
        d = load(f"{SITE}/data.json", {})
        auto_texts(d)
        save(f"{SITE}/data.json", d)
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "week":
        weekly_run()
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "highlights":
        import media
        d = load(f"{SITE}/data.json", {})
        media.highlights(get, d, load(f"{SITE}/archive.json", {"games": []}), d.get("results_date"), LOG)
        save(f"{SITE}/data.json", d)
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "preview":
        d = load(f"{SITE}/data.json", {})
        preview_data(d)
        save(f"{SITE}/data.json", d)
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "edge":
        edge_run((now_utc().astimezone(ET).date() - dt.timedelta(days=1)).isoformat())
        d = load(f"{SITE}/data.json", {})
        d.setdefault("fetch", {})["edge"] = dict(t=iso(), ok=LOG["ok"], fail=LOG["fail"])
        save(f"{SITE}/data.json", d)
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if mode == "img":
        news_images()
        print(json.dumps(LOG, ensure_ascii=False))
        sys.exit(0)
    if {"am": am, "pm": pm}[mode]() is not False:
        news_images()
        snapshot(mode)
    print(json.dumps(LOG, ensure_ascii=False))
