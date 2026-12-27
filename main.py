"""
Bot observador: simula a estratégia no dólar e escreve um relatório por dia. Não manda ordem para lugar nenhum.

O GitHub atrasa e pula execuções agendadas (em dezembro de 2026, das 40 por dia vieram de 1 a 3). Por isso o bot não
depende da hora: a cada execução, ele refaz todo dia já encerrado que ainda está sem relatório.
"""
import json, os
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
from config import *
from strategy import accumulate, hold, load, session, signals, simulate, summary

NY = ZoneInfo(TZ)

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_state(s):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)

def finished_days(df, now, after):
    """Os dias úteis já encerrados, depois do último relatório, que têm preço."""
    days = sorted({d for d in df.index.date if d.weekday() < 5 and str(d) > after})
    return [d for d in days if now >= datetime.combine(d, dtime(*CLOSE), NY) and len(session(df, d))]

def closed_bars(df, now):
    """Sem o candle que ainda está se formando."""
    return df[df.index + timedelta(minutes=MINUTES) <= now]

def report(df, day, trades, now):
    d = session(df, day)
    L = [f"# Relatório {SYMBOL} — {day}\n",
         f"- Abertura: **{d.open.iloc[0]:.4f}** | Fechamento: **{d.close.iloc[-1]:.4f}**",
         f"- Máxima: {d.high.max():.4f} às {d.high.idxmax():%H:%M} | "
         f"Mínima: {d.low.min():.4f} às {d.low.idxmin():%H:%M}\n",
         "## Sinais (fundo / queda de fluxo)\n",
         "| Hora (NY) | Sinal | Preço | RSI | Fluxo |", "|---|---|---|---|---|"]
    for ts, r in d[d.entry | d.flow_exit].iterrows():
        L.append(f"| {ts:%H:%M} | {'🟢 COMPRA' if r.entry else '🔴 SAÍDA FLUXO'} "
                 f"| {r.close:.4f} | {r.rsi:.1f} | {r.flow:.1f} |")

    L += ["\n## Operações simuladas\n"]
    if not trades:
        L.append("Nenhuma operação no dia.")
    else:
        L += ["| Entrada (NY) | Preço | Stop | Alvo | Saída | Preço | Motivo | Resultado |", "|---|---|---|---|---|---|---|---|"]
        L += [f"| {t['entry_ts'][11:16]} | {t['entry']:.4f} | {t['stop']:.4f} | {t['target']:.4f} "
              f"| {t['exit_ts'][11:16]} | {t['exit']:.4f} | {t['result']} | {t['pnl_pct']:.3f}% |" for t in trades]
        wins = sum(t["pnl_pct"] > 0 for t in trades)
        L += [f"\n**Acerto:** {wins} de {len(trades)} | **Resultado:** {sum(t['pnl_pct'] for t in trades):.3f}%"]
    L += [f"\n_Gerado em {now:%Y-%m-%d às %H:%M} (NY)._\n"]
    return "\n".join(L)

def score(df, now):
    """O placar: tudo o que a versão atual simulou, desde SCORE_SINCE, num arquivo só."""
    days = sorted(f[:-3] for f in os.listdir(REPORT_DIR) if f[:4].isdigit() and f.endswith(".md") and f[:-3] >= SCORE_SINCE)
    trades = pd.read_csv(TRADES_FILE).to_dict("records") if os.path.exists(TRADES_FILE) else []
    trades = [t for t in trades if str(t["day"]) >= SCORE_SINCE]
    s = summary(trades)
    L = ["# Placar da simulação\n",
         f"Tudo o que a versão atual do bot simulou desde {SCORE_SINCE}, com as regras do README e sem olhar o futuro. Nenhuma ordem de verdade.\n",
         "| | |", "|---|---|",
         f"| Dias simulados | {len(days)} |",
         f"| Operações | {s['trades']} |"]
    if s["trades"]:
        pf = "sem perdas" if s["profit_factor"] is None else f"{s['profit_factor']:.2f}"
        L += [f"| Acertos | {s['wins']} de {s['trades']} |",
              f"| Resultado, com juros compostos | {s['total']:+.2%} |",
              f"| Fator de lucro | {pf} |",
              f"| Maior queda | {s['drawdown']:.2%} |"]
    bh = hold(df, date.fromisoformat(days[0]), date.fromisoformat(days[-1])) if days else None
    if bh is not None:
        L.append(f"| O dólar no mesmo período | {bh:+.2%} |")
    L += ["\nCom menos de 30 operações, estes números não dizem se a estratégia funciona: são só o registro do que ela fez.\n",
          f"_Atualizado em {now:%Y-%m-%d às %H:%M} (NY)._\n"]
    with open(SCORE_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(L))

def main(now=None, df=None):
    """`df`, nos testes: os candles já prontos, sem a internet e sem mexer no histórico guardado."""
    now = now or datetime.now(NY)
    df = signals(accumulate(closed_bars(load(), now)) if df is None else closed_bars(df, now))
    state = load_state()
    last = state.get("report_day") or str(now.date() - timedelta(days=1))

    days = finished_days(df, now, last)
    for day in days:
        trades, _ = simulate(df, day)
        if trades:
            os.makedirs(os.path.dirname(TRADES_FILE), exist_ok=True)
            pd.DataFrame(trades).to_csv(TRADES_FILE, mode="a", header=not os.path.exists(TRADES_FILE), index=False)
        txt = report(df, day, trades, now)
        os.makedirs(REPORT_DIR, exist_ok=True)
        with open(f"{REPORT_DIR}/{day}.md", "w", encoding="utf-8") as f:
            f.write(txt)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(txt)
        save_state({"report_day": str(day)})        # um dia por vez: se o próximo falhar, este já está guardado
        print(txt)

    if days or not os.path.exists(SCORE_FILE):
        os.makedirs(REPORT_DIR, exist_ok=True)
        score(df, now)

    today = now.date()
    print(f"{now:%Y-%m-%d %H:%M} NY | relatórios novos: {len(days)}")
    if today not in days and len(session(df, today)):
        trades, pos = simulate(df, today, finished=False)
        print(f"Hoje até agora: {len(trades)} operação(ões) fechada(s); posição aberta: {pos}")

if __name__ == "__main__":
    main()
