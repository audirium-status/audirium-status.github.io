#!/usr/bin/python3 -I
"""statuspagina - berichten op de openbare statuspagina zetten en de pagina bouwen.

Draait in GitHub Actions (.github/workflows/status.yml), alleen Python-stdlib. De stand is één bestand, stand.json.

    statuspagina.py formulier <stand.json> <event.json>   verwerkt het ingevulde formulier (code 0 = geplaatst,
                                                          3 = voorbeeld, 2 = geweigerd)
    statuspagina.py meet <meting.json>                    controleert de adressen uit controle.json
    statuspagina.py bouw <stand.json> <meting.json> <index.html>

Het logboek van een run is openbaar: geen uitvoer van dit programma herhaalt wat er in het formulier is getypt.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

HIER = os.path.dirname(os.path.realpath(__file__))
TZ = ZoneInfo("Europe/Amsterdam")
ONDERDELEN = [
    ("login", "Inloggen en portaal", "Sign-in and portal"),
    ("werk", "Werkomgeving (audit, risico, compliance)", "Workspace (audit, risk, compliance)"),
    ("kluis", "Bestandskluis", "File vault"),
    ("ai", "AI-functies", "AI features"),
    ("mail", "E-mailmeldingen", "Email notifications"),
    ("betalen", "Betalingen", "Payments"),
    ("web", "Websites", "Websites"),
]
IDS = [o[0] for o in ONDERDELEN]
VEROUDERD_NA = dt.timedelta(hours=2)   # open storing zonder aangekondigde volgende update
BEWAAR = 5                             # aantal eerdere standen voor terugdraaien
MAX_TEKST = 600
EIGEN_NAAM = "audirium"
POGINGEN, PAUZE, WACHT = 3, 5, 10      # controle: aantal pogingen, seconden ertussen, seconden per poging

# Vormen die nooit op een openbare pagina horen. Namen staan niet hier maar in het secret VERBODEN.
VERBODEN = [
    ("een e-mailadres", r"[\w.+-]+@[\w-]+\.\w+"),
    ("een IP-adres", r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
    ("een IP-adres", r"(?i)\b(?:[0-9a-f]{1,4}:){3,}[0-9a-f:]*|\b[0-9a-f]{1,4}::[0-9a-f:]*"),
    ("een webadres of servernaam", r"(?i)\b(?!(?:www\.)?audirium\.(?:net|com|nl)(?![\w-]|\.\w))"
                                   r"(?:[a-z0-9-]+\.)+(?:net|com|nl|dev|io|eu|org|de|be|local|internal|lan|cloud|info|ai|app|tech|host|biz)(?![\w-])"),
    ("een pad op een server", r"(?<![\w/])/(?:opt|etc|var|root|home|usr|srv|tmp)\b"),
    ("een telefoonnummer", r"(?<!\d)(?:(?:\+31|0)[\s-]?6(?:[\s-]?\d){8}|\+\d{10,12}|0\d{1,3}[\s-]?\d{6,8})(?![\d:])"),
    ("een foutmelding of sleutel", r"(?i)traceback|\b\w+\.\w*(?:error|exception)\b|\bsk-\w|\b\w+\.(?:db|py|sqlite)\b"),
    ("een foutmelding of sleutel", r"\b[A-Z]\w*(?:Error|Exception)\b|(?i:database is locked|segmentation fault)"),
    ("een poortnummer", r"(?i)\b(?:poort|port)\s*\d{2,5}\b"),
    ("een versienummer", r"(?<![\w.])\d{1,2}\.\d{1,3}\.\d{1,3}(?!\.?\d)"),
    ("een nog niet ingevuld [veld]", r"\[[^\]]*\]"),
]


class Fout(Exception):
    """Tekst komt in een openbaar logboek: nooit formulierinvoer erin."""


def nu():
    return dt.datetime.now(TZ).replace(microsecond=0)


def lees_tijd(s, vooruit, t0, veld):
    """«14:30» of «+60» (minuten). vooruit: een klok die al voorbij is, is morgen; anders: later = gisteren."""
    s = (s or "").strip().replace(".", ":")
    if re.fullmatch(r"\+\d{1,4}", s, re.A):
        return t0 + dt.timedelta(minutes=int(s))
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s, re.A)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise Fout("Tijd bij «%s» niet begrepen. Schrijf 14:30 of +60 (minuten)." % veld)
    t = t0.replace(hour=int(m[1]), minute=int(m[2]), second=0)
    if vooruit and t < t0:
        t += dt.timedelta(days=1)
    if not vooruit and t > t0:
        t -= dt.timedelta(days=1)
    return t


def lees_onderdelen(s):
    """«kluis,ai», «3,4» of «*»."""
    if s.strip() == "*":
        return list(IDS)
    uit = []
    for w in re.split(r"[,\s]+", s.strip().lower()):
        if not w:
            continue
        if re.fullmatch(r"[1-9]", w) and int(w) <= len(IDS):
            w = IDS[int(w) - 1]
        if w not in IDS:
            raise Fout("Onbekend onderdeel. Kies uit: %s." % ", ".join(IDS))
        if w not in uit:
            uit.append(w)
    return uit


def verboden_namen():
    """Namen die nooit openbaar mogen: één per regel in het secret VERBODEN."""
    return [r.strip() for r in os.environ.get("VERBODEN", "").splitlines() if r.strip() and not r.startswith("#")]


def naam_vorm(naam):
    """Regex voor een naam uit de lijst, ook met streepje, punt of spatie ertussen, in het meervoud of met volgnummer."""
    delen = [d for d in re.split(r"[\s_.-]+", naam) if d]
    if not delen:                                    # een regel met alleen leestekens: letterlijk
        return r"(?<!\w)%s(?!\w)" % re.escape(naam)
    return r"(?i)(?<!\w)%s(?:'?s|-?\d+)?(?!\w)" % r"[\s_.-]*".join("[-_.]?".join(map(re.escape, d)) for d in delen)


def zonder_accent(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def controleer_tekst(s, namen=True):
    """namen=False alleen voor een sjabloonzin: wat de bediener daarin invulde is al apart op namen getoetst."""
    s = " ".join((s or "").split())
    if len(s) > MAX_TEKST:
        raise Fout("Bericht is te lang (%d tekens, hoogstens %d)." % (len(s), MAX_TEKST))
    for wat, rx in VERBODEN:
        if re.search(rx, s):
            raise Fout("Niet geplaatst: de tekst bevat %s. De pagina is openbaar." % wat)
    for n in verboden_namen() if namen else ():
        # onze eigen naam staat boven de pagina en in de sjablonen: die weren zou alleen gewone zinnen weigeren
        if n.casefold() != EIGEN_NAAM and re.search(naam_vorm(zonder_accent(n)), zonder_accent(s)):
            raise Fout("Niet geplaatst: de tekst noemt een naam van de verboden-lijst.")
    return s


# ---- stand -----------------------------------------------------------------

def lege_stand():
    return {"volgnr": 0, "bijgewerkt": nu().isoformat(), "berichten": [], "vorige": []}


def lees(pad):
    with open(pad, encoding="utf-8") as f:
        return json.load(f)


def schrijf(pad, inhoud):
    tmp = "%s.tmp" % pad
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(inhoud)
    os.replace(tmp, pad)


def staten(berichten):
    """Stand per onderdeel volgt uit de berichten, oudste eerst: zo herstelt weghalen vanzelf."""
    s = {i: "ok" for i in IDS}
    for b in berichten[::-1]:
        if b["soort"] == "aankondiging":
            continue
        for i in b.get("weer_ok", []):
            s[i] = "ok"
        for i in b["onderdelen"]:
            s[i] = "ok" if b["soort"] == "hersteld" else b["soort"]
    return s


def openstaand(berichten):
    """De openstaande storingen als [onderdelen, beloofde volgende update], oudste eerst.
    Een bericht over een deel van een openstaande storing hoort bij die storing en vernieuwt haar belofte."""
    open_ = []
    for b in berichten[::-1]:
        if b["soort"] == "aankondiging":
            continue
        klaar = set(b.get("weer_ok", []))
        if b["soort"] == "hersteld":
            klaar |= set(b["onderdelen"])
        for groep in open_:
            groep[0] -= klaar
        if b["soort"] == "hersteld":
            continue
        nieuw = set(b["onderdelen"])
        belofte = (dt.datetime.fromisoformat(b["volgende"]) if b.get("volgende")
                   else dt.datetime.fromisoformat(b["tijd"]) + VEROUDERD_NA)
        heel = next((g for g in open_ if nieuw <= g[0]), None)
        if heel:
            heel[1] = belofte
        else:
            for groep in open_:
                groep[0] -= nieuw
            open_.append([nieuw, belofte])
    return [g for g in open_ if g[0]]


def verwacht(berichten):
    """Moment waarna de pagina zichzelf als verouderd toont; None als er niets openstaat."""
    momenten = [m for _, m in openstaand(berichten)]
    return min(momenten).isoformat() if momenten else None      # de oudste openstaande belofte telt


def onthoud(stand):
    """Zet de huidige berichten bij de vorige standen, voor «terugdraaien»."""
    stand["vorige"] = (stand["vorige"] + [list(stand["berichten"])])[-BEWAAR:]


def plaats(stand, soort, onderdelen, nl, en="", volgende=None, weer_ok=(), namen=True):
    nl, en = controleer_tekst(nl, namen), controleer_tekst(en, namen)
    if not nl:
        raise Fout("Geen tekst: een bericht heeft minstens Nederlandse tekst nodig.")
    if soort != "aankondiging" and not onderdelen:
        raise Fout("Kies minstens een onderdeel.")
    onthoud(stand)
    stand["volgnr"] += 1
    stand["berichten"].insert(0, {"nr": stand["volgnr"], "tijd": nu().isoformat(), "soort": soort,
                                  "onderdelen": onderdelen, "weer_ok": list(weer_ok), "nl": nl, "en": en,
                                  "volgende": volgende.isoformat() if volgende else None})


def haal_weg(stand, plek):
    """Het bericht gaat ook uit de vorige standen: een tekst die er niet had mogen staan, blijft nergens achter."""
    if not re.fullmatch(r"\d{1,3}", plek.strip(), re.A) or not 1 <= int(plek) <= len(stand["berichten"]):
        raise Fout("Vul bij «aanvulling» in het hoeveelste bericht weg moet, van boven geteld (1 tot en met %d)."
                   % len(stand["berichten"]))
    nr = stand["berichten"][int(plek) - 1]["nr"]
    stand["berichten"] = [b for b in stand["berichten"] if b["nr"] != nr]
    stand["vorige"] = [[b for b in v if b["nr"] != nr] for v in stand["vorige"]]
    while stand["vorige"] and stand["vorige"][-1] == stand["berichten"]:
        stand["vorige"].pop()


# ---- formulier -------------------------------------------------------------

STADIA = {"Sjabloon: eerste melding": "eerste", "Sjabloon: update": "update", "Sjabloon: hersteld": "hersteld"}
EIGEN = {"Eigen tekst: storing": "storing", "Eigen tekst: onderhoud (nu bezig)": "onderhoud",
         "Eigen tekst: aankondiging": "aankondiging"}
WAT = [*STADIA, *EIGEN, "Alles hersteld melden", "Eén bericht weghalen", "Alles weghalen",
       "Laatste wijziging terugdraaien", "Alleen verversen"]
DOEN = ["Voorbeeld (plaatst niets)", "Plaatsen"]
ENGELS = {"[tijd]": "[time]", "[volgende update]": "[next update]", "[werkt]": "[what works]",
          "[werkt niet]": "[what does not work]", "[hersteltijd]": "[restore time]", "[termijn]": "[timeframe]",
          "[datum]": "[date]", "[herstelpunt]": "[restore point]"}


def sjabloon_doel(stand, sj, stadium):
    """De onderdelen als «onderdelen» leeg is: nooit meer dan het sjabloon zelf noemt, en weigeren zodra niet
    vaststaat wat de bediener bedoelt. Zo gaat een open storing nooit ongemerkt op groen of op oranje."""
    eigen, st = lees_onderdelen(sj["onderdelen"]), staten(stand["berichten"])
    nu_open = [i for i in IDS if st[i] != "ok"]
    staat_open = ", ".join("%s: %s" % (i, st[i]) for i in nu_open)
    if stadium == "eerste" or not nu_open:
        aankondiging = sj["titel"] == "Gepland onderhoud" and stadium == "eerste"
        if sj["soort"] == "onderhoud" and not aankondiging and any(st[i] == "storing" for i in eigen):
            raise Fout("Er staat een storing open (%s); dit sjabloon zou die als onderhoud tonen. Vul «onderdelen» in."
                       % staat_open)
        return eigen
    doel = [i for i in nu_open if st[i] == sj["soort"] and (not eigen or i in eigen)]
    if not doel:
        raise Fout("Bij dit sjabloon staat niets open. Open staat: %s. Kies het passende sjabloon of vul «onderdelen» in."
                   % staat_open)
    # een sjabloon zonder vaste onderdelen (of over alles) wijst alleen iets aan als er precies één storing openstaat
    if (not eigen or sj["onderdelen"] == "*") and (
            doel != nu_open or sum(bool(g & set(doel)) for g, _ in openstaand(stand["berichten"])) > 1):
        raise Fout("Er staat meer dan één ding open (%s): niet te zien wat je bedoelt. Vul «onderdelen» in (* = alles)."
                   % staat_open)
    return doel


def uit_sjabloon(stand, v, stadium):
    sj = next((s for s in lees(os.path.join(HIER, "sjablonen.json")) if s["titel"] == v["sjabloon"]), None)
    if not sj:
        raise Fout("Kies een sjabloon.")
    t0, st = nu(), staten(stand["berichten"])
    genoemd = lees_onderdelen(v["onderdelen"])
    onderdelen = genoemd or sjabloon_doel(stand, sj, stadium)
    if not onderdelen:
        raise Fout("Dit sjabloon hoort niet bij één vast onderdeel: vul «onderdelen» in.")
    soort = "hersteld" if stadium == "hersteld" else sj["soort"]
    if sj["titel"] == "Gepland onderhoud" and stadium == "eerste":
        soort = "aankondiging"                       # vooraf gemeld: de onderdelen werken nog gewoon
    # Een update die noemt wat nog niet werkt, zegt over de rest van díé storing dat het weer werkt. Alleen als de
    # bediener de onderdelen zelf invulde en de sjabloonzin ook opsomt wat werkt; een andere storing blijft staan.
    weer_ok = []
    if stadium == "update" and genoemd and "[werkt]" in sj["stadia"]["update"]["nl"]:
        zelfde = set().union(*[g for g, _ in openstaand(stand["berichten"]) if g & set(onderdelen)])
        weer_ok = [i for i in IDS if i in zelfde and i not in onderdelen]
    volgende, delen = None, re.split(r"\s+/\s+", controleer_tekst(v["aanvulling"]), maxsplit=1)

    def namen(ok, k):
        return ", ".join(o[k] for o in ONDERDELEN
                         if (o[0] not in onderdelen and (st[o[0]] == "ok" or o[0] in weer_ok)) == ok)

    nl, en = sj["stadia"][stadium]["nl"], sj["stadia"][stadium]["en"]
    for veld in re.findall(r"\[[^\]]+\]", nl):
        if veld == "[volgende update]":
            volgende = lees_tijd(v["volgende"] or "+60", True, t0, "volgende")
            w_nl = w_en = volgende.strftime("%H:%M")
        elif veld in ("[tijd]", "[hersteltijd]"):
            naam = "begin" if veld == "[tijd]" else "hersteltijd"
            vooruit = sj["soort"] == "onderhoud" and stadium != "hersteld"
            if vooruit and not v[naam]:
                raise Fout("Vul «%s» in." % naam)
            w_nl = w_en = lees_tijd(v[naam] or t0.strftime("%H:%M"), vooruit, t0, naam).strftime("%H:%M")
        elif veld in ("[werkt]", "[werkt niet]"):
            w_nl = namen(veld == "[werkt]", 1) or "niets"
            w_en = namen(veld == "[werkt]", 2) or "nothing"
        else:                                        # [termijn], [datum], [herstelpunt]
            if not delen[0]:
                raise Fout("Dit sjabloon heeft «aanvulling» nodig: %s, als «Nederlands / Engels»." % veld[1:-1])
            w_nl, w_en = delen[0], delen[-1]
        # de ingevulde waarde zelf mag geen veld meer bevatten; controleer_tekst weigert dan
        nl, en = nl.replace(veld, w_nl), en.replace(ENGELS[veld], w_en)
    if volgende is None and soort in ("storing", "onderhoud"):
        volgende = lees_tijd(v["volgende"] or "+120", True, t0, "volgende")
    plaats(stand, soort, onderdelen, nl, en, volgende, weer_ok, namen=False)


def formulier(stand, v):
    """Wijzigt `stand` volgens het ingevulde formulier; Fout = niets gewijzigd (de aanroeper schrijft dan niet)."""
    wat = v["wat"]
    if wat not in WAT or v["doen"] not in DOEN:
        raise Fout("Onbekende keuze in het formulier.")
    if (wat in STADIA or wat in EIGEN) and not verboden_namen():
        raise Fout("Het secret VERBODEN ontbreekt: namen worden dan niet tegengehouden. Niets geplaatst.")
    if wat in STADIA:
        if v["nl"] or v["en"]:
            raise Fout("Een sjabloon heeft zijn eigen tekst. Maak «nl» en «en» leeg, of kies «Eigen tekst».")
        uit_sjabloon(stand, v, STADIA[wat])
    elif wat in EIGEN:
        soort, t0 = EIGEN[wat], nu()
        volgende = lees_tijd(v["volgende"] or "+60", True, t0, "volgende") if soort != "aankondiging" else None
        plaats(stand, soort, [] if soort == "aankondiging" else lees_onderdelen(v["onderdelen"]), v["nl"], v["en"], volgende)
    elif wat == "Alles hersteld melden":
        s, t = staten(stand["berichten"]), nu().strftime("%H:%M")
        doel = [i for i in IDS if s[i] != "ok"]
        if not doel:
            raise Fout("Er staat niets open om als hersteld te melden.")
        plaats(stand, "hersteld", doel, "Opgelost sinds %s." % t, "Resolved since %s." % t)
    elif wat == "Eén bericht weghalen":
        haal_weg(stand, v["aanvulling"])
    elif wat == "Alles weghalen":
        # ook de vorige standen: dit is de knop voor «er staat iets op dat er niet hoort», dus niet terug te draaien
        stand["berichten"], stand["vorige"] = [], []
    elif wat == "Laatste wijziging terugdraaien":
        if not stand["vorige"]:
            raise Fout("Er is niets om terug te draaien.")
        stand["berichten"] = stand["vorige"].pop()
    if wat != "Alleen verversen":
        stand["bijgewerkt"] = nu().isoformat()


def moment(iso):
    """Datum en tijd, met «vandaag»/«morgen»: «14:30» getypt om 14:31 is morgen, en dat moet je zien."""
    t = dt.datetime.fromisoformat(iso).astimezone(TZ)
    dag = {0: "vandaag", 1: "morgen", -1: "gisteren"}.get((t.date() - nu().date()).days)
    return t.strftime("%d-%m %H:%M") + (" (%s)" % dag if dag else "")


def samenvatting(stand):
    """Voor het openbare logboek: standen, aantallen en tijden, geen berichttekst."""
    s, v = staten(stand["berichten"]), verwacht(stand["berichten"])
    open_ = ["%s: %s" % (n, s[i]) for i, n, _ in ONDERDELEN if s[i] != "ok"]
    uit = ["Onderdelen: %s" % ("; ".join(open_) if open_ else "geen storingen gemeld"),
           "Berichten op de pagina: %d" % len(stand["berichten"])]
    if stand["berichten"]:
        b = stand["berichten"][0]
        uit.append("Bovenste bericht: %s, %s, Nederlands %d tekens, Engels %d tekens"
                   % (b["soort"], moment(b["tijd"]), len(b["nl"]), len(b["en"])))
    if v:
        uit.append("Volgende update beloofd: %s. Daarna toont de pagina zich als verouderd." % moment(v))
    return "\n".join(uit)


# ---- meten en bouwen -------------------------------------------------------

def antwoordt(url, bevat):
    for poging in range(POGINGEN):
        if poging:
            time.sleep(PAUZE)
        try:
            r = urllib.request.Request(url, headers={"User-Agent": "statuspagina", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(r, timeout=WACHT) as a:
                if a.status == 200 and bevat in a.read(500000).decode("utf-8", "replace"):
                    return True
        except Exception:                            # elke fout is «geen antwoord»; details horen niet in het logboek
            pass
    return False


def meet():
    goed = all(antwoordt(a["url"], a["bevat"]) for a in lees(os.path.join(HIER, "controle.json"))["adressen"])
    return {"tijd": nu().isoformat(), "uitslag": "ok" if goed else "geen"}


def pagina(stand, meting):
    s = staten(stand["berichten"])
    controle = lees(os.path.join(HIER, "controle.json"))
    vers_min, gemeten = controle["vers_min"], controle["gemeten"]
    d = {"bijgewerkt": stand["bijgewerkt"], "verwacht": verwacht(stand["berichten"]),
         "controle": {"tijd": meting["tijd"], "uitslag": meting["uitslag"], "vers_min": vers_min},
         "onderdelen": [{"id": i, "nl": n, "en": e, "staat": s[i], "gemeten": i in gemeten} for i, n, e in ONDERDELEN],
         "berichten": [{"tijd": b["tijd"], "nl": b["nl"], "en": b["en"]} for b in stand["berichten"]]}
    blok = json.dumps(d, ensure_ascii=False).replace("<", "\\u003c")

    def kort(iso, plus=0):
        return (dt.datetime.fromisoformat(iso).astimezone(TZ) + dt.timedelta(minutes=plus)).strftime("%d-%m-%Y %H:%M")
    # zonder JavaScript kan de pagina haar leeftijd niet uitrekenen: dan staat erbij tot wanneer de stand geldt
    staat = "storing" if "storing" in s.values() else "onderhoud" if "onderhoud" in s.values() else \
        "ok" if meting["uitslag"] == "ok" else "geen"
    plat = []
    for taal, koppen, standregel, geldig, belofte in (
            ("nl", {"ok": "Geen storingen gemeld", "storing": "Er is een storing", "onderhoud": "Er loopt onderhoud",
                    "geen": "Onze automatische controle krijgt geen antwoord van Audirium"},
             "(stand van %s, Nederlandse tijd)", "Geldig tot %s. Is dat voorbij, dan is de stand onbekend.",
             "Volgende update uiterlijk %s. Is dat voorbij, dan is deze informatie mogelijk verouderd."),
            ("en", {"ok": "No disruptions reported", "storing": "There is a disruption",
                    "onderhoud": "Maintenance in progress",
                    "geen": "Our automatic check gets no response from Audirium"},
             "(as of %s, Dutch time)", "Valid until %s. After that time the status is unknown.",
             "Next update by %s. After that time this information may be out of date.")):
        plat.append('<p lang="%s"><strong>%s</strong> %s</p>' % (taal, koppen[staat], standregel % kort(meting["tijd"])))
        plat.append('<p lang="%s">%s</p>' % (taal, geldig % kort(meting["tijd"], vers_min)))
        if d["verwacht"]:
            plat.append('<p lang="%s">%s</p>' % (taal, belofte % kort(d["verwacht"])))
        plat += ['<p lang="%s">%s — %s</p>' % (taal if b[taal] else "nl", kort(b["tijd"]), html.escape(b[taal] or b["nl"]))
                 for b in stand["berichten"]]
    with open(os.path.join(HIER, "pagina.html"), encoding="utf-8") as f:
        sjabloon = f.read()
    delen = {"__NOSCRIPT__": "".join(plat), "__STAND__": blok}
    return re.sub("__NOSCRIPT__|__STAND__", lambda m: delen[m.group(0)], sjabloon)


def main(argv):
    if len(argv) == 3 and argv[0] == "formulier":
        stand = lees(argv[1])
        inv = lees(argv[2]).get("inputs") or {}
        v = {k: str(inv.get(k) or "").strip() for k in
             ("doen", "wat", "sjabloon", "onderdelen", "begin", "volgende", "hersteltijd", "nl", "en", "aanvulling")}
        voor = staten(stand["berichten"])
        try:
            formulier(stand, v)
        except Fout as e:
            print("GEWEIGERD. %s" % e)
            return 2
        print("VOORBEELD, er is niets geplaatst. Zo zou het worden:" if v["doen"] == DOEN[0] else "Verwerkt:")
        print(samenvatting(stand))
        na = staten(stand["berichten"])
        weer = [n for i, n, _ in ONDERDELEN if voor[i] != "ok" and na[i] == "ok"]
        if weer:
            print("Niet meer als storing of onderhoud getoond: %s" % "; ".join(weer))
        stond = [n for i, n, _ in ONDERDELEN if voor[i] == "storing"]
        if stond and v["onderdelen"] == "*" and (v["wat"] in STADIA or EIGEN.get(v["wat"]) in ("storing", "onderhoud")):
            print("LET OP: «*» geldt voor alle onderdelen, ook voor wat al als storing openstond: %s. Hoort dat niet "
                  "allemaal bij dit bericht, noem dan bij «onderdelen» alleen wat je bedoelt." % "; ".join(stond))
        if v["doen"] == DOEN[0]:
            return 3
        schrijf(argv[1], json.dumps(stand, ensure_ascii=False, indent=1))
        return 0
    if len(argv) == 2 and argv[0] == "meet":
        m = meet()
        schrijf(argv[1], json.dumps(m))
        print("Controle: %s" % m["uitslag"])
        return 0
    if len(argv) == 4 and argv[0] == "bouw":
        schrijf(argv[3], pagina(lees(argv[1]), lees(argv[2])))
        return 0
    if len(argv) == 2 and argv[0] == "begin":        # lege stand, alleen bij het inrichten
        schrijf(argv[1], json.dumps(lege_stand(), ensure_ascii=False, indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
