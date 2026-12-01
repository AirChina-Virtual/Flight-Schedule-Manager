"""Resolve plan/FR24 ICAOs against the airport codes used in a VAMSYS snapshot."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Mapping

if TYPE_CHECKING:
    from .vamsys import VAirport


BUILTIN_AIRPORT_ALIASES = {"ZSJA": "ZSGS", "ZPLX": "ZPMS"}
ICAO = re.compile(r"[A-Z]{4}")
IATA = re.compile(r"[A-Z]{3}")


def validate_manual(value: object) -> None:
    if not isinstance(value, dict) or any(not isinstance(c, str) or not ICAO.fullmatch(c)
                                          for pair in value.items() for c in pair):
        raise ValueError("[airports] alias 的原代码和目标代码都必须是 4 位大写字母")


@dataclass(slots=True)
class Aliases:
    rows: list[dict]
    conflicts: list[dict]

    @property
    def mapping(self) -> dict[str, str]:
        return {r["from"]: r["to"] for r in self.rows}


def resolve(manual: Mapping[str, str], airports: Mapping[str, VAirport],
            info: Mapping[str, tuple[str, str]] | None, used_codes: Iterable[str]) -> Aliases:
    """An unavailable FR24 catalogue (None) yields only configured and built-in aliases."""
    by_iata: dict[str, set[str]] = defaultdict(set)
    iatas = {c: pair[0] for c, pair in (info or {}).items() if pair[0]}
    known = set(airports)
    for code, ap in airports.items():
        # The workspace key may itself be the IATA. Count distinct ICAOs, not just four-letter keys.
        icao = code if ICAO.fullmatch(code) else ap.icao
        iata = ap.iata or code
        if ap.icao:
            known.add(ap.icao)
        if IATA.fullmatch(iata) and ICAO.fullmatch(icao):
            by_iata[iata].add(icao)
            iatas[icao] = iata
    entries = {c: (to, "builtin") for c, to in BUILTIN_AIRPORT_ALIASES.items()}
    conflicts = []
    for c in sorted(set(used_codes if info is not None else ()) - known - manual.keys()):
        iata = iatas.get(c)
        targets = sorted(by_iata.get(iata, ()))
        if not ICAO.fullmatch(c):
            continue
        if len(targets) == 1:
            entries[c] = (targets[0], "auto")
        elif len(targets) > 1 and c not in entries:
            conflicts.append({"code": c, "iata": iata, "candidates": targets})
    entries.update({c: (to, "manual") for c, to in manual.items()})
    return Aliases([{"from": c, "to": to, "iata": iatas.get(c) or iatas.get(to) or "", "source": source}
                    for c, (to, source) in sorted(entries.items())], conflicts)
