"""
Bot de PAPER TRADING (simulação) com dados públicos da MEXC.
Estratégia: cruzamento de médias móveis (SMA rápida/lenta) + stop-loss + take-profit.
Não usa chaves API nem envia ordens reais. Apenas stdlib de Python.

Uso:  python bot.py                 (corre em ciclo, Ctrl+C para parar)
      python bot.py --once          (um único ciclo, para testar)
      python bot.py --symbol ETHUSDT --capital 1000 --interval 60m
"""
import argparse, json, os, time, urllib.request
from datetime import datetime

API = "https://api.mexc.com/api/v3"
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trades.log")

def get(path):
    with urllib.request.urlopen(f"{API}{path}", timeout=15) as r:
        return json.load(r)

def sma(vals, n):
    return sum(vals[-n:]) / n

def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def load(capital):
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    return {"cash": capital, "qty": 0.0, "entry": 0.0, "start": capital}

def save(s):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)

def step(a, s):
    k = get(f"/klines?symbol={a.symbol}&interval={a.interval}&limit={a.slow + 2}")
    closes = [float(c[4]) for c in k[:-1]]          # só velas fechadas
    price = float(get(f"/ticker/price?symbol={a.symbol}")["price"])
    fast, slow = sma(closes, a.fast), sma(closes, a.slow)
    pf, ps = sma(closes[:-1], a.fast), sma(closes[:-1], a.slow)
    fee = a.fee

    if s["qty"] > 0:                                # posição aberta: gerir saída
        chg = price / s["entry"] - 1
        reason = ("stop-loss" if chg <= -a.stop else
                  "take-profit" if chg >= a.take else
                  "cruzamento de baixa" if (pf >= ps and fast < slow) else None)
        if reason:
            s["cash"] = s["qty"] * price * (1 - fee)
            log(f"VENDA  {a.symbol} {s['qty']:.6f} @ {price:.4f} ({chg:+.2%}) motivo={reason}")
            s["qty"], s["entry"] = 0.0, 0.0
    elif pf <= ps and fast > slow:                  # sem posição: cruzamento de alta
        spend = s["cash"] * a.size
        s["qty"] = spend * (1 - fee) / price
        s["entry"], s["cash"] = price, s["cash"] - spend
        log(f"COMPRA {a.symbol} {s['qty']:.6f} @ {price:.4f}")

    equity = s["cash"] + s["qty"] * price
    print(f"{datetime.now():%H:%M:%S} preço={price:.4f} SMA{a.fast}={fast:.4f} SMA{a.slow}={slow:.4f} "
          f"equity={equity:.2f} ({equity / s['start'] - 1:+.2%})")
    save(s)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--interval", default="60m")
    p.add_argument("--capital", type=float, default=1000.0, help="capital fictício inicial")
    p.add_argument("--fast", type=int, default=10)
    p.add_argument("--slow", type=int, default=30)
    p.add_argument("--stop", type=float, default=0.03, help="stop-loss (3%%)")
    p.add_argument("--take", type=float, default=0.06, help="take-profit (6%%)")
    p.add_argument("--size", type=float, default=0.5, help="fração do caixa por entrada")
    p.add_argument("--fee", type=float, default=0.001, help="taxa simulada por ordem")
    p.add_argument("--every", type=int, default=60, help="segundos entre ciclos")
    p.add_argument("--once", action="store_true")
    a = p.parse_args()
    s = load(a.capital)
    print("MODO SIMULAÇÃO: nenhuma ordem real é enviada.")
    while True:
        try:
            step(a, s)
        except Exception as e:
            print("erro:", e)
        if a.once:
            break
        time.sleep(a.every)

if __name__ == "__main__":
    main()
