#!/usr/bin/env python3
"""Reporte diario "Tratos de Mayor interés" (TDS, CIAAE, ESEC Pregrados 2026, FABIQ).

Uso:  python3 reportes/tratos_mayor_interes.py --out DIR [--now 2026-12-04T07:40]
Requiere la variable de entorno ACTIVECAMPAIGN_API_KEY.
Genera en DIR: correo.html (cuerpo del correo), un PDF por facultad (adjuntos), reporte_completo.html, reporte.txt (versión texto) y datos.json.
Solo lee datos de ActiveCampaign; no modifica nada.
"""
import argparse, collections, concurrent.futures as cf, datetime as dt, html, json, os, re, statistics, sys, time, urllib.parse, urllib.request

API_KEY = os.environ.get("ACTIVECAMPAIGN_API_KEY", "")
BASE = "https://galileo96250.api-us1.com"  # host de la API (la variable ACTIVECAMPAIGN_API_URL apunta a la app web)
B3 = BASE + "/api/3"
APP = "https://galileo96250.activehosted.com/app"
TZ = dt.timezone(dt.timedelta(hours=-6))  # Guatemala
AUTO = {"0", "1", "76", "106", "107", "196"}  # automatizaciones, integración, agente IA

PROGRAMS = {
    "TDS": dict(name="TDS · IVN Dr. Miguel Morales", codes=["TDS"], groups={"225", "260"}),
    "ESEC": dict(name="ESEC Pregrados 2026", codes=["DBD", "TF", "DVS", "LICOMU", "LIE", "DDPW", "LMF", "DRC"], groups={"225", "270"}),
    "FABIQ": dict(name="FABIQ", codes=["INQ", "LAN", "LQF", "LAC", "MAH", "MBM", "MNDH", "MPCS", "TEHSB", "MEF", "MF"], groups={"225", "251", "252", "253", "254", "255", "256"}),
}
CIAAE_TAG = "4398"
SIGNAL = re.compile(r"link de inscrip|enlace de inscrip|me quiero inscribir|quiero inscribirme|ya (me )?inscrib|ya pagu|ya pag[oó]|listo para inscribirse|pasos (para|de) inscrip|c[oó]mo me inscribo", re.I)


def _get(url, tries=6):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"Api-Token": API_KEY})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:
            time.sleep(min(30, 2 * (i + 1)))
    raise RuntimeError("No se pudo leer de ActiveCampaign: " + url.split("?")[0].replace(API_KEY, "***"))


def g3(path):
    return _get(B3 + path)


def v1(action, **params):
    q = urllib.parse.urlencode(dict(api_key=API_KEY, api_action=action, api_output="json", **params))
    return _get(BASE + "/admin/api.php?" + q)


def pmap(fn, items, workers=6):
    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


def p(s):
    return dt.datetime.fromisoformat(s)


def clean(t):
    t = re.sub(r"<br\s*/?>", "\n", t or "")
    return html.unescape(re.sub(r"<[^>]+>", " ", t))


def one(t):
    return re.sub(r"\s+", " ", clean(t)).strip()


def field(t, k):
    m = re.search(k + r":\s*(.*?)(?:\n\s*(?:Carrera|Estado|Calificación|Resumen|Lo que dijo|Dudas sin resolver|Qué hacer|Plantilla|Mensaje enviado|Key Signals|Profile Fit|Rationale):|$)", t, re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


# ---------------------------------------------------------------- datos
def search_deals(code, since):
    out, off = [], 0
    while True:
        r = g3(f"/deals?filters[search]={urllib.parse.quote(code)}&filters[created_after]={since:%Y-%m-%d}&orders[id]=ASC&limit=100&offset={off}")
        for d in r["deals"]:
            suf = (d.get("title") or "").split("|")[-1].strip().upper()
            if suf == code:
                out.append(d)
        off += 100
        if off >= int(r["meta"]["total"]):
            return out


def get_users():
    out, off = {}, 0
    while True:
        r = g3(f"/users?limit=100&offset={off}")
        for u in r["users"]:
            nm = ((u.get("firstName") or "") + " " + (u.get("lastName") or "")).replace("  ", " ").strip()
            out[u["id"]] = "Asesor IVN" if "Von Neumann" in nm else nm
        off += 100
        if not r["users"] or off >= int(r.get("meta", {}).get("total", 0) or 0):
            return out


def deal_detail(d):
    notes = g3(f"/deals/{d['id']}/notes?limit=100").get("notes", [])
    acts = g3(f"/deals/{d['id']}/dealActivities?limit=100").get("dealActivities", [])
    return notes, acts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--now")
    ap.add_argument("--send", action="store_true", help="enviar el correo con Resend al terminar")
    ap.add_argument("--subject", default="Tratos de Mayor interés")
    a = ap.parse_args()
    if not API_KEY:
        sys.exit("Falta ACTIVECAMPAIGN_API_KEY")
    os.makedirs(a.out, exist_ok=True)
    now = dt.datetime.fromisoformat(a.now).replace(tzinfo=TZ) if a.now else dt.datetime.now(TZ)
    back = 3 if now.weekday() == 0 else 1  # lunes cubre viernes-domingo
    start = now - dt.timedelta(days=back)
    hist_from = (now - dt.timedelta(days=36)).date()
    recent_from = now - dt.timedelta(days=14)

    users = get_users()
    groups, stages = {}, {}

    def gname(gid):
        if gid and gid not in groups:
            try:
                groups[gid] = g3(f"/dealGroups/{gid}")["dealGroup"]["title"]
            except Exception:
                groups[gid] = gid
        return groups.get(gid, "")

    def sname(sid):
        if sid and sid not in stages:
            try:
                stages[sid] = g3(f"/dealStages/{sid}")["dealStage"]["title"]
            except Exception:
                stages[sid] = sid
        return stages.get(sid, "")

    contacts = {}

    def contact(cid):
        if cid and cid not in contacts:
            try:
                c = g3(f"/contacts/{cid}")["contact"]
                contacts[cid] = dict(name=((c.get("firstName") or "") + " " + (c.get("lastName") or "")).strip(), email=c.get("email") or "", phone=c.get("phone") or "")
            except Exception:
                contacts[cid] = dict(name="", email="", phone="")
        return contacts.get(cid, dict(name="", email="", phone=""))

    report = {"now": now.isoformat(), "start": start.isoformat(), "programs": {}}

    for key, P in PROGRAMS.items():
        deals = {}
        for code in P["codes"]:
            for d in search_deals(code, hist_from):
                if d.get("group") in P["groups"]:
                    deals[d["id"]] = d
        deals = list(deals.values())
        daily = collections.Counter(p(d["cdate"]).astimezone(TZ).date().isoformat() for d in deals)
        recent = [d for d in deals if p(d["cdate"]) >= recent_from]
        det = pmap(deal_detail, recent)
        items = []
        for d, (notes, acts) in zip(recent, det):
            notes = sorted(notes, key=lambda n: n["cdate"])
            acts = sorted(acts, key=lambda x: x["cdate"])
            ev = [n for n in notes if n["note"].startswith("Evaluación de Lead")]
            ag = [n for n in notes if n["note"].startswith("Agente seguimiento") and "Resumen:" in n["note"]]
            evs = max([int(m.group(1)) for n in ev for m in [re.search(r"Score: (\d+)", n["note"])] if m] or [0])
            agc = [int(m.group(1)) for n in ag for m in [re.search(r"Calificación: (\d+) de 10", n["note"])] if m]
            agt = clean(ag[-1]["note"]) if ag else ""
            evt = clean(ev[-1]["note"]) if ev else ""
            estado = field(agt, "Estado")
            ctx = field(agt, "Resumen") or field(evt, "Rationale")
            dijo = field(agt, "Lo que dijo")
            qh = field(agt, "Qué hacer")
            intent = max(evs, agc[-1] if agc else 0)
            hi_dates = [p(n["cdate"]) for n in ev for m in [re.search(r"Score: (\d+)", n["note"])] if m and int(m.group(1)) >= 7]
            hi_dates += [p(n["cdate"]) for n in ag for m in [re.search(r"Calificación: (\d+) de 10", n["note"])] if m and int(m.group(1)) >= 7]
            became = bool(hi_dates) and min(hi_dates) >= start  # alcanzó mayor interés dentro del período
            sig = bool(SIGNAL.search(" ".join([estado, ctx, dijo])))
            hum = [x for x in acts if str(x["userid"]) not in AUTO and x["dataType"] in ("note", "task", "email", "connection_email", "d_stageid")]
            last_h = max((p(x["cdate"]) for x in hum), default=None)
            events = []
            for x in acts:
                if p(x["cdate"]) < start or p(d["cdate"]) >= start:
                    continue
                who = "Automatización" if str(x["userid"]) in AUTO else users.get(str(x["userid"]), str(x["userid"]))
                if x["dataType"] == "d_stageid":
                    events.append(f"{who} → {sname(x['dataAction'])}")
                elif x["dataType"] == "d_groupid":
                    events.append(f"pasó al embudo {gname(x['dataAction'])}")
                elif x["dataType"] == "status":
                    events.append("Ganado/inscrito" if x["dataAction"] == "1" else "Marcado perdido" if x["dataAction"] == "2" else "Reabierto")
            for n in notes:
                if p(n["cdate"]) >= start and p(d["cdate"]) < start:
                    if n["note"].startswith("Agente seguimiento") and "Resumen:" in n["note"]:
                        events.append(f"Agente IA: {field(clean(n['note']), 'Estado') or 'conversación'} ({field(clean(n['note']), 'Calificación')})")
                    elif n["note"].startswith("Evaluación de Lead"):
                        events.append("Nueva evaluación de IA")
                    elif str(n["userid"]) not in AUTO and not n["note"].startswith("[Chatbot]"):
                        events.append(f"Nota de {users.get(str(n['userid']), n['userid'])}: {one(n['note'])[:120]}")
            items.append(dict(id=d["id"], title=d["title"], code=d["title"].split("|")[-1].strip().upper(), contact=d.get("contact"),
                              group=gname(d.get("group")), stage=sname(d.get("stage")), status=d.get("status"), cdate=d["cdate"],
                              new=p(d["cdate"]) >= start, intent=intent, signal=sig, estado=estado, ctx=ctx, dijo=dijo, qh=qh,
                              human=bool(hum), last_h=last_h.isoformat() if last_h else "", events=events, became=became))
        hi = [i for i in items if (i["intent"] >= 7 or i["signal"]) and i["status"] != "2"]
        # "Nuevos de mayor interés": llegaron en el período o la IA los calificó 7+ por primera vez en el período
        # (la evaluación suele llegar 1-6 días después del lead, tras la conversación por WhatsApp).
        new_hi = sorted([i for i in hi if i["new"] or i["became"]], key=lambda i: (-i["intent"], i["cdate"]))
        chg = sorted([i for i in hi if not (i["new"] or i["became"]) and i["events"]], key=lambda i: -i["intent"])
        alerts = sorted([i for i in hi if not i["human"] and i["status"] == "0" and (now - p(i["cdate"])) > dt.timedelta(hours=48)
                         and not any(w in i["stage"] for w in ("Inscrito", "Perdido", "Cerrado", "Inactivo", "NO APLICA"))], key=lambda i: (-i["intent"], i["cdate"]))
        for i in new_hi[:30] + chg[:30] + alerts[:15]:
            i.update(contact(i["contact"]))
        report["programs"][key] = dict(name=P["name"], daily=daily, new_total=sum(1 for i in items if i["new"]), new_hi=new_hi, chg=chg, alerts=alerts,
                                       in_lq=sum(1 for i in items if i["new"] and i["group"] == "Lead Qualification Pipeline"))

    # --- CIAAE (contactos de Meta, sin tratos)
    cts, off = [], 0
    while True:
        r = g3(f"/contacts?tagid={CIAAE_TAG}&orders[cdate]=DESC&limit=100&offset={off}")
        batch = r["contacts"]
        cts += batch
        off += 100
        if not batch or off >= int(r["meta"]["total"]) or p(batch[-1]["cdate"]).date() < hist_from:
            break
    daily = collections.Counter(p(c["cdate"]).astimezone(TZ).date().isoformat() for c in cts if p(c["cdate"]).date() >= hist_from)
    rec = [c for c in cts if p(c["cdate"]) >= recent_from]

    def cview(c):
        try:
            return v1("contact_view", id=c["id"])
        except Exception:
            return {}
    views = pmap(cview, rec, 4)
    citems = []
    for c, v in zip(rec, views):
        acts = v.get("actions") or []
        t0 = c["cdate"][:19].replace("T", " ")
        A = [x for x in acts if (x.get("tstamp") or "") >= t0]
        cl = lambda k: [x for x in A if x.get("type") == "click" and k in (x.get("text") or "").lower()]
        wa, bit = cl("whatsapp"), cl("bit.ly")
        web = [x for x in A if x.get("type") == "click" and "galileo.edu" in (x.get("text") or "").lower()]
        form = [x for x in A if x.get("type") == "tracking" and "gracias-certificacion" in (x.get("text") or "")]
        pg = [x for x in A if x.get("type") == "tracking" and "certificacion-inteligencia" in (x.get("text") or "") and "gracias" not in (x.get("text") or "")]
        op = {x.get("text") for x in A if x.get("type") == "open"}
        fl = v.get("fields") or {}
        fv = {f.get("title"): f.get("val") for f in (fl.values() if isinstance(fl, dict) else fl) if isinstance(f, dict)}
        nodisp = "No tengo" in (fv.get("Disponibilidad de horario / Modalidad") or "")
        sc = max(0, min(10, 4 * bool(form) + 4 * bool(wa) + 3 * bool(bit) + 2 * bool(web) + 2 * bool(pg) + (1 if len(pg) >= 3 else 0) + (1 if op else 0) + (1 if len(op) >= 2 else 0) - (3 if nodisp else 0)))
        why = [w for w, ok in [("llenó el formulario web", form), ("clic en WhatsApp", wa), ("clic en enlace de información", bit), ("clic al sitio", web), (f"visitó la página ({len(pg)})", pg), (f"abrió {len(op)} correo(s)", op)] if ok]
        since = start.strftime("%Y-%m-%d %H:%M:%S")
        newact = [x for x in A if (x.get("tstamp") or "") >= since and x.get("type") in ("click", "tracking")]
        citems.append(dict(id=c["id"], name=((c.get("firstName") or "") + " " + (c.get("lastName") or "")).strip(), email=c.get("email", ""), phone=c.get("phone", ""),
                           cdate=c["cdate"], new=p(c["cdate"]) >= start, intent=sc, why=why, nodisp=nodisp, events=[one(x.get("text", ""))[:100] for x in newact][:3],
                           docente=fv.get("¿Se dedica a la docencia?", "")))
    hi = [i for i in citems if i["intent"] >= 7 or any("WhatsApp" in w or "formulario" in w for w in i["why"])]
    report["programs"]["CIAAE"] = dict(name="CIAAE · IVN Certificación en IA Aplicada a la Educación", daily=daily, new_total=sum(1 for i in citems if i["new"]),
                                       new_hi=sorted([i for i in hi if i["new"]], key=lambda i: -i["intent"]),
                                       chg=sorted([i for i in hi if not i["new"] and i["events"]], key=lambda i: -i["intent"]), alerts=[], in_lq=0, ciaae=True)

    # --- estadística y anomalías
    stats = {}
    for key, P in report["programs"].items():
        d = P["daily"]
        days = [(now.date() - dt.timedelta(days=k)) for k in range(1, back + 1)][::-1]  # días completos cubiertos
        hist = [d.get((now.date() - dt.timedelta(days=k)).isoformat(), 0) for k in range(back + 1, back + 29)]
        mu = statistics.mean(hist) if hist else 0
        sd = statistics.pstdev(hist) if hist else 0
        last7 = [d.get((now.date() - dt.timedelta(days=k)).isoformat(), 0) for k in range(back + 1, back + 8)]
        m7 = statistics.mean(last7) if last7 else 0
        rows = []
        for day in days:
            n = d.get(day.isoformat(), 0)
            same = [d.get((day - dt.timedelta(weeks=w)).isoformat(), 0) for w in range(1, 5)]
            flag = ""
            if mu >= 3 and n == 0:
                flag = "ALERTA: cero entradas (¿falla de integración o pauta detenida?)"
            elif sd and n > mu + 2 * sd and n >= 1.5 * max(m7, 1):
                flag = "Pico inusual (muy por encima de lo normal)"
            elif mu >= 5 and sd and n < mu - 2 * sd:
                flag = "Caída inusual (muy por debajo de lo normal)"
            elif m7 >= 5 and n >= 1.8 * m7:
                flag = "Subida fuerte vs. la última semana"
            elif m7 >= 5 and n <= 0.5 * m7:
                flag = "Bajada fuerte vs. la última semana"
            rows.append(dict(day=day.isoformat(), n=n, mean28=round(mu, 1), mean7=round(m7, 1), same_wd=round(statistics.mean(same), 1), flag=flag))
        spark = [(now.date() - dt.timedelta(days=k)).isoformat() for k in range(14, 0, -1)]
        stats[key] = dict(rows=rows, today=d.get(now.date().isoformat(), 0), last14=[(x[5:], d.get(x, 0)) for x in spark])
    report["stats"] = stats
    json.dump(report, open(os.path.join(a.out, "datos.json"), "w"), ensure_ascii=False, default=str)
    # Gmail recorta correos de más de ~102 KB: si el reporte es largo, se muestran menos filas por sección.
    for caps in ((25, 15, 10), (15, 10, 8), (10, 6, 5), (6, 4, 3)):
        body = render(report, now, start, back, caps)
        if len(body.encode()) < 95000:
            break
    open(os.path.join(a.out, "reporte_completo.html"), "w").write(body)
    # Un PDF por facultad con todas las filas, y un cuerpo de correo corto con estilos en línea.
    pdfs = []
    for fac, title, keys in FACULTIES:
        hp = os.path.join(a.out, f"{fac}.html")
        open(hp, "w").write(render(report, now, start, back, (999, 999, 999), keys=keys, title=title, pdf=True))
        pdfs.append(html_to_pdf(hp, os.path.join(a.out, f"Tratos_mayor_interes_{fac}_{now:%Y-%m-%d}.pdf")))
    open(os.path.join(a.out, "correo.html"), "w").write(render_body_full(report, now, start, back, [os.path.basename(x) for x in pdfs]))
    open(os.path.join(a.out, "reporte.txt"), "w").write(render_txt(report, now, start))
    print("OK", {k: (v["new_total"], len(v["new_hi"]), len(v["chg"]), len(v["alerts"])) for k, v in report["programs"].items()})
    if a.send:
        import enviar_resend
        mid = enviar_resend.send(a.subject, open(os.path.join(a.out, "correo.html")).read(), open(os.path.join(a.out, "reporte.txt")).read(),
                                 pdfs, idempotency_key=f"tmi-{now:%Y-%m-%d}-{a.subject}")
        print("ENVIADO", mid)


# ---------------------------------------------------------------- formato
MES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
DIA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def fdate(x):
    d = x if isinstance(x, (dt.date, dt.datetime)) else dt.date.fromisoformat(str(x)[:10])
    return f"{DIA[d.weekday()]} {d.day} {MES[d.month - 1]}"


def e(s):
    return html.escape(str(s or ""))


def wa(phone):
    n = re.sub(r"\D", "", phone or "")
    if len(n) == 8:
        n = "502" + n
    return f'<a href="https://wa.me/{n}">{e(phone)}</a>' if n else "—"


TH = ""
TD = ""
CSS = ("<style>table{border-collapse:collapse;width:100%}th{background:#1F4E78;color:#fff;text-align:left;font-size:12px;padding:4px}"
       "td{font-size:12px;border-bottom:1px solid #ddd;padding:4px;vertical-align:top}h3{color:#1F4E78}</style>")


CSS_PDF = ("<style>@page{size:A4 landscape;margin:10mm}body{margin:0}table{border-collapse:collapse;width:100%}"
           "thead{display:table-header-group}tr{page-break-inside:avoid}th{background:#1F4E78;color:#fff;text-align:left;font-size:10px;padding:3px;"
           "-webkit-print-color-adjust:exact;print-color-adjust:exact}td{font-size:10px;border-bottom:1px solid #ddd;padding:3px;vertical-align:top}"
           "h2{font-size:18px}h3{color:#1F4E78;font-size:14px}p{font-size:11px}a{color:#1F4E78}"
           "div{-webkit-print-color-adjust:exact;print-color-adjust:exact}</style>")
ALL_KEYS = ("TDS", "CIAAE", "ESEC", "FABIQ")
FACULTIES = (("IVN", "IVN · TDS y CIAAE", ("TDS", "CIAAE")), ("ESEC", "ESEC Pregrados 2026", ("ESEC",)), ("FABIQ", "FABIQ", ("FABIQ",)))


def table(head, rows):
    h = "".join(f"<th>{x}</th>" for x in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table><br>"


def html_to_pdf(html_path, pdf_path):
    """Convierte HTML a PDF con el Chromium del entorno."""
    import shutil, subprocess
    for b in (os.environ.get("CHROME_BIN"), "/opt/pw-browsers/chromium", shutil.which("chromium"), shutil.which("google-chrome"), shutil.which("chromium-browser")):
        if b and os.path.exists(b):
            subprocess.run([b, "--headless", "--no-sandbox", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}",
                            "file://" + os.path.abspath(html_path)], check=True, capture_output=True, timeout=180)
            if os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 1000:
                return pdf_path
    raise RuntimeError("No se encontró Chromium para generar el PDF")


TDI = 'style="font-family:Arial,sans-serif;font-size:13px;padding:6px 8px;border-bottom:1px solid #dddddd"'
THI = 'style="font-family:Arial,sans-serif;font-size:13px;padding:6px 8px;background-color:#1F4E78;color:#ffffff;text-align:left"'


def inline_css(h):
    """Pasa los estilos del bloque <style> a cada elemento: Gmail no aplica bien los bloques <style>."""
    h = h.replace(CSS, "")
    h = h.replace("<table>", '<table cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;width:100%">')
    h = h.replace("<th>", '<th style="font-family:Arial,sans-serif;font-size:12px;padding:4px 6px;background-color:#1F4E78;color:#ffffff;text-align:left">')
    h = h.replace("<td>", '<td style="font-family:Arial,sans-serif;font-size:12px;padding:4px 6px;border-bottom:1px solid #dddddd;vertical-align:top">')
    h = h.replace("<h3>", '<h3 style="color:#1F4E78">').replace('<h3 style="border-top', '<h3 style="color:#1F4E78;border-top')
    h = h.replace("<thead>", "").replace("</thead>", "").replace("<tbody>", "").replace("</tbody>", "")
    return h


def render_body_full(R, now, start, back, pdf_names):
    """Cuerpo completo (como antes: anomalías y las secciones de cada programa, 5 filas por sección) con estilos en línea."""
    for caps in ((5, 5, 5), (4, 3, 3), (3, 2, 2)):  # Gmail recorta correos de más de ~102 KB
        h = render(R, now, start, back, caps, short=True)
        if len(inline_css(h).encode()) < 90000:
            break
    h = h.replace("El detalle completo (todas las filas y últimos 14 días) está en el archivo adjunto reporte_completo.html.",
                  "El detalle completo (todas las filas y últimos 14 días) va en los PDF adjuntos, uno por facultad: " + ", ".join(e(x) for x in pdf_names) + ".")
    h = h.replace("(ver adjunto)", "(ver PDF adjunto)")
    return inline_css(h)


def render_body(R, now, start, pdf_names):
    """Cuerpo del correo con estilos en línea (Gmail ignora los bloques <style>)."""
    o = ['<div style="font-family:Arial,sans-serif;color:#222222;font-size:14px">',
         '<p style="font-size:20px;font-weight:bold;color:#1F4E78;margin:0">Tratos de Mayor interés</p>',
         f'<p style="color:#555555;margin:2px 0 12px">{fdate(now)} {now.year} · cubre desde {fdate(start)} {start:%H:%M}</p>']
    al = []
    for k in ALL_KEYS:
        for r in R["stats"][k]["rows"]:
            if r["flag"]:
                al.append(f"{R['programs'][k]['name'].split(' ·')[0]} ({fdate(r['day'])}): {r['flag']} — {r['n']} vs. promedio 7 días {r['mean7']}")
    if al:
        o.append('<table cellpadding="0" cellspacing="0" width="100%"><tr><td style="background-color:#FFF2CC;border-left:4px solid #BF8F00;padding:8px 10px;font-family:Arial,sans-serif;font-size:13px">'
                 "<b>Atención:</b><br>" + "<br>".join(e(x) for x in al) + "</td></tr></table><br>")
    h = ["Programa", "Entraron (día anterior)", "Prom. 7 días", "Comportamiento", "Mayor interés", "Cambios", "Alertas +48 h"]
    rows = []
    for k in ALL_KEYS:
        P, S = R["programs"][k], R["stats"][k]
        last = S["rows"][-1] if S["rows"] else {"n": 0, "mean7": 0, "flag": ""}
        col = "#C00000" if last["flag"].startswith(("ALERTA", "Caída", "Bajada")) else "#006100" if last["flag"] else "#222222"
        rows.append([f"<b>{e(P['name'].split(' ·')[0])}</b>", f"<b>{last['n']}</b>", last["mean7"], f'<span style="color:{col}">{e(last["flag"]) or "Normal"}</span>',
                     len(P["new_hi"]), len(P["chg"]), "—" if P.get("ciaae") else (f'<span style="color:#C00000"><b>{len(P["alerts"])}</b></span>' if P["alerts"] else "0")])
    o.append('<table cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse"><tr>' + "".join(f"<th {THI}>{x}</th>" for x in h) + "</tr>"
             + "".join("<tr>" + "".join(f"<td {TDI}>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")
    tops = []
    for k in ALL_KEYS:
        for i in R["programs"][k]["new_hi"][:3]:
            nm = i.get("name") or (i.get("title") or "").split("|")[0]
            tops.append(f"<li><b>{e(R['programs'][k]['name'].split(' ·')[0])}</b> · {e(nm)} · intención {i['intent']} · {wa(i.get('phone'))}</li>")
    if tops:
        o.append('<p style="margin:14px 0 4px"><b>Primeros de mayor interés por programa:</b></p><ul style="margin-top:0">' + "".join(tops) + "</ul>")
    o.append('<p style="margin-top:14px">El detalle completo va en los PDF adjuntos, uno por facultad: <b>' + ", ".join(e(x) for x in pdf_names) + "</b>.</p>")
    o.append('<p style="font-size:11px;color:#777777">Reporte automático de solo lectura sobre ActiveCampaign.</p></div>')
    return "\n".join(o)


def deal_rows(lst, mode, ciaae=False, cap=25, short=False):
    rows = []
    for i in lst[:cap]:
        link = f'<a href="{APP}/{"contacts" if ciaae else "deals"}/{i["id"]}">#{i["id"]}</a>'
        name = e(i.get("name") or (i.get("title") or "").split("|")[0])
        if ciaae:
            ctx = "; ".join(i["why"]) + (" · <b>sin disponibilidad de horario</b>" if i.get("nodisp") else "")
            if mode == "chg":
                ctx = "Nuevo: " + e("; ".join(i["events"]))
            rows.append([link, name, wa(i.get("phone")), f"<b>{i['intent']}</b>", ctx])
            continue
        ctx = e(i["dijo"] and f'"{i["dijo"][:(250 if cap >= 999 else 120)]}"' or i["ctx"][:(90 if short else 300 if cap >= 999 else 150)])
        if mode == "chg":
            ctx = "<b>" + e(" · ".join(i["events"][-2:] if short else i["events"][:4])) + "</b>" + ("" if short else (f"<br>{ctx}" if ctx else ""))
        if mode == "new" and not i.get("new") and i.get("cdate"):
            ctx = f"<i>Calificado en este período (lead del {fdate(i['cdate'])}).</i> " + ctx
        if mode == "alert":
            ctx = f"Sin gestión de asesor desde que entró ({fdate(i['cdate'])})." + ("" if short else (f"<br>{ctx}" if ctx else ""))
        rows.append([link, name, wa(i.get("phone")), e(i["code"]), e(i["stage"] or i["group"]), f"<b>{i['intent'] or '—'}</b>" + (" ★" if i["signal"] else ""), ctx])
    more = f'<p style="font-size:12px;color:#666">… y {len(lst) - cap} más{" (ver adjunto)" if short else ""}.</p>' if len(lst) > cap else ""
    return rows, more


def render(R, now, start, back, caps=(25, 15, 10), short=False, keys=None, title="TDS, CIAAE, ESEC Pregrados 2026 y FABIQ", pdf=False):
    keys = keys or ALL_KEYS
    o = [CSS_PDF if pdf else CSS, f'<div style="font-family:Arial,sans-serif;color:#222{"" if pdf else ";max-width:1000px"}">',
         f'<h2 style="color:#1F4E78;margin-bottom:2px">Tratos de Mayor interés{" · " + e(title) if pdf else ""}</h2>',
         f'<p style="margin-top:0;color:#555">{fdate(now)} {now.year} · cubre desde {fdate(start)} {start:%H:%M}{"" if pdf else " · " + e(title)}</p>']
    # resumen estadístico
    o.append('<h3>1. Entradas del día y anomalías</h3>')
    rows, alerts = [], []
    for k in keys:
        P, S = R["programs"][k], R["stats"][k]
        for r in S["rows"]:
            col = "#C00000" if r["flag"].startswith(("ALERTA", "Caída", "Bajada")) else "#006100" if r["flag"] else "#222"
            rows.append([e(P["name"]), fdate(r["day"]), f"<b>{r['n']}</b>", r["mean7"], r["same_wd"], r["mean28"], f'<span style="color:{col}">{e(r["flag"]) or "Normal"}</span>'])
            if r["flag"]:
                alerts.append(f"{P['name']} ({fdate(r['day'])}): {r['flag']} — {r['n']} vs. promedio 7 días {r['mean7']}")
    o.append(table(["Programa", "Día", "Entraron", "Prom. 7 días", "Mismo día sem. ant. (prom. 4)", "Prom. 28 días", "Comportamiento"], rows))
    o.append('<p style="font-size:12px;color:#555">Hoy, hasta la hora del reporte: ' + " · ".join(f"{R['programs'][k]['name'].split(' ·')[0]} {R['stats'][k]['today']}" for k in keys) + "</p>")
    if short:
        o.append('<p style="font-size:12px;color:#555"><b>El detalle completo (todas las filas y últimos 14 días) está en el archivo adjunto reporte_completo.html.</b></p>')
    if not short:
        o.append('<p style="font-size:12px;color:#555">Últimos 14 días: ' + "<br>".join(f"<b>{R['programs'][k]['name'].split(' ·')[0]}</b>: " + " ".join(f"{d}={n}" for d, n in R["stats"][k]["last14"]) for k in keys) + "</p>")
    if alerts:
        o.insert(4, '<div style="background:#FFF2CC;border-left:4px solid #BF8F00;padding:8px 10px;margin:8px 0;font-size:13px"><b>Atención:</b><br>' + "<br>".join(e(x) for x in alerts) + "</div>")
    # por programa
    n = 2
    for k in keys:
        P = R["programs"][k]
        ci = P.get("ciaae", False)
        o.append(f'<h3 style="border-top:2px solid #1F4E78;padding-top:8px{";page-break-before:always" if pdf and n > 2 else ""}">{n}. {e(P["name"])}</h3>')
        n += 1
        o.append(f'<p style="font-size:13px">Entraron <b>{P["new_total"]}</b> en el período; <b>{len(P["new_hi"])}</b> con mayor interés.'
                 + (f' {P["in_lq"]} de los nuevos siguen en Lead Qualification (llegan al asesor en unos días).' if P["in_lq"] else "")
                 + (f' <span style="color:#C00000"><b>{len(P["alerts"])}</b> de mayor interés llevan más de 48 h sin gestión de asesor.</span>' if P["alerts"] else "") + "</p>")
        head = ["Trato" if not ci else "Contacto", "Nombre", "Teléfono / WhatsApp"] + ([] if ci else ["Carrera", "Etapa"]) + ["Intención", "Contexto"]
        for title, lst, mode in (("Nuevos de mayor interés (llegaron o la IA los calificó en el período)", P["new_hi"], "new"), ("Cambios en tratos de mayor interés anteriores", P["chg"], "chg"), ("Alertas: mayor interés sin gestión (+48 h)", P["alerts"], "alert")):
            if mode == "alert" and ci:
                continue
            o.append(f'<p style="margin:6px 0 2px;font-weight:bold;font-size:13px">{title} ({len(lst)})</p>')
            if lst:
                rows, more = deal_rows(lst, mode, ci, caps[2] if mode == "alert" else caps[1] if mode == "chg" else caps[0], short)
                o.append(table(head, rows) + more)
            else:
                o.append('<p style="font-size:12px;color:#777;margin:0 0 8px">Ninguno.</p>')
    o.append('<p style="font-size:11px;color:#777;border-top:1px solid #ddd;padding-top:6px">Mayor interés = intención 7+ en la Evaluación de Lead o el Agente de seguimiento, o una señal clara (pidió link/pasos, ya pagó, listo para inscribirse) ★. '
             'En CIAAE (sin tratos) se mide con la actividad: formulario web, clic en WhatsApp, visitas y aperturas. "Gestión" = nota, correo, tarea o cambio de etapa hecho por una persona. '
             'Anomalías: se compara cada día con el promedio de los 7 y 28 días anteriores y con el mismo día de las 4 semanas previas. Reporte automático de solo lectura sobre ActiveCampaign.</p></div>')
    return "\n".join(o)


def render_txt(R, now, start):
    o = [f"Tratos de Mayor interés — {fdate(now)} {now.year} (desde {fdate(start)} {start:%H:%M})", ""]
    for k in ("TDS", "CIAAE", "ESEC", "FABIQ"):
        P, S = R["programs"][k], R["stats"][k]
        o.append(f"{P['name']}: entraron {P['new_total']}, mayor interés {len(P['new_hi'])}, cambios {len(P['chg'])}, alertas {len(P['alerts'])}")
        for r in S["rows"]:
            o.append(f"  {r['day']}: {r['n']} (prom. 7 días {r['mean7']}) {r['flag']}")
    return "\n".join(o)


if __name__ == "__main__":
    main()
