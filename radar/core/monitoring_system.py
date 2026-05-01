"""
monitoring_system.py — оркестратор мониторинга.
"""

import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from radar.core.anomaly_detector import AlertLevel, AnomalyDetector, AnomalyReport

logger = logging.getLogger(__name__)


@dataclass
class MonitoringRecord:
    timestamp: float
    data:      Dict[str, float]
    report:    AnomalyReport


AlertCallback = Callable[[MonitoringRecord], None]


class MonitoringSystem:
    _ICONS = {
        AlertLevel.NORMAL:   "✅",
        AlertLevel.WARNING:  "⚠️ ",
        AlertLevel.CRITICAL: "🔴",
        AlertLevel.FAILURE:  "💥",
    }

    def __init__(
        self,
        detector:       AnomalyDetector,
        history_size:   int   = 500,
        alert_cooldown: float = 30.0,
    ):
        self.detector       = detector
        self.history:       deque[MonitoringRecord] = deque(maxlen=history_size)
        self.alert_cooldown = alert_cooldown
        self._callbacks:    Dict[AlertLevel, List[AlertCallback]] = defaultdict(list)
        self._last_alert:   Dict[AlertLevel, float] = {}
        self._prev_level:   Optional[AlertLevel]    = None

    def process(self, data: Dict[str, float]) -> MonitoringRecord:
        report = self.detector.update(data)
        record = MonitoringRecord(timestamp=time.time(), data=data, report=report)
        self.history.append(record)
        self._log(record)
        self._fire(record)
        self._prev_level = report.alert_level
        return record

    def add_alert_callback(
        self,
        cb:     AlertCallback,
        levels: Optional[List[AlertLevel]] = None,
    ) -> None:
        if levels is None:
            levels = [AlertLevel.WARNING, AlertLevel.CRITICAL, AlertLevel.FAILURE]
        for level in levels:
            self._callbacks[level].append(cb)

    def last_record(self) -> Optional[MonitoringRecord]:
        return self.history[-1] if self.history else None

    def recent_health(self, n: int = 50) -> List[float]:
        return [r.report.health for r in list(self.history)[-n:]]

    def _log(self, record: MonitoringRecord) -> None:
        r = record.report
        icon = self._ICONS[r.alert_level]
        pred = f" | До отказа: {r.prediction_hours} ч" if r.prediction_hours is not None else ""
        top  = sorted(r.z_scores.items(), key=lambda x: -x[1])[:2]
        anom = ", ".join(f"{k}=Z{v:.1f}" for k, v in top)
        logger.info("%s [%s] health=%.1f%s%s", icon, r.alert_level.value, r.health,
                    f" | {anom}" if anom else "", pred)

    def _fire(self, record: MonitoringRecord) -> None:
        level = record.report.alert_level
        if level == AlertLevel.NORMAL:
            return
        now           = time.time()
        level_changed = level != self._prev_level
        cooldown_ok   = (now - self._last_alert.get(level, 0.0)) >= self.alert_cooldown
        if not (level_changed or cooldown_ok):
            return
        self._last_alert[level] = now
        for cb in self._callbacks[level]:
            try:
                cb(record)
            except Exception:
                logger.exception("Ошибка в alert callback")
