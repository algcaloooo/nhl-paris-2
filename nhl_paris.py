"""
NHL PARIS v13 : tickets fun, interface aux couleurs des équipes, comptes et abonnement (éteints tant que les Secrets ne sont pas remplis), paris de l'IA à enregistrer, ajout d'un pari déjà fait, direct, équipes, résultats de l'IA, bilan par type, comparateur, recherche de joueur, chargement régulier, je joue ou pas, blessés, gardiens, temps de jeu, % corrigés sur les vrais résultats, face à face, combiné à la cote demandée, suivi de mes paris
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
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

BASE = "https://api-web.nhle.com/v1"
PARIS = ZoneInfo("Europe/Paris")
NY = ZoneInfo("America/New_York")
FAV_FILE = "favoris_nhl.json"
BETS_FILE = "paris_nhl.json"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"  # blessés et gardiens attendus
RECHERCHE = "https://search.d3.nhle.com/api/v1/search/player"  # recherche de joueurs de la NHL
WINAMAX_URL = "https://www.winamax.fr/paris-sportifs"
CACHE_TTL = 600  # 10 min
MARGE_DEFAUT = 0.08  # marge bookmaker utilisée pour estimer une cote
SEUIL_VALUE = 1.05  # feu vert à partir de 5 % d'avantage, car les % ne sont pas parfaits

# Réglages trouvés en comparant les % aux vrais résultats (saison 2026-27, 9 773 cas joueur-match) :
# la saison passée compte comme 40 matchs, et la forme des 5-10 derniers matchs n'améliore pas les %.
POIDS_SAISON_PASSEE = 40
NIVEAU_BUTS = 0.95
FORCE_ADVERSAIRE = 0.5
# (marché, % annoncé, % réel) : les 10 % de joueurs les mieux notés, du 17/11 au 20/12/2026 (487 cas chacun)
FIABILITE = [("Buteur", 37.7, 36.3), ("Passeur", 54.9, 55.9), ("1+ point", 69.6, 70.2)]

# % de victoire des équipes : réglés sur la saison 2025-26, vérifiés sur 499 matchs de 2026-27
EQ_MATCHS_MOYENS = 60  # matchs « moyens » ajoutés à chaque équipe, car peu de matchs trompent
EQ_FORCE = 1.2
EQ_DOMICILE = 1.03
EQ_FATIGUE = 0.9  # une équipe qui a joué la veille marque moins
EQ_NUL = 1.6  # les égalités après 60 min sont plus fréquentes que le calcul simple
# (favori annoncé, nombre de matchs, % annoncé, % réel)
FIABILITE_EQ = [("entre 50 et 55 %", 260, 52.3, 50.0), ("entre 55 et 60 %", 169, 57.3, 59.2), ("à plus de 60 %", 70, 63.2, 71.4)]

CATS = {
    "Buteurs": dict(key="goals", thr=1, unit="but", season="S_buts", sname="buts"),
    "Passeurs": dict(key="assists", thr=1, unit="passe", season="S_passes", sname="passes"),
    "Points": dict(key="points", thr=1, unit="point", season="S_pts", sname="points"),
    "Tirs": dict(key="shots", thr=3, unit="tir", season="S_tirs", sname="tirs"),
}

# marché -> (colonne proba, colonne forme, proba mini par défaut)
MARKETS = {
    "Buteur": ("p_but", "f_but", 15),
    "Passeur": ("p_passe", "f_passe", 25),
    "1+ point": ("p_point", "f_point", 35),
}

# paris de l'IA : (titre, marché affiché, colonne proba, type, colonnes de tri)
PICK_DEFS = [
    ("Le plus sûr", "1+ point", "p_point", "point", ["p_point"]),
    ("Buteur du soir", "Buteur", "p_but", "but", ["p_but"]),
    ("Passeur du soir", "Passeur", "p_passe", "passe", ["p_passe"]),
    ("Joueur en feu", "1+ point", "p_point", "point", ["f_point", "p_point"]),
    ("Pari osé", "Buteur", "p_but", "but", ["f_but", "p_but"]),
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
    "1 buteur + 1 joueur à 1+ point": ["but", "point"],
    "1 joueur à 1+ point": ["point"],
    "Aucun pari sur ce match": [],
}
SLOT = {
    "but": ("p_but", "Buteur"),
    "passe": ("p_passe", "Passeur"),
    "point": ("p_point", "1+ point"),
    "tirs": ("p_tirs", "3+ tirs"),  # plus proposé (pas sur Winamax), gardé pour les anciens paris enregistrés
    "victoire": ("", "Victoire (prolongation incluse)"),
    "victoire60": ("", "Victoire en 60 min"),
    "autre": ("", "Autre pari"),  # texte libre : l'appli ne peut pas le corriger, c'est l'utilisateur qui le fait
}
PARIS_EQUIPE = ("victoire", "victoire60")

st.set_page_config(page_title="NHL Paris", page_icon=":material/sports_hockey:", layout="centered", initial_sidebar_state="collapsed")

# Thème sombre pour les menus, curseurs et tableaux (sans fichier de config à part)
THEME = {
    "theme.base": "dark",
    "theme.primaryColor": "#f0384a",
    "theme.backgroundColor": "#0a1230",
    "theme.secondaryBackgroundColor": "#18234f",
    "theme.textColor": "#f1f4ff",
    "client.toolbarMode": "minimal",
}
try:
    if st.get_option("theme.primaryColor") != THEME["theme.primaryColor"] and not st.session_state.get("_theme"):
        st.session_state["_theme"] = True
        for _k, _v in THEME.items():
            st._config.set_option(_k, _v)
        st.rerun()
except (AttributeError, RuntimeError):
    pass  # version de Streamlit différente : l'appli marche quand même

TEAM_COLORS = {
    "ANA": "#F47A38", "BOS": "#C98A00", "BUF": "#0A4FB3", "CAR": "#CE1126", "CBJ": "#1D4B94",
    "CGY": "#D2001C", "CHI": "#CF0A2C", "COL": "#8A2140", "DAL": "#00804F", "DET": "#CE1126",
    "EDM": "#E8500A", "FLA": "#C8102E", "LAK": "#6B7680", "MIN": "#1C6B4A", "MTL": "#B3202C",
    "NJD": "#CE1126", "NSH": "#D99A00", "NYI": "#0062B8", "NYR": "#0A48B5", "OTT": "#C52032",
    "PHI": "#F74902", "PIT": "#C99A0E", "SEA": "#2B8C99", "SJS": "#007889", "STL": "#1450A8",
    "TBL": "#0B4AA8", "TOR": "#0B45A0", "UTA": "#3E8FC4", "VAN": "#0B5CA8", "VGK": "#A88A4A",
    "WPG": "#1F5597", "WSH": "#C8102E",
}


def tcolor(ab):
    return TEAM_COLORS.get(ab, "#2b6cb0")


def logo_url(ab):
    return f"https://assets.nhle.com/logos/nhl/svg/{ab}_dark.svg"


CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Barlow+Condensed:ital,wght@0,600;0,700;1,700;1,800&family=Barlow:wght@400;500;600;700&display=swap');
:root{--bg:#0a1230;--surf:#141e47;--surf2:#1d2a5c;--line:rgba(160,182,255,.16);--ink:#f1f4ff;--soft:#aab6dc;--acc:#f0384a;--ok:#4fe08f;--ko:#ff8590;--gros:'Barlow Condensed','Arial Narrow',sans-serif}
.stApp{color:var(--ink);background:radial-gradient(900px 420px at 50% -140px,#3d5bc4 0,rgba(61,91,196,0) 100%) no-repeat,var(--bg)}
.stApp,.stApp [data-testid="stMarkdownContainer"],.stApp p,.stApp label,.stApp input,.stApp button,.stApp textarea,.stApp li,.stApp td,.stApp th{font-family:Barlow,system-ui,-apple-system,'Segoe UI',sans-serif}
.stApp [data-testid="stIconMaterial"]{font-family:'Material Symbols Rounded'}
[data-testid="stHeader"]{background:transparent;height:2.4rem;pointer-events:none}
[data-testid="stHeader"] button,[data-testid="stHeader"] a{pointer-events:auto}
.block-container{padding-top:1.3rem;padding-bottom:5rem;max-width:980px}
[data-testid="stMarkdownContainer"] img{max-width:none}

/* en-tête */
.hero{margin-bottom:14px;display:flex;align-items:center;gap:12px}
.hero .ico{font-family:'Material Symbols Rounded';font-size:28px;line-height:1;width:46px;height:46px;display:grid;place-items:center;flex:none;border-radius:14px;background:var(--acc);color:#fff;overflow:hidden;font-feature-settings:'liga'}
.hero .t{font:italic 800 2.1rem/1 var(--gros);color:#fff;white-space:nowrap}
.hero .s{margin-left:auto;text-align:right;color:#cfd9ff;font-size:.84rem;line-height:1.35}
.hero .s b{color:#fff}

/* onglets : la barre principale reste visible en haut */
:is([data-testid="stLayoutWrapper"],[data-testid="stVerticalBlockBorderWrapper"]):has(>.st-key-nav1){position:sticky;top:8px;z-index:990}
.st-key-nav1,.st-key-nav2{width:100%}
:is(.st-key-nav1,.st-key-nav2) :is([data-testid="stElementContainer"],[data-testid="stButtonGroup"],[role="radiogroup"],[role="group"]){width:100%!important;max-width:none!important;display:flex;flex-wrap:nowrap!important}
:is(.st-key-nav1,.st-key-nav2) label[data-testid="stWidgetLabel"]{display:none!important}
.st-key-nav1 [data-testid="stButtonGroup"]{background:#1b2859;border:1px solid var(--line);border-radius:20px;padding:6px;box-shadow:0 10px 26px rgba(3,7,26,.5)}
.st-key-nav1 :is([role="radiogroup"],[role="group"]){gap:4px}
:is(.st-key-nav1,.st-key-nav2) button{flex:1 1 0!important;min-width:0!important;border:0!important;margin:0!important;background:transparent!important;color:#c5d0f5!important;transition:background .15s,color .15s}
.st-key-nav1 button{height:auto!important;min-height:60px!important;padding:7px 4px!important;border-radius:15px!important}
.st-key-nav1 button p{font-size:.92rem;font-weight:600;line-height:1.2;text-align:center}
.st-key-nav1 button span:has(>span [data-testid="stIconMaterial"]){flex-direction:column!important;gap:1px!important}
.st-key-nav1 button [data-testid="stIconMaterial"]{font-size:1.75rem!important;width:auto!important;height:auto!important;line-height:1.1!important}
.st-key-nav1 button:is([kind$="Active"],[aria-checked="true"],[aria-pressed="true"]){background:#fff!important;color:#0a1230!important}
.st-key-nav1 button:is([kind$="Active"],[aria-checked="true"],[aria-pressed="true"]) [data-testid="stIconMaterial"]{color:var(--acc)!important}
.st-key-nav2 :is([role="radiogroup"],[role="group"]){gap:6px}
.st-key-nav2 button{min-height:44px!important;height:auto!important;padding:6px 8px!important;border-radius:999px!important;background:rgba(255,255,255,.07)!important}
.st-key-nav2 button p{font-size:.94rem;font-weight:600;white-space:nowrap}
.st-key-nav2 button{flex:1 1 auto!important}
.st-key-nav2 button:is([kind$="Active"],[aria-checked="true"],[aria-pressed="true"]){background:var(--acc)!important;color:#fff!important}
@media(hover:hover){.st-key-nav1 button:not([aria-checked="true"]):hover,.st-key-nav2 button:not([aria-checked="true"]):hover{background:rgba(255,255,255,.14)!important;color:#fff!important}}
.stApp button:focus-visible{outline:3px solid #9db4ff!important;outline-offset:2px}

/* jour + réglages sur une ligne */
.st-key-jour{flex-direction:row!important;flex-wrap:nowrap!important;align-items:center;justify-content:space-between;gap:8px!important}
.st-key-jour>*{width:auto!important;flex:none}
.st-key-jour [data-testid="stButtonGroup"] button{padding:4px 11px!important;min-height:38px!important}
.st-key-jour [data-testid="stPopover"] button{border-radius:999px;min-height:38px;padding:4px 12px;background:transparent;border:1px solid var(--line)}

/* autres choix (Buteurs / Passeurs...) */
[data-testid="stMain"] [data-testid="stButtonGroup"] button{border-color:var(--line)!important}
[data-testid="stButtonGroup"] button p{font-weight:600}
:is(.st-key-jour,.stApp) [data-testid="stElementContainer"]:not(.st-key-rubrique):not([class*="st-key-page_"]) [data-testid="stButtonGroup"] button:is([kind$="Active"],[aria-checked="true"],[aria-pressed="true"]){background:#fff!important;color:#0a1230!important;border-color:#fff!important}

/* boutons, champs, volets */
.stButton button:not([kind="tertiary"]),.stLinkButton a,.stDownloadButton button{border-radius:14px;font-weight:700;min-height:46px;padding:0 20px}
.stButton button p,.stLinkButton a p{font-weight:700}
[data-baseweb="select"]>div,[data-baseweb="input"],[data-testid="stNumberInputContainer"],[data-testid="stTextInputRootElement"]{border-radius:14px!important}
[data-testid="stExpander"] details{background:var(--surf);border:1px solid var(--line);border-radius:16px}
[data-testid="stExpander"] summary{min-height:48px}
[data-testid="stExpander"] summary p{font-size:.96rem;font-weight:600;color:#dbe3ff}
[data-testid="stAlertContainer"]{border-radius:16px}

.sec{font:italic 800 2.05rem/1.05 var(--gros);margin:14px 0 4px;color:#fff}
.sec2{display:flex;align-items:center;gap:8px;font:italic 700 1.5rem/1.1 var(--gros);margin:12px 0 2px;color:#fff}
.sec2 img{width:36px;height:36px;object-fit:contain}
.sub{color:var(--soft);font-size:1rem;line-height:1.5;margin:0 0 12px;max-width:62ch}

/* affiche de match */
.aff{position:relative;z-index:1;overflow:hidden;border-radius:22px;margin-bottom:10px;color:#fff;background:linear-gradient(180deg,rgba(6,11,34,.05),rgba(6,11,34,.55)),linear-gradient(104deg,var(--t) 0 49.6%,#fff 49.6% 50.2%,var(--t2) 50.2%);box-shadow:0 10px 24px rgba(3,7,26,.4)}
.moitie{position:absolute;top:0;bottom:0;left:0;width:47%;overflow:hidden}
.moitie.d{left:auto;right:0}
.moitie img{position:absolute;top:-25%;left:-22%;width:135%;height:150%;object-fit:contain;opacity:.17}
.moitie.d img{left:auto;right:-22%}
.duel{position:relative;display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:6px;padding:18px 12px}
.eqp{position:relative;display:flex;flex-direction:column;align-items:center;text-align:center;min-width:0}
.eqp img{width:78px;height:62px;object-fit:contain;filter:drop-shadow(0 5px 8px rgba(0,0,0,.45))}
.eqp b{font:700 1.3rem/1.05 var(--gros);margin-top:6px;text-shadow:0 1px 6px rgba(0,0,0,.5)}
.eqp small{font-size:.8rem;margin-top:3px;color:#fff;text-shadow:0 1px 4px rgba(0,0,0,.7)}
.mid{position:relative;text-align:center;background:rgba(7,12,36,.86);border-radius:16px;padding:10px 13px 11px}
.gros{font:italic 800 2.2rem/1 var(--gros);white-space:nowrap;font-variant-numeric:tabular-nums;margin-bottom:6px}
.mid .gros:last-child{margin-bottom:0}
.bas{position:relative;background:rgba(7,12,36,.78);padding:10px 16px 11px}
.aff.grand .duel{padding:38px 14px}
.aff.grand .eqp img{width:min(29vw,170px);height:min(23vw,130px)}
.aff.grand .eqp b{font-size:clamp(1.55rem,5vw,2.4rem);font-style:italic;font-weight:800}
.aff.grand .gros{font-size:clamp(2.6rem,8vw,4rem)}
.duo{display:flex;align-items:center;gap:4px}
.duo b{font:700 1.3rem/1 var(--gros);min-width:2.3em}.duo b:last-child{text-align:right}
.duo i{height:10px;border-radius:5px 2px 2px 5px;background:#fff}
.duo i.d{border-radius:2px 5px 5px 2px;background:rgba(255,255,255,.32)}
.leg-duo{text-align:center;font-size:.8rem;color:#cfd9ff;margin-top:5px}

/* cartes */
.card{position:relative;overflow:hidden;background:var(--surf);border:1px solid var(--line);border-radius:20px;padding:16px;margin-bottom:10px;color:var(--ink)}
.card b{color:#fff}
.card.team{padding:0}
.card.suite{margin-top:-22px;padding-top:26px;border-radius:0 0 20px 20px}
.corps{padding:14px 16px 16px}
.ban{position:relative;overflow:hidden;display:flex;align-items:center;gap:12px;min-height:116px;padding:0 16px 0 122px;background:linear-gradient(90deg,rgba(6,11,34,0) 20%,rgba(6,11,34,.62)),var(--t)}
.ban .wm{position:absolute;right:-26px;top:-34px;width:210px;height:190px;object-fit:contain;opacity:.16}
.ban .cut{position:absolute;left:4px;bottom:0;width:114px;height:114px;object-fit:contain;object-position:bottom;filter:drop-shadow(0 4px 10px rgba(0,0,0,.45))}
.ban .cut.eq{left:16px;bottom:14px;width:88px;height:88px}
.ban .txt{position:relative;flex:1;min-width:0;padding:12px 0}
.tag{display:inline-block;background:#fff;color:#0a1230;font-weight:700;font-size:.8rem;border-radius:7px;padding:2px 9px;margin-bottom:6px}
.nom{font:italic 800 1.6rem/1 var(--gros);color:#fff;text-shadow:0 1px 8px rgba(0,0,0,.45)}
.ban .vs{color:#fff;text-shadow:0 1px 5px rgba(0,0,0,.6)}
.ring{position:relative;flex:none;width:74px;height:74px;border-radius:50%;display:grid;place-items:center;background:conic-gradient(var(--c) var(--p),rgba(255,255,255,.25) 0)}
.ring b{width:60px;height:60px;border-radius:50%;background:#0b1333;display:flex;align-items:center;justify-content:center;font:700 1.75rem/1 var(--gros)}
.ring small{font-size:.95rem;margin-left:1px}
.big{position:relative;flex:none;font:italic 800 2.7rem/.95 var(--gros);text-align:center;color:#fff;font-variant-numeric:tabular-nums}
.big small{display:block;font:500 .78rem/1.2 Barlow,sans-serif;color:#fff;margin-top:4px;max-width:78px}
.row{display:flex;justify-content:space-between;align-items:center;gap:12px}
.pied{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-top:12px;font-weight:600;font-size:.95rem;line-height:1.3}
.card .pied b{flex:none;background:#fff;color:#0a1230;font:700 1.55rem/1 var(--gros);border-radius:12px;padding:9px 16px}
.who{display:flex;align-items:center;gap:12px;min-width:0}
.ava{flex:none;width:56px;height:56px;border-radius:15px;overflow:hidden;background:linear-gradient(180deg,rgba(255,255,255,.18),rgba(6,11,34,.3)),var(--t)}
.ava img{width:100%;height:100%;object-fit:cover;display:block}
.ava.eq img{object-fit:contain;padding:7px;box-sizing:border-box}
.name{font:700 1.28rem/1.1 var(--gros);color:#fff}
.vs{display:flex;align-items:center;flex-wrap:wrap;gap:3px;font-size:.88rem;color:var(--soft);margin-top:4px}
.vs img{width:22px;height:22px;object-fit:contain}
.pari{font-size:.9rem;font-weight:600;color:#fff;margin-top:3px}
.muted{color:var(--soft);font-size:.9rem;line-height:1.45}
.form{display:flex;gap:4px;margin:2px 3px 11px}
.form i{flex:1;height:14px;border-radius:3px;transform:skewX(-14deg);background:rgba(255,255,255,.13)}
.form i.on{background:var(--ok)}
.badge{display:inline-block;padding:4px 10px;border-radius:8px;font-size:.8rem;font-weight:700;white-space:nowrap}
.b-clair{background:rgba(255,255,255,.18);color:#fff}
.b-fut{background:rgba(125,156,255,.24);color:#c3d1ff}
.b-live{background:var(--acc);color:#fff}
.b-end{background:rgba(255,255,255,.14);color:#dbe3ff}
.b-win{background:#1c7a49;color:#fff}
.b-lose{background:#a02336;color:#fff}
.chip{font-weight:700;font-size:1rem;color:#fff}
.why{margin-top:10px;font-size:.92rem;line-height:1.5;color:var(--soft)}
.verdict{font:italic 800 1.9rem/1 var(--gros)}
.alerte{display:inline-block;margin-top:9px;background:#a02336;color:#fff;font-weight:700;font-size:.84rem;border-radius:8px;padding:4px 10px}
.hint{margin-top:10px;font-size:.96rem;line-height:1.5;color:var(--ink)}
.leg{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 14px 10px 10px;margin-top:8px;border-radius:16px;background:var(--surf2)}
.leg .odd{text-align:right;flex:none;font-size:.8rem;color:var(--soft);line-height:1.5}
.leg .odd b{font:700 1.6rem/1 var(--gros);display:block;font-variant-numeric:tabular-nums}
.leg .odd .badge{margin-top:4px}
.total{display:flex;gap:8px}
.combo .total{position:relative;margin:16px -16px 0;padding:16px 16px 0;border-top:2px dashed rgba(160,182,255,.35)}
.combo .total::before,.combo .total::after{content:"";position:absolute;top:-12px;width:22px;height:22px;border-radius:50%;background:var(--bg)}
.combo .total::before{left:-12px}.combo .total::after{right:-12px}
.total div{flex:1;min-width:0;background:var(--surf2);border-radius:14px;padding:11px 6px;text-align:center;font-size:.84rem;line-height:1.3;color:var(--soft)}
.total b{display:block;font:700 1.65rem/1.1 var(--gros);color:#fff;font-variant-numeric:tabular-nums}
.total .ok b{color:var(--ok)}
.total .ko b{color:var(--ko)}
.card table{border-collapse:collapse}
.card table th{color:var(--soft)!important;font-weight:600!important;font-size:.84rem}
.card table td{font-size:.92rem}
.card table th,.card table td{border:0!important;border-bottom:1px solid var(--line)!important;padding:10px 6px!important;font-variant-numeric:tabular-nums}
.card table tr:last-child td{border-bottom:0!important}
@media(max-width:640px){
 .st-key-nav2 button :is([data-testid="stIconMaterial"],span:has(>[data-testid="stIconMaterial"])){display:none!important}
 .st-key-nav2 button{padding:6px 4px!important}
 .st-key-nav2 button p{font-size:.88rem}
 .st-key-jour [data-testid="stPopover"] button p{display:none}
 .st-key-jour [data-testid="stButtonGroup"] button{padding:4px 9px!important}
 .st-key-jour [data-testid="stButtonGroup"] button p{font-size:.86rem}
 .ban{padding:0 12px 0 104px;gap:8px}.ban .cut{width:100px;height:104px;left:2px}.ban .cut.eq{left:12px;width:78px;height:78px}
 .nom{font-size:1.42rem}.big{font-size:2.3rem}.ring{width:66px;height:66px}.ring b{width:54px;height:54px;font-size:1.55rem}
 .eqp img{width:68px;height:54px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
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
    return fetch(path)


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def api_log(pid):
    # les matchs passés changent peu : 6 h en mémoire pour ménager l'API
    return fetch(f"/player/{pid}/game-log/now").get("gameLog", [])


@st.cache_data(ttl=86400, show_spinner=False)
def api_log_saison(pid, saison):
    # saison passée : ne bouge plus, gardée 24 h
    return fetch(f"/player/{pid}/game-log/{saison}/2").get("gameLog", [])


@st.cache_data(ttl=25, show_spinner=False)
def api_direct(path):
    # matchs en cours : 25 secondes en mémoire seulement
    return fetch(path)


@st.cache_data(ttl=86400, show_spinner=False)
def feuille_finie(gid):
    """Feuille d'un match terminé, gardée 24 h. Une erreur n'est jamais gardée en mémoire."""
    b = fetch(f"/gamecenter/{gid}/boxscore")
    if b.get("gameState") not in ("OFF", "FINAL"):
        raise ValueError("match pas fini")
    return b


INTERVALLE = 0.5  # secondes entre deux demandes à l'API NHL : plus vite, elle bloque tout pendant 1 minute


@st.cache_resource(show_spinner=False)
def cadence():
    """Partagé par tous les visiteurs, car la limite de l'API vaut pour tout le serveur."""
    return {"verrou": threading.Lock(), "prochain": 0.0}


def attendre_son_tour():
    c = cadence()
    with c["verrou"]:
        maintenant = time.monotonic()
        tour = max(maintenant, c["prochain"])
        c["prochain"] = tour + INTERVALLE
    time.sleep(tour - maintenant)


def fetch(path, essais=4):
    for essai in range(essais):
        attendre_son_tour()
        r = requests.get(BASE + path, timeout=20)
        if r.status_code != 429 or essai == essais - 1:
            break
        # bloqué (429) : tout le monde attend le délai demandé, pas seulement cette demande
        delai = r.headers.get("Retry-After", "")
        c = cadence()
        with c["verrou"]:
            c["prochain"] = max(c["prochain"], time.monotonic() + min(int(delai) if delai.isdigit() else 30, 60) + 1)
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


def game_ids(games):
    """Équipe -> identifiant du match (sert à retrouver le résultat plus tard)."""
    m = {}
    for g in games:
        m[g["awayTeam"]["abbrev"]] = g["id"]
        m[g["homeTeam"]["abbrev"]] = g["id"]
    return m


def games_map(games):
    m = {}
    for g in games:
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        m[a] = (h, False)
        m[h] = (a, True)
    return m


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def goals_against_per_game(quand="now"):
    data = safe_api(f"/standings/{quand}", {})
    ga = {}
    for t in data.get("standings", []):
        ab = t["teamAbbrev"]["default"]
        gp = t.get("gamesPlayed", 0) or 1
        ga[ab] = t.get("goalAgainst", t.get("goalsAgainst", 0)) / gp
    avg = sum(ga.values()) / len(ga) if ga else 3.0
    return ga, avg


def equipes_fatiguees(d):
    """Équipes qui ont joué la veille du jour d."""
    return set(games_map([g for g in games_of_day(d - timedelta(days=1)) if g.get("gameScheduleState", "OK") == "OK"]))


# ----------------------------------------------------------------------------
# Équipes : chances de victoire
# ----------------------------------------------------------------------------
def classement():
    return {t["teamAbbrev"]["default"]: t for t in safe_api("/standings/now", {}).get("standings", [])}


def chances_match(ext, dom, cl, fatigue):
    """Chances de victoire pour un match, ou None s'il manque des données."""
    if ext not in cl or dom not in cl or min(cl[ext]["gamesPlayed"], cl[dom]["gamesPlayed"]) < 5:
        return None
    moy = sum(x["goalFor"] for x in cl.values()) / sum(x["gamesPlayed"] for x in cl.values())

    def force(ab, cle):
        return (cl[ab][cle] / moy + EQ_MATCHS_MOYENS) / (cl[ab]["gamesPlayed"] + EQ_MATCHS_MOYENS)

    bd = moy * (force(dom, "goalFor") * force(ext, "goalAgainst")) ** EQ_FORCE * EQ_DOMICILE * (EQ_FATIGUE if dom in fatigue else 1)
    be = moy * (force(ext, "goalFor") * force(dom, "goalAgainst")) ** EQ_FORCE / EQ_DOMICILE * (EQ_FATIGUE if ext in fatigue else 1)

    def poisson(lam):
        return [math.exp(-lam) * lam**i / math.factorial(i) for i in range(16)]

    pd_, pe = poisson(bd), poisson(be)
    v_dom = sum(pd_[i] * pe[j] for i in range(16) for j in range(i))
    v_ext = sum(pd_[i] * pe[j] for j in range(16) for i in range(j))
    nul = EQ_NUL * sum(a * b for a, b in zip(pd_, pe))
    tot = v_dom + v_ext + nul
    v_dom, v_ext, nul = v_dom / tot, v_ext / tot, nul / tot
    # en prolongation c'est presque 50/50, avec un petit plus pour la meilleure équipe
    p_dom = v_dom + nul * (0.25 + 0.5 * v_dom / (v_dom + v_ext))
    return {"nul": nul, dom: {"victoire": p_dom, "victoire60": v_dom}, ext: {"victoire": 1 - p_dom, "victoire60": v_ext}}


# ----------------------------------------------------------------------------
# Blessés et gardiens attendus (ESPN : la NHL ne les donne pas)
# ----------------------------------------------------------------------------
ESPN_EQUIPES = {"TB": "TBL", "LA": "LAK", "NJ": "NJD", "SJ": "SJS", "UTAH": "UTA", "WAS": "WSH"}


def cle_nom(nom):
    """« Tim Stützle » -> « t stutzle » : les deux sites n'écrivent pas toujours les prénoms pareil."""
    n = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().lower().replace(".", "").strip()
    prenom, _, famille = n.partition(" ")
    return f"{prenom[:1]} {famille}"


def espn_get(path):
    r = requests.get(ESPN + path, timeout=15)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def lire_blesses():
    """{(équipe, nom): (nom complet, statut)}"""
    out = {}
    for eq in espn_get("/injuries")["injuries"]:
        for x in eq.get("injuries", []):
            ab = x["athlete"]["team"]["abbreviation"]
            ab = ESPN_EQUIPES.get(ab, ab)
            nom = x["athlete"]["displayName"]
            out[(ab, cle_nom(nom))] = (nom, x.get("status", ""))
    return out


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def lire_gardiens(d):
    """{équipe: (nom du gardien, confirmé ou non)}"""
    out = {}
    for e in espn_get(f"/scoreboard?dates={d:%Y%m%d}").get("events", []):
        for c in e["competitions"][0]["competitors"]:
            ab = c["team"]["abbreviation"]
            for p in c.get("probables", []):
                if p.get("name") == "probableStartingGoalie" and p.get("athlete"):
                    sur = (p.get("status") or {}).get("type", "") == "confirmed"
                    out[ESPN_EQUIPES.get(ab, ab)] = (p["athlete"]["displayName"], sur)
    return out


def blesses():
    try:
        return lire_blesses()
    except Exception:
        return None  # None = pas pu vérifier, à dire à l'écran


def gardiens():
    try:
        return lire_gardiens(jour)
    except Exception:
        return {}


def gardien_txt(team):
    """« Anthony Stolarz (attendu, 90.7 % d'arrêts) »"""
    if team not in (g := gardiens()):
        return "pas encore connu"
    nom, sur = g[team]
    infos = ["confirmé" if sur else "attendu"]
    for s in safe_api(f"/club-stats/{team}/now", {}).get("goalies", []):
        if cle_nom(f'{s["firstName"]["default"]} {s["lastName"]["default"]}') == cle_nom(nom):
            infos.append(f'{100 * s.get("savePercentage", 0):.1f} % d\'arrêts en {s.get("gamesPlayed", 0)} matchs')
    return f'{nom} ({", ".join(infos)})'


def minutes(log):
    """Temps de jeu moyen, en minutes."""
    v = [int(m) + int(s) / 60 for m, s in (x["toi"].split(":") for x in log if ":" in str(x.get("toi", "")))]
    return sum(v) / len(v) if v else 0.0


def toi_txt(l5, saison):
    d = l5 - saison
    tendance = f"{d:+.1f} min" if abs(d) >= 1 else "stable"
    return f"{l5:.1f} min/match sur les 5 derniers (saison : {saison:.1f}, {tendance})"


def fetch_log(pid):
    try:
        return api_log(pid)
    except Exception:
        return None  # None = échec, [] = aucun match joué


def en_parallele(fn, valeurs, texte):
    """Lance fn sur chaque valeur, avec une barre de progression si ça dure."""
    debut, zone, res = time.monotonic(), st.empty(), {}
    with ThreadPoolExecutor(6) as ex:
        futurs = {ex.submit(fn, v): v for v in valeurs}
        for n, f in enumerate(as_completed(futurs), start=1):
            res[futurs[f]] = f.result()
            if time.monotonic() - debut > 1:
                zone.progress(n / len(futurs), text=f"{texte} : {n}/{len(futurs)} (long seulement la première fois)")
    zone.empty()
    return [res[v] for v in valeurs]


def load_players(teams: tuple, top_k: int):
    rows = []
    stats = en_parallele(lambda e: safe_api(f"/club-stats/{e}/now", {}), teams, "Chargement des équipes")
    for t, club in zip(teams, stats):
        sk = club.get("skaters", [])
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
    logs = en_parallele(fetch_log, [r["id"] for r in rows], "Chargement des joueurs")
    manquants = sum(lg is None for lg in logs)
    return rows, {r["id"]: lg or [] for r, lg in zip(rows, logs)}, manquants


# ----------------------------------------------------------------------------
# Face à face : les matchs d'un joueur contre un adversaire précis
# ----------------------------------------------------------------------------
H2H_MAX = 10
H2H_SAISONS_PASSEES = 3
ALIAS = {"UTA": {"UTA", "ARI"}}  # Utah a repris l'équipe de l'Arizona


def saison_de(d):
    y = d.year if d.month >= 9 else d.year - 1
    return y * 10000 + y + 1


@st.cache_data(ttl=3600, show_spinner=False)
def h2h_passe(pid, opp, saison, deja):
    """Matchs contre opp sur les saisons précédentes, jusqu'à avoir H2H_MAX en tout. None si l'API a échoué."""
    vs, out = ALIAS.get(opp, {opp}), []
    for k in range(1, H2H_SAISONS_PASSEES + 1):
        if deja + len(out) >= H2H_MAX:
            break
        y = saison // 10000 - k
        try:
            lg = api_log_saison(pid, y * 10000 + y + 1)
        except Exception:
            return None
        out += [x for x in lg if x.get("opponentAbbrev") in vs]
    return out


def load_h2h(joueurs, logs, saison):
    """joueurs : liste de (row, adversaire). Renvoie {id: matchs contre l'adversaire, du plus récent au plus ancien}."""
    actuels = {
        r["id"]: [x for x in logs.get(r["id"], []) if x.get("opponentAbbrev") in ALIAS.get(opp, {opp})]
        for r, opp in joueurs
    }
    with ThreadPoolExecutor(4) as ex:
        passes = list(ex.map(lambda j: h2h_passe(j[0]["id"], j[1], saison, len(actuels[j[0]["id"]])), joueurs))
    res, manquants = {}, 0
    for (r, _), passe in zip(joueurs, passes):
        manquants += passe is None
        tous = actuels[r["id"]] + (passe or [])
        tous.sort(key=lambda x: x.get("gameDate", ""), reverse=True)
        res[r["id"]] = tous[:H2H_MAX]
    return res, manquants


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


@st.cache_data(ttl=86400, show_spinner="Chargement de la saison passée (environ 20 secondes, une fois par jour)…")
def saison_passee(equipes: tuple, saison):
    """Totaux de chaque joueur la saison passée. Lève une erreur si l'API échoue (donc rien de faux en mémoire)."""
    with ThreadPoolExecutor(4) as ex:
        stats = list(ex.map(lambda e: fetch(f"/club-stats/{e}/{saison}/2").get("skaters", []), equipes))
    tot = {}
    for s in (s for liste in stats for s in liste):
        j = tot.setdefault(s["playerId"], dict(gp=0, goals=0, assists=0, points=0, shots=0))
        j["gp"] += s.get("gamesPlayed", 0)
        for k in ("goals", "assists", "points", "shots"):
            j[k] += s.get(k, 0)
    return tot


def moyenne_groupe(rows, passe, key, defenseur):
    """Pour les joueurs sans vraie saison passée (débutants) : la moyenne des autres joueurs du même poste."""
    v = [
        passe[r["id"]][key] / passe[r["id"]]["gp"]
        for r in rows
        if (r["Pos"] == "D") == defenseur and passe.get(r["id"], {}).get("gp", 0) >= 20
    ]
    return sum(v) / len(v) if v else None


def poisson_at_least(lam, k):
    return 1 - sum(math.exp(-lam) * lam**i / math.factorial(i) for i in range(k))


def projections(rows, logs, gmap, passe_le=None):
    """passe_le : refait les % comme ils étaient le matin de cette date (les logs doivent déjà être coupés à cette date)."""
    ga, ga_avg = goals_against_per_game((passe_le - timedelta(days=1)).isoformat() if passe_le else "now")
    y = saison_de(passe_le or jour) // 10000 - 1
    try:
        passe = saison_passee(tuple(sorted(ga)), y * 10000 + y + 1)
    except Exception:
        passe = {}
    if not passe:
        st.warning("La saison passée n'a pas pu être chargée : les % sont moins fiables. Recharge la page dans une minute.")
    cles = ("goals", "assists", "points", "shots")
    groupe = {(k, d): moyenne_groupe(rows, passe, k, d) for k in cles for d in (True, False)}
    out = []
    for r in rows:
        if r["Équipe"] not in gmap:
            continue
        lg = logs.get(r["id"], [])
        if len(lg) < 5:
            continue
        opp, home = gmap[r["Équipe"]]
        dom = 1.03 if home else 0.97
        # défense adverse, ramenée vers la moyenne (10 matchs fictifs) car peu de matchs trompent
        n_adv = len(lg)
        ga_adv = (ga.get(opp, ga_avg) * n_adv + 10 * ga_avg) / (n_adv + 10)
        f = (ga_adv / ga_avg) ** FORCE_ADVERSAIRE * dom
        hist = passe.get(r["id"], {})

        def rythme(key):
            actuel = avg(lg, key)
            avant = hist[key] / hist["gp"] if hist.get("gp", 0) >= 20 else groupe[(key, r["Pos"] == "D")]
            if avant is None:
                return actuel
            return (actuel * len(lg) + POIDS_SAISON_PASSEE * avant) / (len(lg) + POIDS_SAISON_PASSEE)

        lam_g = NIVEAU_BUTS * rythme("goals") * f
        lam_a = rythme("assists") * f
        lam_p = rythme("points") * f
        lam_s = rythme("shots") * dom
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
                "toi5": minutes(lg[:5]),
                "toi": minutes(lg),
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
    if abs(r["toi5"] - r["toi"]) >= 1:
        b.append(f'{r["toi5"] - r["toi"]:+.1f} min de temps de jeu récemment')
    if r["home"]:
        b.append("joue à domicile")
    if not b:
        b.append("forme régulière sur la saison")
    alerte = ["Incertain (petite blessure)"] if r["incertain"] else []
    return " · ".join(alerte + b[:3])


def ai_picks(proj):
    picks, used = [], set()
    for titre, marche, pcol, kind, sortcols in PICK_DEFS:
        d = proj[~proj["id"].isin(used)]
        if d.empty:
            d = proj
        row = d.sort_values(sortcols, ascending=False).iloc[0]
        used.add(row["id"])
        picks.append((titre, marche, pcol, kind, row))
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
# Comptes et abonnement. Tout est éteint tant que [auth] et [supabase] ne sont pas dans les Secrets :
# l'appli marche alors comme avant, avec un seul fichier pour tout le monde.
# La connexion et les mots de passe sont gérés par le service de connexion, jamais par cette appli.
# ----------------------------------------------------------------------------
PAGES_PERSO = ("Mes paris", "Favoris")
PAGES_ABONNES = ("Équipes", "Vérifier une cote", "Sélections IA", "Combiné", "Tickets fun")


def secret(nom, defaut=None):
    try:
        return st.secrets.get(nom, defaut)
    except Exception:
        return defaut


def comptes_actifs():
    return bool(secret("auth") and secret("supabase"))


def connecte():
    return comptes_actifs() and bool(st.user.is_logged_in)


def base(methode, filtre="", corps=None, prefer=""):
    """Demande à la base Supabase. La clé secrète reste sur le serveur."""
    conf = st.secrets["supabase"]
    entetes = {"apikey": conf["key"], "Content-Type": "application/json", "Prefer": prefer}
    if conf["key"].startswith("eyJ"):  # ancien format de clé
        entetes["Authorization"] = f'Bearer {conf["key"]}'
    r = requests.request(
        methode, conf["url"].rstrip("/") + "/rest/v1/comptes", params=filtre, json=corps, headers=entetes, timeout=15
    )
    r.raise_for_status()
    return r.json() if r.content else []


def base_ou_stop(*args, **kw):
    """Si la base ne répond pas, on arrête la page : surtout ne pas afficher une liste vide puis l'enregistrer."""
    try:
        return base(*args, **kw)
    except Exception:
        st.error("Tes données ne sont pas accessibles pour le moment. Rien n'est perdu : recharge la page dans une minute.")
        st.stop()


def moi():
    return {"id": f"eq.{st.user.sub}"}


def mon_compte(frais=False):
    """Ma ligne dans la base (gardée 60 secondes), ou None si le compte n'est pas encore créé."""
    garde = st.session_state.get("_compte")
    if frais or not garde or garde[0] != st.user.sub or time.monotonic() - garde[1] > 60:
        res = base_ou_stop("GET", {**moi(), "select": "id,email,premium_jusqu,cree_le"})
        garde = st.session_state["_compte"] = (st.user.sub, time.monotonic(), res[0] if res else None)
    return garde[2]


def lire_mien(colonne):
    if not connecte():
        return []
    res = base_ou_stop("GET", {**moi(), "select": colonne})
    return (res[0][colonne] or []) if res else []


def ecrire_mien(colonne, valeur):
    if connecte():
        base_ou_stop("PATCH", moi(), {colonne: valeur}, "return=minimal")


def est_admin():
    chef = str(secret("ADMIN_EMAIL", "")).strip().lower()
    return connecte() and bool(chef) and st.user.get("email_verified") is True and str(st.user.get("email", "")).lower() == chef


def est_abonne():
    if est_admin():
        return True
    c = mon_compte() if connecte() else None
    return bool(c and c.get("premium_jusqu") and c["premium_jusqu"] >= datetime.now(PARIS).date().isoformat())


def bouton_connexion(cle):
    if st.button("Se connecter ou créer un compte", key=f"login_{cle}", type="primary"):
        st.login()


def controler_acces(page):
    """À appeler avant d'afficher une page. Arrête la page si la personne n'y a pas droit."""
    if not comptes_actifs():
        return
    if connecte():
        if st.user.get("email_verified") is not True:
            section("Vérifie ton e-mail")
            st.info("Clique sur le lien reçu par e-mail, puis déconnecte-toi et reconnecte-toi ici.")
            if st.button("Se déconnecter", key="deco_mail"):
                st.logout()
            st.stop()
        if mon_compte() is None:
            section("Bienvenue", "Une dernière étape avant de créer ton compte.")
            ok = st.checkbox("J'ai 18 ans ou plus, et j'ai compris que l'appli ne garantit aucun gain.")
            st.caption("On enregistre ton e-mail, la date d'inscription, tes paris et tes favoris. Tu peux tout effacer dans Mon compte.")
            if st.button("Créer mon compte", type="primary", disabled=not ok):
                base_ou_stop(
                    "POST", "", {"id": st.user.sub, "email": str(st.user.email).lower(), "majeur_le": datetime.now(PARIS).isoformat()},
                    "resolution=ignore-duplicates,return=minimal",
                )
                mon_compte(frais=True)
                st.rerun()
            st.stop()
    elif page in PAGES_PERSO:
        section(page)
        st.info("Connecte-toi pour garder tes paris et tes favoris : chacun ne voit que les siens.")
        bouton_connexion("perso")
        st.stop()
    if secret("ABONNEMENT", False) is True and page in PAGES_ABONNES and not est_abonne():
        section("Réservé aux abonnés")
        st.info("Cette page fait partie de l'abonnement. Les matchs, le direct, la recherche et les résultats de l'IA restent gratuits.")
        if not connecte():
            bouton_connexion("abo")
        elif secret("LIEN_PAIEMENT"):
            st.link_button("S'abonner ↗", secret("LIEN_PAIEMENT"))
            st.caption("Utilise la même adresse e-mail que ton compte. L'accès est ouvert après vérification du paiement.")
        st.caption("Les paris comportent des risques. Aucun gain n'est garanti. Aide gratuite : 09 74 75 13 13 (Joueurs Info Service).")
        st.stop()


def compte_page():
    section("Mon compte")
    if not connecte():
        st.info("Avec un compte, tes paris et favoris sont gardés, et toi seul les vois.")
        bouton_connexion("compte")
        return
    c = mon_compte(frais=True)
    st.markdown(f'Connecté avec **{esc(c["email"])}**')
    if est_admin():
        st.markdown("Administrateur")
    elif secret("ABONNEMENT", False) is True:
        st.markdown(f'Abonné jusqu\'au {jour_txt(c["premium_jusqu"])}' if est_abonne() else "Compte gratuit")
    if st.button("Se déconnecter", key="deco"):
        st.logout()
    with volet("Effacer mes données"):
        st.warning("Ton e-mail, tes paris et tes favoris seront effacés de l'appli pour toujours. Télécharge d'abord une sauvegarde dans Mes paris.")
        sur = st.checkbox("Oui, je veux tout effacer")
        if st.button("Effacer définitivement", disabled=not sur):
            base_ou_stop("DELETE", moi(), None, "return=minimal")
            st.session_state.clear()
            st.logout()
    st.caption("Les paris comportent des risques : endettement, dépendance. Aide gratuite : 09 74 75 13 13 (Joueurs Info Service).")
    if est_admin():
        admin_page()


def admin_page():
    section("Administration", "Visible seulement par toi.")
    tous = base_ou_stop("GET", {"select": "email,premium_jusqu,cree_le", "order": "cree_le.desc", "limit": "1000"})
    auj = datetime.now(PARIS).date()
    actifs = sum((x["premium_jusqu"] or "") >= auj.isoformat() for x in tous)
    tuiles([(len(tous), "comptes"), (actifs, "abonnés actifs")])
    st.caption("Abonnement " + ("allumé" if secret("ABONNEMENT", False) is True else "éteint : toutes les pages sont gratuites") + ".")
    mail = st.text_input("E-mail du compte", key="adm_mail").strip().lower()
    jours = st.number_input("Nombre de jours d'accès", 1, 400, 31, key="adm_jours")
    c1, c2 = st.columns(2)
    donner, retirer = c1.button("Donner l'accès"), c2.button("Retirer l'accès")
    if (donner or retirer) and mail:
        ligne = next((x for x in tous if x["email"] == mail), None)
        if not ligne:
            st.warning("Aucun compte avec cet e-mail. La personne doit d'abord créer son compte.")
        else:
            # un abonné qui renouvelle garde ses jours restants
            debut = max(auj, date.fromisoformat(ligne["premium_jusqu"])) if ligne["premium_jusqu"] else auj
            fin = (debut + timedelta(days=int(jours))).isoformat() if donner else None
            base_ou_stop("PATCH", {"email": f"eq.{mail}"}, {"premium_jusqu": fin}, "return=minimal")
            ligne["premium_jusqu"] = fin
            st.success(f"{mail} : accès jusqu'au {jour_txt(fin)}." if fin else f"{mail} : accès retiré.")
    if tous:
        st.dataframe(
            pd.DataFrame([{"E-mail": x["email"], "Abonné jusqu'au": x["premium_jusqu"] or "-", "Créé le": x["cree_le"][:10]} for x in tous]),
            hide_index=True,
        )


# ----------------------------------------------------------------------------
# Favoris
# ----------------------------------------------------------------------------
def load_favs():
    if comptes_actifs():
        return lire_mien("favoris")
    try:
        with open(FAV_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_favs(favs):
    if comptes_actifs():
        return ecrire_mien("favoris", favs)
    try:
        with open(FAV_FILE, "w", encoding="utf-8") as f:
            json.dump(favs, f, ensure_ascii=False)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Mes paris : enregistrement et correction automatique à la fin des matchs
# ----------------------------------------------------------------------------
# état d'une sélection -> (texte affiché, couleur)
ETATS = {
    "gagné": ("Réussi", "b-win"), "réussi": ("Réussi", "b-win"), "perdu": ("Raté", "b-lose"), "annulé": ("Annulé", "b-end"),
    "en cours": ("En cours", "b-fut"), "en tête": ("En tête", "b-win"), "à venir": ("À venir", "b-end"), "inconnu": ("Indisponible", "b-end"),
}


def load_bets():
    if comptes_actifs():
        return lire_mien("paris")
    try:
        with open(BETS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_bets(bets):
    if comptes_actifs():
        return ecrire_mien("paris", bets)
    try:
        with open(BETS_FILE, "w", encoding="utf-8") as f:
            json.dump(bets, f, ensure_ascii=False, indent=1)
    except Exception:
        st.error("Impossible d'enregistrer le fichier des paris.")


def make_leg(r, kind, p, cote=None):
    """Une sélection d'un pari, au format enregistré dans le fichier."""
    return {
        "id": int(r["id"]),
        "Joueur": str(r["Joueur"]),
        "Équipe": str(r["Équipe"]),
        "Adv": str(r["Adv"]),
        "home": bool(r["home"]),
        "Photo": str(r["Photo"]),
        "game_id": int(r["game_id"]),
        "incertain": bool(r["incertain"]),
        "kind": kind,
        "p": float(p),
        "cote": float(cote) if cote else round((1 - MARGE_DEFAUT) / max(float(p), 0.01), 2),
        "statut": "en cours",
        "detail": "",
    }


def add_bet(legs, mise, cote):
    bets = load_bets()
    sig = sorted((l["id"], l["kind"]) for l in legs)
    for b in bets:
        if b["statut"] == "en cours" and sorted((l["id"], l["kind"]) for l in b["legs"]) == sig:
            return False  # déjà enregistré
    bets.append(
        {
            "id": uuid.uuid4().hex[:10],
            "cree": datetime.now(PARIS).strftime("%d/%m %H:%M"),
            "mise": float(mise),
            "cote": float(cote),
            "legs": legs,
            "statut": "en cours",
            "gain": 0.0,
        }
    )
    save_bets(bets)
    return True


@st.cache_data(ttl=120, show_spinner=False)
def boxscore(gid):
    return fetch(f"/gamecenter/{gid}/boxscore")


def settle_leg(leg):
    """Regarde la feuille de match. Renvoie True si le statut a changé."""
    if leg["statut"] != "en cours" or leg["kind"] == "autre":
        return False
    try:
        b = boxscore(leg["game_id"])
    except Exception:
        return False
    if b.get("gameScheduleState") in ("PPD", "CNCL"):
        leg["statut"], leg["detail"] = "annulé", "match reporté"
        return True
    if b.get("gameState") not in ("OFF", "FINAL"):
        return False
    ok, leg["detail"] = reussi(leg, b)
    leg["statut"] = "annulé" if ok is None else ("gagné" if ok else "perdu")
    return True


def joueur_du_match(b, pid):
    for side in ("awayTeam", "homeTeam"):
        for grp in ("forwards", "defense"):
            for p in b.get("playerByGameStats", {}).get(side, {}).get(grp, []):
                if p.get("playerId") == pid:
                    return p
    return None


def reussi(leg, b):
    """(réussi ou non d'après la feuille de match, détail). None = le joueur n'est pas sur la feuille."""
    if leg["kind"] in PARIS_EQUIPE:
        nous, eux = (b["homeTeam"], b["awayTeam"]) if leg["home"] else (b["awayTeam"], b["homeTeam"])
        n, e = nous.get("score", 0), eux.get("score", 0)
        periode = (b.get("gameOutcome") or {}).get("lastPeriodType") or (b.get("periodDescriptor") or {}).get("periodType", "REG")
        apres = {"OT": " (prolongation)", "SO": " (tirs au but)"}.get(periode, "")
        return n > e and (leg["kind"] == "victoire" or not apres), f"score {n} - {e}{apres}"
    j = joueur_du_match(b, leg["id"])
    if j is None:
        return None, "n'a pas joué"
    g, a, sog = j.get("goals", 0), j.get("assists", 0), j.get("sog", 0)
    ok = {"but": g >= 1, "passe": a >= 1, "point": g + a >= 1, "tirs": sog >= 3}[leg["kind"]]
    return ok, f"{g} but · {a} passe · {sog} tirs"


def settle_bet(b):
    statuts = [l["statut"] for l in b["legs"]]
    if "perdu" in statuts:
        b["statut"], b["gain"] = "perdu", 0.0
    elif "en cours" in statuts:
        b["statut"], b["gain"] = "en cours", 0.0
    elif all(s == "annulé" for s in statuts):
        b["statut"], b["gain"] = "remboursé", b["mise"]
    else:
        # une sélection annulée compte comme une cote de 1 (estimation)
        div = math.prod(l["cote"] for l in b["legs"] if l["statut"] == "annulé")
        b["statut"], b["gain"] = "gagné", round(b["mise"] * b["cote"] / div, 2)


def settle_all(bets):
    change = False
    for b in bets:
        if b["statut"] == "en cours":
            avant = [l["statut"] for l in b["legs"]]
            for leg in b["legs"]:
                settle_leg(leg)
            settle_bet(b)
            change |= avant != [l["statut"] for l in b["legs"]]
    return change


# ----------------------------------------------------------------------------
# Composants visuels
# ----------------------------------------------------------------------------
def _garder_choix(key):
    # un clic sur l'onglet déjà ouvert ne doit pas le désélectionner
    if st.session_state[key] is None:
        st.session_state[key] = st.session_state.get("_" + key)


def nav(options, key, default=None, fmt=str):
    default = default or options[0]
    v = st.segmented_control(
        "nav", options, default=default, key=key, label_visibility="collapsed", format_func=fmt, on_change=_garder_choix, args=(key,)
    ) or default
    st.session_state["_" + key] = v
    return v


# rubrique -> pages, avec leur icône
MENU = {
    "Matchs": {"Matchs du jour": "calendar_month", "En direct": "sensors", "Équipes": "shield"},
    "Joueurs": {"Classement": "leaderboard", "Recherche": "search", "Face à face": "compare_arrows", "Favoris": "star"},
    "Paris": {"Sélections IA": "auto_awesome", "Combiné": "layers", "Tickets fun": "celebration", "Vérifier une cote": "fact_check"},
    "Suivi": {"Mes paris": "receipt_long", "Résultats IA": "query_stats"},
    "Compte": {"Mon compte": "person"},
}
ICONES = {"Matchs": "sports_hockey", "Joueurs": "groups", "Paris": "confirmation_number", "Suivi": "monitoring", "Compte": "account_circle"}


COURT = {"Vérifier une cote": "Vérifier", "Sélections IA": "Sélections"}  # noms courts : 4 onglets doivent tenir sur un téléphone
SANS_JOUR = ("En direct", "Mes paris", "Résultats IA", "Mon compte")  # pages où le choix du jour ne sert pas


def menu():
    """Deux niveaux : la rubrique, puis la page."""
    rubriques = [r for r in MENU if r != "Compte" or comptes_actifs()]
    with st.container(key="nav1"):
        r = nav(rubriques, "rubrique", fmt=lambda x: f":material/{ICONES[x]}: {x}")
    pages = MENU[r]
    if len(pages) == 1:
        return list(pages)[0]
    with st.container(key="nav2"):
        return nav(list(pages), f"page_{r}", fmt=lambda x: f":material/{pages[x]}: {COURT.get(x, x)}")


def volet(titre, expanded=False):
    """Volet dépliant rangé dans une boîte au nom de la page : on peut cacher ceux de la page d'avant pendant un chargement."""
    VOLETS.append(titre)
    return st.container(key=f"volet_{num_page()}_{len(VOLETS)}").expander(titre, expanded=expanded)


VOLETS = []


def num_page():
    return [p for pages in MENU.values() for p in pages].index(page)


def section(titre, sous=""):
    st.markdown(f'<div class="sec">{esc(titre)}</div>', unsafe_allow_html=True)
    if sous:
        st.markdown(f'<div class="sub">{esc(sous)}</div>', unsafe_allow_html=True)


def avatar(url, team):
    """Petite photo sur un carré à la couleur de l'équipe (ou le logo, pour un pari sur une équipe)."""
    if not url or "/logos/" in url:
        return f'<div class="ava eq"><img src="{logo_url(esc(team))}" alt="{esc(team)}"></div>'
    return f'<div class="ava"><img src="{esc(url)}" alt=""></div>'


def bandeau(photo, team, nom, sous, droite="", tag=""):
    """Haut d'une fiche : grande photo détourée, couleur et logo de l'équipe."""
    logo = logo_url(esc(team)) if team else ""
    if photo and "/logos/" not in photo:
        image = f'<img class="cut" src="{esc(photo)}" alt="">'
    else:
        image = f'<img class="cut eq" src="{logo}" alt="">' if logo else ""
    fond = f'<img class="wm" src="{logo}" alt="">' if logo else ""
    return (
        f'<div class="ban">{fond}{image}<div class="txt">{f"<div class=tag>{esc(tag)}</div>" if tag else ""}'
        f'<div class="nom">{esc(nom)}</div>{sous}</div>{droite}</div>'
    )


def affiche(a, h, centre, noms=None, sous=("", ""), bas="", grand=False):
    """Affiche de match : une moitié par équipe."""
    noms = noms or (a, h)

    def cote(ab, nom, s, cls):
        return (
            f'<div class="moitie {cls}"><img src="{logo_url(esc(ab))}" alt=""></div><div class="eqp {cls}"><img src="{logo_url(esc(ab))}" alt="">'
            f'<b>{esc(nom)}</b>{f"<small>{s}</small>" if s else ""}</div>'
        )

    return (
        f'<div class="aff{" grand" if grand else ""}" style="--t:{tcolor(a)};--t2:{tcolor(h)}"><div class="duel">'
        f'{cote(a, noms[0], sous[0], "g")}<div class="mid">{centre}</div>{cote(h, noms[1], sous[1], "d")}</div>'
        f'{f"<div class=bas>{bas}</div>" if bas else ""}</div>'
    )


def barre_chances(pa, ph):
    """Barre partagée entre les deux équipes (pourcentages)."""
    return (
        f'<div class="duo"><b>{pa:.0f}%</b><i style="flex:{pa:.0f}"></i><i class="d" style="flex:{ph:.0f}"></i><b>{ph:.0f}%</b></div>'
    )


def versus(team, opp, home, extra=""):
    lien = "vs" if home else "@"
    return (
        f'<div class="vs">{esc(team)} {lien} <img src="{logo_url(esc(opp))}" alt=""> {esc(opp)}'
        f'{" · " + esc(extra) if extra else ""}</div>'
    )


def fmt_pct(p):
    """p entre 0 et 1 -> texte lisible, même pour les toutes petites chances."""
    v = p * 100
    return f"{v:.0f}%" if v >= 10 else (f"{v:.1f}%" if v >= 1 else f"{v:.2f}%")


def ring(p, color="#fff"):
    """Pourcentage dans son cercle."""
    return f'<div class="ring" style="--c:{color};--p:{p:.0f}%"><b>{p:.0f}<small>%</small></b></div>'


def game_card(g, grand=False):
    a, h = g["awayTeam"], g["homeTeam"]
    etat = g.get("gameState", "")
    if etat in ("LIVE", "CRIT"):
        badge = '<span class="badge b-live">En direct</span>'
    elif etat in ("FINAL", "OFF"):
        badge = '<span class="badge b-end">Terminé</span>'
    else:
        badge = f'<span class="badge b-clair">{"Prochain match" if grand else "À venir"}</span>'
    if a.get("score") is not None and h.get("score") is not None:
        gros = f'{a["score"]} - {h["score"]}'
    else:
        gros = heure_paris(g["startTimeUTC"])
    bas = ""
    if etat in ("FUT", "PRE") and (secret("ABONNEMENT", False) is not True or est_abonne()):
        if c := chances_match(a["abbrev"], h["abbrev"], classement(), fatigue):
            pa = round(100 * c[a["abbrev"]]["victoire"])
            bas = barre_chances(pa, 100 - pa) + '<div class="leg-duo">Chances de victoire, prolongation incluse</div>'
    st.markdown(
        affiche(
            a["abbrev"], h["abbrev"], f'<div class="gros">{gros}</div>{badge}',
            [x.get("commonName", {}).get("default") or x["abbrev"] for x in (a, h)],
            ["a joué hier" if x["abbrev"] in fatigue else "" for x in (a, h)], bas, grand,
        ),
        unsafe_allow_html=True,
    )
    if etat not in ("FUT", "PRE"):
        return
    with volet(f'Gardiens et blessés : {a["abbrev"]} @ {h["abbrev"]}'):
        bl, gd = blesses(), gardiens()
        for ab in (a["abbrev"], h["abbrev"]):
            nom, sur = gd.get(ab, ("pas encore connu", None))
            etat_g = {True: " (confirmé)", False: " (attendu)", None: ""}[sur]
            if bl is None:
                liste = "liste indisponible pour le moment"
            else:
                noms = [f'{n} ({"incertain" if s == "Day-To-Day" else "absent"})' for (eq, _), (n, s) in bl.items() if eq == ab]
                liste = ", ".join(noms) or "aucun"
            st.markdown(f"**{ab}**  \nGardien : {nom}{etat_g}  \nBlessés : {liste}")


def player_card(r, s, cfg, tag, fav, rank=None, note=None):
    pct = s["pct"]
    if cfg["key"] == "shots":
        big, bigsub = f'{s["avg"]:.1f}', "tirs / match"
        line = f'{s["hits"]}/{s["k"]} matchs à 3+ tirs'
    else:
        big, bigsub = f'{s["total"]}', f'{cfg["unit"]}s en {s["k"]} matchs'
        line = f'{s["hits"]}/{s["k"]} matchs avec {cfg["unit"]}'
    form = "".join(f'<i class="{"on" if d else ""}"></i>' for d in s["dots"])
    saison = f'saison : {r[cfg["season"]]} {cfg["sname"]} en {r["GP"]} matchs'
    team = r["Équipe"]
    lg = logs.get(r["id"], [])
    infos = f'<div class="muted">Temps de jeu : {esc(toi_txt(minutes(lg[:5]), minutes(lg)))}</div>' if lg else ""
    tag = " · ".join(([f"N° {rank}"] if rank else []) + (["Favori"] if fav else []))
    b = (blesses() or {}).get((team, cle_nom(r["Joueur"])))
    if b:
        infos += f'<div class="alerte">{esc("Incertain" if b[1] == "Day-To-Day" else "Blessé / absent")}</div>'
    if team in gmap:
        sous = versus(team, *gmap[team], extra=r["Pos"])
    else:
        sous = f'<div class="vs">{esc(team)} · {esc(r["Pos"])}</div>'
    st.markdown(
        f'<div class="card team" style="--t:{tcolor(team)}">'
        + bandeau(r.get("Photo"), team, r["Joueur"], sous, f'<div class="big">{big}<small>{bigsub}</small></div>', tag)
        + f'<div class="corps"><div class="form">{form}</div>'
        f'<div class="muted"><b>{pct:.0f}%</b> · {esc(line)} · {esc(note or saison)}</div>{infos}</div></div>',
        unsafe_allow_html=True,
    )


def ai_card(titre, marche, pcol, kind, r):
    prob = r[pcol]
    team = r["Équipe"]
    st.markdown(
        f'<div class="card team" style="--t:{tcolor(team)}">'
        + bandeau(r["Photo"], team, r["Joueur"], versus(team, r["Adv"], r["home"], extra=marche), ring(prob), titre)
        + f'<div class="corps"><div class="muted">{esc(reason(r, kind))}</div>'
        f'<div class="pied"><span>À jouer seulement si la cote est d\'au moins</span><b>{100 / prob:.2f}</b></div></div></div>',
        unsafe_allow_html=True,
    )


def leg_html(r, label, prob, cote=None, etat=None, detail=""):
    """Une ligne de ticket : photo, joueur, type de pari, cote et état."""
    team = r["Équipe"]
    if r.get("incertain", False):
        label += " · incertain"
    droite = f"<b>{cote:.2f}</b>{prob:.0f}% de chances" if cote else f"<b>{prob:.0f}%</b>de chances"
    if etat:
        txt, cls = ETATS[etat]
        droite += f'<br><span class="badge {cls}">{txt}</span>'
    suite = f'<div class="muted">{esc(detail)}</div>' if detail else ""
    return (
        f'<div class="leg" style="--t:{tcolor(team)}"><div class="who">{avatar(r["Photo"], team)}'
        f'<div><div class="name">{esc(r["Joueur"])}</div>{versus(team, r["Adv"], r["home"])}<div class="pari">{esc(label)}</div>{suite}</div></div>'
        f'<div class="odd">{droite}</div></div>'
    )


# ----------------------------------------------------------------------------
# Combiné à la demande : on donne une cote, l'appli cherche les joueurs
# ----------------------------------------------------------------------------
def combo_candidates(proj, kinds, marge):
    """Tous les paris possibles, avec une cote Winamax ESTIMÉE (cote juste moins la marge)."""
    out = []
    for r in proj.to_dict("records"):
        for kind in kinds:
            p = r[SLOT[kind][0]] / 100
            if p < 0.08:
                continue
            cote = round((1 - marge) / p, 2)
            if cote >= 1.15:
                match = tuple(sorted([r["Équipe"], r["Adv"]]))
                out.append(dict(r=r, kind=kind, p=p, cote=cote, log=math.log(cote), match=match))
    return out


def build_combo(cands, cible, n, max_match):
    """Cherche n paris dont les cotes multipliées tombent au plus près de la cible."""
    but = math.log(cible)
    beam = [((), 0.0)]
    for step in range(n):
        suivants = {}
        for legs, total in beam:
            ids = {c["r"]["id"] for c in legs}
            par_match = {}
            for c in legs:
                par_match[c["match"]] = par_match.get(c["match"], 0) + 1
            voulu = (but - total) / (n - step)
            libres = [c for c in cands if c["r"]["id"] not in ids and par_match.get(c["match"], 0) < max_match]
            libres.sort(key=lambda c: abs(c["log"] - voulu))
            for c in libres[:12]:
                nouveau = legs + (c,)
                cle = frozenset((x["r"]["id"], x["kind"]) for x in nouveau)
                suivants[cle] = (nouveau, total + c["log"])
        if not suivants:
            return None
        reste = n - step - 1
        if reste:
            # à chances égales, on garde d'abord les joueurs en forme
            beam = sorted(suivants.values(), key=lambda b: -sum(c["r"]["f_point"] for c in b[0]))[:40]
        else:
            beam = list(suivants.values())

    def note(b):
        ecart = abs(b[1] - but)
        return max(ecart - 0.04, 0), -sum(c["r"]["f_point"] for c in b[0])

    return list(min(beam, key=note)[0])


def combo_totals(legs):
    return math.prod(c["cote"] for c in legs), math.prod(c["p"] for c in legs)


def combo_options(cands, cible, n_choisi, max_match):
    """Jusqu'à 3 combinés (titre, paris). Sans cible atteignable, renvoie le plus proche."""
    def ecart(legs):
        return abs(math.log(combo_totals(legs)[0] / cible))

    if n_choisi:
        out, reste = [], cands
        for _ in range(3):
            legs = build_combo(reste, cible, n_choisi, max_match)
            if not legs or (out and ecart(legs) > 0.12):
                break
            out.append(legs)
            pris = {c["r"]["id"] for c in legs}
            reste = [c for c in reste if c["r"]["id"] not in pris]
        return [(f"Proposition {i}", legs) for i, legs in enumerate(out, start=1)]

    essais = [legs for n in range(2, 9) if (legs := build_combo(cands, cible, n, max_match))]
    if not essais:
        return []
    bons = [legs for legs in essais if ecart(legs) <= 0.10]
    if not bons:
        return [("Le plus proche possible", min(essais, key=ecart))]
    bons.sort(key=lambda legs: -combo_totals(legs)[1])
    out = [("Le plus probable", bons[0])]
    autres = sorted(bons[1:], key=len)[:4]
    if len(autres) > 1:
        out.append(("Entre les deux", autres[(len(autres) - 1) // 2]))
    if autres:
        out.append(("Plus de joueurs, paris plus faciles", autres[-1]))
    return out


# ----------------------------------------------------------------------------
# Tickets fun : une idée par ticket, avec des joueurs que les stats récentes soutiennent
# ----------------------------------------------------------------------------
# (ticket, tickets refaits, réussites prévues, tickets passés) du 17/11 au 20/12/2026, avec les seules stats d'avant match
FIABILITE_FUN = [
    ("Les joueurs en feu", 30, 9.5, 13), ("Les complices", 31, 7.0, 9), ("Défenses en difficulté", 23, 4.7, 6),
    ("Doublé de buteurs", 31, 5.9, 3), ("Le grand mélange", 26, 2.6, 2), ("Triplé de buteurs", 30, 1.5, 3),
    ("Le gros fun", 22, 0.5, 1),
]
FUN_MINI = {"but": 25, "passe": 40, "point": 55}  # % minimum d'une sélection : fun, mais réalisable


def tickets_fun(proj):
    """[(titre, idée, [(type, joueur)])], du plus probable au plus fou."""
    d = proj[~proj["incertain"]]
    pris, out = set(), []

    def choisir(recette):
        """recette : [(type, joueurs triés)]. Un joueur par match ; on évite ceux des autres tickets si possible."""
        legs, matchs = [], set()
        for kind, cand in recette:
            libres = [
                r for r in cand.to_dict("records")
                if r["game_id"] not in matchs and r[SLOT[kind][0]] >= FUN_MINI[kind] and r["id"] not in {x["id"] for _, x in legs}
            ]
            if not libres:
                return None
            r = next((x for x in libres if x["id"] not in pris), libres[0])
            legs.append((kind, r))
            matchs.add(r["game_id"])
        return legs

    def ajouter(titre, idee, legs):
        if legs and len(legs) >= 2:
            pris.update(r["id"] for _, r in legs)
            out.append((titre, idee, legs))

    but = d[d["f_but"] >= 2].sort_values("p_but", ascending=False)
    ajouter("Doublé de buteurs", "Deux buteurs qui ont marqué au moins 2 fois sur leurs 5 derniers matchs.", choisir([("but", but)] * 2))

    feu = d[d["f_point"] >= 5].sort_values(["f_point", "p_point"], ascending=False)
    ajouter("Les joueurs en feu", "Trois joueurs à au moins 1 point par match en ce moment.", choisir([("point", feu)] * 3))

    # le meilleur duo buteur + passeur d'une même équipe
    b, p = d[(d["f_but"] >= 1) & (d["p_but"] >= FUN_MINI["but"])], d[(d["f_passe"] >= 2) & (d["p_passe"] >= FUN_MINI["passe"])]
    duos = [(x, y) for x in b.to_dict("records") for y in p.to_dict("records") if x["Équipe"] == y["Équipe"] and x["id"] != y["id"]]
    if duos:
        x, y = max(duos, key=lambda c: (not {c[0]["id"], c[1]["id"]} & pris, c[0]["p_but"] * c[1]["p_passe"]))
        ajouter("Les complices", "Un buteur et un passeur de la même équipe : l'un peut faire marquer l'autre.", [("but", x), ("passe", y)])

    trous = d[d["ga_opp"] >= d["ga_avg"] * 1.03]
    ajouter(
        "Défenses en difficulté", "Trois joueurs face à des équipes qui encaissent plus de buts que la moyenne.",
        choisir([("but", trous.sort_values("p_but", ascending=False))] + [("point", trous.sort_values("p_point", ascending=False))] * 2),
    )
    ajouter("Triplé de buteurs", "Trois buteurs en forme, dans trois matchs différents.", choisir([("but", but)] * 3))

    forme = d[d["f_point"] >= 3]
    ajouter(
        "Le grand mélange", "Un buteur, un passeur et deux joueurs à 1+ point, dans quatre matchs différents.",
        choisir([("but", forme.sort_values("p_but", ascending=False)), ("passe", forme.sort_values("p_passe", ascending=False))]
                + [("point", forme.sort_values("p_point", ascending=False))] * 2),
    )
    ajouter(
        "Le gros fun", "Deux buteurs, deux passeurs et un joueur à 1+ point, dans cinq matchs différents.",
        choisir([("but", forme.sort_values("p_but", ascending=False))] * 2 + [("passe", forme.sort_values("p_passe", ascending=False))] * 2
                + [("point", forme.sort_values("p_point", ascending=False))]),
    )
    return sorted(out, key=lambda x: -math.prod(r[SLOT[k][0]] / 100 for k, r in x[2]))


def forme_courte(r, kind):
    col, mot = {"but": ("f_but", "but"), "passe": ("f_passe", "passe"), "point": ("f_point", "point")}[kind]
    n = int(r[col])
    pluriel = "s" if n > 1 else ""
    return f"{n} {mot}{pluriel} en 5 matchs" + (", défense fragile en face" if r["ga_opp"] >= r["ga_avg"] * 1.05 else "")


def fun_page(proj):
    section("Tickets fun", "Des tickets à thème, avec des joueurs en forme selon leurs derniers matchs. C'est pour s'amuser : petite mise conseillée.")
    # « d'autres tickets » : on écarte les joueurs déjà proposés
    if st.session_state.get("fun_jour") != jour:
        st.session_state["fun_jour"], st.session_state["fun_exclus"] = jour, set()
    exclus = st.session_state["fun_exclus"]
    tickets = tickets_fun(proj[~proj["id"].isin(exclus)])
    if exclus and len(tickets) < 2:
        st.session_state["fun_exclus"] = exclus = set()
        tickets = tickets_fun(proj)
        st.caption("Les autres joueurs ne sont pas assez en forme : je reviens aux premiers tickets.")
    if not tickets:
        st.info("Pas de ticket réalisable avec les matchs restants : trop peu de joueurs en forme. Essaie « Demain » en haut de la page.")
        return
    for i, (titre, idee, choix) in enumerate(tickets):
        legs = [make_leg(r, k, r[SLOT[k][0]] / 100) for k, r in choix]
        prob, cote = math.prod(l["p"] for l in legs), math.prod(l["cote"] for l in legs)
        niveau, cls = ("Jouable", "b-win") if prob >= 0.12 else (("Osé", "b-fut") if prob >= 0.05 else ("Fou", "b-lose"))
        lignes = "".join(leg_html(l, SLOT[l["kind"]][1], l["p"] * 100, l["cote"], None, forme_courte(r, k)) for l, (k, r) in zip(legs, choix))
        st.markdown(
            f'<div class="card combo"><div class="row"><span class="nom">{esc(titre)}</span><span class="badge {cls}">{niveau}</span></div>'
            f'<div class="muted" style="margin-top:6px">{esc(idee)}</div>{lignes}'
            f'<div class="total"><div><b>{cote:.2f}</b>cote estimée</div><div class="ok"><b>{fmt_pct(prob)}</b>1 chance sur {1 / prob:.0f}</div>'
            f'<div><b>{cote:.0f} €</b>pour 1 € misé</div></div></div>',
            unsafe_allow_html=True,
        )
        if len({l["game_id"] for l in legs}) < len(legs):
            st.caption("Deux joueurs du même match : leurs résultats sont liés, donc la cote Winamax sera sûrement différente de l'estimation.")
        bet_actions(legs, f"fun_{i}_" + "_".join(f'{l["id"]}{l["kind"]}' for l in legs), prob, cote, 1.0)
    with volet("Est-ce que ces tickets passent vraiment ?"):
        n, prevu, ok = (sum(x[i] for x in FIABILITE_FUN) for i in (1, 2, 3))
        st.markdown(f"Refaits sur 31 soirs, du 17/11 au 20/12/2026 : **{ok} tickets passés sur {n}** ({prevu:.0f} prévus), soit environ 1 sur {n / ok:.0f}.")
        petit_tableau(["Ticket", "Passés", "Prévus"], [(nom, f"{o}/{k}", f"{p:.1f}".replace(".", ",")) for nom, k, p, o in FIABILITE_FUN])
        st.caption("Calculé pour les joueurs qui ont vraiment joué. Ça ne dit pas si tu gagnes de l'argent : je n'ai pas les cotes Winamax de ces soirs-là.")
    if st.button("Proposer d'autres tickets", icon=":material/casino:"):
        st.session_state["fun_exclus"] = exclus | {r["id"] for _, _, choix in tickets for _, r in choix}
        st.rerun()
    st.caption(
        "Les cotes sont estimées : vérifie-les sur Winamax. Même « Jouable », un ticket perd bien plus souvent qu'il ne gagne. "
        "Ne mise que ce que tu peux perdre."
    )


def fiabilite():
    with volet("Est-ce que les % sont fiables ?"):
        st.markdown(
            "Comparés aux vrais résultats du 17/11 au 20/12/2026, pour les joueurs les mieux notés :\n\n"
            "| Pari | L'appli annonçait | En vrai |\n|---|---|---|\n"
            + "\n".join(f"| {m} | {a:.0f} % | {v:.0f} % |" for m, a, v in FIABILITE)
        )
        st.caption(
            "Des % justes ne veulent pas dire que tu gagnes : il faut aussi que la cote Winamax soit au-dessus de la cote juste. "
            "Les blessés et gardiens viennent d'ESPN et peuvent changer jusqu'au match : revérifie avant de jouer."
        )


def combo_page(proj, games):
    section("Combiné sur mesure", "Dis-moi la cote totale que tu vises, je cherche les joueurs et je te donne tes chances.")
    choix = nav(["5", "10", "20", "50", "100", "500", "Autre"], "cote_cible", default="20")
    if choix == "Autre":
        cible = st.number_input("Ta cote", min_value=2.0, max_value=10000.0, value=30.0, step=1.0)
    else:
        cible = float(choix)
    c1, c2 = st.columns(2)
    mise = c1.number_input("Ta mise (€)", min_value=1.0, max_value=1000.0, value=5.0, step=1.0, key="mise_combo")
    n_txt = c2.selectbox("Nombre de joueurs", ["L'appli choisit", "2", "3", "4", "5", "6", "7", "8"])

    with volet("Plus d'options"):
        noms = {"but": "Buteur", "passe": "Passeur", "point": "1+ point"}
        kinds = st.multiselect("Types de paris autorisés", list(noms), default=list(noms), format_func=noms.get, placeholder="Choisis")
        max_match = st.selectbox(
            "Joueurs maximum par match", [1, 2, 3], index=0 if len(games) >= 4 else 1,
            help="Deux joueurs du même match sont liés : le % affiché est alors moins précis.",
        )
        marge = st.slider(
            "Marge du bookmaker estimée (%)", 0, 20, 8,
            help="Sert à estimer la cote Winamax. Augmente-la si les vraies cotes sont plus basses que celles affichées.",
        ) / 100
    if not kinds:
        st.info("Choisis au moins un type de pari.")
        return

    n_choisi = int(n_txt) if n_txt.isdigit() else None
    reglages = (cible, n_choisi, tuple(kinds), max_match, marge, jour.isoformat())
    if st.session_state.get("combo_reglages") != reglages:
        st.session_state["combo_reglages"] = reglages
        st.session_state["combo_exclus"] = set()

    tous = combo_candidates(proj, kinds, marge)
    exclus = st.session_state["combo_exclus"]
    options = combo_options([c for c in tous if c["r"]["id"] not in exclus], cible, n_choisi, max_match)
    if exclus and (not options or abs(math.log(combo_totals(options[0][1])[0] / cible)) > 0.10):
        # plus assez de nouveaux joueurs : on repart de la première proposition
        st.session_state["combo_exclus"] = set()
        options = combo_options(tous, cible, n_choisi, max_match)
        st.caption("J'ai fait le tour des joueurs, je reviens aux premières propositions.")
    if not options:
        st.info("Pas assez de matchs pour ce combiné. Baisse le nombre de joueurs ou autorise plus de joueurs par match.")
        return
    if abs(math.log(combo_totals(options[0][1])[0] / cible)) > 0.12:
        st.warning(f"Impossible de s'approcher de {cible:g} avec ces réglages. Voici le plus proche.")

    for i, (titre, legs) in enumerate(options):
        cote, prob = combo_totals(legs)
        lignes = "".join(leg_html(c["r"], SLOT[c["kind"]][1], c["p"] * 100, c["cote"]) for c in legs)
        st.markdown(
            f'<div class="card combo"><div class="row"><span class="name">{esc(titre)}</span>'
            f'<span class="muted">{len(legs)} joueurs</span></div>{lignes}'
            f'<div class="total"><div><b>{cote:.2f}</b>cote estimée</div>'
            f'<div class="ok"><b>{fmt_pct(prob)}</b>1 chance sur {1 / prob:.0f}</div>'
            f'<div><b>{mise * cote:.0f} €</b>si ça passe</div></div></div>',
            unsafe_allow_html=True,
        )
        # la clé change avec les joueurs : une cote saisie ne reste pas sur un autre combiné
        ident = "_".join(f'{c["r"]["id"]}{c["kind"]}' for c in legs)
        bet_actions(
            [make_leg(c["r"], c["kind"], c["p"], c["cote"]) for c in legs], f"combo_{i}_{ident}", prob, cote, mise
        )

    if st.button("Proposer d'autres joueurs"):
        st.session_state["combo_exclus"] = exclus | {c["r"]["id"] for _, legs in options for c in legs}
        st.rerun()
    st.caption(
        "Les cotes affichées sont estimées à partir des stats : l'appli n'a pas accès aux cotes Winamax. "
        "Vérifie-les avant de jouer. Les % sont des estimations, pas une garantie : ne mise que ce que tu peux perdre."
    )


def bet_actions(legs, key, prob, cote_defaut, mise_defaut):
    """Sous chaque pari : liste à recopier sur Winamax, vérif de la cote, bouton pour l'enregistrer."""
    with volet("Jouer ce pari sur Winamax et le suivre"):
        st.markdown(
            "Winamax ne laisse pas les autres applis remplir ton panier. "
            "Copie la liste (bouton en haut à droite du cadre), ouvre Winamax et ajoute ces paris :"
        )
        st.code(
            "\n".join(f'{l["Joueur"]} ({l["Équipe"]} - {l["Adv"]}) : {SLOT[l["kind"]][1]}' for l in legs),
            language=None,
        )
        st.link_button("Ouvrir Winamax ↗", WINAMAX_URL)
        st.markdown("**Une fois le pari fait**, note la vraie cote et ta mise pour le suivre dans Mes paris :")
        c1, c2 = st.columns(2)
        cote = c1.number_input(
            "Cote Winamax", min_value=1.01, max_value=100000.0, value=float(max(round(cote_defaut, 2), 1.01)),
            step=0.05, format="%.2f", key=f"bc_{key}",
        )
        mise = c2.number_input("Mise (€)", min_value=0.1, max_value=10000.0, value=float(mise_defaut), step=1.0, key=f"bm_{key}")
        if prob * cote > 1:
            st.success(f"Cote au-dessus de la cote juste ({1 / prob:.2f}) : elle paye le risque. Gain si ça passe : {mise * cote:.2f} €.")
        else:
            st.warning(f"Cote sous la cote juste ({1 / prob:.2f}) : elle paye peu pour le risque. Gain si ça passe : {mise * cote:.2f} €.")
        if comptes_actifs() and not connecte():
            st.info("Pour enregistrer ce pari, connecte-toi dans Mon compte.")
        elif st.button("J'ai joué ce pari : l'enregistrer", key=f"bs_{key}", type="primary"):
            if add_bet(legs, mise, cote):
                st.success("Enregistré ! Il sera corrigé tout seul à la fin des matchs, dans Mes paris.")
            else:
                st.info("Ce pari est déjà dans Mes paris.")


def verdict_cote(p, cote):
    if p * cote >= SEUIL_VALUE:
        return "La cote vaut le coup", "Elle paye plus que le risque.", "#3ddc84"
    if p * cote >= 1:
        return "Trop juste", "L'avantage est trop petit, l'appli peut se tromper de quelques %.", "#f5a524"
    return "Ne joue pas", "Winamax ne paye pas assez pour le risque.", "#ff6b78"


def je_joue_page(proj):
    section("Vérifier une cote", "Choisis un joueur, tape la cote Winamax : je te dis si elle vaut le coup.")
    d = proj.sort_values("Joueur").set_index("id")
    pid = st.selectbox(
        "Joueur (tape son nom)", list(d.index), index=None, placeholder="Cherche un joueur…",
        format_func=lambda i: f'{d.loc[i, "Joueur"]} ({d.loc[i, "Équipe"]} {d.loc[i, "Match"]})',
    )
    mk = nav(list(MARKETS), "jj_mk")
    cote = st.number_input("Cote Winamax", min_value=1.01, max_value=1000.0, value=None, step=0.05, format="%.2f", placeholder="ex. 2.60")
    if pid is None or cote is None:
        st.info("Choisis un joueur et tape sa cote.")
        return
    r = {"id": pid, **d.loc[pid].to_dict()}
    kind = {v[0]: k for k, v in SLOT.items()}[MARKETS[mk][0]]
    p = r[MARKETS[mk][0]] / 100
    mini = SEUIL_VALUE / p
    titre, texte, col = verdict_cote(p, cote)
    rate = round(100 * (1 - p))
    st.markdown(
        f'<div class="card team" style="--t:{tcolor(r["Équipe"])}">'
        + bandeau(r["Photo"], r["Équipe"], r["Joueur"], versus(r["Équipe"], r["Adv"], r["home"], extra=mk), ring(100 * p))
        + f'<div class="corps"><div class="verdict" style="color:{col}">{titre}</div>'
        f'<div class="hint">{texte} À jouer seulement à partir de <b>{mini:.2f}</b>.</div>'
        f'<div class="why">Même avec une bonne cote, ce pari rate environ {rate} fois sur 100.</div></div></div>',
        unsafe_allow_html=True,
    )
    if r["incertain"]:
        st.warning("Ce joueur est incertain (petite blessure). Attends la composition avant de jouer.")
    st.markdown(f'**Gardien en face :** {gardien_txt(r["Adv"])}\n\n**Temps de jeu :** {toi_txt(r["toi5"], r["toi"])}')
    for eq in (r["Équipe"], r["Adv"]):
        if eq in fatigue:
            st.markdown(f"**{eq} a joué hier**, donc équipe moins reposée (pour info, le % du joueur n'en tient pas compte).")
    st.caption(
        "Le gardien et le temps de jeu sont là pour info. Testés sur 4 877 cas de cette saison, "
        "ils n'amélioraient pas les % : ils ne changent donc pas le verdict."
    )
    bet_actions([make_leg(r, kind, p, cote)], f"jj_{pid}_{kind}_{cote}", p, cote, 1.0)


def petit_tableau(entetes, lignes):
    """Tableau qui tient en entier sur un téléphone."""
    st.markdown(
        '<div class="card" style="padding:10px"><table style="width:100%;font-size:.8rem"><tr>'
        + "".join(f"<th>{esc(e)}</th>" for e in entetes) + "</tr>"
        + "".join("<tr>" + "".join(f'<td style="white-space:{"nowrap" if i else "normal"}">{esc(c)}</td>' for i, c in enumerate(l)) + "</tr>" for l in lignes) + "</table></div>",
        unsafe_allow_html=True,
    )


def bilan_par_type(finis):
    """Où l'argent est gagné ou perdu, et si les % affichés étaient justes."""
    comptes = [b for b in finis if b["statut"] in ("gagné", "perdu")]
    if not comptes:
        return
    types = {}
    for b in comptes:
        n = len(b["legs"])
        nom = SLOT[b["legs"][0]["kind"]][1] if n == 1 else ("Combiné de 2 ou 3" if n <= 3 else "Combiné de 4 et plus")
        types.setdefault(nom, []).append(b)
    lignes = []
    for nom, bs in types.items():
        mise, gain = sum(b["mise"] for b in bs), sum(b["gain"] for b in bs)
        lignes.append((gain - mise, nom, f'{sum(b["statut"] == "gagné" for b in bs)}/{len(bs)}', mise))
    lignes.sort(reverse=True)
    section("Bilan par type de pari", "Du plus rentable au moins rentable.")
    petit_tableau(["Type", "Gagnés", "Misé", "Bilan"], [(nom, g, f"{m:.2f} €", f"{x:+.2f} €") for x, nom, g, m in lignes])

    sel = {}
    for b in comptes:
        for l in b["legs"]:
            if l["statut"] in ("gagné", "perdu") and l["kind"] != "autre":
                sel.setdefault(l["kind"], []).append(l)
    if sel:
        st.markdown("**Tes sélections, une par une** (même dans un combiné perdu) :")
    lignes = []
    for k, ls in sel.items():
        ok = sum(l["statut"] == "gagné" for l in ls)
        lignes.append((SLOT[k][1], f"{ok}/{len(ls)}", f'{100 * sum(l["p"] for l in ls) / len(ls):.0f} %', f"{100 * ok / len(ls):.0f} %"))
    if lignes:
        petit_tableau(["Sélection", "Réussies", "Annoncé", "En vrai"], lignes)
    if len(comptes) < 30:
        st.caption(f"Seulement {len(comptes)} pari(s) fini(s) : c'est trop peu pour conclure, la chance compte encore beaucoup.")


# ----------------------------------------------------------------------------
# En direct
# ----------------------------------------------------------------------------
def moment(b):
    """« 2e période, reste 12:40 »"""
    n = (b.get("periodDescriptor") or {}).get("number") or 1
    genre = (b.get("periodDescriptor") or {}).get("periodType", "REG")
    nom = {"OT": "prolongation", "SO": "tirs au but"}.get(genre, "1re période" if n == 1 else f"{n}e période")
    h = b.get("clock") or {}
    if genre == "SO":
        return nom
    return f"pause, {nom}" if h.get("inIntermission") else f'{nom}, reste {h.get("timeRemaining", "?")}'


def heure_paris(utc):
    return datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(PARIS).strftime("%H:%M")


def etat_direct(leg):
    """(état du pari pendant le match, texte)."""
    if leg["statut"] != "en cours":
        return leg["statut"], leg["detail"]
    try:
        b = api_direct(f'/gamecenter/{leg["game_id"]}/boxscore')
    except Exception:
        return "inconnu", "résultat indisponible, nouvel essai dans une minute"
    etat = b.get("gameState")
    if b.get("gameScheduleState") in ("PPD", "CNCL"):
        return "annulé", "match reporté"
    if etat in ("FUT", "PRE"):
        return "à venir", f'commence à {heure_paris(b["startTimeUTC"])}'
    if leg["kind"] == "autre":
        score = f'{b["awayTeam"].get("score", 0)} - {b["homeTeam"].get("score", 0)}'
        if etat in ("OFF", "FINAL"):
            return "en cours", f"match fini ({score}) : note le résultat dans Mes paris"
        return "en cours", f"score {score} · {moment(b)}"
    ok, detail = reussi(leg, b)
    if etat in ("OFF", "FINAL"):
        return ("annulé", f"{detail}") if ok is None else (("gagné", f"{detail}") if ok else ("perdu", f"{detail}"))
    if ok is None:
        return "en cours", f"pas sur la feuille de match · {moment(b)}"
    if leg["kind"] in PARIS_EQUIPE:
        return ("en tête" if ok else "en cours"), f"{detail} · {moment(b)}"
    return ("réussi", f"{detail}") if ok else ("en cours", f"{detail} · {moment(b)}")


@st.fragment(run_every=60)
def direct_page():
    section("En direct", "Se met à jour tout seul toutes les minutes. Laisse la page ouverte.")
    paris = [b for b in load_bets() if b["statut"] == "en cours"]
    st.markdown('<div class="sec2">Tes paris en cours</div>', unsafe_allow_html=True)
    if comptes_actifs() and not connecte():
        st.info("Connecte-toi dans Mon compte pour suivre tes paris ici.")
    elif not paris:
        st.info("Aucun pari en cours. Enregistre un pari avec « J'ai joué ce pari » pour le suivre ici.")
    for b in reversed(paris):
        etats = [etat_direct(l) for l in b["legs"]]
        noms = [e for e, _ in etats]
        if "perdu" in noms:
            badge = '<span class="badge b-lose">Perdu</span>'
        elif all(e in ("gagné", "réussi", "annulé") for e in noms):
            badge = '<span class="badge b-win">Tout est bon</span>'
        else:
            faits = sum(e in ("gagné", "réussi") for e in noms)
            badge = f'<span class="badge b-fut">{faits}/{len(noms)} réussi(s)</span>'
        lignes = "".join(leg_html(l, SLOT[l["kind"]][1], l["p"] * 100, l["cote"], e, txt) for l, (e, txt) in zip(b["legs"], etats))
        st.markdown(
            f'<div class="card combo"><div class="row"><span class="muted">{b["mise"]:.2f} € à {b["cote"]:.2f} · '
            f'{b["mise"] * b["cote"]:.2f} € si ça passe</span>{badge}</div>{lignes}</div>',
            unsafe_allow_html=True,
        )

    try:
        sc = api_direct("/score/now")
    except Exception:
        st.warning("Les scores ne répondent pas. Nouvel essai dans une minute.")
        return
    st.markdown('<div class="sec2">Les matchs</div>', unsafe_allow_html=True)
    if not sc.get("games"):
        st.info("Aucun match pour le moment.")
    for g in sorted(sc.get("games", []), key=lambda g: g.get("gameState") not in ("LIVE", "CRIT")):
        a, h, etat = g["awayTeam"], g["homeTeam"], g.get("gameState")
        if g.get("gameScheduleState", "OK") != "OK":
            quand, badge = "Reporté", "b-end"
        elif etat in ("LIVE", "CRIT"):
            quand, badge = moment(g), "b-live"
        elif etat in ("OFF", "FINAL"):
            quand, badge = "Terminé", "b-end"
        else:
            quand, badge = "À venir", "b-clair"
        score = f'{a.get("score", 0)} - {h.get("score", 0)}' if etat in ("LIVE", "CRIT", "OFF", "FINAL") else heure_paris(g["startTimeUTC"])
        buts = {}
        for x in g.get("goals", []):
            cle = (x.get("teamAbbrev"), x.get("name", {}).get("default", "?"))
            buts[cle] = buts.get(cle, 0) + 1
        txt = " · ".join(f'{n} ({eq}){f" x{k}" if k > 1 else ""}' for (eq, n), k in buts.items())
        st.markdown(
            affiche(
                a["abbrev"], h["abbrev"], f'<div class="gros">{score}</div><span class="badge {badge}">{esc(quand)}</span>',
                [x.get("name", {}).get("default") or x["abbrev"] for x in (a, h)], bas=f'<div class="muted">Buteurs : {esc(txt)}</div>' if txt else "",
            ),
            unsafe_allow_html=True,
        )
    st.caption(f"Mis à jour à {datetime.now(PARIS):%H:%M:%S}. Un but peut être annulé par la vidéo : le résultat final est celui de Mes paris.")


# ----------------------------------------------------------------------------
# Équipes
# ----------------------------------------------------------------------------
def equipes_page(games):
    section("Équipes", "Les chances de victoire de chaque équipe, avec la cote à partir de laquelle ça vaut le coup.")
    a_venir = [g for g in games if g.get("gameState") in ("FUT", "PRE")]
    if not a_venir:
        st.info("Tous les matchs de ce jour ont commencé ou sont finis. Choisis « Demain » en haut de la page.")
        return
    cl = classement()
    if not cl:
        st.warning("L'API NHL n'a pas envoyé le classement. Recharge la page dans une minute.")
        return
    calculs = {}
    for g in a_venir:
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        c = chances_match(a, h, cl, fatigue)
        if c is None:
            st.info(f"{a} @ {h} : pas assez de matchs joués pour donner un %.")
            continue
        calculs[f"{a} @ {h}"] = (g, c)

        def bilan_eq(ab):
            x = cl[ab]
            return f'{x["wins"]} V · {x["losses"] + x["otLosses"]} D' + (" · a joué hier" if ab in fatigue else "")

        fav = max((a, h), key=lambda e: c[e]["victoire"])
        st.markdown(
            affiche(
                a, h, f'<div class="gros">{heure_paris(g["startTimeUTC"])}</div>',
                [g[k].get("commonName", {}).get("default") or g[k]["abbrev"] for k in ("awayTeam", "homeTeam")], [bilan_eq(a), bilan_eq(h)],
                barre_chances(100 * c[a]["victoire"], 100 * c[h]["victoire"]) + '<div class="leg-duo">Chances de victoire, prolongation incluse</div>',
            )
            + f'<div class="card suite"><div class="total"><div><b>{100 * c[a]["victoire60"]:.0f}%</b>{esc(a)} en 60 min</div>'
            f'<div><b>{100 * c["nul"]:.0f}%</b>nul à 60 min</div><div><b>{100 * c[h]["victoire60"]:.0f}%</b>{esc(h)} en 60 min</div></div>'
            f'<div class="hint">Favori : {esc(fav)}. À jouer seulement à partir de <b>{SEUIL_VALUE / c[fav]["victoire"]:.2f}</b> '
            f'(prolongation incluse) ou <b>{SEUIL_VALUE / c[fav]["victoire60"]:.2f}</b> (60 min).</div>'
            f'<div class="muted" style="margin-top:8px">Buts marqués / encaissés par match : '
            + " · ".join(f'{esc(e)} {cl[e]["goalFor"] / cl[e]["gamesPlayed"]:.1f} / {cl[e]["goalAgainst"] / cl[e]["gamesPlayed"]:.1f}' for e in (a, h))
            + "</div></div>",
            unsafe_allow_html=True,
        )

    if calculs:
        section("Vérifie la cote d'une équipe")
        c1, c2 = st.columns(2)
        m = c1.selectbox("Match", list(calculs), key="eq_match")
        g, c = calculs[m]
        eq = c2.selectbox("Vainqueur", m.split(" @ "), key="eq_choix")
        kind = {"Prolongation incluse": "victoire", "60 minutes (1N2)": "victoire60"}[nav(["Prolongation incluse", "60 minutes (1N2)"], "eq_type")]
        st.caption("Regarde bien quel pari c'est sur Winamax : en « 60 minutes », une victoire en prolongation est perdue.")
        cote = st.number_input("Cote Winamax", min_value=1.01, max_value=100.0, value=None, step=0.05, format="%.2f", placeholder="ex. 1.95", key="eq_cote")
        if cote:
            p = c[eq][kind]
            titre, texte, col = verdict_cote(p, cote)
            st.markdown(
                f'<div class="card team" style="--t:{tcolor(eq)}">'
                + bandeau("", eq, eq, f'<div class="vs">{esc(SLOT[kind][1])}</div>', ring(100 * p))
                + f'<div class="corps"><div class="verdict" style="color:{col}">{titre}</div>'
                f'<div class="hint">{texte} À jouer seulement à partir de <b>{SEUIL_VALUE / p:.2f}</b>.</div>'
                f'<div class="why">Même avec une bonne cote, ce pari rate environ {100 * (1 - p):.0f} fois sur 100.</div></div></div>',
                unsafe_allow_html=True,
            )
            dom = g["homeTeam"]["abbrev"] == eq
            t = g["homeTeam"] if dom else g["awayTeam"]
            r = {
                "id": t["id"], "Joueur": t.get("commonName", {}).get("default", eq), "Équipe": eq, "home": dom, "Photo": logo_url(eq),
                "Adv": (g["awayTeam"] if dom else g["homeTeam"])["abbrev"], "game_id": g["id"], "incertain": False,
            }
            bet_actions([make_leg(r, kind, p, cote)], f"eq_{g['id']}_{eq}_{kind}_{cote}", p, cote, 1.0)

    with volet("Est-ce que ces % sont fiables ?"):
        st.markdown(
            "Vérifiés sur 499 matchs de cette saison (prolongation incluse) :\n\n"
            "| L'appli donnait le favori | Matchs | Annoncé | En vrai |\n|---|---|---|---|\n"
            + "\n".join(f"| {n} | {k} | {a:.0f} % | {v:.0f} % |" for n, k, a, v in FIABILITE_EQ)
        )
        st.caption(
            "Sous 55 %, c'est du pile ou face. La fatigue compte ici : sur 355 matchs, une équipe qui avait joué la veille contre une équipe "
            "reposée n'a gagné que 41 % du temps. Les blessés et le gardien ne sont pas pris en compte : regarde Matchs du jour. "
            "Je ne donne pas de % sur le nombre de buts (plus ou moins de 5,5) : testé, l'appli ne faisait pas mieux que le hasard."
        )


# ----------------------------------------------------------------------------
# Résultats de l'IA : ses paris des jours passés, refaits avec les stats d'avant le match
# ----------------------------------------------------------------------------
def paris_ia_du(d):
    """[(titre, pari corrigé)], ou None si tout n'a pas pu être chargé."""
    gs = [g for g in games_of_day(d) if g.get("gameState") in ("OFF", "FINAL") and g.get("gameType") in (2, 3)]
    if not gs:
        return []
    feuilles = {}
    try:
        for g, b in zip(gs, en_parallele(feuille_finie, [g["id"] for g in gs], f"Résultats du {d:%d/%m}")):
            feuilles[g["id"]] = b
    except Exception:
        return None
    rows, logs_, manque = load_players(tuple(sorted(games_map(gs))), 6)
    if manque or not rows:
        return None
    gm, ids = games_map(gs), game_ids(gs)
    # seulement ce qu'on savait avant le match
    avant = {pid: [x for x in lg if x.get("gameDate", "") < d.isoformat()] for pid, lg in logs_.items()}
    rows = [r for r in rows if joueur_du_match(feuilles[ids[r["Équipe"]]], r["id"])]
    proj = projections(rows, avant, gm, passe_le=d)
    if proj.empty:
        return []
    proj["game_id"], proj["incertain"] = proj["Équipe"].map(ids), False
    out = []
    for titre, _, pcol, kind, r in ai_picks(proj):
        out.append((titre, make_leg(r, kind, r[pcol] / 100)))
    out += [("Combiné", make_leg(r, "point", r["p_point"] / 100)) for r in ai_combo(proj)]
    for _, l in out:
        ok, l["detail"] = reussi(l, feuilles[l["game_id"]])
        l["statut"] = "gagné" if ok else "perdu"
    return out


def resultats_ia_page():
    section("Résultats de l'IA", "Ses paris des jours passés, comparés à ce qui s'est vraiment passé. Compte 1 à 2 minutes au premier chargement.")
    choix = nav(["Hier", "Avant-hier", "7 derniers jours"], "ia_jours")
    n = {"Hier": [1], "Avant-hier": [2], "7 derniers jours": list(range(1, 8))}[choix]
    if len(n) > 1 and not st.toggle("Charger les 7 jours (2 à 3 minutes la première fois)", key="ia_7"):
        return
    tous, combis, rates, detail = [], [], 0, []
    for k in n:
        d = today_nhl - timedelta(days=k)
        res = paris_ia_du(d)
        if res is None:
            rates += 1
            continue
        if res:
            combi = [l for t, l in res if t == "Combiné"]
            tous += [l for t, l in res if t != "Combiné"]
            if len(combi) >= 2:
                combis.append(all(l["statut"] == "gagné" for l in combi))
            detail.append((d, res))
    if rates:
        st.warning(f"{rates} jour(s) pas encore disponibles : matchs pas finis ou API NHL occupée. Réessaie plus tard.")
    if not tous:
        if not rates:
            st.info("Aucun match ce jour-là.")
        return
    ok, attendu = sum(l["statut"] == "gagné" for l in tous), sum(l["p"] for l in tous)
    tuiles([(f"{ok}/{len(tous)}", "paris réussis"), (f"{attendu:.1f}".replace(".0", ""), "réussites prévues"), (f"{sum(combis)}/{len(combis)}", "combinés réussis")])
    for d, res in detail:
        lignes = "".join(
            leg_html(l, t if t.startswith(SLOT[l["kind"]][1]) else f'{t} · {SLOT[l["kind"]][1]}', l["p"] * 100, None, l["statut"], l["detail"]) for t, l in res
        )
        st.markdown(f'<div class="card combo"><span class="name">Matchs du {d:%d/%m}</span>{lignes}</div>', unsafe_allow_html=True)
    st.caption(
        "Les paris sont recalculés avec les stats d'avant chaque match, pour les joueurs qui ont vraiment joué, avec les 6 meilleurs de chaque équipe. "
        "Ils peuvent donc être un peu différents de ceux affichés ce jour-là. Peu de paris = beaucoup de chance dans le résultat."
    )


def chance_pari(kind, g, d, eq, joueur, cote):
    """Le % de l'appli pour un pari ajouté à la main. Sans assez de données, on le déduit de la cote."""
    a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
    try:
        if kind in PARIS_EQUIPE:
            if c := chances_match(a, h, classement(), equipes_fatiguees(d)):
                return c[eq][kind]
        elif joueur:
            avant = [x for x in api_log(joueur["id"]) if x.get("gameDate", "") < d.isoformat()]
            proj = projections([joueur], {joueur["id"]: avant}, games_map([g]))
            if not proj.empty:
                return float(proj.iloc[0][SLOT[kind][0]]) / 100
    except Exception:
        pass
    return min((1 - MARGE_DEFAUT) / cote, 0.95)


def ajouter_pari():
    """Formulaire pour un pari pris directement sur Winamax."""
    if msg := st.session_state.pop("aj_msg", None):
        st.success(msg)
    legs = st.session_state.setdefault("aj_legs", [])
    with volet("Ajouter un pari déjà fait sur Winamax", expanded=bool(legs)):
        matchs = [
            (d, g)
            for d in (today_nhl, today_nhl + timedelta(days=1), today_nhl - timedelta(days=1))
            for g in games_of_day(d)
        ]
        if not matchs:
            st.info("Aucun match trouvé entre hier et demain. Recharge la page dans une minute.")
            return
        quand = {today_nhl: "Ce soir", today_nhl + timedelta(days=1): "Demain", today_nhl - timedelta(days=1): "Hier"}
        n = st.session_state.setdefault("aj_n", 0)  # change après chaque ajout : le formulaire repart vide
        i = st.selectbox(
            "Match", range(len(matchs)), key=f"aj_match_{n}",
            format_func=lambda i: f'{quand[matchs[i][0]]} : {matchs[i][1]["awayTeam"]["abbrev"]} @ {matchs[i][1]["homeTeam"]["abbrev"]}',
        )
        d, g = matchs[i]
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        kind = st.selectbox(
            "Type de pari", ["but", "passe", "point", "victoire", "victoire60", "autre"], key=f"aj_kind_{n}", format_func=lambda k: SLOT[k][1]
        )
        joueur, eq, nom = None, h, ""
        if kind == "autre":
            nom = st.text_input("Écris ton pari", placeholder="Exemple : plus de 5,5 buts", key=f"aj_txt_{n}").strip()[:60]
            st.caption("L'appli ne sait pas corriger ce pari toute seule : tu noteras toi-même s'il est gagné ou perdu.")
        elif kind in PARIS_EQUIPE:
            eq = st.selectbox("Équipe", [a, h], key=f"aj_eq_{g['id']}_{n}")
        else:
            joueurs = []
            for e in (a, h):
                for s in safe_api(f"/club-stats/{e}/now", {}).get("skaters", []):
                    joueurs.append({
                        "id": s["playerId"], "Joueur": f'{s["firstName"]["default"]} {s["lastName"]["default"]}', "Équipe": e,
                        "Pos": s.get("positionCode", ""), "Photo": s.get("headshot", ""),
                    })
            joueurs.sort(key=lambda j: j["Joueur"])
            if not joueurs:
                st.warning("L'API NHL n'a pas envoyé les joueurs. Recharge la page dans une minute.")
            k = st.selectbox(
                "Joueur (tape son nom)", range(len(joueurs)), index=None, placeholder="Cherche un joueur…", key=f"aj_j_{g['id']}_{n}",
                format_func=lambda k: f'{joueurs[k]["Joueur"]} ({joueurs[k]["Équipe"]})',
            )
            if k is not None:
                joueur = joueurs[k]
                eq = joueur["Équipe"]
        cote = st.number_input(
            "Cote Winamax de cette sélection", min_value=1.01, max_value=1000.0, value=None, step=0.05, format="%.2f",
            placeholder="ex. 2.60", key=f"aj_cote_{n}",
        )
        if st.button("Ajouter cette sélection", key="aj_plus", type="secondary" if legs else "primary"):
            if cote is None or (kind == "autre" and not nom) or (kind in ("but", "passe", "point") and not joueur):
                st.warning("Il manque le joueur, le texte du pari ou la cote.")
            else:
                dom = eq == h
                t = g["homeTeam"] if dom else g["awayTeam"]
                r = {
                    "id": joueur["id"] if joueur else (t["id"] if kind != "autre" else uuid.uuid4().int % 10**9),
                    "Joueur": joueur["Joueur"] if joueur else (nom or t.get("commonName", {}).get("default", eq)),
                    "Équipe": eq, "Adv": a if dom else h, "home": dom, "Photo": joueur["Photo"] if joueur else logo_url(eq),
                    "game_id": g["id"], "incertain": False,
                }
                with st.spinner("Calcul des chances…"):
                    legs.append(make_leg(r, kind, chance_pari(kind, g, d, eq, joueur, cote), cote))
                st.session_state["aj_n"] = n + 1
                st.rerun()

        if legs:
            st.markdown("**Ton pari**")
            st.markdown("".join(leg_html(l, SLOT[l["kind"]][1], l["p"] * 100, l["cote"]) for l in legs), unsafe_allow_html=True)
            st.caption("Pari simple : passe à la mise. Combiné : ajoute les autres sélections avec le formulaire au-dessus.")
            c1, c2 = st.columns(2)
            mise = c1.number_input("Mise (€)", min_value=0.1, max_value=10000.0, value=None, step=1.0, placeholder="ex. 5", key="aj_mise")
            total = c2.number_input(
                "Cote totale", min_value=1.01, max_value=100000.0, value=float(round(math.prod(l["cote"] for l in legs), 2)),
                step=0.05, format="%.2f", key=f"aj_total_{n}", help="Corrige-la si Winamax affiche une autre cote.",
            )
            if st.button("Enregistrer ce pari", key="aj_ok", type="primary"):
                if mise is None:
                    st.warning("Écris ta mise.")
                elif add_bet(legs, mise, total):
                    st.session_state["aj_legs"], st.session_state["aj_n"] = [], n + 1
                    st.session_state["aj_msg"] = "Pari enregistré ! Suis-le dans En direct."
                    st.rerun()
                else:
                    st.info("Ce pari est déjà enregistré.")
            if st.button("Tout effacer et recommencer", key="aj_non"):
                st.session_state["aj_legs"], st.session_state["aj_n"] = [], n + 1
                st.rerun()


def mes_paris_page():
    section("Mes paris", "Corrigés tout seuls quand les matchs sont finis.")
    bets = load_bets()
    if any(b["statut"] == "en cours" for b in bets):
        with st.spinner("Vérification des résultats…"):
            if settle_all(bets):
                save_bets(bets)
    ajouter_pari()

    if not bets:
        st.info("Aucun pari enregistré. Ouvre « Ajouter un pari déjà fait » juste au-dessus, ou « Jouer ce pari » dans Combiné et Sélections IA.")
    else:
        finis = [b for b in bets if b["statut"] != "en cours"]
        en_cours = [b for b in bets if b["statut"] == "en cours"]
        mises = sum(b["mise"] for b in finis)
        gains = sum(b["gain"] for b in finis)
        bilan = gains - mises
        gagnes = sum(b["statut"] == "gagné" for b in finis)
        st.markdown(
            f'<div class="total"><div><b>{len(en_cours)}</b>en cours ({sum(b["mise"] for b in en_cours):.0f} € misés)</div>'
            f'<div><b>{gagnes}/{len(finis)}</b>paris gagnés</div>'
            f'<div class="{"ok" if bilan >= 0 else "ko"}"><b>{bilan:+.2f} €</b>bilan des paris finis</div></div>',
            unsafe_allow_html=True,
        )
        bilan_par_type(finis)
        filtre = st.radio("Afficher", ["En cours", "Terminés", "Tous"], horizontal=True, label_visibility="collapsed")
        liste = {"En cours": en_cours, "Terminés": finis, "Tous": bets}[filtre]
        if not liste:
            st.info("Rien ici pour l'instant.")
        badges = {
            "en cours": '<span class="badge b-fut">En cours</span>',
            "gagné": '<span class="badge b-win">Gagné</span>',
            "perdu": '<span class="badge b-lose">Perdu</span>',
            "remboursé": '<span class="badge b-end">Remboursé</span>',
        }
        for b in reversed(liste):
            lignes = "".join(
                leg_html(
                    l, SLOT[l["kind"]][1], l["p"] * 100, l["cote"], None if l["statut"] == "en cours" else l["statut"], l["detail"]
                )
                for l in b["legs"]
            )
            if b["statut"] == "gagné":
                fin = f'<div class="ok"><b>+{b["gain"] - b["mise"]:.2f} €</b>gagné ({b["gain"]:.2f} € reçus)</div>'
            elif b["statut"] == "perdu":
                fin = f'<div class="ko"><b>-{b["mise"]:.2f} €</b>perdu</div>'
            elif b["statut"] == "remboursé":
                fin = f'<div><b>{b["mise"]:.2f} €</b>remboursés</div>'
            else:
                fin = f'<div><b>{b["mise"] * b["cote"]:.2f} €</b>si ça passe</div>'
            st.markdown(
                f'<div class="card combo"><div class="row"><span class="muted">Joué le {esc(b["cree"])} · '
                f'{len(b["legs"])} sélection(s)</span>{badges.get(b["statut"], "")}</div>{lignes}'
                f'<div class="total"><div><b>{b["mise"]:.2f} €</b>mise</div><div><b>{b["cote"]:.2f}</b>cote</div>{fin}</div></div>',
                unsafe_allow_html=True,
            )
            for i, l in enumerate(b["legs"]):
                if l["kind"] == "autre" and l["statut"] == "en cours" and b["statut"] == "en cours":
                    st.markdown(f'**{l["Joueur"]}** : quand le match est fini, note le résultat.')
                    for c, txt, statut in zip(st.columns(3), ("Gagné", "Perdu", "Annulé"), ("gagné", "perdu", "annulé")):
                        if c.button(txt, key=f'man_{b["id"]}_{i}_{statut}'):
                            l["statut"] = statut
                            settle_bet(b)
                            save_bets(bets)
                            st.rerun()
            if st.button("Supprimer ce pari", key=f'del_{b["id"]}', type="tertiary", icon=":material/delete:"):
                save_bets([x for x in load_bets() if x["id"] != b["id"]])
                st.rerun()
        if any(l["statut"] == "annulé" for b in bets for l in b["legs"]):
            st.caption("Joueur absent ou match reporté : Winamax compte en général la sélection à cote 1. Vérifie le gain sur Winamax.")

    with volet("Sauvegarde"):
        st.caption(
            "Tes paris sont gardés dans ton compte. Tu peux aussi en télécharger une copie." if comptes_actifs() else
            "Sur un hébergement gratuit (Streamlit Cloud), le fichier des paris peut être effacé quand l'appli redémarre. "
            "Télécharge une sauvegarde de temps en temps."
        )
        st.download_button(
            "Télécharger mes paris", json.dumps(load_bets(), ensure_ascii=False, indent=1), "paris_nhl.json", "application/json"
        )
        f = st.file_uploader("Restaurer une sauvegarde", type="json")
        if f is not None:
            try:
                nouveaux = json.load(f)
                actuels = load_bets()
                ids = {b["id"] for b in actuels}
                ajout = [b for b in nouveaux if isinstance(b, dict) and "legs" in b and b.get("id") not in ids]
                if ajout:
                    save_bets(actuels + ajout)
                    st.success(f"{len(ajout)} pari(s) restauré(s). Recharge la page pour les voir.")
                else:
                    st.info("Tous les paris de ce fichier sont déjà là.")
            except Exception:
                st.error("Ce fichier n'est pas une sauvegarde valide.")


def face_a_face_page(rows, logs, games):
    section(
        "Face à face",
        "Ce que chaque joueur a fait uniquement contre l'équipe d'en face, sur leurs dernières rencontres.",
    )
    if not games:
        st.info("Aucun match ce jour-là. Choisis un autre jour en haut de la page.")
        return
    noms = [f'{g["awayTeam"]["abbrev"]} @ {g["homeTeam"]["abbrev"]}' for g in games]
    choix = st.selectbox("Match", noms)
    a, h = choix.split(" @ ")
    c1, c2 = st.columns(2)
    with c1:
        n = int(nav(["5", "10"], "h2h_n", default="10"))
    with c2:
        poste = st.selectbox("Poste", ["Tous", "Attaquants", "Défenseurs"], key="h2h_poste", label_visibility="collapsed")
    cat = nav(list(CATS), "cat_h2h")
    cfg = CATS[cat]

    joueurs = [(r, h if r["Équipe"] == a else a) for r in rows if r["Équipe"] in (a, h)]
    if poste == "Attaquants":
        joueurs = [j for j in joueurs if j[0]["Pos"] in ("C", "L", "R")]
    elif poste == "Défenseurs":
        joueurs = [j for j in joueurs if j[0]["Pos"] == "D"]
    with st.spinner("Recherche des anciens face-à-face (un peu long la première fois)…"):
        h2h, manquants = load_h2h(joueurs, logs, saison_de(jour))
    if manquants:
        h2h_passe.clear()
        st.warning(f"L'API NHL n'a pas tout envoyé ({manquants} joueurs incomplets). Recharge dans une minute.")

    debut = saison_de(jour) // 10000 - H2H_SAISONS_PASSEES
    for team, opp in ((a, h), (h, a)):
        st.markdown(
            f'<div class="sec2"><img src="{logo_url(esc(team))}" alt="">{esc(team)} contre {esc(opp)}<img src="{logo_url(esc(opp))}" alt=""></div>',
            unsafe_allow_html=True,
        )
        items, jamais = [], 0
        for r, _ in joueurs:
            if r["Équipe"] != team:
                continue
            s = stats_for(h2h.get(r["id"], []), cfg, n)
            if s["k"]:
                items.append((r, s))
            else:
                jamais += 1
        items.sort(key=lambda it: (it[1]["avg"], it[1]["pct"]), reverse=True)
        if not items:
            st.info(f"Aucun joueur de {team} n'a affronté {opp} depuis {debut}.")
            continue
        for i, (r, s) in enumerate(items, start=1):
            moy_saison = r[cfg["season"]] / max(r["GP"], 1)
            unite = "tirs" if cfg["key"] == "shots" else cfg["unit"]
            fleche = "↑" if s["avg"] > moy_saison * 1.15 else ("↓" if s["avg"] < moy_saison * 0.85 else "=")
            dernier = h2h[r["id"]][0].get("gameDate", "")[:4]
            note = (
                f"{s['avg']:.2f} {unite}/match contre {opp} {fleche} "
                f"(saison : {moy_saison:.2f}) · dernier face-à-face : {dernier}"
            )
            player_card(r, s, cfg, "", False, rank=i, note=note)
        if jamais:
            st.caption(f"{jamais} joueur(s) de {team} n'ont pas affronté {opp} depuis {debut}.")
    st.caption(
        f"Saison régulière uniquement, saison en cours et les {H2H_SAISONS_PASSEES} d'avant. "
        "Chaque barre est un face-à-face (le plus récent à droite). Peu de matchs = à prendre avec prudence."
    )


# ----------------------------------------------------------------------------
# Recherche : la fiche de n'importe quel joueur de la NHL
# ----------------------------------------------------------------------------
POSTES = {"C": "Centre", "L": "Ailier gauche", "R": "Ailier droit", "D": "Défenseur", "G": "Gardien"}


def sans_accent(x):
    return unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower()


@st.cache_data(ttl=3600, show_spinner=False)
def chercher_joueur(nom):
    """Joueurs en activité dont le nom correspond ; sinon, les retraités."""
    for actif in ({"active": "true"}, {}):
        r = requests.get(RECHERCHE, params={"culture": "en-us", "limit": 100, "q": nom, **actif}, timeout=15)
        r.raise_for_status()
        if res := r.json():
            # l'API ajoute des noms qui ressemblent : on garde d'abord ceux qui contiennent tout ce qui est tapé
            exacts = [j for j in res if all(mot in sans_accent(j["name"]) for mot in sans_accent(nom).split())]
            return exacts or res[:20]
    return []


def tuiles(valeurs):
    st.markdown(
        '<div class="total" style="margin:0 0 12px">' + "".join(f"<div><b>{esc(v)}</b>{esc(n)}</div>" for v, n in valeurs) + "</div>",
        unsafe_allow_html=True,
    )


def saison_txt(s):
    return f"{str(s)[:4]}-{str(s)[6:]}" if s else ""


def jour_txt(iso):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[2:4]}"


def barres(dots):
    return '<div class="form">' + "".join(f'<i class="{"on" if d else ""}"></i>' for d in dots) + "</div>"


def par_saison(totaux, gardien):
    """Une ligne par saison NHL (saison régulière), même si le joueur a changé d'équipe en cours de route."""
    saisons = {}
    for x in totaux:
        if x.get("leagueAbbrev") == "NHL" and x.get("gameTypeId") == 2:
            saisons.setdefault(x["season"], []).append(x)
    out = []
    for s in sorted(saisons, reverse=True):
        xs = saisons[s]

        def tot(k):
            return sum(x.get(k) or 0 for x in xs)

        ligne = {
            "Saison": saison_txt(s),
            "Équipe": " / ".join(x.get("teamCommonName", {}).get("default", "?") for x in xs),
            "Matchs": tot("gamesPlayed"),
        }
        if gardien:
            tirs = tot("shotsAgainst")
            ligne |= {
                "Victoires": tot("wins"),
                "% arrêts": round(100 * (1 - tot("goalsAgainst") / tirs), 1) if tirs else None,
                "Blanchissages": tot("shutouts"),
            }
        else:
            ligne |= {
                "Buts": tot("goals"),
                "Passes": tot("assists"),
                "Points": tot("points"),
                "Points/match": round(tot("points") / max(tot("gamesPlayed"), 1), 2),
                "Tirs": tot("shots"),
            }
        out.append(ligne)
    return out


def choisir_joueur(label, exemple, key):
    """Champ de recherche. Renvoie le joueur choisi, ou None."""
    nom = st.text_input(label, placeholder=f"Exemple : {exemple}", key=key).strip()
    if len(nom) < 2:
        st.info("Écris au moins 2 lettres du nom.")
        return None
    try:
        res = chercher_joueur(nom)
    except Exception:
        st.warning("La recherche NHL ne répond pas. Réessaie dans une minute.")
        return None
    if not res:
        st.info(f"Aucun joueur trouvé pour « {nom} ». Vérifie l'orthographe ou tape seulement le début du nom.")
        return None
    if len(res) == 1:
        return res[0]
    i = st.selectbox(
        f"{len(res)} joueurs trouvés, choisis le bon",
        range(len(res)),
        format_func=lambda i: f'{res[i]["name"]} ({res[i].get("teamAbbrev") or res[i].get("lastTeamAbbrev") or "sans équipe"}'
        f' · {POSTES.get(res[i].get("positionCode"), "?")})',
        key=f"{key}_choix_{nom.lower()}",
    )
    return res[i]


def recherche_page():
    section("Recherche", "Tape le nom d'un joueur NHL, même s'il ne joue pas ce soir, puis valide.")
    comparer = nav(["Un joueur", "Comparer 2 joueurs"], "rech_mode") != "Un joueur"
    try:
        if not comparer:
            if j := choisir_joueur("Nom du joueur", "McDavid", "rech_nom"):
                with st.spinner("Chargement du joueur…"):
                    fiche_joueur(j["name"], int(j["playerId"]))
            return
        c1, c2 = st.columns(2)
        with c1:
            j1 = choisir_joueur("Joueur 1", "McDavid", "cmp_1")
        with c2:
            j2 = choisir_joueur("Joueur 2", "Matthews", "cmp_2")
        if j1 and j2:
            if j1["playerId"] == j2["playerId"]:
                st.info("C'est deux fois le même joueur.")
            elif (j1.get("positionCode") == "G") != (j2.get("positionCode") == "G"):
                st.info("Un gardien ne peut être comparé qu'à un autre gardien.")
            else:
                with st.spinner("Chargement des joueurs…"):
                    comparer_joueurs(j1, j2)
    except requests.RequestException:
        st.warning("L'API NHL n'a pas tout envoyé. Réessaie dans une minute.")


def chances_du_jour(joueurs, logs_):
    """% de ce soir, les mêmes que dans Sélections IA. Vide si le joueur ne joue pas ou n'a pas de vraie saison passée."""
    a_venir = games_map([g for g in games if g.get("gameState") in ("FUT", "PRE")])
    rows = [
        {"id": int(j["playerId"]), "Joueur": j["name"], "Équipe": j.get("teamAbbrev"), "Pos": j.get("positionCode"), "Photo": ""}
        for j in joueurs
        if j.get("teamAbbrev") in a_venir
    ]
    if not rows:
        return {}
    y = saison_de(jour) // 10000 - 1
    try:
        passe = saison_passee(tuple(sorted(goals_against_per_game()[0])), y * 10000 + y + 1)
    except Exception:
        return {}
    rows = [r for r in rows if passe.get(r["id"], {}).get("gp", 0) >= 20]
    return {r["id"]: r for r in projections(rows, logs_, a_venir).to_dict("records")} if rows else {}


def comparer_joueurs(j1, j2):
    js, gardien = (j1, j2), j1.get("positionCode") == "G"
    ids = [int(j["playerId"]) for j in js]
    fiches = [api(f"/player/{i}/landing") for i in ids]
    vedettes = [f.get("featuredStats") or {} for f in fiches]
    saisons = [(v.get("regularSeason") or {}).get("subSeason") for v in vedettes]
    for j, s in zip(js, saisons):
        if not s:
            st.info(f'Pas de statistiques récentes en NHL pour {j["name"]}.')
            return
    logs_ = {i: api_log(i) for i in ids}
    c1, c2 = st.columns(2)
    for c, j, f, v in zip((c1, c2), js, fiches, vedettes):
        team = f.get("currentTeamAbbrev")
        sous = versus(team, *gmap[team]) if team in gmap else f'<div class="vs">{esc(team or "Sans équipe")}</div>'
        etat = (blesses() or {}).get((team, cle_nom(j["name"])))
        alerte = f'<div class="alerte">{"Incertain" if etat[1] == "Day-To-Day" else "Blessé / absent"}</div>' if etat else ""
        c.markdown(
            f'<div class="card team" style="--t:{tcolor(team)}">{bandeau(f.get("headshot"), team, j["name"], sous)}'
            f'<div class="corps"><div class="muted">Saison {saison_txt(v["season"])}</div>{alerte}</div></div>',
            unsafe_allow_html=True,
        )

    # (libellé, valeurs, format, le plus haut est le mieux ; None = juste une info)
    lignes = [("Matchs joués", [s.get("gamesPlayed", 0) for s in saisons], "{:.0f}", None)]
    if gardien:
        lignes += [
            ("Victoires", [s.get("wins", 0) for s in saisons], "{:.0f}", True),
            ("% d'arrêts", [100 * s.get("savePctg", 0) for s in saisons], "{:.1f}", True),
            ("Buts pris/match", [s.get("goalsAgainstAvg", 0) for s in saisons], "{:.2f}", False),
            ("Blanchissages", [s.get("shutouts", 0) for s in saisons], "{:.0f}", True),
        ]
    else:
        def par_match(cle):
            return [s.get(cle, 0) / max(s.get("gamesPlayed", 0), 1) for s in saisons]

        def reussite(cat, n):
            return [stats_for(logs_[i], CATS[cat], n)["pct"] for i in ids]

        lignes += [
            ("Buts/match", par_match("goals"), "{:.2f}", True),
            ("Passes/match", par_match("assists"), "{:.2f}", True),
            ("Points/match", par_match("points"), "{:.2f}", True),
            ("Tirs/match", par_match("shots"), "{:.1f}", True),
            ("Minutes/match", [minutes(logs_[i]) for i in ids], "{:.1f}", True),
            ("A marqué (10 derniers)", reussite("Buteurs", 10), "{:.0f} %", True),
            ("A fait une passe (10 derniers)", reussite("Passeurs", 10), "{:.0f} %", True),
            ("A pris un point (10 derniers)", reussite("Points", 10), "{:.0f} %", True),
        ]
        ch = chances_du_jour(js, logs_)
        if ch:
            for nom, col in (("Chance de marquer", "p_but"), ("Chance de passe", "p_passe"), ("Chance de point", "p_point")):
                lignes.append((f"{nom}, prochain match", [ch.get(i, {}).get(col) for i in ids], "{:.0f} %", True))

    def cellule(vals, k, fmt, haut):
        if vals[k] is None:
            return '<td style="text-align:center">-</td>'
        autre = vals[1 - k]
        textes = [None if v is None else fmt.format(v) for v in vals]
        mieux = haut is not None and autre is not None and textes[0] != textes[1] and (vals[k] > autre) == haut
        style = "color:#4fe08f;font-weight:700" if mieux else ""
        return f'<td style="text-align:center;{style}">{textes[k]}{" ◀" if mieux else ""}</td>'

    corps = "".join(
        f'<tr><td>{esc(nom)}</td>{cellule(v, 0, fmt, haut)}{cellule(v, 1, fmt, haut)}</tr>' for nom, v, fmt, haut in lignes
    )
    st.markdown(
        f'<div class="card"><table style="width:100%"><tr><th style="text-align:left"></th><th>{esc(j1["name"])}</th>'
        f'<th>{esc(j2["name"])}</th></tr>{corps}</table></div>',
        unsafe_allow_html=True,
    )
    note = "Le meilleur des deux est en vert. Les 10 derniers matchs montrent la forme, mais ne prédisent pas bien le prochain match."
    if not gardien:
        note += " Pour choisir, regarde surtout les lignes « Chance » (affichées si le joueur a un match à venir et assez joué la saison passée)."
    st.caption(note)


def fiche_joueur(nom, pid):
    p = api(f"/player/{pid}/landing")
    team, pos = p.get("currentTeamAbbrev"), p.get("position", "")
    gardien = pos == "G"
    vedette = p.get("featuredStats") or {}
    saison = (vedette.get("regularSeason") or {}).get("subSeason") or {}
    en_cours = vedette.get("season") == saison_de(today_nhl)
    log = api(f"/player/{pid}/game-log/now").get("gameLog", []) if saison else []

    infos = [POSTES.get(pos, pos)]
    if p.get("sweaterNumber"):
        infos.append(f'n° {p["sweaterNumber"]}')
    if p.get("birthDate") and p.get("isActive"):
        ne = date.fromisoformat(p["birthDate"])
        infos.append(f"{today_nhl.year - ne.year - ((today_nhl.month, today_nhl.day) < (ne.month, ne.day))} ans")
    if team in gmap:
        sous = versus(team, *gmap[team], extra=" · ".join(infos))
    else:
        sous = f'<div class="vs">{esc(" · ".join([team or "Sans équipe"] + infos))}</div>'
    alerte = ""
    b = (blesses() or {}).get((team, cle_nom(nom)))
    if b:
        alerte = f'<div class="alerte">{"Incertain" if b[1] == "Day-To-Day" else "Blessé / absent"}</div>'
    st.markdown(
        f'<div class="card team" style="--t:{tcolor(team)}">{bandeau(p.get("headshot"), team, nom, sous)}'
        + (f'<div class="corps">{alerte}</div>' if alerte else "") + "</div>",
        unsafe_allow_html=True,
    )
    if not saison:
        st.info("Pas de statistiques récentes en NHL pour ce joueur.")
    else:
        section(f'Saison {saison_txt(vedette["season"])}', "" if en_cours else "Sa dernière saison jouée : il n'a pas de match cette saison.")
        gp = saison.get("gamesPlayed", 0)
        if gardien:
            tuiles([
                (gp, "matchs"),
                (saison.get("wins", 0), "victoires"),
                (f'{100 * saison.get("savePctg", 0):.1f}%', "arrêts"),
                (f'{saison.get("goalsAgainstAvg", 0):.2f}', "buts pris/match"),
            ])
        else:
            tuiles([(gp, "matchs"), (saison.get("goals", 0), "buts"), (saison.get("assists", 0), "passes"), (saison.get("points", 0), "points")])
            tuiles([
                (f'{saison.get("points", 0) / max(gp, 1):.2f}', "pts/match"),
                (f'{saison.get("shots", 0) / max(gp, 1):.1f}', "tirs/match"),
                (f"{minutes(log):.1f}", "min/match"),
                (saison.get("powerPlayPoints", 0), "pts en sup."),
            ])

    if log:
        section("Ses derniers matchs")
        n = int(nav(["5", "10", "20"], "rech_n", default="10"))
        w = log[:n]
        if gardien:
            v = sum(x.get("decision") == "W" for x in w)
            st.markdown(
                f'<div class="card">{barres([x.get("decision") == "W" for x in w][::-1])}'
                f'<div class="muted">{v} victoires sur les {len(w)} derniers matchs (le plus récent à droite)</div></div>',
                unsafe_allow_html=True,
            )
        else:
            cfg = CATS[nav(list(CATS), "rech_cat", default="Points")]
            s, tous = stats_for(log, cfg, n), stats_for(log, cfg, len(log))
            quoi = "3+ tirs" if cfg["key"] == "shots" else f'Au moins 1 {cfg["unit"]}'
            st.markdown(
                f'<div class="card"><div class="row"><div class="chip">{quoi} : {s["hits"]} matchs sur {s["k"]}</div>'
                f'<div class="big">{s["pct"]:.0f}%</div></div>{barres(s["dots"])}'
                f'<div class="muted">{s["total"]} {cfg["sname"]} en {s["k"]} matchs · sur toute la saison : '
                f'{tous["pct"]:.0f}% des matchs · le plus récent à droite</div></div>',
                unsafe_allow_html=True,
            )
        table_matchs(w, gardien)

        if team in gmap and en_cours and not gardien:
            opp = gmap[team][0]
            section(f"Contre {opp}", "Son adversaire du jour choisi en haut de la page, sur leurs 10 dernières rencontres au maximum.")
            h2h, manquants = load_h2h([({"id": pid}, opp)], {pid: log}, saison_de(jour))
            vs = h2h[pid]
            if manquants:
                h2h_passe.clear()
                st.warning("L'API NHL n'a pas envoyé les anciennes saisons. Recharge dans une minute.")
            elif not vs:
                st.info(f"Aucun match contre {opp} ces dernières saisons.")
            if vs:
                tuiles([(len(vs), "matchs")] + [(sum(x.get(k, 0) for x in vs), l) for k, l in (("goals", "buts"), ("assists", "passes"), ("points", "points"))])
                table_matchs(vs, False)

    lignes = par_saison(p.get("seasonTotals", []), gardien)
    if lignes:
        section("Saison par saison", "NHL, saison régulière.")
        st.dataframe(pd.DataFrame(lignes), hide_index=True)
    st.caption("Ces chiffres montrent ce qu'il a déjà fait, pas ce qu'il fera au prochain match.")


def table_matchs(matchs, gardien):
    lignes = []
    for x in matchs:
        ligne = {
            "Date": jour_txt(x.get("gameDate", "")),
            "Match": ("vs " if x.get("homeRoadFlag") == "H" else "@ ") + x.get("opponentAbbrev", "?"),
        }
        if gardien:
            pris, tirs = x.get("goalsAgainst", 0), x.get("shotsAgainst", 0)
            ligne |= {
                "Résultat": {"W": "Victoire", "L": "Défaite", "O": "Défaite prol."}.get(x.get("decision"), "-"),
                "Arrêts": tirs - pris,
                "Buts pris": pris,
                "% arrêts": round(100 * (1 - pris / tirs), 1) if tirs else None,
            }
        else:
            ligne |= {"Buts": x.get("goals", 0), "Passes": x.get("assists", 0), "Points": x.get("points", 0), "Tirs": x.get("shots", 0)}
        ligne["Temps"] = x.get("toi", "")
        lignes.append(ligne)
    st.dataframe(pd.DataFrame(lignes), hide_index=True)


def combo_card(legs):
    prob = math.prod(r["p_point"] / 100 for r in legs)
    lines = "".join(leg_html(r, "1+ point", r["p_point"]) for r in legs)
    st.markdown(
        f'<div class="card combo"><div class="row"><span class="name">Combiné du soir</span>'
        f'<span class="muted">{len(legs)} matchs différents</span></div>{lines}'
        f'<div class="total"><div class="ok"><b>{fmt_pct(prob)}</b>chance de tout réussir</div>'
        f'<div><b>{1 / prob:.2f}</b>cote juste</div></div></div>',
        unsafe_allow_html=True,
    )


def ticket_builder(proj, games):
    section(
        "Construis ton ticket par match",
        "Choisis le type de pari (ex. 2 buteurs, 1 buteur + 1 passeur). L'IA place les meilleurs joueurs, tu peux les changer.",
    )
    names = list(TEMPLATES)
    base = st.selectbox("Pour chaque match :", names[:-1], index=0)
    par_match = st.checkbox("Choisir un type de pari différent pour chaque match")

    all_legs, ticket_legs = [], []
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
            ticket_legs.append(make_leg(r, kind, r[pcol] / 100))
            lines += leg_html(r, label, r[pcol])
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
        verdict = "Value : la cote paye plus que le risque" if ev > 0 else "Cote trop basse par rapport au risque"
        extra = (
            f'<div class="hint">Gain potentiel <b>{mise * cote_w:.2f} €</b> pour {mise:.0f} € misés · '
            f'gain moyen {ev * 100:+.0f}%<br>{verdict}</div>'
        )
    else:
        extra = f'<div class="hint">Si Winamax paye plus de <b>{1 / prob:.2f}</b>, c\'est une value. Tape la cote pour vérifier.</div>'
    risque = '<div class="hint">Ticket très risqué : peu de chances de tout réussir.</div>' if prob < 0.05 else ""
    st.markdown(
        f'<div class="card ticket"><div class="muted">Ton ticket · {len(all_legs)} sélection(s)</div>'
        f'<div class="row" style="margin-top:6px"><div><b style="font-size:1.1rem">Cote juste {1 / prob:.2f}</b>'
        f'<div class="muted">Chance de tout réussir ≈ {prob * 100:.1f}%</div></div>'
        f'<div class="big">{prob * 100:.0f}%<small>réussite</small></div></div>{extra}{risque}</div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "Plus il y a de paris, plus la cote monte mais plus la chance de réussite baisse. "
        "Deux joueurs d'un même match sont liés, donc la vraie proba peut différer."
    )
    cote_est = cote_w if cote_w > 1 else math.prod(l["cote"] for l in ticket_legs)
    ident = "_".join(f'{l["id"]}{l["kind"]}' for l in ticket_legs)
    bet_actions(ticket_legs, f"ticket_{ident}", prob, cote_est, mise)


# ----------------------------------------------------------------------------
# En-tête + réglages
# ----------------------------------------------------------------------------
today_nhl = datetime.now(NY).date()
zone_entete = st.container()
page = menu()
# en changeant de page, on cache l'ancienne au lieu de la laisser en gris pendant le chargement
# (pas pour En direct, qui se recharge toute seule : elle clignoterait)
change = st.session_state.get("_page_vue") not in (None, page) and page != "En direct"
st.session_state["_page_vue"] = page
st.markdown(
    f'<style>[class*="st-key-volet_"]:not([class*="st-key-volet_{num_page()}_"]){{display:none}}'
    + ('[data-testid="stMain"] [data-stale="true"]{display:none}' if change else "")
    + (".st-key-jour{display:none!important}" if page in SANS_JOUR else "") + "</style>",
    unsafe_allow_html=True,
)
with st.container(key="jour"):
    jour_choix = nav(["Hier", "Ce soir", "Demain", "Autre date"], "jour_choix", default="Ce soir")
    with st.popover("Réglages", icon=":material/tune:"):
        top_k = st.slider("Joueurs analysés par équipe", 6, 20, 12, help="Les meilleurs de l'équipe aux points")
        toutes = st.checkbox("Analyser toutes les équipes (plus lent)", value=False)
        if (not comptes_actifs() or est_admin()) and st.button("Rafraîchir les données"):
            st.cache_data.clear()
            st.rerun()
if jour_choix == "Autre date":
    jour = st.date_input("Date (date NHL)", value=today_nhl)
else:
    jour = today_nhl + timedelta(days={"Hier": -1, "Ce soir": 0, "Demain": 1}[jour_choix])

games = games_of_day(jour)
gmap = games_map(games)
fatigue = equipes_fatiguees(jour)


zone_entete.markdown(
    f'<div class="hero"><span class="ico">sports_hockey</span><div class="t">NHL Paris</div>'
    f'<div class="s"><b>{jour.strftime("%d/%m/%Y")}</b><br>{len(games)} match{"s" if len(games) > 1 else ""}</div></div>',
    unsafe_allow_html=True,
)
controler_acces(page)
if page == "Mon compte":
    compte_page()
    st.stop()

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
if page == "Matchs du jour":
    if not games:
        section("Matchs du jour")
        st.info("Aucun match ce jour-là. Choisis un autre jour juste au-dessus.")
    # en grand : le match en direct, sinon le prochain
    vedette = next((g for g in games if g.get("gameState") in ("LIVE", "CRIT")), None) or next(
        (g for g in games if g.get("gameState") in ("FUT", "PRE")), None
    )
    if vedette:
        game_card(vedette, grand=True)
    autres = [g for g in games if g is not vedette]
    if autres:
        section("Les autres matchs" if vedette else "Matchs du jour")
    for i in range(0, len(autres), 2):  # par paires : l'ordre des heures est gardé sur téléphone
        for c, g in zip(st.columns(2), autres[i : i + 2]):
            with c:
                game_card(g)
    if games:
        st.caption("Heures de Paris. Données rafraîchies toutes les 10 minutes.")
    st.stop()

if page == "Mes paris":
    mes_paris_page()
    st.stop()

if page == "Recherche":
    recherche_page()
    st.stop()

if page == "En direct":
    direct_page()
    st.stop()

if page == "Équipes":
    equipes_page(games)
    st.stop()

if page == "Résultats IA":
    resultats_ia_page()
    st.stop()

if not teams:
    st.info("Aucun match ce jour-là, donc pas de joueurs à analyser. Change le jour, ou coche « toutes les équipes » dans Réglages.")
    st.stop()

rows, logs, manquants = load_players(teams, top_k)
if manquants or not rows:
    st.warning(f"L'API NHL n'a pas tout envoyé ({manquants} joueurs manquants). Recharge la page dans une minute.")
favs = load_favs()

if page == "Face à face":
    face_a_face_page(rows, logs, games)
    st.stop()

# ----------------------------------------------------------------------------
# Page : Joueurs
# ----------------------------------------------------------------------------
if page == "Classement":
    section("Classement des joueurs", "Choisis la catégorie et la période : chaque barre est un match, verte si le joueur a réussi.")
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
# Pages : Paris et Combiné (seulement les matchs pas encore commencés)
# ----------------------------------------------------------------------------
elif page in ("Vérifier une cote", "Sélections IA", "Combiné", "Tickets fun"):
    a_venir = [g for g in games if g.get("gameState") in ("FUT", "PRE")]
    if not a_venir:
        st.info("Tous les matchs de ce jour ont commencé ou sont finis. Choisis « Demain » en haut de la page.")
        st.stop()
    proj = projections(rows, logs, games_map(a_venir))
    if proj.empty:
        st.info("Pas assez de données pour proposer des paris sur ce jour.")
        st.stop()
    proj["game_id"] = proj["Équipe"].map(game_ids(a_venir))

    bl = blesses()
    if bl is None:
        st.warning("Impossible de vérifier les blessés pour le moment. Regarde les compositions avant de jouer.")
    statut = [(bl or {}).get((e, cle_nom(j)), ("", ""))[1] for e, j in zip(proj["Équipe"], proj["Joueur"])]
    proj["incertain"] = [s == "Day-To-Day" for s in statut]
    absent = pd.Series([bool(s) and s != "Day-To-Day" for s in statut], index=proj.index)
    if absent.any():
        st.caption("Absents retirés : " + ", ".join(f"{j} ({e})" for j, e in zip(proj.loc[absent, "Joueur"], proj.loc[absent, "Équipe"])))
        proj = proj[~absent].reset_index(drop=True)
    if len(a_venir) < len(games):
        st.caption(f"{len(games) - len(a_venir)} match(s) déjà commencé(s) ou fini(s) : leurs joueurs ne sont pas proposés.")

    if page == "Vérifier une cote":
        je_joue_page(proj)
        fiabilite()
        st.stop()

    if page == "Tickets fun":
        fun_page(proj)
        fiabilite()
        st.stop()

    if page == "Combiné":
        combo_page(proj, a_venir)
        fiabilite()
        st.stop()

    section("Sélections IA", "Calculés avec cette saison, la saison passée, la défense adverse et le domicile. Ouvre « Jouer ce pari » sous une sélection pour la suivre.")
    fiabilite()
    for titre, marche, pcol, kind, row in ai_picks(proj):
        ai_card(titre, marche, pcol, kind, row)
        leg = make_leg(row, kind, row[pcol] / 100)
        bet_actions([leg], f'ia_{leg["id"]}_{kind}', leg["p"], leg["cote"], 1.0)

    legs = ai_combo(proj)
    if len(legs) >= 2:
        combo_card(legs)
        choisis = [make_leg(r, "point", r["p_point"] / 100) for r in legs]
        bet_actions(
            choisis, "ia_combo_" + "_".join(str(l["id"]) for l in choisis),
            math.prod(l["p"] for l in choisis), math.prod(l["cote"] for l in choisis), 1.0,
        )

    st.caption("Cote juste = 100 ÷ probabilité. Si Winamax paye plus que la cote juste, c'est une « value ».")

    ticket_builder(proj, a_venir)

    with volet("Analyse rédigée par Claude"):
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
                        .drop(columns=["id", "Photo", "home", "ga_avg", "Adv", "game_id", "p_tirs", "f_tirs", "tirs_att", "toi5", "toi"])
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
                                "(buteur, passeur ou 1+ point uniquement), explique-les en une phrase, signale les risques et "
                                "rappelle qu'aucun pari n'est garanti. Réponds en français.\n\n" + top.to_csv(index=False),
                            }
                        ],
                    )
                    st.markdown(msg.content[0].text)
                except Exception as e:
                    st.error(f"Erreur : {e}")

    section("Mode expert : cotes Winamax par joueur", "Choisis un marché, coche tes paris, tape la cote Winamax : l'appli calcule la value.")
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
                "Ajouter": st.column_config.CheckboxColumn("Choisir"),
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
            section("Value détectée avec tes cotes")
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
                    f'<div class="card ticket"><div class="muted">Ton ticket · {len(avec_cote)} sélection(s)</div>'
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
                kind_mk = {"Buteur": "but", "Passeur": "passe", "1+ point": "point"}[mk]
                exp_legs = [
                    make_leg(d.loc[i], kind_mk, avec_cote.loc[i, "Proba %"] / 100, avec_cote.loc[i, "Cote Winamax"])
                    for i in avec_cote.index
                ]
                ident = "_".join(str(l["id"]) for l in exp_legs)
                bet_actions(exp_legs, f"exp_{mk}_{ident}", proba_t, cote_t, 10.0)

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
    choix = st.multiselect("Choisis tes joueurs", noms, default=[f for f in favs if f in noms], placeholder="Tape un nom")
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
