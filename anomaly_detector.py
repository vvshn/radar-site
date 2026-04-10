"""
anomaly_detector.py — гибридный детектор аномалий: Z-score + Isolation Forest.
"""

import math
import statistics
import logging
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

import numpy as np

try:
    from sklearn.ensemble import IsolationForest
    _SKLEARN_AVAILABLE = True
except ImportError:
    _SKLEARN_AVAILABLE = False

logger = logging.getLogger(__name__)


class AlertLevel(Enum):
    NORMAL   = "Норма"
    WARNING  = "Предупреждение"
    CRITICAL = "Критично"
    FAILURE  = "Авария"


@dataclass
class AnomalyReport:
    z_scores:         Dict[str, float]
    health:           float
    alert_level:      AlertLevel
    prediction_steps: Optional[float]
    if_score:         float = 0.0
    anomaly_source:   str  = "zscore"


_ALERT_THRESHOLDS = [
    (75.0, AlertLevel.NORMAL),
    (50.0, AlertLevel.WARNING),
    (25.0, AlertLevel.CRITICAL),
    (0.0,  AlertLevel.FAILURE),
]


def _health_to_alert(health: float) -> AlertLevel:
    for threshold, level in _ALERT_THRESHOLDS:
        if health >= threshold:
            return level
    return AlertLevel.FAILURE


class AnomalyDetector:
    FEATURE_KEYS = ["vibration", "temperature", "pressure", "suction_pressure", "current"]

    def __init__(
        self,
        window_size:      int   = 30,
        z_critical:       float = 3.0,
        ema_alpha:        float = 0.2,
        if_contamination: float = 0.05,
        retrain_every:    int   = 50,
        if_weight:        float = 0.4,
    ):
        self.window_size      = window_size
        self.z_critical       = z_critical
        self.ema_alpha        = ema_alpha
        self.if_contamination = if_contamination
        self.retrain_every    = retrain_every
        self.if_weight        = if_weight if _SKLEARN_AVAILABLE else 0.0

        self._history:        Dict[str, deque] = {}
        self._health_history: deque            = deque(maxlen=200)
        self._ema_health:     Optional[float]  = None
        self._if_model                         = None
        self._if_buffer:      deque            = deque(maxlen=500)
        self._step:           int              = 0

    def update(self, data: Dict[str, float]) -> AnomalyReport:
        self._step += 1
        z_scores   = self._compute_z_scores(data)
        if_score   = self._compute_if_score(data)
        health     = self._compute_health(z_scores, if_score)
        prediction = self._predict_failure()
        alert      = _health_to_alert(health)

        if if_score < -0.1 and z_scores:
            source = "combined"
        elif if_score < -0.1:
            source = "isolation_forest"
        else:
            source = "zscore"

        return AnomalyReport(
            z_scores=z_scores,
            health=health,
            alert_level=alert,
            prediction_steps=prediction,
            if_score=round(if_score, 4),
            anomaly_source=source,
        )

    def reset(self) -> None:
        self._history.clear()
        self._health_history.clear()
        self._ema_health = None
        self._if_model   = None
        self._if_buffer.clear()
        self._step       = 0

    # ── Z-score ──────────────────────────────────────────────────────────

    def _compute_z_scores(self, data: Dict[str, float]) -> Dict[str, float]:
        z_scores: Dict[str, float] = {}
        for key, value in data.items():
            if key not in self._history:
                self._history[key] = deque(maxlen=self.window_size)
            buf = self._history[key]
            buf.append(value)
            if len(buf) < max(5, self.window_size // 4):
                continue
            mean = statistics.mean(buf)
            try:
                stdev = statistics.stdev(buf)
            except statistics.StatisticsError:
                continue
            if stdev < 1e-9:
                continue
            z_scores[key] = abs((value - mean) / stdev)
        return z_scores

    # ── Isolation Forest ─────────────────────────────────────────────────

    def _compute_if_score(self, data: Dict[str, float]) -> float:
        if not _SKLEARN_AVAILABLE:
            return 0.0
        row = [data.get(k, 0.0) for k in self.FEATURE_KEYS]
        self._if_buffer.append(row)
        min_samples = max(30, self.retrain_every)
        if len(self._if_buffer) < min_samples:
            return 0.0
        if self._step % self.retrain_every == 0 or self._if_model is None:
            try:
                self._if_model = IsolationForest(
                    n_estimators=100,
                    contamination=self.if_contamination,
                    random_state=42,
                    n_jobs=1,  # FIX: n_jobs=1 для стабильности в потоках
                )
                self._if_model.fit(np.array(self._if_buffer))
            except Exception as e:
                logger.warning("IF retrain failed: %s", e)
                return 0.0
        if self._if_model is None:
            return 0.0
        return float(self._if_model.score_samples(np.array([row]))[0])

    # ── Health ───────────────────────────────────────────────────────────

    def _compute_health(self, z_scores: Dict[str, float], if_score: float) -> float:
        if z_scores:
            mean_z = sum(z_scores.values()) / len(z_scores)
            k = math.log(100 / 5) / self.z_critical
            z_health = 100.0 * math.exp(-k * mean_z)
        else:
            z_health = 100.0

        if _SKLEARN_AVAILABLE and self._if_model is not None:
            if_health = max(0.0, min(100.0, (if_score + 0.5) * 200))
        else:
            if_health = 100.0

        w = self.if_weight
        raw = max(0.0, min(100.0, (1 - w) * z_health + w * if_health))

        if self._ema_health is None:
            self._ema_health = raw
        else:
            self._ema_health = self.ema_alpha * raw + (1 - self.ema_alpha) * self._ema_health

        self._health_history.append(self._ema_health)
        return round(self._ema_health, 2)

    # ── Prediction ───────────────────────────────────────────────────────

    def _predict_failure(self, min_points: int = 15) -> Optional[float]:
        if len(self._health_history) < min_points:
            return None
        recent = list(self._health_history)[-min_points:]
        n = len(recent)
        x_mean = (n - 1) / 2
        y_mean = sum(recent) / n
        num = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(recent))
        den = sum((i - x_mean) ** 2 for i in range(n))
        if den == 0 or num >= 0:
            return None
        slope = num / den
        if recent[-1] <= 0:
            return 0.0
        return round(-recent[-1] / slope, 1)
