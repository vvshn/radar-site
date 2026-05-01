"""
tests/test_basic.py — базовые тесты системы РАДАР.

Запуск: python -m pytest tests/ -v
"""

import pytest
from radar.core.data_simulator import PumpSimulator
from radar.core.anomaly_detector import AnomalyDetector, AlertLevel


class TestPumpSimulator:
    def test_generates_all_keys(self):
        sim = PumpSimulator()
        data = sim.generate()
        assert set(data.keys()) == {
            "vibration", "temperature", "pressure",
            "suction_pressure", "current",
        }

    def test_values_within_limits(self):
        sim = PumpSimulator()
        for _ in range(100):
            data = sim.generate()
            assert 0.3 <= data["vibration"] <= 15.0
            assert 25.0 <= data["temperature"] <= 100.0
            assert 4.0 <= data["pressure"] <= 22.0
            assert 0.1 <= data["suction_pressure"] <= 5.0
            assert 15.0 <= data["current"] <= 110.0

    def test_degradation_increases(self):
        sim = PumpSimulator(degradation_rate=0.01)
        for _ in range(50):
            sim.generate()
        assert sim.degradation_level > 0

    def test_reset(self):
        sim = PumpSimulator(degradation_rate=0.1)
        for _ in range(10):
            sim.generate()
        sim.reset()
        assert sim.degradation_level == 0.0

    @pytest.mark.parametrize("mode", ["bearing", "seal", "overload"])
    def test_failure_modes(self, mode):
        sim = PumpSimulator(failure_mode=mode)
        data = sim.generate()
        assert isinstance(data, dict)


class TestAnomalyDetector:
    def test_starts_normal(self):
        det = AnomalyDetector()
        data = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                "suction_pressure": 2.0, "current": 67.0}
        report = det.update(data)
        assert report.alert_level == AlertLevel.NORMAL

    def test_health_in_range(self):
        det = AnomalyDetector()
        data = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                "suction_pressure": 2.0, "current": 67.0}
        for _ in range(30):
            report = det.update(data)
        assert 0 <= report.health <= 100

    def test_detects_anomaly(self):
        # window_size должен быть заметно больше числа аномальных апдейтов:
        # rolling-z-score адаптивен, и при полном заполнении окна аномалией
        # stdev обнуляется → z-фича отключается → health возвращается к 100.
        # Детектор полагается на Isolation Forest для устойчивых аномалий;
        # IF требует ≥ max(30, retrain_every=50) сэмплов до первой обучения,
        # поэтому шлём 60 нормальных перед аномальной серией.
        det = AnomalyDetector(window_size=50)
        normal = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                  "suction_pressure": 2.0, "current": 67.0}
        for _ in range(60):
            det.update(normal)
        abnormal = {"vibration": 14.0, "temperature": 99.0, "pressure": 5.0,
                    "suction_pressure": 0.2, "current": 108.0}
        for _ in range(30):
            report = det.update(abnormal)
        assert report.health < 50

    def test_reset(self):
        det = AnomalyDetector()
        data = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                "suction_pressure": 2.0, "current": 67.0}
        for _ in range(10):
            det.update(data)
        det.reset()
        report = det.update(data)
        assert report.alert_level == AlertLevel.NORMAL

    def test_prediction_none_initially(self):
        det = AnomalyDetector()
        data = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                "suction_pressure": 2.0, "current": 67.0}
        report = det.update(data)
        assert report.prediction_steps is None


class TestMonitoringSystem:
    def test_process(self):
        from radar.core.monitoring_system import MonitoringSystem
        det = AnomalyDetector()
        ms = MonitoringSystem(det)
        data = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                "suction_pressure": 2.0, "current": 67.0}
        record = ms.process(data)
        assert record is not None
        assert record.report.health >= 0

    def test_history(self):
        from radar.core.monitoring_system import MonitoringSystem
        det = AnomalyDetector()
        ms = MonitoringSystem(det, history_size=10)
        data = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                "suction_pressure": 2.0, "current": 67.0}
        for _ in range(20):
            ms.process(data)
        assert len(ms.history) == 10

    def test_callback(self):
        from radar.core.monitoring_system import MonitoringSystem
        det = AnomalyDetector(window_size=5)
        ms = MonitoringSystem(det, alert_cooldown=0)
        alerts = []

        def cb(record):
            alerts.append(record)

        ms.add_alert_callback(cb, levels=[AlertLevel.WARNING, AlertLevel.CRITICAL, AlertLevel.FAILURE])

        # Нормальные данные
        normal = {"vibration": 2.0, "temperature": 55.0, "pressure": 16.5,
                  "suction_pressure": 2.0, "current": 67.0}
        for _ in range(10):
            ms.process(normal)

        # Аномальные данные
        abnormal = {"vibration": 14.0, "temperature": 99.0, "pressure": 5.0,
                    "suction_pressure": 0.2, "current": 108.0}
        for _ in range(20):
            ms.process(abnormal)

        assert len(alerts) > 0


class TestSafeUrl:
    def test_valid_path(self):
        from radar.app import _safe_next_url
        assert _safe_next_url("/dashboard") == "/dashboard"
        assert _safe_next_url("/") == "/"

    def test_blocks_external(self):
        from radar.app import _safe_next_url
        assert _safe_next_url("http://evil.com") == "/"
        assert _safe_next_url("https://evil.com/path") == "/"
        assert _safe_next_url("//evil.com") == "/"

    def test_blocks_relative(self):
        from radar.app import _safe_next_url
        assert _safe_next_url("evil.com") == "/"
        assert _safe_next_url("") == "/"

    def test_blocks_javascript(self):
        from radar.app import _safe_next_url
        assert _safe_next_url("javascript:alert(1)") == "/"
