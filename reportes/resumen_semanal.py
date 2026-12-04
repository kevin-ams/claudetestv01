#!/usr/bin/env python3
"""Resumen semanal (lunes) de TDS, CIAAE, ESEC Pregrados 2026 y FABIQ.

Uso:  python3 reportes/resumen_semanal.py --out DIR [--now 2026-12-07T07:20]
Cubre la semana anterior completa (lunes a domingo) y la compara con las semanas previas.
Genera en DIR: correo.html (cuerpo del correo), Resumen_semanal_<fecha>.pdf (adjunto), resumen.txt y datos.json. Solo lee ActiveCampaign.
"""
import argparse, collections, datetime as dt, json, os, statistics, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tratos_mayor_interes as T  # noqa: E402

ADVISOR_GROUPS = {"TDS": ["260"], "ESEC": ["270"], "FABIQ": ["251", "252", "253", "254", "255", "256"]}
HUMAN_TYPES = ("note", "task", "email", "connection_email", "d_stageid")


def week_bounds(now):
    monday = (now - dt.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday - dt.timedelta(days=7), monday  # semana anterior [inicio, fin)


def list_group(gid):
    out, off = [], 0
    while True:
        r = T.g3(f"/deals?filters[group]={gid}&orders[id]=ASC&limit=100&offset={off}")
        out += r["deals"]
        off += 100
        if off >= int(r["meta"]["total"]):
            return out


def acts_of(d):
    return T.g3(f"/deals/{d['id']}/dealActivities?limit=100").get("dealActivities", [])


def notes_of(d):
    return T.g3(f"/deals/{d['id']}/notes?limit=100").get("notes", [])


def pct(a, b):
    return f"{round(100 * a / b)}%" if b else "—"


def delta(a, b):
    if not b:
        return ""
    d = round(100 * (a - b) / b)
    col = "#006100" if d > 0 else "#C00000" if d < 0 else "#555"
    return f'<span style="color:{col}">{"+" if d > 0 else ""}{d}%</span>'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--now")
    ap.add_argument("--send", action="store_true", help="enviar el correo con Resend al terminar")
    ap.add_argument("--subject", default="Resumen semanal · Tratos de Mayor interés")
    a = ap.parse_args()
    if not T.API_KEY:
        sys.exit("Falta ACTIVECAMPAIGN_API_KEY")
    os.makedirs(a.out, exist_ok=True)
    now = dt.datetime.fromisoformat(a.now).replace(tzinfo=T.TZ) if a.now else dt.datetime.now(T.TZ)
    ws, we = week_bounds(now)
    hist_from = (ws - dt.timedelta(days=35)).date()
    users = T.get_users()
    stage_names = {}
    R = {"now": now.isoformat(), "week_start": ws.isoformat(), "week_end": we.isoformat(), "programs": {}}
    inweek = lambda s: ws <= T.p(s) < we

    for key, P in T.PROGRAMS.items():
        # 1) leads por fecha de llegada (cualquier embudo del programa)
        leads = {}
        for code in P["codes"]:
            for d in T.search_deals(code, hist_from):
                if d.get("group") in P["groups"]:
                    leads[d["id"]] = d
        leads = list(leads.values())
        daily = collections.Counter(T.p(d["cdate"]).astimezone(T.TZ).date().isoformat() for d in leads)
        weeks = []
        for k in range(0, 5):
            a0 = (ws - dt.timedelta(weeks=k)).date()
            weeks.append(sum(daily.get((a0 + dt.timedelta(days=i)).isoformat(), 0) for i in range(7)))
        days = [((ws + dt.timedelta(days=i)).date().isoformat(), daily.get((ws + dt.timedelta(days=i)).date().isoformat(), 0)) for i in range(7)]
        prev28 = [daily.get((ws.date() - dt.timedelta(days=i)).isoformat(), 0) for i in range(1, 29)]
        mu, sd = statistics.mean(prev28), statistics.pstdev(prev28)
        anomalies = []
        for day, n in days:
            if mu >= 3 and n == 0:
                anomalies.append(f"{T.fdate(day)}: cero entradas")
            elif sd and n > mu + 2 * sd:
                anomalies.append(f"{T.fdate(day)}: pico ({n} vs. promedio {round(mu, 1)})")
            elif mu >= 5 and sd and n < mu - 2 * sd:
                anomalies.append(f"{T.fdate(day)}: caída ({n} vs. promedio {round(mu, 1)})")
        week_leads = [d for d in leads if inweek(d["cdate"])]
        by_code = collections.Counter(d["title"].split("|")[-1].strip().upper() for d in week_leads)
        # calidad y velocidad de los leads de la semana
        det = T.pmap(lambda d: (notes_of(d), acts_of(d)), week_leads)
        hi = hi_touched = touched = 0
        resp = []
        for d, (ns, ac) in zip(week_leads, det):
            evs = max([int(m.group(1)) for n in ns for m in [T.re.search(r"Score: (\d+)", n["note"])] if m and n["note"].startswith("Evaluación")] or [0])
            agc = [int(m.group(1)) for n in ns for m in [T.re.search(r"Calificación: (\d+) de 10", n["note"])] if m]
            is_hi = max(evs, agc[-1] if agc else 0) >= 7
            hum = sorted(T.p(x["cdate"]) for x in ac if str(x["userid"]) not in T.AUTO and x["dataType"] in HUMAN_TYPES)
            hi += is_hi
            if hum:
                touched += 1
                hi_touched += is_hi
                ent = [T.p(x["cdate"]) for x in ac if x["dataType"] == "d_groupid" and x["dataAction"] in ADVISOR_GROUPS[key]]
                base = ent[0] if ent else T.p(d["cdate"])
                resp.append(max(0, (hum[0] - base).total_seconds() / 3600))
        # 2) embudo(s) del asesor: actividad de la semana, inscritos, etapas
        pdeals = [d for gid in ADVISOR_GROUPS[key] for d in list_group(gid)]
        valid = set()  # solo etapas de los embudos de asesores (no Lead Qualification)
        for gid in ADVISOR_GROUPS[key]:
            for stg in T.g3(f"/dealStages?filters[d_groupid]={gid}&limit=100")["dealStages"]:
                valid.add(stg["id"])
                stage_names[stg["id"]] = stg["title"]
        pacts = T.pmap(acts_of, pdeals)
        st_now, st_start = collections.Counter(), collections.Counter()
        by_user = collections.defaultdict(lambda: collections.Counter())
        moves = collections.Counter()
        enrolled = []
        for d, ac in zip(pdeals, pacts):
            sid = d.get("stage")
            if sid not in stage_names:
                try:
                    stage_names[sid] = T.g3(f"/dealStages/{sid}")["dealStage"]["title"]
                except Exception:
                    stage_names[sid] = "(etapa eliminada)"
            st_now[stage_names[sid]] += 1
            ac = sorted(ac, key=lambda x: x["cdate"])
            before = [x for x in ac if x["dataType"] == "d_stageid" and T.p(x["cdate"]) < ws]
            entered = [x for x in ac if x["dataType"] == "d_groupid" and x["dataAction"] in ADVISOR_GROUPS[key]]
            before = [x for x in before if x["dataAction"] in valid]
            if T.p(d["cdate"]) < ws and (not entered or T.p(entered[0]["cdate"]) < ws) and before:
                s0 = before[-1]["dataAction"]
                if s0 not in stage_names:
                    try:
                        stage_names[s0] = T.g3(f"/dealStages/{s0}")["dealStage"]["title"]
                    except Exception:
                        stage_names[s0] = s0
                st_start[stage_names[s0]] += 1
            for x in ac:
                if not inweek(x["cdate"]):
                    continue
                u = str(x["userid"])
                if x["dataType"] == "d_stageid" and x["dataAction"] in valid:
                    s = x["dataAction"]
                    if s not in stage_names:
                        try:
                            stage_names[s] = T.g3(f"/dealStages/{s}")["dealStage"]["title"]
                        except Exception:
                            stage_names[s] = s
                    moves[stage_names[s]] += 1
                    if "Inscrito" in stage_names[s]:
                        enrolled.append(f"#{d['id']} {d['title'].split('|')[0].strip()} ({d['title'].split('|')[-1].strip()})")
                if u not in T.AUTO and x["dataType"] in HUMAN_TYPES:
                    nm = users.get(u, u)
                    by_user[nm]["acciones"] += 1
                    by_user[nm]["notas" if x["dataType"] == "note" else "correos" if "email" in x["dataType"] else "cambios de etapa" if x["dataType"] == "d_stageid" else "tareas"] += 1
                    by_user[nm]["_deals_" + d["id"]] = 1
        users_tbl = sorted(((nm, c["acciones"], sum(1 for k in c if k.startswith("_deals_")), c["notas"], c["correos"], c["cambios de etapa"]) for nm, c in by_user.items()), key=lambda r: -r[1])
        R["programs"][key] = dict(name=P["name"], weeks=weeks, days=days, anomalies=anomalies, by_code=by_code.most_common(), week_total=len(week_leads),
                                  hi=hi, touched=touched, hi_touched=hi_touched, resp_med=round(statistics.median(resp), 1) if resp else None,
                                  st_now=dict(st_now), st_start=dict(st_start), moves=dict(moves), enrolled=enrolled, users=users_tbl, pipeline_total=len(pdeals))

    # CIAAE
    cts, off = [], 0
    while True:
        r = T.g3(f"/contacts?tagid={T.CIAAE_TAG}&orders[cdate]=DESC&limit=100&offset={off}")
        cts += r["contacts"]
        off += 100
        if not r["contacts"] or off >= int(r["meta"]["total"]) or T.p(r["contacts"][-1]["cdate"]).date() < hist_from:
            break
    daily = collections.Counter(T.p(c["cdate"]).astimezone(T.TZ).date().isoformat() for c in cts)
    weeks = [sum(daily.get(((ws - dt.timedelta(weeks=k)).date() + dt.timedelta(days=i)).isoformat(), 0) for i in range(7)) for k in range(5)]
    wk = [c for c in cts if inweek(c["cdate"])]
    views = T.pmap(lambda c: T.v1("contact_view", id=c["id"]), wk, 4)
    wa = form = opened = 0
    for c, v in zip(wk, views):
        A = [x for x in (v.get("actions") or [])]
        wa += any(x.get("type") == "click" and "whatsapp" in (x.get("text") or "").lower() for x in A)
        form += any(x.get("type") == "tracking" and "gracias-certificacion" in (x.get("text") or "") for x in A)
        opened += any(x.get("type") == "open" for x in A)
    R["programs"]["CIAAE"] = dict(name="CIAAE · IVN Certificación en IA Aplicada a la Educación", weeks=weeks,
                                  days=[((ws + dt.timedelta(days=i)).date().isoformat(), daily.get((ws + dt.timedelta(days=i)).date().isoformat(), 0)) for i in range(7)],
                                  week_total=len(wk), wa=wa, form=form, opened=opened, ciaae=True)
    json.dump(R, open(os.path.join(a.out, "datos.json"), "w"), ensure_ascii=False, default=str)
    hp = os.path.join(a.out, "semanal.html")
    open(hp, "w").write(render(R, ws, we, pdf=True))
    pdf = T.html_to_pdf(hp, os.path.join(a.out, f"Resumen_semanal_{ws:%Y-%m-%d}.pdf"))
    open(os.path.join(a.out, "correo.html"), "w").write(render_body(R, ws, we, os.path.basename(pdf)))
    open(os.path.join(a.out, "resumen.txt"), "w").write(render_txt(R, ws, we))
    print("OK", {k: v["week_total"] for k, v in R["programs"].items()})
    if a.send:
        import enviar_resend
        mid = enviar_resend.send(a.subject, open(os.path.join(a.out, "correo.html")).read(), open(os.path.join(a.out, "resumen.txt")).read(),
                                 [pdf], idempotency_key=f"sem-{ws:%Y-%m-%d}-{a.subject}")
        print("ENVIADO", mid)


def get_tips(R):
    order = ("TDS", "CIAAE", "ESEC", "FABIQ")
    tips = []
    for k in order:
        P = R["programs"][k]
        nm = P["name"].split(" ·")[0]
        w = P["weeks"]
        avg4 = statistics.mean(w[1:5]) if any(w[1:5]) else 0
        if avg4 and w[0] >= 1.3 * avg4:
            tips.append(f"{nm}: los leads subieron a {w[0]} (+{round(100 * (w[0] - avg4) / avg4)}% vs. promedio de 4 semanas).")
        elif avg4 and w[0] <= 0.7 * avg4:
            tips.append(f"{nm}: los leads bajaron a {w[0]} ({round(100 * (w[0] - avg4) / avg4)}% vs. promedio de 4 semanas).")
        for an in P.get("anomalies", []):
            tips.append(f"{nm}: {an}.")
        if not P.get("ciaae"):
            if P["hi"] and P["hi"] - P["hi_touched"] > 0:
                tips.append(f"{nm}: {P['hi'] - P['hi_touched']} de {P['hi']} leads de mayor interés de la semana siguen sin gestión de asesor.")
            if P["enrolled"]:
                tips.append(f"{nm}: {len(P['enrolled'])} inscripción(es) en la semana.")
            if not P["users"]:
                tips.append(f"{nm}: ningún asesor registró gestiones en la semana.")
    return tips


def render_body(R, ws, we, pdf_name):
    """Cuerpo del correo con estilos en línea (Gmail ignora los bloques <style>); el detalle va en el PDF."""
    e = T.e
    last = we - dt.timedelta(days=1)
    o = ['<div style="font-family:Arial,sans-serif;color:#222222;font-size:14px">',
         '<p style="font-size:20px;font-weight:bold;color:#1F4E78;margin:0">Resumen semanal · Tratos de Mayor interés</p>',
         f'<p style="color:#555555;margin:2px 0 12px">Semana del {T.fdate(ws)} al {T.fdate(last)} {last.year}</p>']
    tips = get_tips(R)
    if tips:
        o.append('<table cellpadding="0" cellspacing="0" width="100%"><tr><td style="background-color:#FFF2CC;border-left:4px solid #BF8F00;padding:8px 10px;font-family:Arial,sans-serif;font-size:13px">'
                 "<b>Lo más importante:</b><br>" + "<br>".join("• " + e(t) for t in tips) + "</td></tr></table><br>")
    h = ["Programa", "Leads de la semana", "Semana anterior", "Cambio", "Prom. 4 semanas", "Mayor interés", "Con gestión de asesor"]
    rows = []
    for k in ("TDS", "CIAAE", "ESEC", "FABIQ"):
        P = R["programs"][k]
        w = P["weeks"]
        avg4 = statistics.mean(w[1:5])
        rows.append([f"<b>{e(P['name'].split(' ·')[0])}</b>", f"<b>{w[0]}</b>", w[1], delta(w[0], w[1]), round(avg4, 1),
                     "—" if P.get("ciaae") else f"{P['hi']} ({pct(P['hi'], P['week_total'])})", "—" if P.get("ciaae") else pct(P["touched"], P["week_total"])])
    o.append('<table cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse"><tr>' + "".join(f"<th {T.THI}>{x}</th>" for x in h) + "</tr>"
             + "".join("<tr>" + "".join(f"<td {T.TDI}>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")
    o.append(f'<p style="margin-top:14px">El detalle completo (calidad, velocidad de atención, etapas de cada embudo y trabajo por asesor) va en el PDF adjunto: <b>{e(pdf_name)}</b>.</p>')
    o.append('<p style="font-size:11px;color:#777777">Reporte automático de solo lectura sobre ActiveCampaign.</p></div>')
    return "\n".join(o)


def render(R, ws, we, pdf=False):
    e = T.e
    last = we - dt.timedelta(days=1)
    o = [T.CSS_PDF if pdf else T.CSS, f'<div style="font-family:Arial,sans-serif;color:#222{"" if pdf else ";max-width:1000px"}">',
         '<h2 style="color:#1F4E78;margin-bottom:2px">Resumen semanal · Tratos de Mayor interés</h2>',
         f'<p style="margin-top:0;color:#555">Semana del {T.fdate(ws)} al {T.fdate(last)} {last.year} · TDS, CIAAE, ESEC Pregrados 2026 y FABIQ</p>']
    order = ("TDS", "CIAAE", "ESEC", "FABIQ")
    tips = get_tips(R)
    if tips:
        o.append('<div style="background:#FFF2CC;border-left:4px solid #BF8F00;padding:8px 10px;margin:8px 0;font-size:13px"><b>Lo más importante:</b><br>' + "<br>".join("• " + e(t) for t in tips) + "</div>")
    # tabla resumen
    o.append("<h3>1. Leads que entraron</h3>")
    rows = []
    for k in order:
        P = R["programs"][k]
        w = P["weeks"]
        avg4 = statistics.mean(w[1:5])
        rows.append([e(P["name"]), f"<b>{w[0]}</b>", w[1], delta(w[0], w[1]), round(avg4, 1), delta(w[0], avg4), " · ".join(str(n) for _, n in P["days"])])
    o.append(T.table(["Programa", "Esta semana", "Semana anterior", "Cambio", "Prom. 4 semanas", "Cambio vs. prom.", "Lun · Mar · Mié · Jue · Vie · Sáb · Dom"], rows))
    o.append("<h3>2. Calidad y velocidad de atención (leads de la semana)</h3>")
    rows = []
    for k in ("TDS", "ESEC", "FABIQ"):
        P = R["programs"][k]
        rows.append([e(P["name"]), P["week_total"], f"{P['hi']} ({pct(P['hi'], P['week_total'])})", f"{P['touched']} ({pct(P['touched'], P['week_total'])})",
                     f"{P['hi_touched']} de {P['hi']}", f"{P['resp_med']} h" if P["resp_med"] is not None else "—", e(", ".join(f"{c} {n}" for c, n in P["by_code"][:8]))])
    o.append(T.table(["Programa", "Leads", "Mayor interés", "Con gestión de asesor", "Mayor interés gestionados", "Tiempo a 1.ª gestión (mediana)", "Por carrera"], rows))
    C = R["programs"]["CIAAE"]
    o.append(f'<p style="font-size:12px">CIAAE (sin tratos): {C["week_total"]} leads nuevos; {C["opened"]} abrieron algún correo, {C["wa"]} hicieron clic en WhatsApp y {C["form"]} llenaron el formulario web.</p>')
    o.append("<h3>3. Embudos de asesores</h3>")
    for k in ("TDS", "ESEC", "FABIQ"):
        P = R["programs"][k]
        o.append(f'<p style="margin:8px 0 2px;font-weight:bold;font-size:13px">{e(P["name"])} · {P["pipeline_total"]} tratos</p>')
        stg = sorted(set(P["st_now"]) | set(P["st_start"]), key=lambda s: -P["st_now"].get(s, 0))
        o.append(T.table(["Etapa", "Inicio de semana", "Hoy", "Movimientos hacia la etapa en la semana"],
                         [[e(s), P["st_start"].get(s, 0), f"<b>{P['st_now'].get(s, 0)}</b>", P["moves"].get(s, 0)] for s in stg]))
        if P["users"]:
            o.append(T.table(["Persona", "Acciones", "Tratos trabajados", "Notas", "Correos", "Cambios de etapa"], [[e(u[0])] + list(u[1:]) for u in P["users"][:10]]))
        else:
            o.append('<p style="font-size:12px;color:#C00000">Sin gestiones de asesores registradas en la semana.</p>')
        if P["enrolled"]:
            o.append('<p style="font-size:12px"><b>Inscripciones:</b> ' + e("; ".join(P["enrolled"])) + "</p>")
    o.append('<p style="font-size:11px;color:#777;border-top:1px solid #ddd;padding-top:6px">Leads = tratos creados en la semana para las carreras del programa (en cualquier embudo, incluido Lead Qualification). '
             'Mayor interés = intención 7+ (Evaluación de Lead o Agente de seguimiento). Gestión = nota, correo, tarea o cambio de etapa hecho por una persona. '
             '"Inicio de semana" se reconstruye con el historial de cada trato. Reporte automático de solo lectura sobre ActiveCampaign.</p></div>')
    return "\n".join(o)


def render_txt(R, ws, we):
    o = [f"Resumen semanal {ws:%d/%m} - {(we - dt.timedelta(days=1)):%d/%m/%Y}"]
    for k, P in R["programs"].items():
        o.append(f"{P['name']}: {P['weeks'][0]} leads (semana anterior {P['weeks'][1]})")
    return "\n".join(o)


if __name__ == "__main__":
    main()
