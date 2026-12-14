"""Tarifs, calcul des couts et budget mensuel.

Tous les montants sont des estimations calculees a partir des tokens reels
renvoyes par l'API et de la table assets/pricing.json (modifiable).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from noor.core.store import Store, day_start_ts, month_start_ts
from noor.system import log

_log = log.get("costs")

ALERT_LEVELS = (50, 75, 90, 100)


# Si la table est illisible ET qu'un modele est inconnu : prix de secours tres prudent (USD / million).
SAFETY_PRICE = (10.0, 50.0)
# Prix par appel d'outil si la table n'en donne pas (tarifs OpenAI de decembre 2026).
DEFAULT_TOOL_PRICES = {"web_search": 0.010, "web_search_preview": 0.025}
# Tokens relus depuis le cache : si la table ne donne pas leur prix, on compte 50 % du tarif d'entree.
# Prudent : toutes les remises de cache d'OpenAI sont d'au moins 50 % (souvent 90 %).
CACHED_FALLBACK_FACTOR = 0.5
# Ecriture dans le cache (modeles recents) : 1,25 fois le tarif d'entree (doc OpenAI, dec. 2026).
CACHE_WRITE_FACTOR = 1.25


class Pricing:
    def __init__(self, path: Path):
        self.table: dict[str, tuple[float, float]] = {}
        self.cached: dict[str, float] = {}     # prix des tokens en cache (3e valeur facultative de la table)
        self.tools: dict[str, float] = dict(DEFAULT_TOOL_PRICES)
        self._warned: set[str] = set()
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            for k, v in raw.items():
                if not k.startswith("_") and isinstance(v, list) and len(v) in (2, 3):
                    self.table[k] = (float(v[0]), float(v[1]))
                    if len(v) == 3:
                        self.cached[k] = float(v[2])
            for k, v in (raw.get("_tools") or {}).items():
                self.tools[k] = float(v)
        except Exception:
            _log.exception("Table de prix illisible")

    def fallback_price(self) -> tuple[float, float]:
        """Prix applique a un modele absent de la table : le plus cher connu.

        Avant, un modele inconnu etait compte 0 EUR : avec un modele recent (gpt-5.4-mini...) le budget
        mensuel ne se bloquait jamais. Mieux vaut bloquer un peu trop tot que depenser sans limite.
        """
        if not self.table:
            return SAFETY_PRICE
        return max(self.table.values(), key=lambda p: p[0] + p[1])

    def tool_cost_usd(self, tool: str, calls: int) -> float:
        """Cout des appels d'un outil facture a l'appel (recherche Web). Outil inconnu : le plus cher."""
        unit = self.tools.get(tool)
        if unit is None:
            unit = max(self.tools.values(), default=DEFAULT_TOOL_PRICES["web_search_preview"])
        return max(0, int(calls)) * unit

    def _table_name(self, model: str) -> str | None:
        if model in self.table:
            return model
        # Modeles dates, ex. "gpt-4o-mini-2024-07-18" -> prefixe le plus long connu.
        best = None
        for name in self.table:
            if model.startswith(name + "-") and (best is None or len(name) > len(best)):
                best = name
        return best

    def price_for(self, model: str) -> tuple[float, float] | None:
        name = self._table_name(model)
        return self.table[name] if name else None

    def cached_price_for(self, model: str, input_price: float) -> float:
        """Prix (USD / million) d'un token relu depuis le cache."""
        name = self._table_name(model)
        if name and name in self.cached:
            return self.cached[name]
        return input_price * CACHED_FALLBACK_FACTOR

    def cost_usd(self, model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0,
                 cache_write_tokens: int = 0) -> tuple[float, bool]:
        """(cout USD, prix connu). Prix inconnu : compte au tarif le plus cher, et signale (False).

        input_tokens contient TOUS les tokens d'entree ; cached_tokens et cache_write_tokens en sont des parts.
        """
        price = self.price_for(model)
        known = price is not None
        if not known:
            price = self.fallback_price()
            if model not in self._warned:          # une seule ligne par modele, pas a chaque appel
                self._warned.add(model)
                _log.warning("Modèle %s absent de pricing.json : compté au tarif le plus cher %s", model, price)
        cached = max(0, min(int(cached_tokens or 0), input_tokens))
        written = max(0, min(int(cache_write_tokens or 0), input_tokens - cached))
        plain = input_tokens - cached - written
        cached_price = self.cached_price_for(model, price[0]) if known else price[0]
        cost = (plain * price[0] + cached * cached_price + written * price[0] * CACHE_WRITE_FACTOR
                + output_tokens * price[1])
        return cost / 1_000_000, known


@dataclass
class BudgetStatus:
    month_eur: float
    today_eur: float
    budget_eur: float
    calls_month: int
    input_tokens_month: int
    output_tokens_month: int
    unknown_price_calls: int
    cached_tokens_month: int = 0      # tokens d'entree relus depuis le cache (factures ~10 %)

    @property
    def cache_percent(self) -> float:
        return 0.0 if not self.input_tokens_month else 100.0 * self.cached_tokens_month / self.input_tokens_month

    @property
    def remaining_eur(self) -> float:
        return max(0.0, self.budget_eur - self.month_eur)

    @property
    def percent(self) -> float:
        return 0.0 if self.budget_eur <= 0 else 100.0 * self.month_eur / self.budget_eur

    @property
    def exhausted(self) -> bool:
        return self.budget_eur > 0 and self.month_eur >= self.budget_eur


def budget_status(store: Store, budget_eur: float, usd_to_eur: float, now: datetime | None = None) -> BudgetStatus:
    month = store.usage_summary(month_start_ts(now))
    today = store.usage_summary(day_start_ts(now))
    return BudgetStatus(
        month_eur=month["cost_usd"] * usd_to_eur,
        today_eur=today["cost_usd"] * usd_to_eur,
        budget_eur=float(budget_eur),
        calls_month=month["calls"],
        input_tokens_month=month["input_tokens"],
        output_tokens_month=month["output_tokens"],
        unknown_price_calls=month["unknown_price_calls"],
        cached_tokens_month=month.get("cached_tokens", 0),
    )


def new_alerts(percent: float, already_sent: list[int]) -> list[int]:
    """Seuils franchis qui n'ont pas encore donne lieu a une alerte ce mois-ci."""
    return [lvl for lvl in ALERT_LEVELS if percent >= lvl and lvl not in already_sent]


def estimate_tokens(text_chars: int) -> int:
    # Approximation prudente pour le francais : ~3,5 caracteres par token.
    return int(text_chars / 3.5) + 1
