"""
Synchronisation des EDS (formulaire Kobo « FICHE DE COLLECTE DES DONNÉES EDS MVE17 », lien CK9INjro) → eds.enc.json

Les noms (défunt, proches, équipes, investigateurs), téléphones, numéros d'alerte et textes libres ne quittent
JAMAIS Kobo : seules les variables utiles aux visuels sont publiées, puis chiffrées (AES-256-GCM, clé dérivée du
code d'accès). Les coordonnées GPS sont arrondies à 0,01° (≈ 1 km).

Variables : KOBO_TOKEN (secret), ACCESS_CODE (secret) ; KOBO_UID_EDS et KOBO_SERVER facultatifs.
Lit aussi les fiches saisies avec l'ancienne version du formulaire (v1).
"""
import base64, datetime, gzip, json, os, re, sys, unicodedata

IT = 300000
OUT = "eds.enc.json"
ENKETO_EDS = "CK9INjro"
LIEU = ["cte", "ess", "communaute", "transit", "inconnu"]
STATUT = ["confirme", "probable", "suspect", "non_cas", "inconnu"]
ISSUE = ["realise", "securise_seulement", "reporte", "echec", "fausse_alerte", "deja_pris_en_charge"]
PTF = {"ifrc__croix_rouge": "Croix-Rouge", "fhi_360": "FHI 360", "oms": "OMS", "msf": "MSF", "protection_civile": "Protection civile",
       "unicef": "UNICEF", "ministere": "Ministère (ZS)", "autres": "Autre"}
# motifs d'échec / de report / de non-déploiement regroupés (les 3 listes du formulaire)
MOTIF = [("resistance", r"r_?sistance"), ("famille", r"refus_de_la_famille"), ("insecurite", r"ins_curit"), ("enterre", r"enterrement_pr_cipit|deja_enterre"),
         ("retard", r"alerte_remont"), ("equipement", r"equipement|maque_d_quipement"), ("vehicule", r"v_hicule"), ("intemperie", r"intemp_rie"),
         ("equipe", r"equipe_indisponible|epuisement"), ("distance", r"longue_distance"), ("fausse", r"fausse_alerte"), ("autres", r"^autres$")]
AUT = ["famille", "communaute", "leader", "autorite", "autres"]
ETAPES = ["composition_de_l_quipe_et_pr_paration_de", "assemblage_de_tous_les__quipements_n_ces", "pr_paration_de_l_inhumation_avec_la_fami",
          "mettre_tout_l_quipement_de_protection_in", "placement_du_corps_dans_le_sac_mortuaire", "placement_du_sac_mortuaire_dans_un_cercu",
          "d_contamination_du_locale", "enlever_les_epi", "g_rer_les_d_chets_et_se_laver_les_mains", "transport_du_cercueil_ou_du_sac_mortuair",
          "placer_le_cercueil_ou_le_sac_mortuaire_d", "engager_la_communaut____prier_pour_dissi", "retour___l_h_pital_ou_au_quartier_g_n_ra"]
FB = ["rumeur", "question", "recommandation", "commentaire"]
SRC = {"saisie_kobo": "Saisie Kobo", "import_fhi360": "FHI 360 (historique)", "import_croix_rouge": "Croix-Rouge (historique)"}
COLS = ["province", "zone", "aire", "date_alerte", "lieu", "statut", "issue", "ecumr", "ptf", "delai_h", "h24", "swab", "swab_res", "protocole",
        "motifs", "auteurs", "sexe", "age", "ppl", "lat", "lon", "consentement", "deploye", "doublon", "source", "etapes", "incident", "feedback",
        "inhume_hors_zs", "decontamination", "date_deces"]

sl = lambda s: re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower()).strip("_")


def kdf(code, salt):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=IT).derive(code.encode())


def kdf_salt():
    try:
        return base64.b64decode(json.load(open("kdf.json"))["salt"])
    except Exception:
        return os.urandom(16)


def encrypt(obj, code):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv, b = kdf_salt(), os.urandom(12), lambda x: base64.b64encode(x).decode()
    raw = gzip.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), 9)
    return {"it": IT, "salt": b(salt), "iv": b(iv), "z": "gz", "ct": b(AESGCM(kdf(code, salt)).encrypt(iv, raw, None))}


def decrypt_existing(code):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        e, b = json.load(open(OUT)), base64.b64decode
        if e.get("z") != "gz" or (os.path.exists("kdf.json") and b(e["salt"]) != kdf_salt()):
            return None
        return json.loads(gzip.decompress(AESGCM(kdf(code, b(e["salt"]))).decrypt(b(e["iv"]), b(e["ct"]), None)))
    except Exception:
        return None


def code():
    c = (os.environ.get("ACCESS_CODE") or os.environ.get("ACCES_CODE") or "").strip()
    if not c:
        sys.exit("Code d'accès absent : créez le secret ACCESS_CODE (Settings → Secrets and variables → Actions).")
    return c


def find_uid(srv, h):
    import requests
    uid = (os.environ.get("KOBO_UID_EDS") or "").strip()
    if uid:
        return uid
    ek = (os.environ.get("KOBO_ENKETO_EDS") or ENKETO_EDS).strip().rstrip("/").split("/")[-1]
    url, seen = f"{srv}/api/v2/assets/", []
    params = {"q": "asset_type:survey", "limit": 200, "format": "json"}
    while url:
        r = requests.get(url, headers=h, params=params, timeout=60); r.raise_for_status(); j = r.json(); params = None
        seen += j.get("results", []); url = j.get("next")
    for a in seen:
        if ek in json.dumps(a.get("deployment__links") or {}):
            return a["uid"]
    for a in seen:
        if a.get("has_deployment") or a.get("deployment__active"):
            d = requests.get(f"{srv}/api/v2/assets/{a['uid']}/", headers=h, params={"format": "json"}, timeout=60)
            if d.ok and ek in json.dumps(d.json().get("deployment__links") or {}):
                return a["uid"]
    sys.exit(f"Formulaire au lien Enketo « {ek} » introuvable avec ce KOBO_TOKEN. Projets lus : {len(seen)}.")


def hours(a, b):
    try:
        f = lambda x: datetime.datetime.fromisoformat(str(x)[:16])
        h = (f(b) - f(a)).total_seconds() / 3600
        return round(h, 1) if 0 <= h <= 720 else None
    except Exception:
        return None


def nice(s):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s.title() if s and (s.islower() or s.isupper()) else s


def clean_zone(s):
    return nice(re.sub(r"\s*zone de sant[ée]\s*$", "", str(s or ""), flags=re.I))


def clean_aire(s):
    return re.sub(r"\s*aire de sant[ée]\s*$", "", str(s or ""), flags=re.I).strip()


def row(s, lab):
    """Une fiche Kobo (dict à chemins de groupes) → valeurs anonymes."""
    g = lambda k: next((v for kk, v in s.items() if kk == k or kk.endswith("/" + k)), None) or ""
    L = lambda lst, k: lab.get((lst, g(k)), g(k))
    issue = g("issue_alerte")
    if not issue:                                                     # fiche saisie avec l'ancien formulaire
        if g("Est_ce_que_l_quipe_s_est_d_p") == "non":
            issue = "fausse_alerte" if "fausse_alerte" in g("pourquoi_").split() else "echec"
        elif g("Avez_vous_r_alis_l_EDS_") == "oui": issue = "realise"
        elif g("Avez_vous_r_alis_l_EDS_") == "non": issue = "echec"
    lieu = g("lieu_deces") or {"communaut": "communaute", "ess": "ess", "cte": "cte"}.get(g("Sources_d_alertes"), "inconnu" if g("Sources_d_alertes") else "")
    res = g("R_sultat_de_SWAB_NB_t_par_le_laboratoire")
    statut = g("statut_cas") or {"cas_confirm": "confirme", "cas_probable": "probable", "non_cas": "non_cas"}.get(g("Si_la_source_d_alert_lassification_finale")) \
        or ("confirme" if "positif" in res else "non_cas" if "n_gatif" in res else "inconnu")
    codes = (g("pourquoi_") + " " + g("Pourquoi__001")).split()
    mot = 0
    for i, (_, rx) in enumerate(MOTIF):
        if any(re.search(rx, c) for c in codes): mot |= 1 << i
    aut = sum(1 << i for i, a in enumerate(AUT) if a in (g("auteurs_refus_eds") + " " + g("auteurs_refus")).split())
    et = sum(1 << i for i, e in enumerate(ETAPES) if e in g("Quelle_s_tape_s_d_t_le_processus_d_EDS").split())
    fb = sum(1 << i for i, e in enumerate(FB) if e in g("type_feedback").split())
    d = g("delai_heures")
    try: d = float(d)
    except ValueError: d = hours(g("dt_reception_alerte"), g("dt_fin_eds"))
    h24 = g("eds_24h")
    h24 = 1 if h24 == "oui" else 0 if h24 == "non" else (-1 if d is None else int(d <= 24))
    lat = lon = None
    gp = (g("gps_deces") or g("gps_enterrement")).split()
    if len(gp) >= 2:
        try: lat, lon = round(float(gp[0]), 2), round(float(gp[1]), 2)
        except ValueError: pass
    age = g("Age_du_d_funt")
    try: age = int(float(age))
    except ValueError: age = -1
    yn = lambda k: 1 if g(k) == "oui" else 0 if g(k) == "non" else -1
    p = str(L("province", "Province") or "").upper()
    return {"p": p, "z": clean_zone(L("district", "Zone_de_sant")) or "Zone non précisée", "a": nice(clean_aire(L("sous_district", "Aire_de_sant")) or g("aire_sante_texte")),
            "da": (g("Date_alerte_d_c_s") or g("dt_reception_alerte") or str(s.get("_submission_time") or ""))[:10], "dd": g("Date_de_d_c_s")[:10],
            "lieu": lieu, "statut": statut, "issue": issue, "ecumr": 1 if g("Type_d_quipe_EDS") == "ecumr" else 0,
            "ptf": PTF.get(g("cocher_un_seul_ptf"), ""), "d": d, "h24": h24, "swab": yn("Avez_vous_r_alis_le_Swab_"),
            "swr": "pos" if "positif" in res else "neg" if "n_gatif" in res else "inv" if res == "invalide" else "",
            "proto": yn("Avez_vous_r_alis_l_EDS_") if issue in ("realise", "securise_seulement") else -1, "mot": mot, "aut": aut,
            "sx": g("Sexe_du_d_funt").upper()[:1] if g("Sexe_du_d_funt") in ("m", "f") else "", "age": age, "ppl": 1 if g("defunt_ppl") == "oui" else 0,
            "lat": lat, "lon": lon, "cons": {"oui": 1, "non": 0}.get(g("consentement"), -1), "dep": yn("Est_ce_que_l_quipe_s_est_d_p"),
            "src": SRC.get(g("origine_fiche"), "Saisie Kobo"), "et": et, "inc": 1 if g("Est_ce_que_l_quipe_EDS_a_subi") == "oui" else 0, "fb": fb,
            "hz": 1 if g("La_zone_de_sant_de_e_celle_de_l_alerte_") == "non" else 0, "dec": yn("La_d_contamination_p_DS_a_t_elle_eu_lieu_"),
            "key": sl(g("Nom_complet_du_d_funt")) + "|" + g("Date_alerte_d_c_s") + "|" + sl(g("Zone_de_sant")) if len(sl(g("Nom_complet_du_d_funt"))) > 3 else ""}


def build(recs):
    P, Z, A, PT, SR = [], [], [], [], []
    ix = lambda L, v: (L.index(v) if v in L else (L.append(v) or len(L) - 1)) if v else -1
    seen = {}
    for r in recs:
        if r["key"]: seen[r["key"]] = seen.get(r["key"], 0) + 1
    rows = []
    for r in sorted(recs, key=lambda r: (r["da"] or "9999", r["z"])):
        rows.append([ix(P, r["p"]), ix(Z, r["z"]), ix(A, r["a"]), r["da"], LIEU.index(r["lieu"]) if r["lieu"] in LIEU else -1,
                     STATUT.index(r["statut"]) if r["statut"] in STATUT else -1, ISSUE.index(r["issue"]) if r["issue"] in ISSUE else -1,
                     r["ecumr"], ix(PT, r["ptf"]), -1 if r["d"] is None else r["d"], r["h24"], r["swab"], r["swr"], r["proto"], r["mot"], r["aut"],
                     r["sx"], r["age"], r["ppl"], r["lat"], r["lon"], r["cons"], r["dep"], 1 if r["key"] and seen[r["key"]] > 1 else 0, ix(SR, r["src"]),
                     r["et"], r["inc"], r["fb"], r["hz"], r["dec"], r["dd"]])
    return {"P": P, "Z": Z, "A": A, "PTF": PT, "SRC": SR, "LIEU": LIEU, "STATUT": STATUT, "ISSUE": ISSUE, "MOTIF": [m for m, _ in MOTIF],
            "AUT": AUT, "FB": FB, "NET": len(ETAPES), "cols": COLS, "rows": rows}


def from_kobo():
    import requests
    if not os.environ.get("KOBO_TOKEN"):
        sys.exit("KOBO_TOKEN absent (secret du dépôt).")
    srv = (os.environ.get("KOBO_SERVER") or "https://kf.kobotoolbox.org").rstrip("/")
    h = {"Authorization": "Token " + os.environ["KOBO_TOKEN"].strip()}
    uid = find_uid(srv, h)
    a = requests.get(f"{srv}/api/v2/assets/{uid}/", headers=h, params={"format": "json"}, timeout=60)
    a.raise_for_status()
    lab = {}
    for c in (a.json().get("content") or {}).get("choices", []):
        l = c.get("label")
        lab[(c.get("list_name"), c.get("name"))] = (l[0] if isinstance(l, list) and l else l) or c.get("name")
    subs, start = [], 0
    while True:
        r = requests.get(f"{srv}/api/v2/assets/{uid}/data/", headers=h, params={"format": "json", "limit": 1000, "start": start}, timeout=180)
        r.raise_for_status()
        j = r.json(); subs += j.get("results", [])
        if not j.get("next"): break
        start += 1000
    print(len(subs), "fiche(s) EDS dans Kobo")
    # historique FHI 360 + Croix-Rouge : les fiches pas (encore) dans Kobo sont lues dans le fichier chiffré du dépôt
    seen = {str(s.get(k) or "").replace("uuid:", "") for s in subs for k in ("_uuid", "meta/instanceID", "meta/rootUuid")}   # y compris les fiches « non approuvées »
    hist = historique()
    add = [r for r in hist if r["_iid"].replace("uuid:", "") not in seen]
    print(f"Historique : {len(hist)} fiche(s), dont {len(hist) - len(add)} déjà dans Kobo et {len(add)} ajoutée(s) depuis {HIST}")
    keep = [s for s in subs if (s.get("_validation_status") or {}).get("uid") != "validation_status_not_approved"]
    return [row(s, lab) for s in keep + add]


HIST = "eds_import.enc"   # bases FHI 360 et Croix-Rouge nettoyées, chiffrées avec le secret EDS_IMPORT_KEY


def historique():
    """Fiches historiques (format Kobo). Une fiche déjà présente dans Kobo n'est jamais comptée deux fois :
    c'est la version Kobo qui fait foi (corrections, validation)."""
    k = (os.environ.get("EDS_IMPORT_KEY") or "").strip()
    if not os.path.exists(HIST):
        print("Pas de fichier historique : seules les fiches Kobo sont publiées."); return []
    if not k:
        print("::warning::EDS_IMPORT_KEY absent : l'historique EDS n'est pas lu (seules les fiches Kobo sont publiées)."); return []
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = open(HIST, "rb").read()
    try:
        return json.loads(gzip.decompress(AESGCM(base64.b64decode(k)).decrypt(raw[:12], raw[12:], None)))
    except Exception:
        sys.exit("EDS_IMPORT_KEY ne déchiffre pas eds_import.enc : recopiez le secret exactement.")


def main():
    recs = from_kobo()
    c = code()
    obj = build(recs)
    old = decrypt_existing(c)
    if old and {k: v for k, v in old.items() if k != "upd"} == obj:
        print("Aucun changement : rien à publier."); return
    obj["upd"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    json.dump(encrypt(obj, c), open(OUT, "w"))
    print(f"{OUT} publié : {len(obj['rows'])} fiches EDS, {len(obj['Z'])} zones de santé.")


if __name__ == "__main__":
    main()
