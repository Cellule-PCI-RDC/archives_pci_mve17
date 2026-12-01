"""
Import de documents (fichiers + fiche descriptive) dans le formulaire Kobo « Dépôt de documents PCI » (variable KOBO_UID_DOCS).

docs_import.enc contient les fichiers et leurs fiches, chiffrés avec une clé aléatoire : illisible sans le secret DOCS_IMPORT_KEY.
Après un import réussi, le workflow retire ce fichier du dépôt.
Un document déjà présent dans Kobo (même nom de fichier, ou même type et même date) n'est pas renvoyé ;
relancer l'import ne crée donc pas de doublon.
"""
import base64, gzip, io, json, os, re, sys, time, unicodedata
from xml.sax.saxutils import escape
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SRC = "docs_import.enc"
norm = lambda s: re.sub(r'[^a-z0-9]+', '', unicodedata.normalize('NFD', str(s or '')).encode('ascii', 'ignore').decode().lower())


def main():
    for k in ("KOBO_TOKEN", "DOCS_IMPORT_KEY", "KOBO_UID_DOCS"):
        if not (os.environ.get(k) or "").strip(): sys.exit(f"{k} absent (secret ou variable du dépôt).")
    if not os.path.exists(SRC):
        print("docs_import.enc absent : import déjà réalisé, rien à faire."); return
    raw = open(SRC, "rb").read()
    try:
        docs = json.loads(gzip.decompress(AESGCM(base64.b64decode(os.environ["DOCS_IMPORT_KEY"].strip())).decrypt(raw[:12], raw[12:], None)))
    except Exception:
        sys.exit("Clé DOCS_IMPORT_KEY incorrecte : recopiez-la exactement (sans espace).")
    srv = (os.environ.get("KOBO_SERVER") or "https://kf.kobotoolbox.org").rstrip("/")
    h = {"Authorization": "Token " + os.environ["KOBO_TOKEN"].strip()}
    uid = os.environ["KOBO_UID_DOCS"].strip()
    a = requests.get(f"{srv}/api/v2/assets/{uid}/", headers=h, params={"format": "json"}, timeout=60); a.raise_for_status(); a = a.json()
    ver = a.get("deployed_version_id") or a.get("version_id") or ""
    # chemin de chaque question (le formulaire peut avoir été réorganisé en groupes)
    PATH, stack, choices = {}, [], {}
    for q in (a.get("content") or {}).get("survey", []):
        t = str(q.get("type", "")); n = q.get("name") or q.get("$autoname")
        if t.startswith("begin"): stack.append(n)
        elif t.startswith("end"): stack and stack.pop()
        elif n: PATH[n] = stack + [n]
    for c in (a.get("content") or {}).get("choices", []): choices.setdefault(c.get("list_name"), set()).add(c.get("name"))
    need = {"type_doc", "titre", "date_doc", "province", "structure", "fichier"}
    if PATH and need - set(PATH): sys.exit("Questions absentes du formulaire de documents : " + ", ".join(sorted(need - set(PATH))))
    print(f"Formulaire de documents : {a.get('name', '')} ({uid}), {a.get('deployment__submission_count', '?')} fiche(s).")

    # documents déjà dans Kobo
    subs, start = [], 0
    while True:
        r = requests.get(f"{srv}/api/v2/assets/{uid}/data/", headers=h, params={"format": "json", "limit": 1000, "start": start}, timeout=120)
        r.raise_for_status(); j = r.json(); subs += j.get("results", []); start += len(j.get("results", []))
        if not j.get("next") or not j.get("results"): break
    have_files, have_td = set(), set()
    for s in subs:
        g = {k.split('/')[-1]: v for k, v in s.items()}
        for at in s.get("_attachments") or []:
            have_files.add(norm(re.sub(r'\.[A-Za-z0-9]+$', '', str(at.get("media_file_basename") or at.get("filename") or '').split('/')[-1])))
        if g.get("fichier"): have_files.add(norm(re.sub(r'\.[A-Za-z0-9]+$', '', str(g["fichier"]))))
        if g.get("type_doc") and g.get("date_doc"): have_td.add((g["type_doc"], str(g["date_doc"])[:10]))

    hosts = [srv.replace("://kf.", "://kc."), srv] if "://kf." in srv else [srv]
    url, ok, skip, err = None, 0, [], []
    for d in docs:
        m = d["meta"]; base = norm(re.sub(r'\.[A-Za-z0-9]+$', '', d["fichier"]))
        if base in have_files or (m["type_doc"], m["date_doc"]) in have_td:
            skip.append(f"{m['date_doc']} – {m['titre']}"); continue
        bad = [k for k in ("type_doc", "province") if choices.get(k) and m[k] not in choices[k]]
        if bad: sys.exit(f"Valeur absente des listes du formulaire pour {bad}")
        tree = {}
        for n, v in list(m.items()) + [("fichier", d["fichier"])]:
            if v in (None, '') or n not in PATH and PATH: continue
            node = tree
            for p in PATH.get(n, [n])[:-1]: node = node.setdefault(p, {})
            node[n] = str(v)
        ser = lambda t: ''.join(f"<{k}>{ser(v) if isinstance(v, dict) else escape(v)}</{k}>" for k, v in t.items())
        xml = (f'<?xml version="1.0" ?><{uid} id="{uid}" version="{ver}">{ser(tree)}<__version__>{ver}</__version__>'
               f'<meta><instanceID>{d["iid"]}</instanceID></meta></{uid}>').encode()
        data = base64.b64decode(d["data"])
        res = None
        for u in ([url] if url else [f"{x}/api/v1/submissions" for x in hosts] + [f"{x}/submission" for x in hosts]):
            for t in range(4):
                try:
                    res = requests.post(u, headers={**h, "X-OpenRosa-Version": "1.0"}, timeout=300, allow_redirects=False,
                                        files=[("xml_submission_file", ("submission.xml", io.BytesIO(xml), "text/xml")),
                                               (d["fichier"], (d["fichier"], io.BytesIO(data), d.get("mime") or "application/octet-stream"))])
                    if res.status_code < 500 and res.status_code != 429: break
                except requests.RequestException:
                    pass
                time.sleep(6 * (t + 1))   # erreurs passagères (502, 503…) : on réessaie
            if res is not None and (res.status_code in (201, 202) or (res.status_code == 200 and "<openrosaresponse" in res.text.lower())):
                url = u; break
            if res is not None and not url: print(f"  {u} → HTTP {res.status_code}")
        if res is not None and url and res.status_code in (200, 201, 202):
            ok += 1; print(f"  envoyé : {m['date_doc']} – {m['titre']} ({len(data) // 1024} Ko)")
        else:
            err.append(f"{m['date_doc']} – {m['titre']} : HTTP {res.status_code if res is not None else '—'}")
    print(f"Import terminé : {ok} document(s) envoyé(s), {len(skip)} déjà présent(s) dans Kobo, {len(err)} erreur(s).")
    for x in skip: print("  déjà présent :", x)
    for x in err: print("  ERREUR :", x)
    if err: sys.exit("Import incomplet : docs_import.enc est conservé ; relancez le workflow (les documents déjà reçus seront ignorés).")
    open(".import_ok", "w").write("ok")


if __name__ == "__main__":
    main()
