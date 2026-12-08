"""
Mesa de trading com 6 agentes - APENAS SIMULAÇÃO (paper trading).
SCOUT -> ANALYST -> SKEPTIC -> RISK -> EXECUTOR, com LOGGER a registar tudo.
Dados públicos da MEXC; não usa chaves API e nunca envia ordens reais.
Só biblioteca padrão de Python. Corre um ciclo completo e termina:  python bot/desk.py
"""
import json, os, sys, urllib.request
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
API = "https://api.mexc.com/api/v3"
RULES_F = os.path.join(BASE, "desk_rules.json")
STATE_F = os.path.join(BASE, "desk_state.json")
LOG_F = os.path.join(BASE, "desk_log.jsonl")
SITE_F = os.path.join(ROOT, "desk.json")
SOURCE = "MEXC API pública"


def now():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or now()).isoformat(timespec="seconds")


RUN_ID = now().strftime("%Y%m%dT%H%M%SZ")


class FeedError(Exception):
    pass


def get(path):
    try:
        req = urllib.request.Request(API + path, headers={"User-Agent": "paper-desk"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except Exception as e:
        raise FeedError(f"{path}: {e}")


def load(f, default):
    if os.path.exists(f):
        with open(f, encoding="utf-8") as h:
            return json.load(h)
    return default


def save(f, obj):
    with open(f, "w", encoding="utf-8") as h:
        json.dump(obj, h, indent=2, ensure_ascii=False)


def log(agent, kind, **data):
    """LOGGER: registo append-only. Nunca se edita nem apaga uma linha."""
    rec = {"t": iso(), "run": RUN_ID, "agent": agent, "kind": kind, **data}
    with open(LOG_F, "a", encoding="utf-8") as h:
        h.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"[{agent}] {kind} {json.dumps(data, ensure_ascii=False)}")
    return rec


def sma(v, n):
    return sum(v[-n:]) / n


def r(x, n=6):
    return float(f"{x:.{n}g}")


# ---------------- SCOUT ----------------
def scout(rules, state):
    """Procura movimentos invulgares. Só reporta: não aprova, não dimensiona, não executa."""
    finds = []
    for sym in rules["markets"]:
        if sym in rules["never_trade"]:
            continue
        k = get(f"/klines?symbol={sym}&interval=60m&limit=50")[:-1]  # só velas fechadas
        closes = [float(c[4]) for c in k]
        vols = [float(c[5]) for c in k]
        trig = []
        avgv = sum(vols[-21:-1]) / 20
        if avgv > 0 and vols[-1] > rules["volume_spike"] * avgv:
            trig.append(f"volume {vols[-1] / avgv:.1f}x a média de 20h")
        mv = closes[-1] / closes[-2] - 1
        if abs(mv) >= rules["move_pct"]:
            trig.append(f"movimento 1h {mv:+.2%}")
        f, s, pf, ps = sma(closes, 10), sma(closes, 30), sma(closes[:-1], 10), sma(closes[:-1], 30)
        cross = None
        if pf <= ps and f > s:
            cross = "LONG"
            trig.append("SMA10 cruzou acima da SMA30")
        elif pf >= ps and f < s:
            cross = "SHORT"
            trig.append("SMA10 cruzou abaixo da SMA30")
        if not trig:
            continue
        find = {
            "asset": sym,
            "direction": cross or ("LONG" if mv >= 0 else "SHORT"),
            "trigger": "; ".join(trig),
            "source": SOURCE + " (velas 1h)",
            "candle_close": iso(datetime.fromtimestamp(int(k[-1][6]) / 1000, timezone.utc)),
            "price": closes[-1],
        }
        log("SCOUT", "ACHADO", **find)
        finds.append((find, k))
    if not finds:
        log("SCOUT", "SEM_ACHADOS", mercados=rules["markets"])
    return finds


# ---------------- ANALYST ----------------
def analyst(find, k, rules):
    """Verifica o achado contra dados de mercado. Responde SIGNAL ou NOISE."""
    sym, long_ = find["asset"], find["direction"] == "LONG"
    t = get(f"/ticker/24hr?symbol={sym}")
    d = get(f"/depth?symbol={sym}&limit=20")
    bid, ask = float(d["bids"][0][0]), float(d["asks"][0][0])
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid
    depth_usd = sum(float(p) * float(q) for p, q in d["bids"][:10] + d["asks"][:10])
    qv = float(t.get("quoteVolume") or 0)
    closes = [float(c[4]) for c in k]
    atr = sum(float(c[2]) - float(c[3]) for c in k[-14:]) / 14
    trend_ok = (sma(closes, 10) > sma(closes, 30)) == long_
    m = {"spread": r(spread, 3), "profundidade_usd": round(depth_usd), "volume_24h_usd": round(qv), "atr_1h": r(atr)}
    reasons = []
    if not trend_ok:
        reasons.append("tendência de curto prazo não confirma a direção")
    if qv < rules["min_quote_volume"]:
        reasons.append("volume de 24h abaixo do mínimo")
    if reasons:
        return log("ANALYST", "NOISE", asset=sym, motivos=reasons, metricas=m, fonte=SOURCE)
    entry = ask if long_ else bid
    stop = entry - rules["atr_stop"] * atr if long_ else entry + rules["atr_stop"] * atr
    target = entry + rules["rr"] * (entry - stop)
    cond = (f"{'Compra' if long_ else 'Venda'} perto de {r(entry)} enquanto SMA10 {'>' if long_ else '<'} SMA30; "
            f"tese errada se o preço tocar {r(stop)}")
    return log("ANALYST", "SIGNAL", asset=sym, direction=find["direction"], entry=r(entry), stop=r(stop),
               target=r(target), condicao=cond, metricas=m, fonte=SOURCE)


# ---------------- SKEPTIC ----------------
def skeptic(find, a, rules, state):
    """Pago para matar a operação. Na dúvida, KILL."""
    kills = []
    m = a["metricas"]
    if rules["spot_only"] and a["direction"] == "SHORT":
        kills.append("conta spot: não é possível vender a descoberto")
    if m["spread"] > rules["max_spread"]:
        kills.append(f"spread largo ({m['spread']:.3%})")
    if m["profundidade_usd"] < rules["min_depth_usd"]:
        kills.append("livro de ordens pouco profundo")
    if m["volume_24h_usd"] < rules["min_quote_volume"]:
        kills.append("liquidez fraca")
    age = (now() - datetime.fromisoformat(find["candle_close"])).total_seconds() / 60
    if age > rules["max_signal_age_min"]:
        kills.append(f"sinal velho ({age:.0f} min)")
    if abs(a["entry"] / find["price"] - 1) > rules["max_chase"]:
        kills.append("preço já fugiu do sinal")
    if any(p["asset"] == a["asset"] for p in state["open"]):
        kills.append("já existe posição aberta neste ativo")
    if kills:
        return log("SKEPTIC", "KILL", asset=a["asset"], motivos=kills)
    return log("SKEPTIC", "PASS", asset=a["asset"], motivos=["nenhuma objeção encontrada"])


# ---------------- RISK ----------------
def equity(state, prices=None):
    prices = prices or {}
    return state["cash"] + sum(p["qty"] * prices.get(p["asset"], p["last"]) for p in state["open"])


def risk(a, state, rules):
    """Regras aplicadas por código. Pode reduzir ou rejeitar, nunca aumentar."""
    today = now().date().isoformat()
    eq = equity(state)
    if state.get("halt_day") == today:
        return log("RISK", "REJECT", asset=a["asset"], motivos=["mesa parada: limite de perda diária atingido"])
    if len(state["open"]) >= rules["max_open"]:
        return log("RISK", "REJECT", asset=a["asset"], motivos=[f"máximo de {rules['max_open']} posições abertas"])
    per_unit = a["entry"] - a["stop"]
    if per_unit <= 0 or per_unit / a["entry"] > rules["max_stop_pct"]:
        return log("RISK", "REJECT", asset=a["asset"], motivos=["stop inválido ou demasiado afastado"])
    risk_amt = eq * rules["risk_per_trade"]
    qty = risk_amt / per_unit
    cap = min(state["cash"], eq * rules["max_notional_pct"])
    notes = []
    if qty * a["entry"] > cap:
        qty = cap / a["entry"]
        notes.append("tamanho reduzido pelo limite de exposição")
    notional = qty * a["entry"]
    if notional < rules["min_notional"]:
        return log("RISK", "REJECT", asset=a["asset"], motivos=["posição abaixo do mínimo"])
    return log("RISK", "APPROVE", asset=a["asset"], qty=r(qty), notional=round(notional, 2),
               risco_max=round(qty * per_unit, 2), stop=a["stop"], target=a["target"], notas=notes)


# ---------------- EXECUTOR ----------------
def executor(a, ok, state, rules):
    """Só executa o que o RISK aprovou, e apenas em simulação."""
    price = float(get(f"/ticker/price?symbol={a['asset']}")["price"])
    if price > a["entry"] * (1 + rules["max_chase"]):
        return log("EXECUTOR", "CANCELADO", asset=a["asset"], preco=price,
                   motivo="preço passou o plano antes do fill; volta ao SCOUT")
    fill = price * (1 + rules["slippage"])
    qty = ok["qty"]
    cost = qty * fill
    if cost * (1 + rules["fee"]) > state["cash"]:
        qty = state["cash"] / (fill * (1 + rules["fee"]))
        cost = qty * fill
    fee = cost * rules["fee"]
    state["cash"] -= cost + fee
    pos = {"id": f"{a['asset']}-{RUN_ID}", "asset": a["asset"], "qty": qty, "entry": fill, "stop": a["stop"],
           "target": a["target"], "opened": iso(), "last": fill, "fees": fee}
    state["open"].append(pos)
    return log("EXECUTOR", "SIMULADO", asset=a["asset"], qty=r(qty), fill=r(fill), stop=a["stop"],
               target=a["target"], taxa=round(fee, 4))


# ---------------- gestão de posições abertas ----------------
def manage(state, rules):
    prices = {}
    for p in list(state["open"]):
        k = get(f"/klines?symbol={p['asset']}&interval=60m&limit=6")
        opened_ms = datetime.fromisoformat(p["opened"]).timestamp() * 1000
        exit_px, why = None, None
        for c in k:
            if int(c[6]) <= opened_ms:
                continue
            if float(c[3]) <= p["stop"]:          # conservador: stop antes do alvo
                exit_px, why = p["stop"], "stop"
                break
            if float(c[2]) >= p["target"]:
                exit_px, why = p["target"], "alvo"
                break
        last = float(k[-1][4])
        p["last"] = prices[p["asset"]] = last
        if exit_px is None:
            continue
        gross = p["qty"] * exit_px
        fee = gross * rules["fee"]
        state["cash"] += gross - fee
        pnl = gross - fee - p["qty"] * p["entry"] - p["fees"]
        state["open"].remove(p)
        trade = {**p, "exit": exit_px, "closed": iso(), "motivo": why, "pnl": round(pnl, 2)}
        state["closed"].append(trade)
        log("LOGGER", "FECHO", asset=p["asset"], motivo=why, saida=r(exit_px), pnl=round(pnl, 2))
    return prices


def daily_check(state, rules, prices):
    today = now().date().isoformat()
    eq = equity(state, prices)
    if state.get("day") != today:
        state["day"], state["day_start_equity"] = today, eq
    dd = eq / state["day_start_equity"] - 1
    if dd <= -rules["daily_loss_halt"] and state.get("halt_day") != today:
        state["halt_day"] = today
        log("RISK", "HALT", motivo=f"perda diária {dd:.2%} atingiu o limite", equity=round(eq, 2))
    return eq


# ---------------- resumo para o site ----------------
def summary(state, rules, eq, status):
    events = []
    if os.path.exists(LOG_F):
        with open(LOG_F, encoding="utf-8") as h:
            events = [json.loads(x) for x in h if x.strip()]
    count = lambda ag, kd: sum(1 for e in events if e["agent"] == ag and e["kind"] == kd)
    closed = state["closed"]
    wins = sum(1 for t in closed if t["pnl"] > 0)
    stats = {
        "scout_achados": count("SCOUT", "ACHADO"),
        "analyst_signal": count("ANALYST", "SIGNAL"), "analyst_noise": count("ANALYST", "NOISE"),
        "skeptic_kill": count("SKEPTIC", "KILL"), "skeptic_pass": count("SKEPTIC", "PASS"),
        "risk_approve": count("RISK", "APPROVE"), "risk_reject": count("RISK", "REJECT"),
        "executor_simulado": count("EXECUTOR", "SIMULADO"), "executor_cancelado": count("EXECUTOR", "CANCELADO"),
        "trades_fechados": len(closed), "win_rate": round(wins / len(closed), 3) if closed else None,
        "stops": sum(1 for t in closed if t["motivo"] == "stop"),
    }
    start = rules["capital_inicial"]
    save(SITE_F, {
        "updated": iso(), "status": status, "modo": "SIMULAÇÃO",
        "started": state["started"], "capital_inicial": start, "equity": round(eq, 2),
        "pnl": round(eq - start, 2), "pnl_pct": round(eq / start - 1, 4), "cash": round(state["cash"], 2),
        "halted": state.get("halt_day") == now().date().isoformat(),
        "open": state["open"], "closed": closed[-20:], "stats": stats, "events": events[-60:],
        "regras": {k: rules[k] for k in ("markets", "risk_per_trade", "max_open", "daily_loss_halt")},
    })


def main():
    rules = load(RULES_F, None)
    if not rules:
        sys.exit("Falta bot/desk_rules.json")
    state = load(STATE_F, {"cash": rules["capital_inicial"], "open": [], "closed": [], "started": iso()})
    status = "ok"
    eq = equity(state)
    try:
        prices = manage(state, rules)
        eq = daily_check(state, rules, prices)
        if state.get("halt_day") == now().date().isoformat():
            log("RISK", "PARADO", motivo="mesa parada hoje; só se gerem posições abertas")
        else:
            for find, k in scout(rules, state):
                a = analyst(find, k, rules)
                if a["kind"] != "SIGNAL":
                    continue
                if skeptic(find, a, rules, state)["kind"] != "PASS":
                    continue
                ok = risk(a, state, rules)
                if ok["kind"] != "APPROVE":
                    continue
                executor(a, ok, state, rules)
        eq = equity(state)
    except FeedError as e:
        status = "erro de dados"
        log("LOGGER", "PARAGEM", erro=str(e), nota="feed de dados falhou; ciclo terminado sem novas decisões")
    save(STATE_F, state)
    summary(state, rules, eq, status)


if __name__ == "__main__":
    main()
