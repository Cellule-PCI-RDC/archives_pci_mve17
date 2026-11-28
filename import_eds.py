"""
Import unique des bases EDS nettoyées (FHI 360 + Croix-Rouge) dans le formulaire Kobo EDS v2 (lien CK9INjro).

eds_import.enc contient les fiches (noms compris) chiffrées avec une clé aléatoire : le fichier est
illisible sans le secret EDS_IMPORT_KEY. Après un import réussi, le workflow supprime ce fichier du dépôt.

Variables : KOBO_TOKEN, EDS_IMPORT_KEY (secrets) ; KOBO_UID_EDS et KOBO_SERVER facultatifs
(le formulaire est retrouvé grâce à son lien Enketo).
Relancer l'import ne crée pas de doublons : chaque fiche a un identifiant fixe, Kobo ignore une fiche déjà reçue.
"""
import base64, gzip, io, json, os, sys, time, threading
from concurrent.futures import ThreadPoolExecutor
from xml.sax.saxutils import escape
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SRC = "eds_import.enc"
ENKETO_EDS = "CK9INjro"   # lien du formulaire EDS : https://ee.kobotoolbox.org/x/CK9INjro
NEED = {"origine_fiche", "issue_alerte", "lieu_deces", "id_alerte_local", "dt_reception_alerte"}


def find_uid(srv, h):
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


def kc_hosts(srv):
    h = [srv]
    if "://kf." in srv: h.insert(0, srv.replace("://kf.", "://kc."))
    if "://eu." in srv: h.insert(0, srv.replace("://eu.", "://kc-eu."))
    return h


def main():
    for k in ("KOBO_TOKEN", "EDS_IMPORT_KEY"):
        if not (os.environ.get(k) or "").strip():
            sys.exit(f"{k} absent : voir les instructions d'installation du formulaire EDS.")
    if not os.path.exists(SRC):
        print("eds_import.enc absent : import déjà réalisé, rien à faire."); return
    raw = open(SRC, "rb").read()
    try:
        recs = json.loads(gzip.decompress(AESGCM(base64.b64decode(os.environ["EDS_IMPORT_KEY"].strip())).decrypt(raw[:12], raw[12:], None)))
    except Exception:
        sys.exit("Clé EDS_IMPORT_KEY incorrecte : recopiez-la exactement (sans espace).")
    srv = (os.environ.get("KOBO_SERVER") or "https://kf.kobotoolbox.org").rstrip("/")
    h = {"Authorization": "Token " + os.environ["KOBO_TOKEN"].strip()}
    uid = find_uid(srv, h)
    a = requests.get(f"{srv}/api/v2/assets/{uid}/", headers=h, params={"format": "json"}, timeout=60)
    a.raise_for_status(); a = a.json()
    print(f"Formulaire EDS trouvé : {a.get('name', '')} ({uid}), {a.get('deployment__submission_count', '?')} fiche(s) déjà présente(s).")
    names = {q.get("name") or q.get("$autoname") for q in (a.get("content") or {}).get("survey", [])}
    if names and NEED - names:
        sys.exit("Le formulaire déployé n'est pas la version 2 (Formulaire_Kobo_EDS_v2.xlsx) : questions absentes "
                 + ", ".join(sorted(NEED - names)) + ". Remplacez le formulaire dans Kobo, déployez-le, puis relancez.")
    ver = a.get("deployed_version_id") or a.get("version_id") or ""
    fuuid = ""
    for host in kc_hosts(srv):
        try:
            r = requests.get(f"{host}/api/v1/forms", headers=h, params={"id_string": uid}, timeout=60)
            if r.ok and isinstance(r.json(), list) and r.json():
                fuuid = r.json()[0].get("uuid") or ""; break
        except Exception:
            pass

    def xml(rec):
        tree = {}
        for k, v in rec.items():
            if k.startswith("_"): continue
            node, parts = tree, k.split("/")
            for p in parts[:-1]: node = node.setdefault(p, {})
            node[parts[-1]] = str(v)
        ser = lambda t: "".join(f"<{k}>{ser(v) if isinstance(v, dict) else escape(v)}</{k}>" for k, v in t.items())
        fh = f"<formhub><uuid>{fuuid}</uuid></formhub>" if fuuid else ""
        return (f'<?xml version="1.0" ?><{uid} id="{uid}" version="{ver}">{fh}{ser(tree)}'
                f'<__version__>{ver}</__version__><meta><instanceID>{rec["_iid"]}</instanceID></meta></{uid}>').encode()

    accepted = lambda res: res is not None and (res.status_code in (201, 202) or (res.status_code == 200 and "<openrosaresponse" in res.text.lower()))

    def post(u, rec):
        res = None
        for t in range(4):
            try:
                res = requests.post(u, headers={**h, "X-OpenRosa-Version": "1.0"}, timeout=90, allow_redirects=False,
                                    files={"xml_submission_file": ("submission.xml", io.BytesIO(xml(rec)), "text/xml")})
                if res.status_code < 500 and res.status_code != 429: break
            except requests.RequestException:
                pass
            time.sleep(4 * (t + 1))
        return res

    url = None                                                  # adresse de soumission : essayée sur la 1re fiche
    for u in [f"{x}/api/v1/submissions" for x in kc_hosts(srv)] + [f"{x}/submission" for x in kc_hosts(srv)]:
        res = post(u, recs[0])
        if accepted(res): url = u; break
        print(f"  {u} → HTTP {res.status_code if res is not None else '—'} {res.text[:150] if res is not None else ''!r}")
    if not url:
        sys.exit("Aucune adresse de soumission Kobo n'accepte les fiches : envoyez ce journal.")
    st, lock = {"ok": 1, "dup": 0, "n": 1}, threading.Lock()
    err = []

    def one(rec):
        res = post(url, rec)
        with lock:
            st["n"] += 1
            if accepted(res): st["dup" if "duplicate" in res.text.lower() else "ok"] += 1
            else: err.append(f"HTTP {res.status_code if res is not None else '—'} {res.text[:200] if res is not None else ''}")
            if st["n"] % 500 == 0: print(f"{st['n']}/{len(recs)}… ({len(err)} erreur(s))", flush=True)

    with ThreadPoolExecutor(int(os.environ.get("EDS_THREADS") or 6)) as ex:
        list(ex.map(one, recs[1:]))
    print(f"Import terminé : {st['ok']} fiche(s) créée(s), {st['dup']} déjà présente(s), {len(err)} erreur(s). Adresse : {url}")
    for e in err[:10]: print(" ", e)
    try:
        r = requests.get(f"{srv}/api/v2/assets/{uid}/data/", headers=h, params={"format": "json", "limit": 1}, timeout=60)
        print(f"Contrôle : le formulaire EDS contient maintenant {r.json().get('count') if r.ok else '?'} fiche(s) dans Kobo.")
    except requests.RequestException:
        pass
    if err:
        sys.exit("Import incomplet : eds_import.enc est conservé ; relancez le workflow (les fiches déjà reçues seront ignorées).")
    open(".import_ok", "w").write("ok")


if __name__ == "__main__":
    main()
