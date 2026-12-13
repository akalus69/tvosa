# TvOsa - TV On SmartfOne App
# Copyright (C) 2011-2026 akalus69
# Licenza GNU GPLv3 - vedi LICENSE
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tvosa_trailer.py — motore "SELETTORE SERATA" di TVOSA (SPEC_TRAILER.md Fase 1).
3 pozzi JustWatch (sala/recenti/capolavori) + pool infinito + trailer IT via yt-dlp.
STESSA catena dei sidecar TVOSA: stdout JSON --json, testo leggibile senza.

Uso:
  py -3.13 tvosa_trailer.py --json --mode misto|sala|recenti|capolavori
                            [--genre azione] [--type film|serie|tutto]
                            [--offset 0] [--pool 10] [--seed N]
                            [--year 2025 | --year 2010-2020] [--seen id1,id2,...]
  py -3.13 tvosa_trailer.py --json --trailerfor "<titolo>" "<anno>"
"""
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")
from tvosa_mcp import jw_gql  # stessa rete JustWatch del motore TROVA FILM

GQL = "https://apis.justwatch.com/graphql"

POPULAR_TITLES = """query T($country: Country!, $language: Language!, $filter: TitleFilter!, $first: Int!, $after: String) {
  popularTitles(country: $country, filter: $filter, first: $first, after: $after, sortBy: POPULAR, sortRandomSeed: 0) {
    pageInfo { hasNextPage }
    edges { cursor node { id objectId
      content(country: $country, language: $language) { title originalReleaseYear genres { shortName } }
    } }
  }
}"""

RANKED_TITLES = """query T($country: Country!, $language: Language!, $filter: TitleFilter!, $first: Int!, $after: String) {
  popularTitles(country: $country, filter: $filter, first: $first, after: $after, sortBy: IMDB_SCORE, sortRandomSeed: 0) {
    pageInfo { hasNextPage }
    edges { cursor node { id objectId
      content(country: $country, language: $language) { title originalReleaseYear genres { shortName } }
    } }
  }
}"""

# generi italiani -> codici corti JustWatch IT (verificati 2026-10-29)
GENRES = {
    "azione": "act", "avventura": "act", "commedia": "cmy", "dramma": "drm",
    "thriller": "trl", "giallo": "crm", "crime": "crm", "poliziesco": "crm",
    "orrore": "hrr", "horror": "hrr", "romantico": "rma", "romance": "rma",
    "fantasy": "fnt", "fantascienza": "scf", "scifi": "scf", "scienza": "scf",
    "animazione": "ani", "cartoni": "ani", "storia": "hst", "guerra": "war",
    "famiglia": "fml", "bambini": "fml", "musica": "msc", "documentario": "doc",
    "western": "wsn", "sport": "spt",
}

MESI_RECENTI = 12


def base_filter(mode_type, genre, year=None):
    f = {}
    if mode_type == "film":
        f["objectTypes"] = ["MOVIE"]
    elif mode_type == "serie":
        f["objectTypes"] = ["SHOW"]
    else:
        f["objectTypes"] = ["MOVIE", "SHOW"]
    if genre:
        codes = []
        for gg in genre.split(","):
            code = GENRES.get(gg.strip().lower())
            if code and code not in codes:
                codes.append(code)
        if codes:
            f["genres"] = codes
    if year:
        ymin, ymax = parse_year(year)
        f["releaseYear"] = {"min": ymin, "max": ymax}  # IntFilter: min/max, NON range/eq
    return f


def parse_year(y):
    """--year accetta '2015' oppure l'intervallo '2010-2020'."""
    y = str(y).strip()
    if "-" in y:
        a, b = y.split("-", 1)
        return int(a), int(b)
    v = int(y)
    return v, v


_MEMO = {}


def jw_popular(filt, first=100, ranked=False, pages=1):
    key = (json.dumps(filt, sort_keys=True), first, ranked, pages)
    if key in _MEMO:
        return _MEMO[key]
    q = RANKED_TITLES if ranked else POPULAR_TITLES
    out = []
    after = None
    for _ in range(max(1, pages)):
        r = jw_gql(q, {"country": "IT", "language": "it", "filter": filt,
                       "first": first, "after": after}, "T")
        pt = (r.get("data") or {}).get("popularTitles", {}) or {}
        edges = pt.get("edges", []) or []
        for e in edges:
            n = e["node"]
            c = n.get("content") or {}
            if not c.get("title"):
                continue
            out.append({"id": n["id"], "objectId": n.get("objectId"),
                        "titolo": c["title"], "anno": c.get("originalReleaseYear"),
                        "genere": [g["shortName"] for g in (c.get("genres") or [])]})
        if not (pt.get("pageInfo") or {}).get("hasNextPage") or not edges:
            break
        after = edges[-1].get("cursor")
        if not after:
            break
    _MEMO[key] = out
    return out


def jw_range(f, ranked=False):
    """JustWatch da' solo i primi 100 per query: con un intervallo di anni si
    interroga anno per anno (dal piu' recente) e si unisce (dedup per id).
    Per il pozzo ordinato-per-voto non serve: una query sola col range da'
    gia' la classifica globale dei primi 100 nell'ordine giusto."""
    ymin, ymax = f["releaseYear"]["min"], f["releaseYear"]["max"]
    if ymax == ymin or ymax - ymin > 15:
        return jw_popular(f, 100, ranked)
    out = []
    ids = set()
    for y in range(ymax, ymin - 1, -1):
        f2 = dict(f)
        f2["releaseYear"] = {"min": y, "max": y}
        for t in jw_popular(f2, 100, ranked):
            if t["id"] not in ids:
                ids.add(t["id"])
                out.append(t)
    return out


def well_sala(f):
    f2 = dict(f)
    f2["monetizationTypes"] = ["CINEMA"]
    out = jw_popular(f2, 100)
    if not out and "releaseYear" in f:
        # un film del 2013 non e' "in sala ora": il pozzo sala con anno e' vuoto per definizione
        out = []
    return out


def well_recenti(f):
    if "releaseYear" in f:
        return jw_range(f)  # anno o intervallo gia' imposto lato JustWatch
    now = time.gmtime()
    min_year = now.tm_year - 1  # ~12 mesi (anno come proxy, JustWatch non ha range)
    out = []
    for t in jw_popular(f, 100):
        try:
            if int(t["anno"]) >= min_year:
                out.append(t)
        except (TypeError, ValueError):
            pass
    return out


def well_capolavori(f):
    # intersezione: ordinati per voto IMDb MA presenti nel POPULAR (serve a
    # togliere la spazzatura poco vista che vince a poche valutazioni).
    # Con un intervallo di anni la classifica va presa ANNO PER ANNO: la top100
    # globale sul range soffoca il pozzo (2010-2015 thriller = 17 titoli contro
    # 100/anno, fix 2026-11-02).
    in_range = "releaseYear" in f and f["releaseYear"]["max"] > f["releaseYear"]["min"]
    if in_range:
        ranked = jw_range(f, ranked=True)
        popular_ids = set(t["id"] for t in jw_range(f))
    else:
        # anno singolo: JustWatch limita 100 risultati per query, ma con i cursor
        # si paginano 300 per cernita (altrimenti l'intersezione si ferma a ~30)
        ranked = jw_popular(f, 100, ranked=True, pages=3)
        popular_ids = set(t["id"] for t in jw_popular(f, 100, pages=3))
    out = [t for t in ranked if t["id"] in popular_ids]
    return out


def pick_wells(mode, f):
    if mode == "sala":
        return {"sala": well_sala(f)}
    if mode == "recenti":
        return {"recenti": well_recenti(f)}
    if mode == "capolavori":
        return {"capolavori": well_capolavori(f)}
    return {"sala": well_sala(f), "recenti": well_recenti(f), "capolavori": well_capolavori(f)}


def blend(wells, pool_size, offset, seed, seen=None):
    seen = seen or set()
    placed = set()

    def fresh(t):
        k = t.get("id") or (t["titolo"], t["anno"])
        if k in seen or k in placed:
            return False  # mai duplicati: ne' visti prima, ne' tra pozzi sovrapposti
        placed.add(k)
        return True

    if len(wells) == 1:
        name, items = list(wells.items())[0]
        cand = [dict(t, pozzo=name) for t in items if fresh(t)]
    else:
        # menù degustazione 60/20/20 (Q16): ogni blocco di 10 = 6 recenti, 2 sala, 2 capolavori
        quotas = {"recenti": 6, "sala": 2, "capolavori": 2}
        idx = {k: 0 for k in wells}
        cand = []
        while len(cand) < offset + pool_size + 20:
            added = False
            for name in ("recenti", "sala", "capolavori"):
                items = wells.get(name) or []
                for _ in range(quotas[name]):
                    while idx[name] < len(items):
                        t = items[idx[name]]
                        idx[name] += 1
                        if fresh(t):
                            cand.append(dict(t, pozzo=name))
                            added = True
                            break
            if not added:
                break
    if seed is not None:
        rnd = random.Random(seed)
        rnd.shuffle(cand)
    return cand[offset:offset + pool_size], len(cand)


_STOP = {"trailer", "ufficiale", "ufficiale", "italiano", "italiana", "official", "teaser",
         "final", "film", "movie", "cinema", "clips", "clip", "scene", "dalla", "parte"}


def _words(s):
    s = (s or "").lower()
    return set(w for w in re.split(r"[^a-z0-9]+", s) if len(w) > 4 and w not in _STOP and not w.isdigit())


def find_trailer(title, year):
    """Il primo risultato che (a) dura <= 5 minuti e (b) condivide almeno una
    parola distintiva col titolo cercato. Niente 'titoli' generici a caso:
    meglio None (il nastro salta da solo al candidato successivo)."""
    py = sys.executable
    want = _words(title)
    queries = ["%s %s trailer italiano ufficiale" % (title, year or ""),
               "%s %s trailer italiano" % (title, year or ""),
               "%s %s official trailer" % (title, year or "")]
    for q in queries:
        q = q.strip()
        try:
            r = subprocess.run([py, "-m", "yt_dlp", "--flat-playlist", "--print",
                                "%(id)s\t%(duration)s\t%(title)s", "ytsearch5:" + q, "--no-warnings"],
                               capture_output=True, text=True, timeout=25)
            for line in (r.stdout or "").strip().splitlines():
                parts = line.split("\t")
                vid = parts[0].strip()
                if not vid:
                    continue
                dur = None
                if len(parts) > 1:
                    try:
                        dur = float(parts[1])
                    except ValueError:
                        dur = None
                vtitle = parts[2] if len(parts) > 2 else ""
                if dur is not None and dur > 300:
                    continue  # non e' un trailer: film interi/featurette
                score = len(want & _words(vtitle))
                if score >= 1:
                    return vid
        except Exception:
            pass
    return None


def main():
    args = sys.argv[1:]
    raw = "--json" in args
    args = [a for a in args if a != "--json"]

    def opt(name, default=None):
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                return args[i + 1]
        return default

    if "--trailerfor" in args:
        i = args.index("--trailerfor")
        title = args[i + 1] if i + 1 < len(args) else ""
        year = args[i + 2] if i + 2 < len(args) else ""
        vid = find_trailer(title, year)
        res = {"titolo": title, "youTubeId": vid,
               "embed": ("https://www.youtube.com/embed/%s?autoplay=1&rel=0&cc_load_policy=1" % vid) if vid else None}
        print(json.dumps(res, ensure_ascii=False))
        return

    mode = (opt("--mode") or "misto").lower()
    genre = (opt("--genre") or "").lower()
    tipo = (opt("--type") or "film").lower()
    offset = int(opt("--offset") or 0)
    pool_size = int(opt("--pool") or 10)
    seed_s = opt("--seed")
    seed = int(seed_s) if seed_s else None
    year = opt("--year")
    seen_s = opt("--seen") or ""
    seen = set(x for x in seen_s.split(",") if x.strip())
    if seen:
        offset = 0  # con la memoria dei visti, il "prossimo blocco" e' sempre in testa

    if genre and genre not in GENRES:
        bad = [x for x in genre.split(",") if x.strip() and x.strip().lower() not in GENRES]
        if bad:
            msg = "genere '%s' sconosciuto; disponibili: %s" % (genre, ", ".join(sorted(set(GENRES))))
            print(json.dumps({"error": msg}, ensure_ascii=False))
            return

    f = base_filter(tipo, genre, year)
    wells = pick_wells(mode, f)
    pool, total = blend(wells, pool_size, offset, seed, seen)
    # mai candidati senza speranza: togli doppioni per titolo+anno
    seen = set()
    uniq = []
    for t in pool:
        k = (t["titolo"], t["anno"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(t)
    out = {"mode": mode, "genre": genre or None, "type": tipo, "offset": offset, "year": year or None,
           "pool": uniq, "next_offset": offset + len(uniq), "pozzi_esauriti": total <= offset + pool_size}
    if raw:
        print(json.dumps(out, ensure_ascii=False))
    else:
        for i, t in enumerate(uniq, 1):
            print("%2d. [%s] %s (%s) %s" % (offset + i, t["pozzo"], t["titolo"], t["anno"], ",".join(t["genere"])))
        print("-- next_offset=%d esauriti=%s" % (out["next_offset"], out["pozzi_esauriti"]))


if __name__ == "__main__":
    main()