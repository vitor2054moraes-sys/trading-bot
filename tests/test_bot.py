"""Sem internet: preços inventados. Rode com `python -m unittest discover -s tests -t .`"""
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest import mock

import pandas as pd

import main as bot
from config import COST, MAX_TRADES
from strategy import accumulate, signals, simulate, summary

DAY = date(2026, 12, 22)                      # uma terça-feira


def bars(changes=None, days=("2026-12-22",), price=5.0, atr=0.01):
    """Um dia parado em 5,00, das 9h às 17h. `changes`: hora -> o que muda naquele candle."""
    rows = {}
    for d in days:
        for ts in pd.date_range(f"{d} 09:00", f"{d} 17:00", freq="15min", tz="America/New_York"):
            rows[ts] = dict(open=price, high=price, low=price, close=price, atr=atr, entry=False, flow_exit=False, rsi=50.0, flow=50.0)
            rows[ts].update((changes or {}).get(f"{ts:%H:%M}", {}))
    return pd.DataFrame.from_dict(rows, orient="index")


class Simulation(unittest.TestCase):
    def test_no_signal_no_trade(self):
        self.assertEqual(simulate(bars(), DAY), ([], None))

    def test_buys_on_the_open_after_the_signal(self):
        trades, _ = simulate(bars({"10:00": dict(entry=True), "10:15": dict(open=5.02, high=5.02, low=5.02, close=5.02)}), DAY)
        self.assertEqual((trades[0]["entry_ts"][11:16], trades[0]["entry"]), ("10:15", 5.02))

    def test_stop_and_target(self):
        t = simulate(bars({"10:00": dict(entry=True), "11:00": dict(low=4.98)}), DAY)[0][0]
        self.assertEqual((t["result"], t["exit"]), ("STOP_LOSS", 4.985))
        self.assertAlmostEqual(t["pnl_pct"], (4.985 / 5 - 1 - 2 * COST) * 100, places=4)
        t = simulate(bars({"10:00": dict(entry=True), "11:00": dict(high=5.03)}), DAY)[0][0]
        self.assertEqual((t["result"], t["exit"]), ("STOP_GAIN", 5.025))

    def test_the_entry_candle_counts_and_the_worst_wins(self):
        t = simulate(bars({"10:00": dict(entry=True), "10:15": dict(low=4.9, high=5.1)}), DAY)[0][0]
        self.assertEqual((t["result"], t["exit_ts"][11:16]), ("STOP_LOSS", "10:15"))

    def test_flow_exit_and_end_of_day(self):
        t = simulate(bars({"10:00": dict(entry=True), "12:00": dict(flow_exit=True, close=5.01)}), DAY)[0][0]
        self.assertEqual((t["result"], t["exit"]), ("FLUXO", 5.01))
        t = simulate(bars({"10:00": dict(entry=True)}), DAY)[0][0]
        self.assertEqual((t["result"], t["exit_ts"][11:16]), ("FECHAMENTO", "15:45"))
        trades, pos = simulate(bars({"10:00": dict(entry=True)}), DAY, finished=False)
        self.assertEqual((trades, pos["entry_ts"][11:16]), ([], "10:15"))

    def test_only_in_the_session_and_up_to_the_limit(self):
        self.assertEqual(simulate(bars({"15:45": dict(entry=True), "16:15": dict(entry=True)}), DAY)[0], [])
        many = {f"{h}:{m:02d}": dict(entry=True, low=4.9) for h in range(10, 15) for m in (0, 15, 30, 45)}
        self.assertEqual(len(simulate(bars(many), DAY)[0]), MAX_TRADES)


class Reports(unittest.TestCase):
    def setUp(self):
        self.before = os.getcwd()
        self.folder = tempfile.TemporaryDirectory()
        os.chdir(self.folder.name)
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(os.chdir, self.before)

    def prices(self):
        """Dez dias úteis que sobem e descem, com candles de 15 minutos."""
        i = pd.date_range("2026-12-14", "2026-12-25 23:45", freq="15min", tz="America/New_York")
        i = i[i.day_of_week < 5]
        c = pd.Series([5 + 0.05 * ((n % 97) / 97) - 0.04 * ((n % 41) / 41) for n in range(len(i))], index=i)
        return pd.DataFrame(dict(open=c.shift(fill_value=c.iloc[0]), high=c + 0.004, low=c - 0.004, close=c, volume=0))

    def run_at(self, *when):
        """Uma compra por dia, às 10h15, que só sai no fim da sessão."""
        days = ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25")
        with mock.patch.object(bot, "signals", lambda df: df):
            bot.main(datetime(*when, tzinfo=bot.NY), bars({"10:00": dict(entry=True)}, days))
        return sorted(f for f in os.listdir("reports") if f[:4].isdigit()) if os.path.isdir("reports") else []

    def trades(self):
        with open("data/trades.csv", encoding="utf-8") as f:
            return f.read().splitlines()

    def test_catches_up_on_every_missed_day_once(self):
        bot.save_state({"report_day": "2026-12-21", "position": None, "day": "2026-12-25", "count": 0})      # o arquivo de antes
        self.assertEqual(self.run_at(2026, 12, 24, 14, 0), ["2026-12-22.md", "2026-12-23.md"])              # o dia 24 ainda não acabou
        self.assertEqual(len(self.trades()), 3)                                                              # o cabeçalho e dois dias
        self.assertEqual(self.run_at(2026, 12, 26, 3, 0), ["2026-12-22.md", "2026-12-23.md", "2026-12-24.md", "2026-12-25.md"])
        self.assertEqual(len(self.trades()), 5)
        self.run_at(2026, 12, 26, 9, 0)
        self.assertEqual(len(self.trades()), 5, "rodar de novo não repete nada")

    def test_the_first_run_ever_starts_today(self):
        self.assertEqual(self.run_at(2026, 12, 23, 14, 0), [])
        self.assertEqual(self.run_at(2026, 12, 23, 18, 0), ["2026-12-23.md"])

    def test_the_hour_of_the_run_does_not_change_the_day(self):
        late, soon = (simulate(signals(bot.closed_bars(self.prices(), datetime(*w, tzinfo=bot.NY))), DAY) for w in ((2026, 12, 25, 20, 0), (2026, 12, 22, 16, 0)))
        self.assertEqual(late, soon)

    def score(self):
        with open("reports/PLACAR.md", encoding="utf-8") as f:
            return f.read()

    def test_the_score_adds_up_every_simulated_day(self):
        bot.save_state({"report_day": "2026-12-21"})
        self.run_at(2026, 12, 26, 3, 0)                       # 22 a 25: quatro dias, uma compra em cada, sem o preço sair do lugar
        s = self.score()
        for linha in ("| Dias simulados | 4 |", "| Operações | 4 |", "| Acertos | 0 de 4 |", "| Fator de lucro | 0.00 |", "| O dólar no mesmo período | +0.00% |"):
            self.assertIn(linha, s)
        self.assertIn(f"| Resultado, com juros compostos | {(1 - 2 * COST) ** 4 - 1:+.2%} |", s)

    def test_the_score_without_trades(self):
        with mock.patch.object(bot, "signals", lambda df: df):
            bot.main(datetime(2026, 12, 23, 18, 0, tzinfo=bot.NY), bars(days=("2026-12-23",)))
        s = self.score()
        self.assertIn("| Operações | 0 |", s)
        self.assertNotIn("Acertos", s)

    def test_the_score_is_written_once_even_with_nothing_new(self):
        bot.save_state({"report_day": "2026-12-21"})
        self.run_at(2026, 12, 26, 3, 0)
        os.remove("reports/PLACAR.md")
        self.run_at(2026, 12, 26, 9, 0)                       # nenhum dia novo, mas o placar faltava
        self.assertIn("| Dias simulados | 4 |", self.score())


class Numbers(unittest.TestCase):
    def test_summary_with_compound_returns(self):
        s = summary([dict(pnl_pct=1.0), dict(pnl_pct=-2.0), dict(pnl_pct=0.5)])
        self.assertEqual((s["trades"], s["wins"]), (3, 2))
        self.assertAlmostEqual(s["total"], 1.01 * 0.98 * 1.005 - 1)
        self.assertAlmostEqual(s["profit_factor"], 0.015 / 0.02)
        self.assertAlmostEqual(s["drawdown"], 1.01 * 0.98 / 1.01 - 1)

    def test_summary_edges(self):
        self.assertEqual(summary([]), dict(trades=0))
        self.assertIsNone(summary([dict(pnl_pct=0.3)])["profit_factor"], "sem perdas, não há divisão")


class History(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = os.path.join(self.folder.name, "data", "candles.csv")

    def candles(self, start, n, price=5.0):
        i = pd.date_range(start, periods=n, freq="15min", tz="America/New_York")
        return pd.DataFrame(dict(open=price, high=price + 0.01, low=price - 0.01, close=price, volume=0, entry=False), index=i)

    def test_keeps_what_was_stored_and_adds_the_new(self):
        accumulate(self.candles("2026-12-22 09:30", 3), self.path)
        later = self.candles("2026-12-22 10:00", 3, price=5.2)       # o das 10h00 já estava guardado, com 5,00
        df = accumulate(later, self.path)
        self.assertEqual(len(df), 5)
        self.assertEqual(df.loc[pd.Timestamp("2026-12-22 10:00", tz="America/New_York"), "close"], 5.0, "o guardado não é trocado")
        self.assertEqual(df.close.iloc[-1], 5.2)
        self.assertEqual(list(df.columns), ["open", "high", "low", "close", "volume"], "só os preços são guardados")
        self.assertEqual(str(df.index.tz), "America/New_York")

    def test_the_history_outlives_the_ten_days(self):
        accumulate(self.candles("2026-12-01 09:30", 4), self.path)
        df = accumulate(self.candles("2026-12-22 09:30", 4), self.path)  # o Yahoo já não traz o dia 1
        self.assertEqual(df.index[0], pd.Timestamp("2026-12-01 09:30", tz="America/New_York"))
        self.assertEqual(len(df), 8)


if __name__ == "__main__":
    unittest.main()
