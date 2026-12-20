"""
NHL PARIS v3 : design premium, paris de l'IA, ticket
-----------------------------------------------------
Installation : pip install streamlit pandas requests anthropic
Lancement    : streamlit run nhl_paris.py
Données      : API officielle NHL (api-web.nhle.com), gratuite, sans clé.
Option IA    : secret ANTHROPIC_API_KEY pour l'analyse rédigée par Claude.
"""
import html as _html
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

BASE = "https://api-web.nhle.com/v1"
PARIS = ZoneInfo("Europe/Paris")
NY = ZoneInfo("America/New_York")
FAV_FILE = "favoris_nhl.json"
CACHE_TTL = 600  # 10 min

W_L5, W_L10, W_L15, W_SAISON = 0.20, 0.30, 0.20, 0.30

CATS = {
    "⚽ Buteurs": dict(key="goals", thr=1, unit="but", season="S_buts", sname="buts"),
    "🎯 Passeurs": dict(key="assists", thr=1, unit="passe", season="S_passes", sname="passes"),
    "⭐ Points": dict(key="points", thr=1, unit="point", season="S_pts", sname="points"),
    "🔫 Tirs": dict(key="shots", thr=3, unit="tir", season="S_tirs", sname="tirs"),
}

# marché -> (colonne proba, colonne forme, proba mini par défaut)
MARKETS = {
    "⚽ Buteur": ("p_but", "f_but", 15),
    "🎯 Passeur": ("p_passe", "f_passe", 25),
    "⭐ 1+ point": ("p_point", "f_point", 35),
    "🔫 3+ tirs": ("p_tirs", "f_tirs", 50),
}

# paris de l'IA : (titre, marché affiché, colonne proba, type, couleur, colonnes de tri)
PICK_DEFS = [
    ("🛡️ Le plus sûr", "1+ point", "p_point", "point", "#22c55e", ["p_point"]),
    ("⚽ Buteur du soir", "Buteur", "p_but", "but", "#f59e0b", ["p_but"]),
    ("🎯 Passeur du soir", "Passeur", "p_passe", "passe", "#38bdf8", ["p_passe"]),
    ("🔫 Machine à tirs", "3+ tirs", "p_tirs", "tirs", "#a78bfa", ["p_tirs"]),
    ("🔥 Joueur en feu", "1+ point", "p_point", "point", "#ef4444", ["f_point", "p_point"]),
    ("🚀 Pari osé", "Buteur", "p_but", "but", "#e879f9", ["f_but", "p_but"]),
]

# modèles de ticket par match : liste des paris à placer
TEMPLATES = {
    "1 buteur": ["but"],
    "2 buteurs": ["but", "but"],
    "3 buteurs": ["but", "but", "but"],
    "1 passeur": ["passe"],
    "2 passeurs": ["passe", "passe"],
    "1 buteur + 1 passeur": ["but", "passe"],
    "2 buteurs + 1 passeur": ["but", "but", "passe"],
    "1 buteur + 1 tireur (3+ tirs)": ["but", "tirs"],
    "1 joueur à 1+ point": ["point"],
    "Aucun pari sur ce match": [],
}
SLOT = {
    "but": ("p_but", "⚽ Buteur"),
    "passe": ("p_passe", "🎯 Passeur"),
    "point": ("p_point", "⭐ 1+ point"),
    "tirs": ("p_tirs", "🔫 3+ tirs"),
}

st.set_page_config(page_title="NHL Paris", page_icon="🏒", layout="centered", initial_sidebar_state="collapsed")

CSS = """
<style>
.block-container{padding-top:.8rem;padding-bottom:5rem;max-width:720px}
.hero{background:linear-gradient(135deg,#0b3b6f 0%,#1d4ed8 48%,#7c3aed 100%);border-radius:24px;padding:18px 18px 14px;margin-bottom:12px;color:#fff;box-shadow:0 12px 30px rgba(29,78,216,.35)}
.hero .t{font-size:1.75rem;font-weight:900;letter-spacing:-.5px;line-height:1.1}
.hero .s{opacity:.85;font-size:.85rem;margin-top:3px}
.stats{display:flex;gap:8px;margin-top:14px}
.stat{flex:1;background:rgba(255,255,255,.15);border-radius:14px;padding:8px 6px;text-align:center}
.stat b{display:block;font-size:1.2rem;color:#fff}
.stat span{font-size:.68rem;opacity:.9;color:#fff}
.sec{display:flex;align-items:center;gap:9px;font-weight:800;font-size:1.12rem;margin:20px 0 9px}
.sec:before{content:"";width:5px;height:22px;border-radius:3px;background:linear-gradient(#38bdf8,#22c55e)}
.sub{opacity:.65;font-size:.82rem;margin:-4px 0 10px}
.card{background:linear-gradient(145deg,#171f35,#0e1424);border:1px solid rgba(255,255,255,.09);border-radius:20px;padding:14px;margin-bottom:11px;color:#e8ecf4;box-shadow:0 6px 18px rgba(0,0,0,.22)}
.card b{color:#fff}
.row{display:flex;justify-content:space-between;align-items:center;gap:10px}
.who{display:flex;align-items:center;gap:11px;min-width:0}
.avatar{width:50px;height:50px;border-radius:50%;object-fit:cover;background:#222b44;border:3px solid #38bdf8;flex:none}
.logo{width:50px;height:50px;border-radius:50%;background:#fff;padding:5px;object-fit:contain}
.tm{display:flex;flex-direction:column;align-items:center;gap:5px;width:84px;font-weight:800;color:#fff}
.mid{text-align:center}
.time{font-size:1.55rem;font-weight:900;color:#fff;line-height:1}
.score{font-size:1.7rem;font-weight:900;color:#fff;line-height:1}
.muted{color:#8a94ab;font-size:.78rem}
.big{font-size:1.7rem;font-weight:900;line-height:1;text-align:right;color:#fff}
.big small{display:block;font-size:.68rem;font-weight:500;color:#8a94ab;margin-top:5px}
.rank{font-size:.95rem;margin-right:4px}
.dots{margin:10px 0 7px 0;line-height:1}
.dot{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:4px;background:#2a3350}
.dot.on{background:#22c55e;box-shadow:0 0 8px rgba(34,197,94,.7)}
.bar{height:7px;background:#2a3350;border-radius:5px;margin:7px 0}
.bar>div{height:7px;border-radius:5px;background:linear-gradient(90deg,#38bdf8,#22c55e)}
.badge{display:inline-block;padding:3px 10px;border-radius:99px;font-size:.72rem;font-weight:800}
.b-fut{background:rgba(56,189,248,.18);color:#38bdf8}
.b-live{background:rgba(239,68,68,.22);color:#f87171}
.b-end{background:rgba(255,255,255,.1);color:#aab3c7}
.chip{display:inline-block;padding:4px 11px;border-radius:99px;font-size:.78rem;font-weight:800}
.pickname{font-size:1.08rem;font-weight:800;color:#fff}
.ring{width:66px;height:66px;border-radius:50%;display:flex;align-items:center;justify-content:center;flex:none}
.ring i{width:51px;height:51px;border-radius:50%;background:#0e1424;display:flex;align-items:center;justify-content:center;font-style:normal;font-weight:900;font-size:1rem;color:#fff}
.why{margin-top:11px;padding:8px 10px;border-radius:12px;background:rgba(255,255,255,.06);font-size:.8rem;color:#c8cfdf}
.hint{margin-top:9px;font-size:.8rem;color:#c8cfdf}
.hint b{color:#22c55e}
.tag{display:inline-block;margin:3px 6px 0 0;padding:2px 9px;border-radius:9px;background:rgba(255,255,255,.09);font-size:.72rem;color:#c8cfdf}
.leg{display:flex;justify-content:space-between;gap:8px;padding:7px 0;border-bottom:1px solid rgba(255,255,255,.07);font-size:.88rem}
.leg:last-of-type{border-bottom:none}
.combo{border-color:rgba(250,204,21,.5);background:linear-gradient(145deg,#2a2410,#14110a)}
.ticket{border-color:rgba(34,197,94,.55);background:linear-gradient(145deg,#10281c,#0b160f)}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


def esc(x):
    return _html.escape(str(x))


# ----------------------------------------------------------------------------
# API NHL
# ----------------------------------------------------------------------------
@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def api(path: str):
    r = requests.get(BASE + path, timeout=20)
    r.raise_for_status()
    return r.json()


def safe_api(path, default):
    try:
        return api(path)
    except Exception:
        return default


def games_of_day(d: date):
    data = safe_api(f"/schedule/{d.isoformat()}", {})
    for day in data.get("gameWeek", []):
        if day.get("date") == d.isoformat():
            return day.get("games", [])
    return []


def games_map(games):
    m = {}
    for g in games:
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        m[a] = (h, False)
        m[h] = (a, True)
    return m


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def goals_against_per_game():
    data = safe_api("/standings/now", {})
    ga = {}
    for t in data.get("standings", []):
        ab = t["teamAbbrev"]["default"]
        gp = t.get("gamesPlayed", 0) or 1
        ga[ab] = t.get("goalAgainst", t.get("goalsAgainst", 0)) / gp
    avg = sum(ga.values()) / len(ga) if ga else 3.0
    return ga, avg


def fetch_log(pid):
    return safe_api(f"/player/{pid}/game-log/now", {}).get("gameLog", [])


@st.cache_data(ttl=CACHE_TTL, show_spinner="Chargement des joueurs et de leurs derniers matchs…")
def load_players(teams: tuple, top_k: int):
    rows = []
    for t in teams:
        sk = safe_api(f"/club-stats/{t}/now", {}).get("skaters", [])
        sk = [s for s in sk if s.get("gamesPlayed", 0) >= 5]
        sk.sort(key=lambda s: s.get("points", 0), reverse=True)
        for s in sk[:top_k]:
            rows.append(
                {
                    "id": s["playerId"],
                    "Joueur": f'{s["firstName"]["default"]} {s["lastName"]["default"]}',
                    "Équipe": t,
                    "Pos": s.get("positionCode", ""),
                    "Photo": s.get("headshot", ""),
                    "GP": s.get("gamesPlayed", 0),
                    "S_buts": s.get("goals", 0),
                    "S_passes": s.get("assists", 0),
                    "S_pts": s.get("points", 0),
                    "S_tirs": s.get("shots", 0),
                }
            )
    with ThreadPoolExecutor(16) as ex:
        logs = list(ex.map(fetch_log, [r["id"] for r in rows]))
    return rows, {r["id"]: lg for r, lg in zip(rows, logs)}


# ----------------------------------------------------------------------------
# Stats & modèle
# ----------------------------------------------------------------------------
def avg(log, key):
    return sum(x.get(key, 0) for x in log) / len(log) if log else 0.0


def stats_for(log, cfg, n):
    w = log[:n]
    k = len(w)
    vals = [x.get(cfg["key"], 0) for x in w]
    total = sum(vals)
    hits = sum(1 for v in vals if v >= cfg["thr"])
    return {
        "k": k,
        "total": total,
        "hits": hits,
        "pct": 100 * hits / k if k else 0,
        "avg": total / k if k else 0,
        "dots": [v >= cfg["thr"] for v in vals][::-1],  # ancien -> récent
    }


def blended(log, key, season_total, gp):
    return (
        W_L5 * avg(log[:5], key)
        + W_L10 * avg(log[:10], key)
        + W_L15 * avg(log[:15], key)
        + W_SAISON * (season_total / max(gp, 1))
    )


def poisson_at_least(lam, k):
    return 1 - sum(math.exp(-lam) * lam**i / math.factorial(i) for i in range(k))


def projections(rows, logs, gmap):
    ga, ga_avg = goals_against_per_game()
    out = []
    for r in rows:
        if r["Équipe"] not in gmap:
            continue
        lg = logs.get(r["id"], [])
        if len(lg) < 5:
            continue
        opp, home = gmap[r["Équipe"]]
        f = min(1.25, max(0.80, ga.get(opp, ga_avg) / ga_avg)) * (1.03 if home else 0.97)
        lam_g = blended(lg, "goals", r["S_buts"], r["GP"]) * f
        lam_a = blended(lg, "assists", r["S_passes"], r["GP"]) * f
        lam_p = blended(lg, "points", r["S_pts"], r["GP"]) * f
        lam_s = blended(lg, "shots", r["S_tirs"], r["GP"]) * (1.03 if home else 0.97)
        out.append(
            {
                "id": r["id"],
                "Joueur": r["Joueur"],
                "Équipe": r["Équipe"],
                "Adv": opp,
                "Match": ("vs " if home else "@ ") + opp,
                "home": home,
                "ga_opp": ga.get(opp, ga_avg),
                "ga_avg": ga_avg,
                "Photo": r["Photo"],
                "p_but": 100 * (1 - math.exp(-lam_g)),
                "p_passe": 100 * (1 - math.exp(-lam_a)),
                "p_point": 100 * (1 - math.exp(-lam_p)),
                "p_tirs": 100 * poisson_at_least(lam_s, 3),
                "f_but": sum(x.get("goals", 0) for x in lg[:5]),
                "f_passe": sum(x.get("assists", 0) for x in lg[:5]),
                "f_point": sum(x.get("points", 0) for x in lg[:5]),
                "f_tirs": avg(lg[:5], "shots"),
                "tirs_att": lam_s,
            }
        )
    return pd.DataFrame(out)


def reason(r, kind):
    b = []
    if kind == "but" and r["f_but"] >= 1:
        b.append(f'{int(r["f_but"])} but(s) sur ses 5 derniers matchs')
    elif kind == "passe" and r["f_passe"] >= 1:
        b.append(f'{int(r["f_passe"])} passe(s) sur ses 5 derniers matchs')
    elif kind == "point" and r["f_point"] >= 1:
        b.append(f'{int(r["f_point"])} point(s) sur ses 5 derniers matchs')
    elif kind == "tirs":
        b.append(f'{r["f_tirs"]:.1f} tirs/match sur ses 5 derniers matchs')
    if r["ga_opp"] >= r["ga_avg"] * 1.05:
        b.append(f'défense adverse perméable ({r["ga_opp"]:.1f} buts encaissés/match)')
    if r["home"]:
        b.append("joue à domicile")
    if not b:
        b.append("forme régulière sur la saison")
    return " · ".join(b[:3])


def ai_picks(proj):
    picks, used = [], set()
    for titre, marche, pcol, kind, color, sortcols in PICK_DEFS:
        d = proj[~proj["id"].isin(used)]
        if d.empty:
            d = proj
        row = d.sort_values(sortcols, ascending=False).iloc[0]
        used.add(row["id"])
        picks.append((titre, marche, pcol, kind, color, row))
    return picks


def ai_combo(proj, legs=3):
    out, seen = [], set()
    for _, r in proj.sort_values("p_point", ascending=False).iterrows():
        key = tuple(sorted([r["Équipe"], r["Adv"]]))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) == legs:
            break
    return out


# ----------------------------------------------------------------------------
# Favoris
# ----------------------------------------------------------------------------
def load_favs():
    try:
        with open(FAV_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_favs(favs):
    try:
        with open(FAV_FILE, "w", encoding="utf-8") as f:
            json.dump(favs, f, ensure_ascii=False)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Composants visuels
# ----------------------------------------------------------------------------
def nav(options, key):
    if hasattr(st, "segmented_control"):
        v = st.segmented_control("nav", options, default=options[0], key=key, label_visibility="collapsed")
        return v or options[0]
    return st.radio("nav", options, horizontal=True, key=key, label_visibility="collapsed")


def section(titre, sous=""):
    st.markdown(f'<div class="sec">{esc(titre)}</div>', unsafe_allow_html=True)
    if sous:
        st.markdown(f'<div class="sub">{esc(sous)}</div>', unsafe_allow_html=True)


def avatar(url, color="#38bdf8"):
    if url:
        return f'<img class="avatar" style="border-color:{color}" src="{esc(url)}">'
    return f'<div class="avatar" style="border-color:{color}"></div>'


def ring(p, color):
    return f'<div class="ring" style="background:conic-gradient({color} {p:.0f}%,rgba(255,255,255,.12) 0)"><i>{p:.0f}%</i></div>'


def game_card(g):
    a, h = g["awayTeam"], g["homeTeam"]
    try:
        heure = datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00")).astimezone(PARIS).strftime("%H:%M")
    except Exception:
        heure = "?"
    etat = g.get("gameState", "")
    if etat in ("LIVE", "CRIT"):
        badge = '<span class="badge b-live">● EN DIRECT</span>'
    elif etat in ("FINAL", "OFF"):
        badge = '<span class="badge b-end">Terminé</span>'
    else:
        badge = '<span class="badge b-fut">À venir</span>'

    def team(t):
        logo = f'<img class="logo" src="{esc(t.get("logo", ""))}">' if t.get("logo") else '<div class="logo"></div>'
        return f'<div class="tm">{logo}<span>{esc(t["abbrev"])}</span></div>'

    if a.get("score") is not None and h.get("score") is not None:
        mid = f'<div class="score">{a["score"]} - {h["score"]}</div>'
    else:
        mid = f'<div class="time">{esc(heure)}</div>'
    st.markdown(
        f'<div class="card"><div class="row">{team(a)}<div class="mid">{mid}<div style="margin-top:7px">{badge}</div>'
        f'<div class="muted" style="margin-top:5px">heure de Paris</div></div>{team(h)}</div></div>',
        unsafe_allow_html=True,
    )


def player_card(r, s, cfg, tag, fav, rank=None):
    pct = s["pct"]
    col = "#22c55e" if pct >= 60 else ("#f59e0b" if pct >= 35 else "#38bdf8")
    medal = ""
    if rank:
        medal = '<span class="rank">' + {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, f"#{rank}") + "</span>"
    star = " ⭐" if fav else ""
    if cfg["key"] == "shots":
        big, bigsub = f'{s["avg"]:.1f}', "tirs / match"
        line = f'{s["hits"]}/{s["k"]} matchs à 3+ tirs'
    else:
        big, bigsub = f'{s["total"]}', f'{cfg["unit"]}s en {s["k"]} m.'
        line = f'{s["hits"]}/{s["k"]} matchs avec {cfg["unit"]}'
    dots = "".join(f'<span class="dot{" on" if d else ""}"></span>' for d in s["dots"])
    saison = f'saison : {r[cfg["season"]]} {cfg["sname"]} en {r["GP"]} m.'
    tag_html = f'<span class="tag">{esc(tag)}</span>' if tag else ""
    st.markdown(
        f'<div class="card"><div class="row"><div class="who">{avatar(r.get("Photo"), col)}<div>'
        f'<div>{medal}<b>{esc(r["Joueur"])}{star}</b></div>'
        f'<div class="muted">{esc(r["Équipe"])} · {esc(r["Pos"])}</div>{tag_html}</div></div>'
        f'<div class="big">{big}<small>{bigsub}</small></div></div>'
        f'<div class="dots">{dots}</div><div class="bar"><div style="width:{pct:.0f}%"></div></div>'
        f'<div class="muted">{pct:.0f}% · {esc(line)} · {esc(saison)}</div></div>',
        unsafe_allow_html=True,
    )


def ai_card(titre, marche, pcol, kind, color, r):
    prob = r[pcol]
    cj = 100 / prob
    st.markdown(
        f'<div class="card" style="border-color:{color}66">'
        f'<div class="row"><span class="chip" style="background:{color}26;color:{color}">{esc(titre)}</span>'
        f'<span class="muted">{esc(r["Équipe"])} {esc(r["Match"])}</span></div>'
        f'<div class="row" style="margin-top:12px"><div class="who">{avatar(r["Photo"], color)}'
        f'<div><div class="pickname">{esc(r["Joueur"])}</div><div class="muted">Pari : {esc(marche)}</div></div></div>'
        f'{ring(prob, color)}</div>'
        f'<div class="why">💡 {esc(reason(r, kind))}</div>'
        f'<div class="hint">Cote juste <b>{cj:.2f}</b> · à jouer si la cote Winamax est <b>supérieure à {cj:.2f}</b></div></div>',
        unsafe_allow_html=True,
    )


def combo_card(legs):
    prob = 1.0
    lines = ""
    for r in legs:
        prob *= r["p_point"] / 100
        lines += (
            f'<div class="leg"><span><b>{esc(r["Joueur"])}</b> <span class="muted">{esc(r["Équipe"])} {esc(r["Match"])}</span></span>'
            f'<span>1+ point · <b>{r["p_point"]:.0f}%</b></span></div>'
        )
    st.markdown(
        f'<div class="card combo"><div class="row"><span class="chip" style="background:#facc1526;color:#facc15">🎟️ Combiné de l\'IA</span>'
        f'<span class="muted">{len(legs)} matchs différents</span></div>'
        f'<div style="margin-top:8px">{lines}</div>'
        f'<div class="row" style="margin-top:10px"><div class="muted">Chance de tout réussir</div><div class="big">{prob * 100:.0f}%'
        f'<small>cote juste {1 / prob:.2f}</small></div></div>'
        f'<div class="hint">Un combiné rapporte plus mais réussit moins souvent. Mise petit.</div></div>',
        unsafe_allow_html=True,
    )


def ticket_builder(proj, games):
    section(
        "🧩 Construis ton ticket par match",
        "Choisis le type de pari (ex. 2 buteurs, 1 buteur + 1 passeur). L'IA place les meilleurs joueurs, tu peux les changer.",
    )
    names = list(TEMPLATES)
    base = st.selectbox("Pour chaque match :", names[:-1], index=0)
    par_match = st.checkbox("Choisir un type de pari différent pour chaque match")

    all_legs = []
    for g in games:
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        gid = f"{a}{h}"
        tpl = base
        if par_match:
            tpl = st.selectbox(f"{a} @ {h}", names, index=names.index(base), key=f"tpl_{gid}")
        slots = TEMPLATES[tpl]
        dm = proj[proj["Équipe"].isin([a, h])]
        if not slots or dm.empty:
            continue
        st.markdown(f'<div class="muted" style="margin:10px 0 2px">{esc(a)} @ {esc(h)} · {esc(tpl)}</div>', unsafe_allow_html=True)
        used, chosen = set(), []
        for i, kind in enumerate(slots):
            pcol, label = SLOT[kind]
            cand = dm[~dm["id"].isin(used)].sort_values(pcol, ascending=False).head(8)
            if cand.empty:
                break

            def fmt(ix, cand=cand, pcol=pcol):
                return f'{cand.loc[ix, "Joueur"]} ({cand.loc[ix, "Équipe"]}) · {cand.loc[ix, pcol]:.0f}%'

            ix = st.selectbox(
                f"{label} n°{i + 1}", list(cand.index), format_func=fmt, key=f"slot_{gid}_{tpl}_{i}"
            )
            used.add(cand.loc[ix, "id"])
            chosen.append((kind, cand.loc[ix]))

        lines = ""
        for kind, r in chosen:
            pcol, label = SLOT[kind]
            all_legs.append(r[pcol])
            lines += (
                f'<div class="leg"><span><b>{esc(r["Joueur"])}</b> <span class="muted">{esc(r["Équipe"])}</span></span>'
                f'<span>{esc(label)} · <b>{r[pcol]:.0f}%</b></span></div>'
            )
        st.markdown(
            f'<div class="card"><div class="muted">{esc(a)} @ {esc(h)}</div>{lines}</div>', unsafe_allow_html=True
        )

    if not all_legs:
        st.info("Aucun pari dans ton ticket pour l'instant.")
        return

    prob = 1.0
    for p in all_legs:
        prob *= p / 100
    c1, c2 = st.columns(2)
    mise = c1.number_input("Mise (€)", min_value=1.0, max_value=1000.0, value=10.0, step=1.0)
    cote_w = c2.number_input("Cote totale Winamax (optionnel)", min_value=0.0, max_value=10000.0, value=0.0, step=0.5)

    extra = ""
    if cote_w > 1:
        ev = prob * cote_w - 1
        verdict = "✅ Value : la cote paye plus que le risque" if ev > 0 else "❌ Cote trop basse par rapport au risque"
        extra = (
            f'<div class="hint">Gain potentiel <b>{mise * cote_w:.2f} €</b> pour {mise:.0f} € misés · '
            f'gain moyen {ev * 100:+.0f}%<br>{verdict}</div>'
        )
    else:
        extra = f'<div class="hint">Si Winamax paye plus de <b>{1 / prob:.2f}</b>, c\'est une value. Tape la cote pour vérifier.</div>'
    risque = '<div class="hint">⚠️ Ticket très risqué : peu de chances de tout réussir.</div>' if prob < 0.05 else ""
    st.markdown(
        f'<div class="card ticket"><div class="muted">🎫 Ton ticket · {len(all_legs)} sélection(s)</div>'
        f'<div class="row" style="margin-top:6px"><div><b style="font-size:1.1rem">Cote juste {1 / prob:.2f}</b>'
        f'<div class="muted">Chance de tout réussir ≈ {prob * 100:.1f}%</div></div>'
        f'<div class="big">{prob * 100:.0f}%<small>réussite</small></div></div>{extra}{risque}</div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "Plus il y a de paris, plus la cote monte mais plus la chance de réussite baisse. "
        "Deux joueurs d'un même match sont liés, donc la vraie proba peut différer."
    )


# ----------------------------------------------------------------------------
# En-tête + réglages
# ----------------------------------------------------------------------------
today_nhl = datetime.now(NY).date()
with st.expander("⚙️ Réglages (jour, équipes…)"):
    jour_choix = st.radio("Jour des matchs", ["Hier", "Ce soir", "Demain", "Autre date"], index=1, horizontal=True)
    if jour_choix == "Autre date":
        jour = st.date_input("Date (date NHL)", value=today_nhl)
    else:
        jour = today_nhl + timedelta(days={"Hier": -1, "Ce soir": 0, "Demain": 1}[jour_choix])
    top_k = st.slider("Joueurs analysés par équipe", 6, 20, 12, help="Les meilleurs de l'équipe aux points")
    toutes = st.checkbox("Analyser toutes les équipes (plus lent)", value=False)
    if st.button("🔄 Rafraîchir les données"):
        st.cache_data.clear()
        st.rerun()

games = games_of_day(jour)
gmap = games_map(games)

st.markdown(
    f'<div class="hero"><div class="t">🏒 NHL Paris</div>'
    f'<div class="s">Stats, forme des joueurs et paris suggérés par l\'IA</div>'
    f'<div class="stats"><div class="stat"><b>{len(games)}</b><span>matchs</span></div>'
    f'<div class="stat"><b>{jour.strftime("%d/%m")}</b><span>jour NHL</span></div>'
    f'<div class="stat"><b>{datetime.now(PARIS):%H:%M}</b><span>mise à jour</span></div></div></div>',
    unsafe_allow_html=True,
)

page = nav(["🏠 Matchs", "🔥 Joueurs", "🎯 Paris", "⭐ Favoris"], "page")

if toutes:
    standings = safe_api("/standings/now", {}).get("standings", [])
    teams = tuple(sorted(t["teamAbbrev"]["default"] for t in standings))
else:
    teams = tuple(sorted(gmap.keys()))


def tag_of(team):
    if team in gmap:
        opp, home = gmap[team]
        return ("Ce soir vs " if home else "Ce soir @ ") + opp
    return ""


# ----------------------------------------------------------------------------
# Page : Matchs
# ----------------------------------------------------------------------------
if page == "🏠 Matchs":
    section("Matchs du jour", "Données rafraîchies automatiquement toutes les 10 minutes.")
    if not games:
        st.info("Aucun match ce jour-là. Change le jour dans ⚙️ Réglages.")
    for g in games:
        game_card(g)
    if games:
        st.caption("Va dans 🔥 Joueurs pour voir qui est en forme, ou 🎯 Paris pour les suggestions de l'IA.")
    st.stop()

if not teams:
    st.info("Aucun match ce jour-là, donc pas de joueurs à analyser. Change le jour ou coche « toutes les équipes ».")
    st.stop()

rows, logs = load_players(teams, top_k)
favs = load_favs()

# ----------------------------------------------------------------------------
# Page : Joueurs
# ----------------------------------------------------------------------------
if page == "🔥 Joueurs":
    section("Classement des joueurs", "Choisis la catégorie et la période : les points verts sont les derniers matchs.")
    cat = nav(list(CATS), "cat")
    cfg = CATS[cat]
    n = st.select_slider("Forme sur les … derniers matchs", options=[5, 10, 15, 20], value=10)
    options_match = ["Tous les matchs"] + [f'{g["awayTeam"]["abbrev"]} @ {g["homeTeam"]["abbrev"]}' for g in games]
    c1, c2 = st.columns(2)
    choix_match = c1.selectbox("Match", options_match)
    poste = c2.selectbox("Poste", ["Tous", "Attaquants", "Défenseurs"])
    c3, c4 = st.columns(2)
    vue = c3.radio("Vue", ["Cartes", "Tableau"], horizontal=True)
    combien = c4.selectbox("Afficher", [10, 20, 30, 50], index=1)

    sel = rows
    if choix_match != "Tous les matchs":
        a, h = choix_match.split(" @ ")
        sel = [r for r in sel if r["Équipe"] in (a, h)]
    if poste == "Attaquants":
        sel = [r for r in sel if r["Pos"] in ("C", "L", "R")]
    elif poste == "Défenseurs":
        sel = [r for r in sel if r["Pos"] == "D"]

    items = []
    for r in sel:
        s = stats_for(logs.get(r["id"], []), cfg, n)
        if s["k"]:
            items.append((r, s))
    items.sort(key=lambda it: (it[1]["total"], it[1]["pct"]), reverse=True)
    items = items[:combien]

    if not items:
        st.info("Aucun joueur avec ces filtres.")
    elif vue == "Cartes":
        for i, (r, s) in enumerate(items, start=1):
            player_card(r, s, cfg, tag_of(r["Équipe"]), r["Joueur"] in favs, rank=i)
    else:
        df = pd.DataFrame(
            [
                {
                    "Joueur": r["Joueur"],
                    "Éq.": r["Équipe"],
                    "Pos": r["Pos"],
                    "Match": tag_of(r["Équipe"]).replace("Ce soir ", ""),
                    f'{cfg["sname"].capitalize()} (L{n})': s["total"],
                    "% matchs": round(s["pct"]),
                    "Moy/match": round(s["avg"], 2),
                    "Saison": r[cfg["season"]],
                }
                for r, s in items
            ]
        )
        st.dataframe(df, hide_index=True)

# ----------------------------------------------------------------------------
# Page : Paris
# ----------------------------------------------------------------------------
elif page == "🎯 Paris":
    proj = projections(rows, logs, gmap) if gmap else pd.DataFrame()
    if proj.empty:
        st.info("Pas assez de données pour proposer des paris sur ce jour.")
        st.stop()

    section("🤖 Les paris de l'IA", "Calculés avec la forme récente, la saison, la défense adverse et le domicile.")
    for titre, marche, pcol, kind, color, row in ai_picks(proj):
        ai_card(titre, marche, pcol, kind, color, row)

    legs = ai_combo(proj)
    if len(legs) >= 2:
        combo_card(legs)

    st.caption("Cote juste = 100 ÷ probabilité. Si Winamax paye plus que la cote juste, c'est une « value ».")

    ticket_builder(proj, games)

    with st.expander("🧠 Analyse rédigée par Claude"):
        if st.button("Demander à Claude"):
            try:
                key = os.environ.get("ANTHROPIC_API_KEY") or st.secrets.get("ANTHROPIC_API_KEY", None)
            except Exception:
                key = os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                st.error("Ajoute ANTHROPIC_API_KEY dans les Secrets de l'appli pour activer ceci.")
            else:
                try:
                    import anthropic

                    top = (
                        proj.sort_values("p_but", ascending=False)
                        .head(25)
                        .drop(columns=["id", "Photo", "home", "ga_avg", "Adv"])
                        .round(1)
                    )
                    msg = anthropic.Anthropic(api_key=key).messages.create(
                        model="claude-sonnet-5-5",
                        max_tokens=1200,
                        messages=[
                            {
                                "role": "user",
                                "content": "Voici les projections NHL du jour (p_* = probabilités en %, f_* = forme sur 5 matchs, "
                                "ga_opp = buts encaissés par match par l'adversaire). Propose 3 à 5 paris pertinents "
                                "(buteur, passeur, point, tirs), explique-les en une phrase, signale les risques et "
                                "rappelle qu'aucun pari n'est garanti. Réponds en français.\n\n" + top.to_csv(index=False),
                            }
                        ],
                    )
                    st.markdown(msg.content[0].text)
                except Exception as e:
                    st.error(f"Erreur : {e}")

    section("🧾 Mode expert : cotes Winamax par joueur", "Choisis un marché, coche tes paris, tape la cote Winamax : l'appli calcule la value.")
    mk = nav(list(MARKETS), "mk")
    pcol, fcol, pdef = MARKETS[mk]
    c1, c2 = st.columns(2)
    minp = c1.slider("Proba minimale (%)", 5, 90, pdef)
    tri = c2.selectbox("Trier par", ["Probabilité", "Forme récente (L5)"])

    d = proj[proj[pcol] >= minp].copy()
    d = d.sort_values(pcol if tri == "Probabilité" else fcol, ascending=False).head(25).reset_index(drop=True)
    if d.empty:
        st.info("Aucun joueur au-dessus de cette probabilité : baisse le curseur.")
    else:
        ed = pd.DataFrame(
            {
                "Ajouter": [False] * len(d),
                "Joueur": d["Joueur"],
                "Match": d["Équipe"] + " " + d["Match"],
                "Proba %": d[pcol].round(1),
                "Cote juste": (100 / d[pcol]).round(2),
                "Cote Winamax": [float("nan")] * len(d),
                "Forme L5": d[fcol].round(1),
            }
        )
        res = st.data_editor(
            ed,
            hide_index=True,
            disabled=["Joueur", "Match", "Proba %", "Cote juste", "Forme L5"],
            column_config={
                "Ajouter": st.column_config.CheckboxColumn("✅"),
                "Cote Winamax": st.column_config.NumberColumn(
                    "Cote Winamax", min_value=1.01, max_value=100.0, step=0.05, format="%.2f"
                ),
            },
            key=f"ed_{mk}_{tri}_{minp}",
        )
        res = res.copy()
        res["EV"] = res["Proba %"] / 100 * res["Cote Winamax"] - 1

        val = res[res["Cote Winamax"].notna() & (res["EV"] > 0)].sort_values("EV", ascending=False)
        if len(val):
            section("✅ Value détectée avec tes cotes")
            v = val[["Joueur", "Match", "Proba %", "Cote Winamax"]].copy()
            v["Gain moyen / 1 €"] = (val["EV"] * 100).round(0).astype(int).astype(str) + " %"
            st.dataframe(v, hide_index=True)
        elif res["Cote Winamax"].notna().any():
            st.warning("Aucune des cotes saisies n'est une value (cote trop basse par rapport à la proba).")

        chosen = res[res["Ajouter"]]
        if len(chosen):
            avec_cote = chosen[chosen["Cote Winamax"].notna()]
            if len(avec_cote) < len(chosen):
                st.info("Entre la cote Winamax des paris cochés pour calculer le ticket.")
            if len(avec_cote):
                cote_t = float(avec_cote["Cote Winamax"].prod())
                proba_t = float((avec_cote["Proba %"] / 100).prod())
                ev_t = proba_t * cote_t - 1
                st.markdown(
                    f'<div class="card ticket"><div class="muted">🎫 Ton ticket · {len(avec_cote)} sélection(s)</div>'
                    f'<div class="row" style="margin-top:6px"><div><b style="font-size:1.15rem">Cote combinée {cote_t:.2f}</b>'
                    f'<div class="muted">Chance de réussite ≈ {proba_t * 100:.1f}%</div></div>'
                    f'<div class="big">{ev_t * 100:+.0f}%<small>gain moyen / 1 €</small></div></div>'
                    f'<div class="hint">Pour 10 € misés : gain potentiel <b>{10 * cote_t:.0f} €</b></div></div>',
                    unsafe_allow_html=True,
                )
                if len(avec_cote) > 1:
                    st.caption(
                        "Un combiné multiplie aussi les risques. Les joueurs d'un même match sont corrélés, "
                        "donc la proba réelle peut différer."
                    )

    st.caption(
        "Outil statistique, pas une garantie : les bookmakers prennent une marge et le hockey est très aléatoire. "
        "Ne mise que ce que tu peux te permettre de perdre."
    )

# ----------------------------------------------------------------------------
# Page : Favoris
# ----------------------------------------------------------------------------
else:
    section("Mes joueurs favoris", "Ils sont gardés en mémoire pour la prochaine fois.")
    noms = sorted(r["Joueur"] for r in rows)
    choix = st.multiselect("Choisis tes joueurs", noms, default=[f for f in favs if f in noms])
    if choix != [f for f in favs if f in noms]:
        save_favs(choix)
        favs = choix
    if not choix:
        st.info("Choisis des joueurs dans la liste.")
    else:
        cat = nav(list(CATS), "cat_fav")
        cfg = CATS[cat]
        n = st.select_slider("Forme sur les … derniers matchs", options=[5, 10, 15, 20], value=10, key="n_fav")
        for r in rows:
            if r["Joueur"] in choix:
                s = stats_for(logs.get(r["id"], []), cfg, n)
                if s["k"]:
                    player_card(r, s, cfg, tag_of(r["Équipe"]), True)
