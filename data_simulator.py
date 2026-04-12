"""
data_simulator.py — симулятор насосного агрегата ЦН-1000-180-3

Нормальные рабочие параметры:
  Вибрация подшипников:   1.5–3.0 мм/с  (предупреждение > 4.5)
  Температура подшипников: 40–70 °C      (максимум 80 °C)
  Давление нагнетания:    15–18 бар      (1.5–1.8 МПа)
  Давление всасывания:    1.0–3.0 бар    (0.1–0.3 МПа)
  Ток двигателя 630 кВт:  60–75 А        (при 6 кВ)
"""

import math
import random
from dataclasses import dataclass
from typing import Dict

_BASE = {
    "vibration":        2.0,
    "temperature":      55.0,
    "pressure":         16.5,
    "suction_pressure": 2.0,
    "current":          67.0,
}

_NOISE = {
    "vibration":        0.15,
    "temperature":      1.0,
    "pressure":         0.22,
    "suction_pressure": 0.08,
    "current":          0.8,
}

_LIMITS = {
    "vibration":        (0.3,   15.0),
    "temperature":      (25.0,  100.0),
    "pressure":         (4.0,   22.0),
    "suction_pressure": (0.1,   5.0),
    "current":          (15.0,  110.0),
}


@dataclass
class DegradationState:
    level:        float = 0.0
    bearing_wear: float = 0.0
    seal_wear:    float = 0.0
    step:         int   = 0


class PumpSimulator:
    """
    Симулятор ЦН-1000-180-3 с пятью параметрами контроля.

    Сценарии деградации:
      bearing  — износ подшипника
      seal     — износ сальника
      overload — кавитация
    """

    def __init__(self, degradation_rate: float = 0.0004, failure_mode: str = "bearing",
                 seed: int = None):
        self.state            = DegradationState()
        self.degradation_rate = degradation_rate
        self.failure_mode     = failure_mode
        # Локальный RNG вместо глобального random — гарантирует
        # воспроизводимость для тестов и не «загрязняет» сторонние модули,
        # которые тоже используют random.
        self._rng             = random.Random(seed)
        self._load_period     = 580 + self._rng.randint(-40, 40)

    def generate(self) -> Dict[str, float]:
        self.state.step += 1
        self._update_degradation()
        data = {
            "vibration":        self._vibration(),
            "temperature":      self._temperature(),
            "pressure":         self._pressure(),
            "suction_pressure": self._suction_pressure(),
            "current":          self._current(),
        }
        for key, (lo, hi) in _LIMITS.items():
            data[key] = round(max(lo, min(hi, data[key])), 3)
        return data

    @property
    def degradation_level(self) -> float:
        return round(self.state.level, 4)

    def reset(self) -> None:
        self.state = DegradationState()

    def _update_degradation(self) -> None:
        s = self.state
        acceleration = 1.0 + 5.0 * s.level ** 2.2
        delta = self.degradation_rate * acceleration * self._rng.uniform(0.85, 1.15)
        s.level = min(s.level + delta, 1.0)

        if self.failure_mode == "bearing":
            s.bearing_wear = s.level
            s.seal_wear    = s.level * 0.12
        elif self.failure_mode == "seal":
            s.seal_wear    = s.level
            s.bearing_wear = s.level * 0.18
        else:
            s.bearing_wear = s.level * 0.55
            s.seal_wear    = s.level * 0.45

    def _load_factor(self) -> float:
        phase = 2 * math.pi * self.state.step / self._load_period
        cycle = 0.09 * math.sin(phase) + 0.04 * math.sin(2 * phase + 0.7)
        return 1.0 + cycle

    def _vibration(self) -> float:
        wear = self.state.bearing_wear
        step = self.state.step
        base    = _BASE["vibration"] * self._load_factor()
        drift   = 9.5 * (wear ** 2.1)
        noise_s = _NOISE["vibration"] * (1.0 + wear * 3.5)
        noise   = self._rng.gauss(0, noise_s)
        pulse   = 0.08 * math.sin(step / 3.1) * (1 + wear * 0.8)
        impulse = 0.0
        if wear > 0.35 and self._rng.random() < 0.04 * wear:
            impulse = self._rng.uniform(1.0, 4.0) * wear
        return base + drift + noise + pulse + impulse

    def _temperature(self) -> float:
        wear = max(self.state.bearing_wear, self.state.seal_wear)
        step = self.state.step
        base         = _BASE["temperature"] * self._load_factor()
        drift        = 28.0 * (wear ** 1.7)
        thermal_wave = 2.5 * math.sin(step / 45.0 + 1.1)
        noise        = self._rng.gauss(0, _NOISE["temperature"] * (1.0 + wear * 1.5))
        seal_heat    = 10.0 * (self.state.seal_wear ** 2.0) if self.failure_mode == "seal" else 0.0
        return base + drift + thermal_wave + noise + seal_heat

    def _pressure(self) -> float:
        seal = self.state.seal_wear
        bear = self.state.bearing_wear
        step = self.state.step
        base       = _BASE["pressure"] * self._load_factor()
        seal_drop  = -7.0 * (seal ** 1.8)
        hydro      = 0.25 * math.sin(step / 4.7) + 0.12 * math.sin(step / 2.3 + 0.5)
        cavitation = 0.0
        if self.failure_mode == "overload" and bear > 0.25:
            if self._rng.random() < 0.06 * bear:
                cavitation = -self._rng.uniform(1.5, 5.0) * bear
        noise = self._rng.gauss(0, _NOISE["pressure"] * (1.0 + seal * 2.0 + bear * 0.5))
        return base + seal_drop + hydro + cavitation + noise

    def _suction_pressure(self) -> float:
        bear = self.state.bearing_wear
        seal = self.state.seal_wear
        step = self.state.step
        base       = _BASE["suction_pressure"]
        pulse      = 0.06 * math.sin(step / 7.3 + 0.3)
        cavitation = 0.0
        if self.failure_mode == "overload" and bear > 0.20:
            if self._rng.random() < 0.10 * bear:
                cavitation = -self._rng.uniform(0.5, 1.8) * bear
        seal_drop = -0.8 * (seal ** 2.2) if self.failure_mode == "seal" else 0.0
        noise     = self._rng.gauss(0, _NOISE["suction_pressure"] * (1.0 + bear * 1.5))
        return base + pulse + cavitation + seal_drop + noise

    def _current(self) -> float:
        wear = self.state.level
        bear = self.state.bearing_wear
        seal = self.state.seal_wear
        step = self.state.step
        base       = _BASE["current"] * self._load_factor()
        bear_load  = 16.0 * (bear ** 1.9)
        seal_load  = 11.0 * (seal ** 1.6)
        net_ripple = 1.2 * math.sin(step / 8.3 + 2.1)
        transient  = 0.0
        if self._rng.random() < 0.008:
            transient = self._rng.gauss(0, 2.5)
        noise = self._rng.gauss(0, _NOISE["current"] * (1.0 + wear * 1.2))
        return base + bear_load + seal_load + net_ripple + transient + noise
