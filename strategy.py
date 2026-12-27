import os
from datetime import time as dtime

import pandas as pd
from config import *

CANDLE_COLUMNS = ["open", "high", "low", "close", "volume"]

def load():
    import yfinance as yf              # só aqui: os testes não usam a internet
    df = yf.download(SYMBOL, interval=INTERVAL, period=PERIOD,
                     progress=False, auto_adjust=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns = [c.lower() for c in df.columns]
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    return df.tz_convert(TZ).dropna()

# ---------- Histórico ----------
def accumulate(fresh, path=CANDLES_FILE):
    """
    Junta os candles fechados que chegaram aos que já estavam guardados e devolve tudo.

    O Yahoo só devolve os últimos 10 dias destes candles: sem guardar, nunca haveria dados para avaliar a estratégia.
    Um candle guardado nunca é trocado pelo que chega depois, para que um dia já simulado não mude de resultado.
    """
    df = merge(stored(path), fresh)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df.to_csv(path, float_format="%.6f")
    return df

def stored(path=CANDLES_FILE):
    """Os candles guardados, no horário de Nova York, ou None se ainda não há nenhum."""
    if not os.path.exists(path):
        return None
    old = pd.read_csv(path, index_col=0)
    old.index = pd.to_datetime(old.index, utc=True).tz_convert(TZ)
    return old

def merge(old, fresh):
    """Os guardados mais os novos; num horário que está nos dois, fica o guardado."""
    fresh = fresh[[c for c in CANDLE_COLUMNS if c in fresh]]
    if old is None:
        return fresh.sort_index()
    return pd.concat([old, fresh[~fresh.index.isin(old.index)]]).sort_index()

# ---------- Indicadores ----------
def rsi(close, n):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)

def mfi(df, n):
    tp = (df.high + df.low + df.close) / 3
    mf = tp * df.volume
    pos = mf.where(tp > tp.shift(), 0).rolling(n).sum()
    neg = mf.where(tp < tp.shift(), 0).rolling(n).sum()
    return 100 - 100 / (1 + pos / neg)

# ---------- Nova estratégia (compra no fundo) ----------
def signals(df):
    c = df.close
    df["ema_slow"] = c.ewm(span=EMA_SLOW, adjust=False).mean()
    tr = pd.concat([df.high - df.low,
                    (df.high - c.shift()).abs(),
                    (df.low - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(ATR_LEN).mean()
    df["rsi"] = rsi(c, RSI_LEN)

    has_vol = "volume" in df and df.volume.sum() > 0      # o câmbio do Yahoo vem sem volume: aí o "fluxo" é o próprio RSI
    df["flow"] = mfi(df, MFI_LEN) if has_vol else df.rsi

    oversold_recent = df.rsi.rolling(3).min() < RSI_OVERSOLD
    df["entry"] = (c < df.ema_slow) & oversold_recent & \
                  (df.rsi > df.rsi.shift()) & (c > df.high.shift())
    df["flow_exit"] = (df.flow.shift() > MFI_HIGH) & (df.flow < df.flow.shift())
    return df.dropna()

# ---------- Simulação de uma sessão ----------
def session(df, day):
    """Os candles de um dia, só no horário da sessão."""
    return df[(df.index.date == day) & (df.index.time >= dtime(*OPEN)) & (df.index.time < dtime(*CLOSE))]

def simulate(df, day, finished=True):
    """
    Passa pelos candles fechados do dia, na ordem, e devolve (operações, posição ainda aberta).

    O sinal sai num candle fechado e a compra é na abertura do seguinte: nada do futuro entra na conta. O resultado
    depende só dos preços, e não da hora em que o bot rodou. Com `finished`, o que sobrou aberto fecha no último preço.
    """
    trades, pos, count = [], None, 0
    signal = df.entry.shift(1, fill_value=False)      # o sinal do candle anterior

    def close(price, ts, result):
        nonlocal pos
        pnl = (price / pos["entry"] - 1 - 2 * COST) * 100
        trades.append({**pos, "exit": round(price, 4), "exit_ts": str(ts), "result": result, "pnl_pct": round(pnl, 4)})
        pos = None

    bars = session(df, day)
    for ts, r in bars.iterrows():
        if pos is None:
            if count >= MAX_TRADES or not signal[ts]:
                continue
            atr = float(df.atr.shift(1)[ts])
            entry = float(r.open)
            pos = dict(day=str(day), side="COMPRA", entry_ts=str(ts), entry=round(entry, 4),
                       stop=round(entry - SL_ATR * atr, 4), target=round(entry + TP_ATR * atr, 4))
            count += 1
        # o candle da entrada também conta; se ele tocou nos dois preços, vale o pior
        if r.low <= pos["stop"]:      close(pos["stop"], ts, "STOP_LOSS")
        elif r.high >= pos["target"]: close(pos["target"], ts, "STOP_GAIN")
        elif r.flow_exit:             close(float(r.close), ts, "FLUXO")
    if pos and finished:
        close(float(bars.close.iloc[-1]), bars.index[-1], "FECHAMENTO")
    return trades, pos

# ---------- Números ----------
def summary(trades):
    """Os números de uma lista de operações, com juros compostos: o mesmo cálculo no backtest e no placar."""
    if len(trades) == 0:
        return dict(trades=0)
    ret = pd.Series([t["pnl_pct"] for t in trades]) / 100
    eq = (1 + ret).cumprod()
    gains, losses = ret[ret > 0].sum(), -ret[ret < 0].sum()
    return dict(trades=len(ret), wins=int((ret > 0).sum()), total=eq.iloc[-1] - 1,
                profit_factor=gains / losses if losses else None,           # None: nenhuma perda ainda
                drawdown=(eq / eq.cummax().clip(lower=1) - 1).min())

def hold(df, first, last):
    """Quanto o dólar andou da abertura do primeiro dia ao fechamento do último, só no horário da sessão."""
    a, b = session(df, first), session(df, last)
    return b.close.iloc[-1] / a.open.iloc[0] - 1 if len(a) and len(b) else None

# ---------- Backtest ----------
def backtest(df):
    """As mesmas regras do bot, em todos os dias que os dados trazem."""
    days = sorted({d for d in df.index.date if len(session(df, d))})
    trades = [t for d in days for t in simulate(df, d)[0]]
    s = summary(trades)
    print(f"Dias:            {len(days)}")
    if not s["trades"]:
        print("Nenhuma operação."); return pd.DataFrame()
    print(f"Operações:       {s['trades']}")
    print(f"Taxa de acerto:  {s['wins'] / s['trades']:.1%}")
    print(f"Retorno total:   {s['total']:.2%}")
    print(f"Fator de lucro:  {'sem perdas' if s['profit_factor'] is None else format(s['profit_factor'], '.2f')}")
    print(f"Drawdown máx.:   {s['drawdown']:.2%}")
    print(f"Buy & hold:      {hold(df, days[0], days[-1]):.2%}")
    tr = pd.DataFrame(trades)
    print(tr.result.value_counts().to_string())
    return tr

if __name__ == "__main__":
    # com o histórico guardado pelo bot, quando ele existe; sem ele, só os 10 dias do Yahoo. Aqui nada é gravado.
    print(backtest(signals(merge(stored(), load()))).tail(10))
