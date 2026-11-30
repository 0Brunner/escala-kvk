"""Proposta de escala de ministérios (KvK) -> JSON + página HTML.

Critério: maximiza a pontuação total encaixada por dia (atribuição ótima).
Equivale a percorrer do maior para o menor pontuador: cada um entra se der para
encaixá-lo sem tirar ninguém acima (quem está acima pode trocar de horário entre
os que marcou). Entre escalas equivalentes, mantém o máximo das vagas atuais.

Uso direto: python -I otimizar.py <pasta_dados> <template.html> <saida.html>
(pasta_dados com subs.json, construction.csv, research.csv, training.csv)
Também é usado pelo servidor.py (atualização ao vivo).
"""
import csv, datetime, hashlib, io, json, sys

N = 48
DAYS = (("construction", "Dia 1 · Construção"), ("research", "Dia 2 · Pesquisa"), ("training", "Dia 4 · Treino"))


def lab(i):
    m = i * 30
    return f"{m//60:02d}:{m%60:02d}"


def slab(i):
    return f"{lab(i)}-{lab(i+1) if i < 47 else '00:00'}"


SLOT_BY_LABEL = {slab(i): i for i in range(N)}


def ranges(slots):
    out, start, prev = [], None, None
    for s in sorted(slots):
        if start is None:
            start = prev = s
        elif s == prev + 1:
            prev = s
        else:
            out.append((start, prev)); start = prev = s
    if start is not None:
        out.append((start, prev))
    return ", ".join(f"{lab(a)}-{lab(b+1) if b < 47 else '24:00'}" for a, b in out)


def hungarian(cost):
    n, m = len(cost), len(cost[0])
    INF = float("inf")
    u, v, p, way = [0]*(n+1), [0]*(m+1), [0]*(m+1), [0]*(m+1)
    for i in range(1, n+1):
        p[0] = i; j0 = 0
        minv, used = [INF]*(m+1), [False]*(m+1)
        while True:
            used[j0] = True; i0 = p[j0]; delta = INF; j1 = 0
            for j in range(1, m+1):
                if not used[j]:
                    cur = cost[i0-1][j-1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur; way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]; j1 = j
            for j in range(m+1):
                if used[j]:
                    u[p[j]] += delta; v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if j0 == 0:
                break
    res = [None]*n
    for j in range(1, m+1):
        if p[j]:
            res[p[j]-1] = j-1
    return res


def _js(v, default):
    if v is None or v == "":
        return default
    return json.loads(v) if isinstance(v, str) else v


def calcular(subs, csvs, generated=None):
    """subs: lista do export_submissions; csvs: {dia: texto do CSV de escala atual}."""
    warnings, days = [], []
    for day, title in DAYS:
        cur = {}
        for row in csv.DictReader(io.StringIO(csvs.get(day, ""))):
            t = (row.get("Appointment Slot") or "").replace("​", "").strip()
            if t not in SLOT_BY_LABEL:
                warnings.append(f"{day}: horário desconhecido no CSV: {t!r}")
                continue
            cur[str(row.get("Player ID"))] = SLOT_BY_LABEL[t]
        ps = sorted([s for s in subs if s.get("day_type") == day], key=lambda s: -(s.get("resources") or 0))
        info = {}
        for s in ps:
            if str(s["player_id"]) in info:
                continue
            fs = sorted({int(x) for x in _js(s.get("feasible_slots"), []) if 0 <= int(x) < N})
            raw = _js(s.get("raw_data"), {})
            info[str(s["player_id"])] = {
                "name": str(s.get("player_name") or "").replace(" ", " "), "ally": str(s.get("alliance_name") or ""),
                "pts": int(round(s.get("resources") or 0)), "fs": fs, "nfs": len(fs), "can": ranges(fs),
                "speed_d": round((raw.get("speedups") or 0) / 1440, 1), "print": bool(s.get("backpack_url")),
            }
        pids = list(info)  # uma linha por jogador (se houver inscrição repetida, fica a de maior pontuação)
        new = {}
        if pids:
            BIG = 10**18
            cost = []
            for pid in pids:
                fs = set(info[pid]["fs"]); w = info[pid]["pts"] * 1000
                cost.append([-(w + (1 if cur.get(pid) == j else 0)) if j in fs else BIG for j in range(N)] + [0]*len(pids))
            asg = hungarian(cost)
            new = {pid: (a if a is not None and a < N else None) for pid, a in zip(pids, asg)}
        byslot = {j: p for p, j in new.items() if j is not None}

        slots = []
        for j in range(N):
            p = byslot.get(j)
            e = {"i": j, "t": slab(j)}
            if p:
                st = "keep" if cur.get(p) == j else ("move" if p in cur else "new")
                e.update(player=p, st=st, frm=slab(cur[p]) if st == "move" else None)
            else:
                gone = next((q for q, c in cur.items() if c == j and new.get(q) != j), None)
                e.update(st="free", vacated=gone)
            slots.append(e)

        actions = []
        for p in cur:
            if p not in info:
                warnings.append(f"{day} {slab(cur[p])} ocupado por ID {p} sem inscrição")
            if new.get(p) is None:
                actions.append({"kind": "remove", "player": p, "frm": slab(cur[p])})
        for p, j in sorted(((p, j) for p, j in new.items() if j is not None and cur.get(p) != j), key=lambda x: x[1]):
            actions.append({"kind": "move" if p in cur else "add", "player": p, "to": slab(j), "frm": slab(cur[p]) if p in cur else None})

        unassigned = [{"player": p, "lose_to": sorted({byslot[j] for j in info[p]["fs"] if j in byslot}, key=lambda q: -info[q]["pts"])}
                      for p in pids if new.get(p) is None]

        days.append({
            "key": day, "title": title, "players": info,
            "cur_count": len(cur), "new_count": len(byslot),
            "pts_cur": sum(info[p]["pts"] for p in cur if p in info),
            "pts_new": sum(info[p]["pts"] for p in byslot.values()),
            "inscritos": len(pids), "slots": slots, "actions": actions, "unassigned": unassigned,
        })
    ver = hashlib.sha1(json.dumps(days, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
    return {"event": "KvK Prep 30Nov", "kingdom": "2026", "ver": ver,
            "generated": generated or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "days": days}, warnings


def montar_html(tpl_text, data):
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return tpl_text.replace("/*__DATA__*/null", payload)


if __name__ == "__main__":
    d, tpl, out = sys.argv[1], sys.argv[2], sys.argv[3]
    subs = json.load(open(f"{d}/subs.json", encoding="utf-8-sig"))
    csvs = {k: open(f"{d}/{k}.csv", encoding="utf-8-sig").read() for k, _ in DAYS}
    data, warns = calcular(subs, csvs)
    for w in warns:
        print("aviso:", w, file=sys.stderr)
    open(out, "w", encoding="utf-8").write(montar_html(open(tpl, encoding="utf-8").read(), data))
    print("ok", [(x["key"], x["new_count"], len(x["actions"])) for x in data["days"]])
