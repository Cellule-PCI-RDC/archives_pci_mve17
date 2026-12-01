"""
Alimentation automatique de la base Kobo de référence PPL à partir d'autres sources.

Base de référence : formulaire « Base PPL infectés – MVE 17 » (UID aYYZXuZGBcYrNFP67XqzgJ, variable KOBO_UID_PPL).
Sources (variable PPL_SOURCES, « uid:type » séparés par des virgules) :
  • aZrS5BhFnJL4BHRBVeMXJU:outil_pci — « Outil de rapportage des activités PCI » (investigations PPL, EDS, décontaminations…).
  • d'autres sources s'ajoutent ici, avec leur propre lecteur (fonction lire_<type>).

Pour chaque source :
  1. seules les fiches dont le CAS est un PPL sont lues (profession « PPL (personnel de santé de première ligne) ») ;
  2. les fiches répétées d'un même PPL sont regroupées (nom identique ou très proche, même sexe, âge proche, même zone) ;
  3. un PPL n'est ajouté que s'il est CONFIRMÉ (prélèvement positif), cohérent (âge ≥ 16 ans, zone connue)
     et ABSENT de la base de référence (comparaison des noms tolérante aux fautes, au sexe et à l'âge près) ;
  4. les fiches écartées sont listées dans le résumé du workflow par leur _id Kobo (jamais par leur nom).
  5. un PPL DÉJÀ présent dans la base de référence est MIS À JOUR avec les informations plus récentes de la source
     (sa fiche Kobo est modifiée, sans créer de doublon) : état (actif → guéri, décédé, évadé) et date du changement d'état,
     champs vides complétés (EPID, âge, sexe, aire, ESS, type, date de confirmation, catégorie), investigation → investigué.
     Une donnée déjà saisie n'est jamais remplacée, sauf l'état quand il évolue ; un retour en arrière (décédé → vivant)
     ou une différence de sexe / d'âge est seulement signalé dans le résumé.
Relancer ne crée pas de doublon : un PPL déjà ajouté est retrouvé dans la base de référence ; une mise à jour déjà faite n'est pas renvoyée.

Secrets : KOBO_TOKEN. Variables facultatives : KOBO_UID_PPL, PPL_SOURCES, KOBO_SERVER.
PPL_SIMULATION=oui : tout est calculé et résumé, rien n'est envoyé à Kobo.
"""
import collections, datetime, io, json, os, re, sys, time, unicodedata, uuid
from xml.sax.saxutils import escape
import requests

REF_DEF = "aYYZXuZGBcYrNFP67XqzgJ"
SRC_DEF = "aZrS5BhFnJL4BHRBVeMXJU:outil_pci"
TODAY = datetime.date.today()

sl = lambda s: re.sub(r'[^a-z0-9]+', '_', unicodedata.normalize('NFD', str(s or '')).encode('ascii', 'ignore').decode().lower()).strip('_')
words = lambda s: re.sub(r'[^a-z ]+', ' ', unicodedata.normalize('NFD', str(s or '')).encode('ascii', 'ignore').decode().lower()).split()
TIT = {'dr', 'mr', 'mme', 'sr', 'ir', 'inf', 'docteur', 'mlle'}
nk = lambda n: ' '.join(sorted(w for w in words(n) if w not in TIT and len(w) > 1))
up = lambda s: re.sub(r'\s+', ' ', str(s or '')).strip()


# ------------------------------------------------------------------ outils Kobo
class Kobo:
    def __init__(s):
        s.srv = (os.environ.get("KOBO_SERVER") or "https://kf.kobotoolbox.org").rstrip("/")
        s.h = {"Authorization": "Token " + os.environ["KOBO_TOKEN"].strip()}

    def get(s, url, **p):
        for t in range(4):
            try:
                r = requests.get(url, headers=s.h, params={"format": "json", **p}, timeout=180)
                if r.status_code < 500 and r.status_code != 429: r.raise_for_status(); return r.json()
            except requests.HTTPError as e:
                sys.exit(f"Kobo refuse l'accès à {url.split('/assets/')[-1].split('/')[0]} (HTTP {e.response.status_code}) : "
                         "le jeton KOBO_TOKEN doit avoir accès à ce projet (propriétaire ou partage « voir les données »).")
            except requests.RequestException:
                pass
            time.sleep(5 * (t + 1))
        sys.exit(f"Kobo ne répond pas : {url}")

    def asset(s, uid): return s.get(f"{s.srv}/api/v2/assets/{uid}/")

    def data(s, uid):
        out, start = [], 0
        while True:
            j = s.get(f"{s.srv}/api/v2/assets/{uid}/data/", limit=1000, start=start)
            out += j.get("results", [])
            if not j.get("next"): return out
            start += 1000


def lexique(asset):
    """Pour un formulaire : nom de question → (libellé, liste de choix) et (liste, code) → libellé, en français si possible."""
    c = asset.get("content") or {}
    tr = c.get("translations") or [None]
    li = next((i for i, t in enumerate(tr) if t and 'fr' in str(t).lower()), 0)
    lab = lambda x: (x[li] if li < len(x) else x[0]) if isinstance(x, list) and x else (x or '')
    Q, byl = {}, collections.defaultdict(list)
    for q in c.get("survey", []):
        n = q.get("name") or q.get("$autoname")
        if not n or str(q.get("type", "")).startswith(("begin", "end")): continue
        L = up(lab(q.get("label")))
        Q[n] = (L, q.get("select_from_list_name"), q.get("type"))
        byl[L].append(n)
    CH = {(x.get("list_name"), x.get("name")): up(lab(x.get("label"))) for x in c.get("choices", [])}
    return Q, byl, CH


def lecteur(sub, Q, byl, CH):
    """Accès à une réponse par son LIBELLÉ (1re question non vide portant ce libellé), traduite en libellé de choix."""
    last = {k.split('/')[-1]: v for k, v in sub.items()}
    def g(label, raw=False):
        for n in byl.get(label, []):
            v = last.get(n)
            if v in (None, ''): continue
            _, lst, typ = Q[n]
            if raw or not lst: return v
            if str(typ).startswith('select_multiple'): return ' '.join(CH.get((lst, x), x) for x in str(v).split())
            return CH.get((lst, v), v)
        return None
    return g


# ------------------------------------------------------------------ lecteur de la source « Outil de rapportage des activités PCI »
CATS = {'Infirmier/Infirmière': 'Infirmier(ère)', "Agent d'entretien (hygiéniste ou blanchisserie)": 'Hygiéniste', 'Personnel de laboratoire': 'Technicien de laboratoire',
        'Préleveur/phlébotomiste': 'Technicien de laboratoire', 'Médecin': 'Médecin', 'Assistant Médical': 'Médecin', 'Sage-femme': 'Sage-femme / Accoucheuse',
        'Pharmacien(ne)/technicien ou distributeur': 'Pharmacien(ne)', 'Nutritionniste/Diététicien(ne)': 'Nutritionniste', "Chauffeur d'ambulance": 'Chauffeur',
        'Agent de Sécurité': 'Agent de sécurité', 'Agent de santé communautaire': 'Agent de santé communautaire (ASC)', 'Brancardier/Transporteur de patients': 'Brancardier'}
KW = [(r'anesth', 'Anesthésiste'), (r'hygi', 'Hygiéniste'), (r'labo', 'Technicien de laboratoire'), (r'medecin|medcin|pediatre', 'Médecin'), (r'infirm', 'Infirmier(ère)'),
      (r'nutri', 'Nutritionniste'), (r'reception', 'Réceptionniste'), (r'comptab', 'Comptable'), (r'securit|sentinelle', 'Agent de sécurité'), (r'sage|accouch', 'Sage-femme / Accoucheuse'),
      (r'brancard', 'Brancardier'), (r'chauffeur', 'Chauffeur'), (r'psycho', 'APS (agent psychosocial)'), (r'pharma', 'Pharmacien(ne)')]
NP = 'Non précisé (personnel de santé / PPL)'
ALIASZ = {'mongbwalu': 'mongbalu', 'nyankunde': 'nyakunde', 'nia_nia': 'nia_nia'}
EPIDRX = re.compile(r'[A-Za-z]{2,}.*\d{3,}')


def dte(v):
    try: return datetime.date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError): return None


def lire_outil_pci(asset, subs):
    Q, byl, CH = lexique(asset)
    need = ['Nom, Postnom & Prénom du cas', 'Profession', 'Résultat du prélèvement', 'Zone de Santé']
    miss = [x for x in need if x not in byl]
    if miss: sys.exit("Source « Outil PCI » : questions introuvables " + ", ".join(miss) + " (formulaire modifié ?).")
    out = []
    for s in subs:
        if (s.get("_validation_status") or {}).get("uid") == "validation_status_not_approved": continue
        g = lecteur(s, Q, byl, CH)
        if not str(g('Profession') or '').startswith('PPL'): continue
        u, v = g('Age'), g("Indiquez l'âge ici", raw=True)
        try: v = float(v)
        except (TypeError, ValueError): v = None
        age = None if v is None else int(v // 12) if 'mois' in str(u).lower() else 0 if 'jour' in str(u).lower() else int(v)
        d, a = g('Détails sur la profession du PPL'), g('Autre profession du PPL (en dehors de celles ci-haut énumérées)')
        cat = CATS.get(d) or next((c for rx, c in KW if a and re.search(rx, ' '.join(words(a)))), NP)
        zr = lambda x: ' '.join(words(re.sub(r'zone de sant[ée]', '', str(x or ''), flags=re.I)))
        ep = up(g('Numéro épidémiologique')).upper().replace(' ', '')
        out.append(dict(id=s.get("_id"), uuid=s.get("_uuid"), date=dte(g("Date de l'intervention/activité")) or dte(s.get("_submission_time")),
                        prov=up(g('Province')), zs=zr(g('Zone de Santé')) or zr(g("Indiquez la ZS où se trouve l'ESS de l'exposition")),
                        aire=up(re.sub(r'aire de sant[ée]', '', str(g('Aire de Santé') or ''), flags=re.I)).upper() or up(g("Indiquez l'AS où se trouve l'ESS de l'exposition")).upper(),
                        ess=up(g("Indiquez le nom de l'ESS dans lequel le PPL aurait été exposé")) or up(g("Nom de l'Etablissement de soins de santé")),
                        name=up(g('Nom, Postnom & Prénom du cas')), sexe=g('Sexe'), age=age, cat=cat, cprec=a or (d if cat == NP else ''),
                        lieu=g("Indiquez le lieu d'exposition du professionnel de santé"), ep=ep if EPIDRX.search(ep) and not re.search(r'HGR|HOPITAL|CLINIQUE|CENTRE', ep) else '',
                        res=g('Résultat du prélèvement'), dres=dte(g('Date de résultat du prélèvement')), dpre=dte(g('Date du prélèvement')), issue=g('Issue du cas'),
                        ddec=dte(g('Date de décès')), dsor=dte(g('Date de sortie')), dsym=dte(g('Date de début des symptômes'))))
    return out


LECTEURS = {"outil_pci": lire_outil_pci}


# ------------------------------------------------------------------ regroupement et règles (identiques au nettoyage du 01/12/2026)
def regrouper(recs):
    from rapidfuzz import fuzz
    for x in recs: x['key'] = nk(x['name'])
    par = list(range(len(recs)))
    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    byk = collections.defaultdict(list)
    for i, x in enumerate(recs): byk[x['key']].append(i)
    for L in byk.values():
        for j in L[1:]: par[f(j)] = f(L[0])
    ks = [k for k in byk if k]
    for a in range(len(ks)):
        for b in range(a + 1, len(ks)):
            A, B = [recs[i] for i in byk[ks[a]]], [recs[i] for i in byk[ks[b]]]
            if A[0]['prov'] != B[0]['prov']: continue
            s1, s2 = fuzz.token_sort_ratio(ks[a], ks[b]), fuzz.token_set_ratio(ks[a], ks[b])
            sx = {x['sexe'] for x in A + B if x['sexe']}
            ages = [x['age'] for x in A + B if x['age'] and x['age'] >= 16]
            age_ok = not ages or max(ages) - min(ages) <= 4
            za, zb = {x['zs'] for x in A}, {x['zs'] for x in B}
            aa, ab = {x['age'] for x in A if x['age']}, {x['age'] for x in B if x['age']}
            twin = bool(aa and ab and min(abs(x - y) for x in aa for y in ab) <= 1)
            if (s1 >= 90 and len(sx) <= 1 and age_ok) or (s2 == 100 and min(len(ks[a].split()), len(ks[b].split())) >= 2 and za & zb and len(sx) <= 1 and age_ok) \
                    or (max(s1, s2) >= 85 and za & zb and len(sx) <= 1 and twin):
                par[f(byk[ks[a]][0])] = f(byk[ks[b]][0])
    CL = collections.defaultdict(list)
    for i, x in enumerate(recs): CL[f(i)].append(x)
    most = lambda L: (collections.Counter([x for x in L if x not in (None, '')]).most_common(1) or [(None, 0)])[0][0]
    P = []
    for L in CL.values():
        L.sort(key=lambda x: (x['date'] or TODAY, x['id'] or 0))
        p = dict(fiches=L, keys=sorted({x['key'] for x in L if x['key']}))
        nm = collections.Counter(x['name'] for x in L if x['name'])
        p['name'] = max(nm, key=lambda n: (nm[n], n.isupper(), len(n))).upper() if nm else ''
        p['sexe'] = most([x['sexe'] for x in L]); ad = [x['age'] for x in L if x['age'] is not None and x['age'] >= 16]
        p['age'] = most(ad); p['jeune'] = not ad and any(x['age'] is not None for x in L)
        for k in ('prov', 'zs', 'aire', 'ess', 'ep', 'cprec'): p[k] = most([x[k] for x in L]) or ''
        p['cat'] = most([x['cat'] for x in L if x['cat'] != NP]) or NP
        pos = [x for x in L if x['res'] == 'Positif']
        p['statut'] = 'Positif' if pos else 'Négatif' if any(x['res'] == 'Négatif' for x in L) else 'Résultat non disponible' if any(x['res'] for x in L) else 'Sans prélèvement'
        dc = [x['dres'] or x['dpre'] for x in pos if x['dres'] or x['dpre']]
        p['dconf'] = min(dc) if dc else None
        iss = [x['issue'] for x in L]
        p['etat'] = 'decede' if 'Décédé' in iss else 'evade' if L[-1]['issue'] == 'Evadé' else 'gueri' if any(x['dsor'] for x in L) \
            else 'actif' if p['dconf'] and (TODAY - p['dconf']).days <= 42 else 'vivant'
        ess = p['ess'].upper(); lieu = most([x['lieu'] for x in L])
        p['type'] = 'cte' if re.search(r'\bCTE\b|\bCT\b|CENTRE DE TRAITEMENT', ess) else 'ess' if lieu == 'Dans un ESS' else 'non_precise'
        P.append(p)
    return P


def trouver_ref(p, REF):
    """Fiche de la base de référence correspondant au PPL (mêmes règles de rapprochement que pour l'import initial), sinon None."""
    from rapidfuzz import fuzz
    for b in REF:
        for k in p['keys']:
            if k == b['key']: return b
    for b in REF:
        for k in p['keys']:
            s1, s2 = fuzz.token_sort_ratio(k, b['key']), fuzz.token_set_ratio(k, b['key'])
            age_ok = not (p['age'] and b['age']) or abs(p['age'] - b['age']) <= 4
            sx_ok = not b['sexe'] or not p['sexe'] or b['sexe'] == p['sexe']
            if s1 >= 90 and sx_ok and age_ok and b['prov'] == sl(p['prov']): return b
            if s2 == 100 and min(len(k.split()), len(b['key'].split())) >= 2 and sx_ok and age_ok and b['zs_nom'] == sl(p['zs']): return b
            if max(s1, s2) >= 85 and b['zs_nom'] == sl(p['zs']) and b['sexe'] == p['sexe'] and p['age'] and b['age'] and abs(p['age'] - b['age']) <= 1: return b
    return None


ORDRE = {'actif': 0, 'vivant': 0, 'suspect': 0, 'transfere': 1, 'evade': 2, 'gueri': 2, 'decede': 3}


def mise_a_jour(b, p, CATN, today):
    """Modifications à apporter à la fiche de référence b d'après le PPL source p : (changements, conflits)."""
    v = b['val']; ch, cf = {}, []
    def fill(n, x):
        if x not in (None, '') and v.get(n) in (None, ''): ch[n] = x
    fill('id_epid', p['ep']); fill('age', p['age']); fill('sexe', p['sexe'] if p['sexe'] in ('M', 'F') else None); fill('aire', p['aire'])
    fill('structure', p['ess'].upper()); fill('date_confirmation', p['dconf'].isoformat() if p['dconf'] else None)
    if v.get('type_structure') in (None, '', 'non_precise') and p['type'] != 'non_precise': ch['type_structure'] = p['type']
    np_code = CATN.get(NP)
    if v.get('categorie') in (None, '', np_code, 'autre') and p['cat'] != NP and CATN.get(p['cat']): ch['categorie'] = CATN[p['cat']]
    if v.get('investigation') != 'investigue': ch['investigation'] = 'investigue'
    e0, e1 = v.get('etat') or '', p['etat']
    dl = max([x['ddec'] for x in p['fiches'] if x['ddec']], default=None) if e1 == 'decede' else max([x['dsor'] for x in p['fiches'] if x['dsor']], default=None) if e1 == 'gueri' else None
    if e1 != e0 and e1 not in ('vivant', 'actif'):
        if ORDRE.get(e1, 0) > ORDRE.get(e0, 0) or (e0 == 'gueri' and e1 == 'decede' and dl):
            ch['etat'] = e1
            if dl and dl <= today: ch['date_etat'] = dl.isoformat()
        else: cf.append(f"état {e0} dans la base, {e1} dans la source")
    elif e0 == 'decede' and e1 in ('vivant', 'actif', 'gueri'): cf.append(f"état decede dans la base, {e1} dans la source")
    if v.get('sexe') in ('M', 'F') and p['sexe'] in ('M', 'F') and v['sexe'] != p['sexe']: cf.append("sexe différent")
    try:
        if p['age'] and v.get('age') not in (None, '') and abs(int(float(v['age'])) - p['age']) > 2: cf.append("âge différent")
    except ValueError: pass
    if ch:
        lib = {'id_epid': 'EPID', 'age': 'âge', 'sexe': 'sexe', 'aire': 'aire', 'structure': 'ESS', 'date_confirmation': 'date de confirmation', 'type_structure': 'type de structure',
               'categorie': 'catégorie', 'investigation': 'investigation', 'etat': f"état → {ch.get('etat')}", 'date_etat': "date de l'état"}
        o = v.get('observations') or ''
        ch['observations'] = (o + ' | ' if o else '') + f"MAJ {today:%d/%m/%Y} (base Kobo {p['src']}) : " + ', '.join(lib[k] for k in ch if k in lib)
    return ch, cf


# ------------------------------------------------------------------ programme
def main():
    if not (os.environ.get("KOBO_TOKEN") or "").strip(): sys.exit("KOBO_TOKEN absent.")
    dry = (os.environ.get("PPL_SIMULATION") or "").strip().lower() in ("1", "oui", "true", "yes")
    K = Kobo()
    ref_uid = (os.environ.get("KOBO_UID_PPL") or REF_DEF).strip()
    ref = K.asset(ref_uid)
    RQ, rbyl, RCH = lexique(ref)
    ZON = {n: L for (lst, n), L in RCH.items() if lst == 'zones'}
    CATN = {L: n for (lst, n), L in RCH.items() if lst == 'categorie'}
    PROV = [n for (lst, n) in RCH if lst == 'provinces']
    ver = ref.get("deployed_version_id") or ref.get("version_id") or ""
    rsubs = K.data(ref_uid)
    REF, nmax = [], 0
    for s in rsubs:
        g = {k.split('/')[-1]: v for k, v in s.items()}
        try: a = int(float(g.get('age')))
        except (TypeError, ValueError): a = None
        z = g.get('zone') or ''; pv = g.get('province') or ''
        REF.append(dict(key=nk(g.get('nom')), sexe=g.get('sexe'), age=a, prov=pv, zs_nom=z[len(pv) + 1:] if z.startswith(pv + '_') else z,
                        val=g, sub=s, id=s.get('_id'), iid=s.get('meta/instanceID') or ('uuid:' + str(s.get('_uuid')) if s.get('_uuid') else None)))
        try: nmax = max(nmax, int(float(g.get('n_base'))))
        except (TypeError, ValueError): pass
    print(f"Base de référence : {ref.get('name', '')} ({ref_uid}) — {len(rsubs)} PPL, dernier N° base centrale : {nmax}.")
    sources = [x.strip() for x in (os.environ.get("PPL_SOURCES") or SRC_DEF).split(",") if x.strip()]
    SUM, NEW, MAJ, CONFL, CHG = [], [], {}, [], collections.Counter()
    PATH = {}; stack = []
    for q in (ref.get("content") or {}).get("survey", []):
        t = str(q.get("type", "")); n = q.get("name") or q.get("$autoname")
        if t.startswith("begin"): stack.append(n)
        elif t.startswith("end"): stack and stack.pop()
        elif n: PATH[n] = '/'.join(stack + [n])
    for src in sources:
        uid, typ = (src.split(":") + ["outil_pci"])[:2]
        if typ not in LECTEURS: sys.exit(f"Type de source inconnu : {typ}")
        a = K.asset(uid); subs = K.data(uid)
        recs = LECTEURS[typ](a, subs)
        P = regrouper(recs)
        st = collections.Counter(); ids = collections.defaultdict(list)
        for p in P:
            p['src'] = uid; fid = [x['id'] for x in p['fiches']]
            if p['statut'] != 'Positif': r = f"non confirmé ({p['statut'].lower()})"
            elif p['jeune'] or (p['age'] is not None and p['age'] < 16): r = "âge < 16 ans (profession PPL douteuse)"
            elif not p['zs']: r = "zone de santé inconnue"
            elif not p['keys'] or max(len(k.split()) for k in p['keys']) < 2: r = "nom incomplet (un seul mot)"
            elif (b := trouver_ref(p, REF)) is not None:
                if b.get('nouveau'): r = "déjà ajouté depuis une autre source"
                else:
                    ch, cf = mise_a_jour(b, p, CATN, TODAY)
                    if cf: CONFL.append((b['id'], '; '.join(cf)))
                    if ch and b.get('iid'):
                        b['val'].update(ch); b['maj'] = b.get('maj', {}); b['maj'].update(ch); MAJ[b['id']] = b
                        r = "déjà dans la base : mis à jour"
                        for k in ch:
                            if k != 'observations': CHG[k] += 1
                    else: r = "déjà dans la base : rien à mettre à jour"
            else:
                pv = sl(p['prov']); zs = ALIASZ.get(sl(p['zs']), sl(p['zs'])); zc = f"{pv}_{zs}"
                zc = zc if zc in ZON else next((n for n in ZON if n.endswith('_' + zs)), None)
                if not zc: r = "zone absente de la liste du formulaire de référence"
                else:
                    r = "ajouté"; p['zc'] = zc; p['pv'] = max((c for c in PROV if zc.startswith(c + '_')), key=len, default=pv)
                    p['src'] = uid; NEW.append(p)
                    REF.append(dict(key=p['keys'][0], sexe=p['sexe'], age=p['age'], prov=p['pv'], zs_nom=sl(p['zs']), nouveau=True))   # évite un doublon entre sources
            st[r] += 1; ids[r] += fid
        SUM.append((uid, len(subs), len(recs), len(P), st, ids))
        print(f"Source {uid} ({typ}) : {len(subs)} fiches, {len(recs)} fiches PPL, {len(P)} personnes → " + ", ".join(f"{k} : {v}" for k, v in st.most_common()))

    # ---------------------------------------------------------------- envoi des nouveaux PPL
    created = dup = 0; err = []
    if NEW and not dry:
        hosts = [K.srv.replace("://kf.", "://kc."), K.srv] if "://kf." in K.srv else [K.srv]
        url = None
        for i, p in enumerate(sorted(NEW, key=lambda q: (q['dconf'] or TODAY, q['name']))):
            nmax += 1
            obs = f"Importé le {TODAY:%d/%m/%Y} depuis la base Kobo {p['src']} ({len(p['fiches'])} fiche(s), _id {', '.join(str(x['id']) for x in p['fiches'][:8])})"
            if p['cat'] == NP and p['cprec']: obs += f" ; profession : {p['cprec']}"
            g = {'g_id': {'nom': p['name'], 'id_epid': p['ep'], 'n_base': nmax, 'age': p['age'], 'sexe': p['sexe'] if p['sexe'] in ('M', 'F') else None,
                          'categorie': CATN.get(p['cat']) or CATN.get(NP)},
                 'g_lieu': {'province': p['pv'], 'zone': p['zc'], 'aire': p['aire'], 'structure': p['ess'].upper(), 'type_structure': p['type']},
                 'g_suivi': {'date_confirmation': p['dconf'].isoformat() if p['dconf'] else None, 'investigation': 'investigue', 'etat': p['etat'], 'observations': obs}}
            iid = 'uuid:' + str(uuid.uuid5(uuid.NAMESPACE_URL, 'ppl-mve17-source|' + p['src'] + '|' + min(str(x['uuid']) for x in p['fiches'])))
            body = ''.join(f"<{k}>" + ''.join(f"<{n}>{escape(str(v))}</{n}>" for n, v in grp.items() if v not in (None, '')) + f"</{k}>" for k, grp in g.items())
            xml = (f'<?xml version="1.0" ?><{ref_uid} id="{ref_uid}" version="{ver}">{body}<__version__>{ver}</__version__>'
                   f'<meta><instanceID>{iid}</instanceID></meta></{ref_uid}>').encode()
            res = None
            for u in ([url] if url else [f"{x}/api/v1/submissions" for x in hosts] + [f"{x}/submission" for x in hosts]):
                for t in range(4):
                    try:
                        res = requests.post(u, headers={**K.h, "X-OpenRosa-Version": "1.0"}, timeout=90, allow_redirects=False,
                                            files={"xml_submission_file": ("submission.xml", io.BytesIO(xml), "text/xml")})
                        if res.status_code < 500 and res.status_code != 429: break
                    except requests.RequestException:
                        pass
                    time.sleep(5 * (t + 1))                       # 502 / 503 passagers : on réessaie
                if res is not None and (res.status_code in (201, 202) or (res.status_code == 200 and "<openrosaresponse" in res.text.lower())):
                    url = u; break
            if res is not None and res.status_code in (201, 202, 200) and url:
                if "duplicate" in res.text.lower(): dup += 1
                else: created += 1
            else:
                err.append(f"PPL n° {nmax} (fiches source _id {', '.join(str(x['id']) for x in p['fiches'][:5])}) : HTTP {res.status_code if res is not None else '—'}")
        print(f"Envoi : {created} PPL créé(s), {dup} déjà reçu(s), {len(err)} erreur(s).")
        for e in err[:20]: print("  ", e)

    # ---------------------------------------------------------------- mises à jour des PPL déjà présents (modification de leur fiche Kobo)
    mod = mdup = 0
    if MAJ and not dry:
        hosts = [K.srv.replace("://kf.", "://kc."), K.srv] if "://kf." in K.srv else [K.srv]
        for b in MAJ.values():
            flat = {k: v for k, v in b['sub'].items() if not k.startswith('_') and not k.startswith(('meta/', 'formhub/')) and k not in ('meta', 'formhub', '__version__')}
            for n, x in b['maj'].items():
                key = next((k for k in flat if k.split('/')[-1] == n), PATH.get(n, n)); flat[key] = x
            tree = {}
            for k, x in flat.items():
                if x in (None, '') or isinstance(x, (list, dict)): continue
                node = tree
                for part in k.split('/')[:-1]: node = node.setdefault(part, {})
                node[k.split('/')[-1]] = str(x)
            ser = lambda t: ''.join(f"<{k}>{ser(x) if isinstance(x, dict) else escape(x)}</{k}>" for k, x in t.items())
            iid = 'uuid:' + str(uuid.uuid5(uuid.NAMESPACE_URL, 'ppl-mve17-maj|' + b['iid'] + '|' + json.dumps(b['maj'], sort_keys=True, default=str)))
            xml = (f'<?xml version="1.0" ?><{ref_uid} id="{ref_uid}" version="{ver}">{ser(tree)}<__version__>{ver}</__version__>'
                   f'<meta><instanceID>{iid}</instanceID><deprecatedID>{b["iid"]}</deprecatedID></meta></{ref_uid}>').encode()
            res = None
            for u in [f"{x}/api/v1/submissions" for x in hosts]:
                for t in range(4):
                    try:
                        res = requests.post(u, headers={**K.h, "X-OpenRosa-Version": "1.0"}, timeout=90, allow_redirects=False,
                                            files={"xml_submission_file": ("submission.xml", io.BytesIO(xml), "text/xml")})
                        if res.status_code < 500 and res.status_code != 429: break
                    except requests.RequestException:
                        pass
                    time.sleep(5 * (t + 1))
                if res is not None and res.status_code in (200, 201, 202): break
            if res is not None and res.status_code in (200, 201, 202):
                if "duplicate" in res.text.lower(): mdup += 1
                else: mod += 1
            else: err.append(f"mise à jour de la fiche _id {b['id']} : HTTP {res.status_code if res is not None else '—'}")
        print(f"Mises à jour : {mod} fiche(s) modifiée(s), {mdup} déjà faite(s).")

    # ---------------------------------------------------------------- résumé (sans aucun nom)
    md = [f"## Alimentation de la base PPL de référence ({TODAY:%d/%m/%Y})", "",
          f"**Mode :** {'simulation (rien n’a été envoyé à Kobo)' if dry else 'import réel'} · **Base de référence :** {ref_uid} ({len(rsubs)} PPL avant l’import)", ""]
    for uid, n, nf, npers, st, ids in SUM:
        md += [f"### Source {uid}", f"{n} fiches lues · {nf} fiches dont le cas est un PPL · {npers} personnes après regroupement des fiches répétées", "",
               "| Décision | Personnes | _id des fiches dans la source |", "|---|---|---|"]
        md += [f"| {k} | {v} | {', '.join(map(str, ids[k][:60]))}{' …' if len(ids[k]) > 60 else ''} |" for k, v in st.most_common()]
        md.append("")
    if NEW: md.append(f"**{len(NEW)} nouveau(x) PPL** {'à ajouter' if dry else 'ajouté(s)'} ; {'' if dry else f'{created} créé(s), {dup} déjà reçu(s), {len(err)} erreur(s).'}")
    else: md.append("Aucun nouveau PPL.")
    LIB = {'etat': 'état', 'date_etat': "date du changement d'état", 'id_epid': 'EPID', 'age': 'âge', 'sexe': 'sexe', 'aire': 'aire de santé', 'structure': 'ESS',
           'type_structure': 'type de structure', 'date_confirmation': 'date de confirmation', 'categorie': 'catégorie', 'investigation': 'investigation'}
    if MAJ:
        md += ["", f"**{len(MAJ)} PPL déjà présent(s) {'à mettre à jour' if dry else 'mis à jour'}**" + ('' if dry else f" ({mod} modifié(s), {mdup} déjà fait(s))") + " — "
               + ", ".join(f"{LIB.get(k, k)} : {v}" for k, v in CHG.most_common()), "",
               "_id dans la base de référence : " + ", ".join(str(i) for i in list(MAJ)[:120])]
    if CONFL:
        md += ["", f"**{len(CONFL)} différence(s) à vérifier (non modifiées)** :", "", "| _id (base de référence) | Différence |", "|---|---|"] + [f"| {i} | {t} |" for i, t in CONFL[:150]]
    if os.environ.get("GITHUB_STEP_SUMMARY"): open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8").write("\n".join(md) + "\n")
    else: print("\n".join(md))
    if err: sys.exit("Certains PPL n'ont pas pu être envoyés : relancez le workflow (les PPL déjà reçus seront ignorés).")


if __name__ == "__main__":
    main()
