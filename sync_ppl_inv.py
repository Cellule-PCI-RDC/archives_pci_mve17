"""
Synchronisation des PPL investigués (formulaire Kobo « MVE — Outil d'investigation approfondie des personnels de première
ligne infectés par le virus Ebola (RDC) », UID aphchB2TWSFLHoTpWrQeyv) → ppl_inv.enc.json

Ne quittent JAMAIS Kobo : l'identifiant du PPL (remplacé par une empreinte irréversible, utile pour repérer les doublons),
les noms de l'enquêteur et des évaluateurs, les liens de parenté, les articles réutilisés, les explications et notes en texte
libre. Seules les réponses codées utiles aux visuels sont publiées, puis chiffrées (AES-256-GCM, clé dérivée du code d'accès).

Variables : KOBO_TOKEN (secret), ACCESS_CODE (secret) ; KOBO_UID_PPL_INV et KOBO_SERVER facultatifs.
"""
import base64, datetime, gzip, hashlib, json, os, re, sys, unicodedata

IT = 300000
OUT = "ppl_inv.enc.json"
UID_DEF = "aphchB2TWSFLHoTpWrQeyv"

# réponses à choix unique (code Kobo publié tel quel) et à choix multiples (liste de codes)
ONE = ["consent_read", "province", "a1_confirmed", "a3_mode", "a4_interpreter", "a5_respondent", "a6_proxy_rel", "a6_proxy_reason",
       "b9_sex", "b11_profession", "b12_experience", "b13_ipc_training", "c_loc1_sector", "c_loc1_type", "c_loc1_role", "c20_multi_loc",
       "c_loc2_sector", "c_loc2_type", "c_loc2_role", "c20b_third_loc", "c_loc3_sector", "c_loc3_type", "c_loc3_role", "c31_community_care",
       "d33_contact", "d36_direct_exp", "d36_utilisation_EPI", "d37_ppe_damaged", "d40_breach", "d42_duration", "d44_night",
       "d46_observer_doffing", "d47_doffing_seq", "d48_pt_status", "d49_shift", "d50_overwhelmed", "d51_colleague", "d52_sharp",
       "d53_sharp_type", "d54_sharp_activity", "d55_visibly_contam", "d57_safety_device", "d58_inj_training", "d60_lab_bsc", "d61_lab_centrifuge",
       "d63_cln_pt_present", "d64_cln_chlorine", "d65_cln_method", "d66_mortuary", "e67_household", "e67_outcome", "e68_funeral",
       "e69_body_contact", "e70_shared_bed", "e71_hands_on_care", "e72_other_contact", "e73_sexual", "e74_healer", "e75_healer_mve", "e78_animals",
       "g2_assessor1_class", "g5_assessor2_class", "g7_agreement", "g8_reviewer_class", "g9_final"]
MULTI = ["c_loc1_unit", "c_loc2_unit", "c_loc3_unit", "d34_contact_type", "d35_activities", "d36_contaminants", "d38_reuse", "d39_ppe_used",
         "d41_reason", "d43_pt_condition", "d56_action", "d59_lab_specimen"]
DATES = ["a1_date_lab", "interview_date", "a1_date_onset", "b14_training_date", "d32_exp1_date", "d32_exp2_date", "d32_exp3_date", "e68_date"]
ORG = [("OMS", r"\b(oms|who|organisation mondiale)"), ("NRC", r"\bnrc\b|norwegian|conseil norv"), ("UNICEF", r"unicef"), ("Concern", r"concern"),
       ("MSF", r"\bmsf\b|m[ée]decins sans"), ("IRC", r"\birc\b|international rescue"), ("ALIMA", r"alima"), ("Croix-Rouge", r"croix|red cross|cicr|ifrc"),
       ("Save the Children", r"save the"), ("Medair", r"medair"), ("IMC", r"\bimc\b|international medical"),
       ("Coordination MVE", r"coordination|riposte (mve|ebola)|sgi|pilier"), ("Équipe de riposte Mpox", r"mpox|monkey"),
       ("Ministère / ZS / DPS", r"minist|\bdps\b|\bbcz\b|zone de sant|\bpnhp\b|\bmsp\b")]

sl = lambda s: re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower()).strip("_")


def kdf(code, salt):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=IT).derive(code.encode())


def kdf_salt():
    try: return base64.b64decode(json.load(open("kdf.json"))["salt"])
    except Exception: return os.urandom(16)


def encrypt(obj, code):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv, b = kdf_salt(), os.urandom(12), lambda x: base64.b64encode(x).decode()
    raw = gzip.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), 9)
    return {"it": IT, "salt": b(salt), "iv": b(iv), "z": "gz", "ct": b(AESGCM(kdf(code, salt)).encrypt(iv, raw, None))}


def decrypt_existing(code):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        e, b = json.load(open(OUT)), base64.b64decode
        if e.get("z") != "gz" or (os.path.exists("kdf.json") and b(e["salt"]) != kdf_salt()): return None
        return json.loads(gzip.decompress(AESGCM(kdf(code, b(e["salt"]))).decrypt(b(e["iv"]), b(e["ct"]), None)))
    except Exception:
        return None


def code():
    c = (os.environ.get("ACCESS_CODE") or os.environ.get("ACCES_CODE") or "").strip()
    if not c: sys.exit("Code d'accès absent : créez le secret ACCESS_CODE (Settings → Secrets and variables → Actions).")
    return c


def nice(s):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s.title() if s and (s.islower() or s.isupper()) else s


def clean(s, what):
    s = re.sub(r"\s*" + what + r"\s+de\s+sant[ée]\s*$", "", str(s or ""), flags=re.I).strip()
    return nice(s)


def prov(s):
    s = re.sub(r"[\s_]+", "-", str(s or "").strip().upper())
    return s.replace("KASAI-CENTRAL", "KASAÏ-CENTRAL") if s else ""


def date(v):
    m = re.match(r"(\d{4}-\d\d-\d\d)", str(v or ""))
    return m.group(1) if m else ""


def langues(t):
    t = sl(t)
    out = [n for n, rx in (("Français", r"fran|french"), ("Swahili", r"swa"), ("Lingala", r"ling"), ("Kikongo", r"kikon|kituba"),
                            ("Tshiluba", r"luba"), ("Anglais", r"angl|engl"), ("Kilendu", r"lend|bale"), ("Alur", r"alur"),
                            ("Kinande", r"nande|kinand"), ("Zande", r"zande|pazande"), ("Bangala", r"bangala"), ("Lugbara", r"lugbara"))
           if re.search(rx, t)]
    return out or (["Autre"] if t else [])


def org(t):
    if not str(t or "").strip(): return []
    o = [n for n, rx in ORG if re.search(rx, str(t), re.I)]
    return o or ["Autre organisme"]


def lab_maps(content):
    lab = {}
    for c in content.get("choices", []):
        l = c.get("label"); l = (l[0] if isinstance(l, list) and l else l) or c.get("name")
        lab[(c.get("list_name"), c.get("name"))] = l
    lst = {}
    for q in content.get("survey", []):
        t = str(q.get("type", "")).split()
        n = q.get("name") or q.get("$autoname")
        if q.get("select_from_list_name"): lst[n] = q["select_from_list_name"]
        elif len(t) > 1 and t[0].startswith("select"): lst[n] = t[1]
    return lab, lst


def row(s, lab, lst, vers):
    g = lambda k: next((v for kk, v in s.items() if kk == k or kk.endswith("/" + k)), None)
    G = lambda k: str(g(k) or "").strip()
    L = lambda k: lab.get((lst.get(k), G(k)), G(k))
    r = {k: G(k) for k in ONE if G(k)}
    r.update({k: G(k).split() for k in MULTI if G(k)})
    r.update({k: date(g(k)) for k in DATES if date(g(k))})
    # g9_final est un champ calculé : recalculé si absent (anciennes versions)
    if not r.get("g9_final"):
        a = r.get("g7_agreement")
        f = r.get("g2_assessor1_class") if a == "yes" else r.get("g8_reviewer_class") if a == "no" else ""
        if not f and r.get("g2_assessor1_class") and r.get("g2_assessor1_class") == r.get("g5_assessor2_class"): f = r["g2_assessor1_class"]
        if f: r["g9_final"] = f
    r["p"] = prov(L("province"))
    for i in (1, 2, 3):
        z, a = clean(L(f"district_{i}"), "zone"), clean(L(f"sous_district_{i}"), "aire")
        e = G(f"nom_etablissement_{i}")
        e = nice(G(f"nom_etablissement_autre_{i}")) if e in ("autre", "other", "") else nice(L(f"nom_etablissement_{i}"))
        if z or e: r[f"l{i}"] = [z, a, e, 1 if G(f"nom_etablissement_{i}") in ("autre", "other", "") else 0]   # 1 : nom saisi en texte libre
    if G("b11_profession") == "other" and G("b11_profession_other"): r["po"] = nice(G("b11_profession_other"))[:40]
    r["age"] = int(float(G("b8_age"))) if re.match(r"^\d+(\.\d+)?$", G("b8_age")) else None
    r["lang"] = langues(G("a4_language"))
    r["org"] = org(G("b14_training_org"))
    r["ev"] = [bool(G("g1_assessor1")), bool(G("g4_assessor2")), bool(G("g8_reviewer"))]     # présence des évaluateurs (sans les noms)
    hid = re.sub(r"[^A-Z0-9]", "", G("hcw_id").upper())
    r["h"] = hashlib.sha256(("ppl-inv-mve17|" + hid).encode()).hexdigest()[:12] if hid else ""
    v = G("__version__")
    if v and v not in vers: vers.append(v)
    r["v"] = vers.index(v) if v else -1
    r["st"] = str(s.get("_submission_time") or "")[:19]
    r["id"] = s.get("_id")
    return {k: v for k, v in r.items() if v not in ("", None, [])}


def from_kobo():
    import requests
    if not os.environ.get("KOBO_TOKEN"): sys.exit("KOBO_TOKEN absent (secret du dépôt).")
    srv = (os.environ.get("KOBO_SERVER") or "https://kf.kobotoolbox.org").rstrip("/")
    h = {"Authorization": "Token " + os.environ["KOBO_TOKEN"].strip()}
    uid = (os.environ.get("KOBO_UID_PPL_INV") or UID_DEF).strip()
    a = requests.get(f"{srv}/api/v2/assets/{uid}/", headers=h, params={"format": "json"}, timeout=90)
    if a.status_code == 404: sys.exit(f"Formulaire {uid} introuvable avec ce KOBO_TOKEN (vérifiez KOBO_UID_PPL_INV et le partage du projet).")
    a.raise_for_status()
    lab, lst = lab_maps(a.json().get("content") or {})
    subs, start = [], 0
    while True:
        r = requests.get(f"{srv}/api/v2/assets/{uid}/data/", headers=h, params={"format": "json", "limit": 1000, "start": start}, timeout=180)
        r.raise_for_status(); j = r.json(); subs += j.get("results", [])
        if not j.get("next"): break
        start += 1000
    keep = [s for s in subs if (s.get("_validation_status") or {}).get("uid") != "validation_status_not_approved"]
    print(f"{len(subs)} fiche(s) d'investigation dans Kobo, {len(subs) - len(keep)} non approuvée(s) écartée(s).")
    vers = []
    rows = [row(s, lab, lst, vers) for s in sorted(keep, key=lambda s: str(s.get("_submission_time") or ""))]
    return rows, len(vers)


def main():
    rows, nv = from_kobo()
    c = code()
    obj = {"rows": rows, "nv": nv}
    old = decrypt_existing(c)
    if old and {k: v for k, v in old.items() if k != "upd"} == obj:
        print("Aucun changement : rien à publier."); return
    obj["upd"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    json.dump(encrypt(obj, c), open(OUT, "w"))
    print(f"{OUT} publié : {len(rows)} fiche(s), {nv} version(s) du formulaire.")


if __name__ == "__main__":
    main()
