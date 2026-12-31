#!/usr/bin/env python3
"""Évaluations PCI des centres de traitement Ebola (CTE) → cte.enc.json (sous-onglet « Évaluations CTE »).

Formulaire Kobo « cte_ipc_eval_v1 » (UID a8XiN9ui6pgSkM47EUYxw3, variable KOBO_UID_CTE pour en changer).
Seules les variables utiles aux visuels sont publiées, puis chiffrées avec le code public de l'application
(rubrique restreinte « cte » : clé = code principal + "|cte", comme EDS et PPL). Ne sont JAMAIS publiés : noms et téléphones de l'évaluateur et du point
focal PCI, observations et plan d'amélioration (textes libres).

Variables : KOBO_TOKEN et ACCESS_CODE (secrets ; le workflow passe ACCESS_CODE + "|cte") ; KOBO_UID_CTE et KOBO_SERVER facultatifs.
Test local :  python sync_cte.py --json fiches.json --labels formulaire.xlsx
"""
import base64, gzip, json, os, re, sys, unicodedata
from datetime import datetime, timezone, date

UID_DEF = "a8XiN9ui6pgSkM47EUYxw3"
OUT = "cte.enc.json"
def code():
    c = (os.environ.get("ACCESS_CODE") or "").strip()
    if not c or c == "|cte":
        sys.exit("ERREUR : secret ACCESS_CODE absent ou vide (Settings > Secrets and variables > Actions).")
    return c
IT = 300000
PROV = ["Bas-Uele", "Équateur", "Haut-Katanga", "Haut-Lomami", "Haut-Uele", "Ituri", "Kasaï", "Kasaï-Central", "Kasaï-Oriental",
        "Kinshasa", "Kongo-Central", "Kwango", "Kwilu", "Lomami", "Lualaba", "Mai-Ndombe", "Maniema", "Mongala", "Nord-Kivu",
        "Nord-Ubangi", "Sankuru", "Sud-Kivu", "Sud-Ubangi", "Tanganyika", "Tshopo", "Tshuapa"]
AU = ["Oui", "Non", "Non renseigné"]
NV = ["Aucun", "1 à 9", "10 et plus"]
sl = lambda s: re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower())


def prov(v):
    k = sl(v)
    for p in PROV:
        if sl(p) == k or (len(k) > 4 and sl(p).startswith(k)):
            return p.upper()
    hit = [p for p in PROV if sl(p) in k]                 # ex. « Ituri / Bunia », « DPS Nord Kivu »
    if hit:
        return max(hit, key=lambda p: len(sl(p))).upper()
    return re.sub(r"\s+", " ", str(v or "")).strip().upper() or "NON PRÉCISÉE"


def zone(v):
    z = re.sub(r"\s+", " ", re.sub(r"(?i)\bzone de sant[ée]\b|^zs\b", "", str(v or ""))).strip(" -")
    return " ".join(w[:1].upper() + w[1:].lower() for w in z.split(" ")) if z else "Non précisée"


def items_from_form(survey):
    """[(nom, n° de thématique, libellé « 1.1 Texte »)] dans l'ordre du formulaire (questions Oui/Non/NA)."""
    out = []
    for q in survey:
        t, n = str(q.get("type") or ""), q.get("name") or q.get("$autoname")
        lab = q.get("label"); lab = (lab[0] if isinstance(lab, list) and lab else lab) or ""
        m = re.match(r"^(\d+)\.(\d+)\s*[–-]?\s*(.*)$", str(lab).strip(), re.S)
        if ("oui_non_na" in t or q.get("select_from_list_name") == "oui_non_na") and m:   # API Kobo : liste dans select_from_list_name
            out.append((n, int(m.group(1)), f"{m.group(1)}.{m.group(2)} {re.sub(r'\s+', ' ', m.group(3)).strip()}"))
    return out


def build(subs, items):
    g = lambda s, k: next((v for kk, v in s.items() if kk == k or kk.endswith("/" + k)), None)
    num = lambda v: None if v in (None, "") or not re.fullmatch(r"-?\d+(\.\d+)?", str(v).strip()) else float(v)
    E = []
    for s in subs:
        if (s.get("_validation_status") or {}).get("uid") == "validation_status_not_approved":
            continue
        d = str(g(s, "date_eval") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            continue
        bits = "".join({"1": "1", "0": "0"}.get(str(g(s, n) or "").strip().lower(), "x" if str(g(s, n) or "").strip().lower() == "na" else "0") for n, _, _ in items)
        app = len(bits.replace("x", ""))
        sc = num(g(s, "pct_total"))
        if sc is None:
            sc = round(bits.count("1") / app * 100, 1) if app else 0.0
        nc, ns = num(g(s, "nb_confirmes")), num(g(s, "nb_suspects"))
        eq = str(g(s, "equipes_8h") or "").strip()
        tw = sum(int(num(g(s, k)) or 0) for k in ("nb_médecins", "nb_medecins", "nb_infirmiers", "nb_hygiénistes", "nb_hygienistes"))
        p, z = prov(g(s, "province")), zone(g(s, "zone_sante"))
        aire = re.sub(r"\s+", " ", str(g(s, "aire_sante") or "")).strip()
        nm = re.sub(r"\s+", " ", str(g(s, "nom_cte") or "")).strip() or "CTE sans nom"
        ft = 1 if str(g(s, "s2_1") or "").strip() == "1" else 0     # 2.1 : tout le personnel formé avant affectation
        E.append({"d": d, "sub": str(s.get("_submission_time") or ""), "p": p, "z": z, "aire": aire, "n": nm, "bits": bits, "sc": round(sc, 1),
                  "au": AU.index({"1": "Oui", "0": "Non"}.get(eq, "Non renseigné")), "nv": 0 if not nc else (1 if nc < 10 else 2),
                  "cas": 1 if ns and ns > 0 else 0, "lt": None if num(g(s, "nb_lits")) is None else int(num(g(s, "nb_lits"))), "tw": tw or None, "ft": ft,
                  "key": sl(p) + "|" + sl(z) + "|" + sl(nm)})
    if not E:
        return None
    E.sort(key=lambda e: (e["d"], e["sub"]))
    d0 = date.fromisoformat(E[0]["d"]); dd = lambda e: (date.fromisoformat(e["d"]) - d0).days
    first, last, cnt, evd = {}, {}, {}, {}
    for e in E:
        first.setdefault(e["key"], e); last[e["key"]] = e; cnt[e["key"]] = cnt.get(e["key"], 0) + 1
        evd.setdefault(e["key"], []).append([dd(e), e["sc"]])
    L = list(last.values())
    P = sorted({e["p"] for e in L}); Z = sorted({e["z"] for e in L})
    rows = [[P.index(e["p"]), Z.index(e["z"]), e["au"], e["nv"], e["cas"], e["sc"], dd(e), e["bits"], first[e["key"]]["sc"], cnt[e["key"]],
             None, None, e["n"][:40], first[e["key"]]["bits"] if cnt[e["key"]] > 1 else "", e["aire"], e["lt"], e["tw"], e["ft"], evd[e["key"]]] for e in L]
    return {"upd": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), "P": P, "Z": Z, "Au": AU, "Nv": NV, "rows": rows,
            "th": [t for _, t, _ in items], "lab": [l for _, _, l in items],
            "q": {"rows": len(E), "ess": len(L), "dups": len(E) - len(L), "nogps": len(L), "gpsout": 0}, "d0": str(d0)}


# ---------------------------------------------------------------- chiffrement (même format que les autres fichiers)
def kdf_salt():
    try:
        return base64.b64decode(json.load(open("kdf.json"))["salt"])
    except Exception:
        return os.urandom(16)


def encrypt(obj):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv = kdf_salt(), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=IT).derive(code().encode())
    ct = AESGCM(key).encrypt(iv, gzip.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"it": IT, "salt": b(salt), "iv": b(iv), "z": "gz", "ct": b(ct)}


def decrypt_existing():
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        e = json.load(open(OUT)); b = base64.b64decode
        key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=b(e["salt"]), iterations=e["it"]).derive(code().encode())
        return json.loads(gzip.decompress(AESGCM(key).decrypt(b(e["iv"]), b(e["ct"]), None)))
    except Exception:
        return None


def from_kobo():
    import requests
    tok = (os.environ.get("KOBO_TOKEN") or "").strip()
    if not tok:
        sys.exit("KOBO_TOKEN absent (secret du dépôt).")
    srv = (os.environ.get("KOBO_SERVER") or "https://kf.kobotoolbox.org").rstrip("/")
    uid = (os.environ.get("KOBO_UID_CTE") or UID_DEF).strip()
    h = {"Authorization": "Token " + tok}
    a = requests.get(f"{srv}/api/v2/assets/{uid}/", headers=h, params={"format": "json"}, timeout=60)
    if a.status_code == 404:
        sys.exit(f"Formulaire {uid} introuvable avec ce KOBO_TOKEN (vérifiez KOBO_UID_CTE et le partage du projet).")
    a.raise_for_status()
    items = items_from_form((a.json().get("content") or {}).get("survey", []))
    subs, start = [], 0
    while True:
        r = requests.get(f"{srv}/api/v2/assets/{uid}/data/", headers=h, params={"format": "json", "limit": 1000, "start": start}, timeout=120)
        r.raise_for_status(); j = r.json(); subs += j.get("results", [])
        if not j.get("next"): break
        start += 1000
    print(len(subs), "évaluation(s) CTE dans Kobo ;", len(items), "critères")
    if not items:
        sys.exit("Aucun critère Oui/Non/NA trouvé dans le formulaire (liste « oui_non_na ») : vérifiez le formulaire déployé.")
    return subs, items


def main():
    if "--json" in sys.argv:
        import openpyxl
        wb = openpyxl.load_workbook(sys.argv[sys.argv.index("--labels") + 1], read_only=True)
        R = list(wb["survey"].iter_rows(values_only=True)); H = R[0]
        items = items_from_form([{"type": r[0], "name": r[1], "label": r[2]} for r in R[1:] if r and r[0]])
        subs = json.load(open(sys.argv[sys.argv.index("--json") + 1], encoding="utf8"))
    else:
        code()                                    # secret vérifié avant de lire Kobo
        subs, items = from_kobo()
    obj = build(subs, items)
    if obj is None:
        print("Aucune évaluation CTE exploitable : rien à publier."); return
    old = decrypt_existing()
    if old and {k: v for k, v in old.items() if k != "upd"} == {k: v for k, v in obj.items() if k != "upd"}:
        print("Aucun changement : rien à publier."); return
    json.dump(encrypt(obj), open(OUT, "w"))
    print(f"{OUT} publié : {obj['q']['ess']} CTE, {obj['q']['rows']} évaluations.")


if __name__ == "__main__":
    main()
