import asyncio
import json
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.config import settings


@dataclass
class TokenLedger:
    session_id: str
    phase: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    api_calls: int = 0
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass
class InnovationScore:
    novelty_score: float = 0.0
    deviation_from_forbidden: float = 0.0
    cross_agent_synthesis: float = 0.0
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class TokenAccountant:
    """
    Tracks token cost vs innovation gain per session.
    Triggers Emergency Synthesis when ROI drops below threshold.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.ledgers: dict[str, TokenLedger] = {}
        self.innovation_scores: list[InnovationScore] = []
        self._phase_counts: dict[str, int] = defaultdict(int)
        self._start_time = time.time()

    def record_api_call(
        self,
        phase: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        key = f"{phase}_{self._phase_counts[phase]}"
        if key not in self.ledgers:
            self.ledgers[key] = TokenLedger(session_id=self.session_id, phase=phase)

        ledger = self.ledgers[key]
        ledger.prompt_tokens += prompt_tokens
        ledger.completion_tokens += completion_tokens
        ledger.api_calls += 1
        self._phase_counts[phase] += 1

    def record_innovation(
        self, novelty: float, forbidden_deviation: float, synthesis: float
    ) -> None:
        self.innovation_scores.append(
            InnovationScore(
                novelty_score=novelty,
                deviation_from_forbidden=forbidden_deviation,
                cross_agent_synthesis=synthesis,
            )
        )

    def total_tokens(self) -> tuple[int, int]:
        total_prompt = sum(l.prompt_tokens for l in self.ledgers.values())
        total_completion = sum(l.completion_tokens for l in self.ledgers.values())
        return total_prompt, total_completion

    def total_cost_estimate(
        self, prompt_cost_per_1k: float = 0.0, completion_cost_per_1k: float = 0.0
    ) -> float:
        prompt, completion = self.total_tokens()
        return (prompt / 1000 * prompt_cost_per_1k) + (
            completion / 1000 * completion_cost_per_1k
        )

    def innovation_gain(self) -> float:
        if not self.innovation_scores:
            return 0.0
        avg_novelty = sum(s.novelty_score for s in self.innovation_scores) / len(
            self.innovation_scores
        )
        avg_deviation = sum(
            s.deviation_from_forbidden for s in self.innovation_scores
        ) / len(self.innovation_scores)
        avg_synthesis = sum(
            s.cross_agent_synthesis for s in self.innovation_scores
        ) / len(self.innovation_scores)
        return (avg_novelty * 0.4) + (avg_deviation * 0.3) + (avg_synthesis * 0.3)

    def roi_ratio(self) -> float:
        cost = self.total_cost_estimate(0.0005, 0.0015)
        gain = self.innovation_gain()
        if cost == 0:
            return float("inf") if gain > 0 else 0.0
        return gain / cost

    def should_emergency_synthesize(
        self, min_roi: float = 0.1, min_rounds: int = 3
    ) -> bool:
        if len(self.innovation_scores) < min_rounds:
            return False
        return self.roi_ratio() < min_roi

    def summary(self) -> dict:
        prompt, completion = self.total_tokens()
        return {
            "session_id": self.session_id,
            "total_prompt_tokens": prompt,
            "total_completion_tokens": completion,
            "total_api_calls": sum(l.api_calls for l in self.ledgers.values()),
            "estimated_cost_usd": round(self.total_cost_estimate(0.0005, 0.0015), 4),
            "innovation_gain": round(self.innovation_gain(), 4),
            "roi_ratio": round(self.roi_ratio(), 4),
            "emergency_synthesis_triggered": self.should_emergency_synthesize(),
            "elapsed_seconds": round(time.time() - self._start_time, 2),
        }

    def to_json(self) -> str:
        return json.dumps(
            {
                "ledgers": {
                    k: {
                        "phase": v.phase,
                        "prompt_tokens": v.prompt_tokens,
                        "completion_tokens": v.completion_tokens,
                        "api_calls": v.api_calls,
                        "timestamp": v.timestamp,
                    }
                    for k, v in self.ledgers.items()
                },
                "innovation_scores": [
                    {
                        "novelty_score": s.novelty_score,
                        "deviation_from_forbidden": s.deviation_from_forbidden,
                        "cross_agent_synthesis": s.cross_agent_synthesis,
                        "timestamp": s.timestamp,
                    }
                    for s in self.innovation_scores
                ],
            },
            indent=2,
            ensure_ascii=False,
            default=str,
        )


_ACTIVE_ACCOUNTANTS: dict[str, TokenAccountant] = {}


def get_accountant(session_id: str) -> TokenAccountant:
    if session_id not in _ACTIVE_ACCOUNTANTS:
        _ACTIVE_ACCOUNTANTS[session_id] = TokenAccountant(session_id)
    return _ACTIVE_ACCOUNTANTS[session_id]


def archive_accountant(session_id: str) -> Path | None:
    acct = _ACTIVE_ACCOUNTANTS.pop(session_id, None)
    if not acct:
        return None
    summary = acct.summary()
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = settings.logs_dir / f"token_accountant_{safe_id}_{ts}.json"
    path.write_text(acct.to_json(), encoding="utf-8")
    return path
