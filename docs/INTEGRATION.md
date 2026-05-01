# Подключение реальных источников данных к РАДАР

## Суть

Система РАДАР работает с данными как с `dict` из 5 параметров. Замена
симулятора на реальные данные требует изменения **только двух мест** в файле
`radar/workers.py` — функция инициализации и цикл чтения данных.

Всё остальное (детектор аномалий, health-index, алёрты, SSE-стриминг,
дашборд, Telegram, Push-уведомления) работает без изменений.


## Формат данных

Система ожидает `dict` со следующими ключами:

```python
{
    "vibration":        float,  # Вибрация, мм/с
    "temperature":      float,  # Температура, °C
    "pressure":         float,  # Давление нагнетания, бар
    "suction_pressure": float,  # Давление всасывания, бар
    "current":          float,  # Ток двигателя, А
}
```

Если какой-то параметр отсутствует — передайте `0.0`. Детектор аномалий
адаптируется автоматически, но точность снизится.


## Что менять

### Файл: `radar/workers.py`

#### 1. Функция `_init_simulator()` (строка ~143)

**Было (симулятор):**
```python
def _init_simulator(failure_mode="bearing", degradation_rate=0.0004) -> None:
    state._simulator = PumpSimulator(failure_mode=failure_mode, degradation_rate=degradation_rate)
    detector = AnomalyDetector(window_size=cfg.WINDOW_SIZE)
    state._system = MonitoringSystem(detector, alert_cooldown=cfg.ALERT_COOLDOWN)
    ...
```

**Стало (реальные данные):**
```python
def _init_simulator(failure_mode="bearing", degradation_rate=0.0004) -> None:
    from your_driver import SensorReader       # ваш модуль
    state._sensor = SensorReader(...)          # вместо PumpSimulator
    detector = AnomalyDetector(window_size=cfg.WINDOW_SIZE)
    state._system = MonitoringSystem(detector, alert_cooldown=cfg.ALERT_COOLDOWN)
    ...
```

#### 2. Функция `_data_loop()` (строка ~253)

**Было:**
```python
data = state._simulator.generate()
```

**Стало:**
```python
data = state._sensor.read()    # → dict с 5 ключами
```

Всё. Остальной код `_data_loop` не трогаем — он корректно работает с любым
источником `dict`.


## Примеры драйверов

### Вариант 1: Modbus TCP (ОВЕН, Siemens и др.)

Зависимость: `pymodbus` (добавить в `requirements.txt`)

```python
# sensor_modbus.py
from pymodbus.client import ModbusTcpClient

class SensorReader:
    def __init__(self, host="192.168.1.10", port=502):
        self._client = ModbusTcpClient(host, port=port)
        self._client.connect()
        # Адреса регистров — подстроить под ваш контроллер
        self._regs = {
            "vibration":        40001,
            "temperature":      40003,
            "pressure":         40005,
            "suction_pressure": 40007,
            "current":          40009,
        }

    def read(self) -> dict:
        result = {}
        for name, addr in self._regs.items():
            rr = self._client.read_holding_registers(addr, 2, slave=1)
            if rr.isError():
                result[name] = 0.0
            else:
                # Конвертация зависит от формата контроллера:
                # float32, int16, uint16 и т.д.
                raw = rr.registers
                result[name] = self._to_float(raw)
        return result

    def _to_float(self, registers: list) -> float:
        import struct
        return struct.unpack(">f", struct.pack(">HH", registers[0], registers[1]))[0]

    def close(self):
        self._client.close()
```

### Вариант 2: OPC UA

Зависимость: `opcua` (добавить в `requirements.txt`)

```python
# sensor_opcua.py
from opcua import Client

class SensorReader:
    def __init__(self, url="opc.tcp://192.168.1.20:4840"):
        self._client = Client(url)
        self._client.connect()
        self._nodes = {
            "vibration":        self._client.get_node("ns=2;s=Vibration"),
            "temperature":      self._client.get_node("ns=2;s=Temperature"),
            "pressure":         self._client.get_node("ns=2;s=Pressure"),
            "suction_pressure": self._client.get_node("ns=2;s=SuctionPressure"),
            "current":          self._client.get_node("ns=2;s=Current"),
        }

    def read(self) -> dict:
        return {name: float(node.get_value()) for name, node in self._nodes.items()}

    def close(self):
        self._client.disconnect()
```

### Вариант 3: MQTT

Зависимость: `paho-mqtt` (добавить в `requirements.txt`)

```python
# sensor_mqtt.py
import json
import threading
import paho.mqtt.client as mqtt

class SensorReader:
    def __init__(self, broker="192.168.1.30", port=1883, topic_prefix="sensor"):
        self._data = {
            "vibration": 0.0, "temperature": 0.0,
            "pressure": 0.0, "suction_pressure": 0.0, "current": 0.0,
        }
        self._lock = threading.Lock()
        self._client = mqtt.Client()
        self._client.on_message = self._on_message
        for key in self._data:
            self._client.subscribe(f"{topic_prefix}/{key}")
        self._client.connect(broker, port)
        self._client.loop_start()

    def _on_message(self, client, userdata, msg):
        key = msg.topic.split("/")[-1]
        if key in self._data:
            with self._lock:
                self._data[key] = float(msg.payload)

    def read(self) -> dict:
        with self._lock:
            return dict(self._data)

    def close(self):
        self._client.loop_stop()
        self._client.disconnect()
```

### Вариант 4: REST API контроллера

Зависимости: стандартная библиотека (`urllib`)

```python
# sensor_http.py
import json
import urllib.request

class SensorReader:
    def __init__(self, base_url="http://192.168.1.40/api"):
        self._url = base_url

    def read(self) -> dict:
        try:
            with urllib.request.urlopen(f"{self._url}/sensors", timeout=5) as resp:
                raw = json.loads(resp.read())
            return {
                "vibration":        float(raw.get("vibration", 0)),
                "temperature":      float(raw.get("temperature", 0)),
                "pressure":         float(raw.get("pressure", 0)),
                "suction_pressure": float(raw.get("suction_pressure", 0)),
                "current":          float(raw.get("current", 0)),
            }
        except Exception:
            return {
                "vibration": 0.0, "temperature": 0.0,
                "pressure": 0.0, "suction_pressure": 0.0, "current": 0.0,
            }
```

### Вариант 5: Чтение из файла / named pipe / serial

```python
# sensor_file.py
import serial

class SensorReader:
    def __init__(self, port="/dev/ttyUSB0", baudrate=9600):
        self._ser = serial.Serial(port, baudrate, timeout=2)

    def read(self) -> dict:
        line = self._ser.readline().decode("utf-8", errors="ignore").strip()
        parts = line.split(",")
        # Формат строки: "2.5,55.3,16.8,2.1,67.2"
        values = [float(x) for x in parts]
        return {
            "vibration":        values[0],
            "temperature":      values[1],
            "pressure":         values[2],
            "suction_pressure": values[3],
            "current":          values[4],
        }

    def close(self):
        self._ser.close()
```


## Полный пример замены в workers.py

```python
# ── radar/workers.py — изменения отмечены <---

# Убрать:
#   from data_simulator import PumpSimulator
# Добавить:
from sensor_modbus import SensorReader          # <---

def _init_simulator(failure_mode="bearing", degradation_rate=0.0004) -> None:
    state._sensor = SensorReader(host="192.168.1.10")  # <---
    detector = AnomalyDetector(window_size=cfg.WINDOW_SIZE)
    state._system = MonitoringSystem(detector, alert_cooldown=cfg.ALERT_COOLDOWN)
    # ... остальное без изменений ...

def _data_loop() -> None:
    db_counter = 0
    while not _stop_event.is_set():
        try:
            if state._sensor is None or state._system is None:   # <---
                _stop_event.wait(0.5)
                continue
            data   = state._sensor.read()                        # <---
            record = state._system.process(data)
            # ... остальное без изменений ...
```

Не забудьте также обновить `state.py` — заменить ссылку `_simulator` на
`_sensor`, и убрать импорт `PumpSimulator`.


## Настройка детектора аномалий

После подключения реальных данных пороги можно подстроить через `config.py`
или переменные окружения:

| Параметр               | По умолчанию | Описание                                    |
|------------------------|--------------|---------------------------------------------|
| `WINDOW_SIZE`          | 30           | Размер окна Z-score (количество замеров)    |
| `ALERT_COOLDOWN`       | 30.0 сек     | Минимальный интервал между алёртами         |
| `DB_WRITE_INTERVAL`    | 10           | Писать в БД каждый N-й замер                |
| `DB_RETENTION_HOURS`   | 168 (7 дней) | Сколько хранить историю                     |
| `step_period_seconds`  | 1.0 сек      | Период опроса датчика (для прогноза RUL)    |

Пороги тревог по health-index зашиты в `anomaly_detector.py:46-51`:

```python
_ALERT_THRESHOLDS = [
    (75.0, AlertLevel.NORMAL),
    (50.0, AlertLevel.WARNING),
    (25.0, AlertLevel.CRITICAL),
    (0.0,  AlertLevel.FAILURE),
]
```

Адаптируйте под характеристики вашего оборудования.


## Пересборка Docker-образа

После внесения изменений:

1. Добавить зависимость в `requirements.txt` (например, `pymodbus>=3.5`)
2. Выполнить `make lock` для обновления хешей
3. Положить файл драйвера (например, `sensor_modbus.py`) в корень проекта
4. Пересобрать:

```bash
docker compose build
docker compose up -d
```


## Чеклист перед запуском на производстве

- [ ] Драйвер датчиков возвращает `dict` с 5 ключами
- [ ] Проверена обработка ошибок (потеря связи с датчиком → `0.0` или последний замер)
- [ ] Пороги тревог адаптированы под реальное оборудование
- [ ] `step_period_seconds` в `AnomalyDetector` соответствует периоду опроса
- [ ] Зависимости драйвера добавлены в `requirements.txt`
- [ ] `make lock` выполнен для обновления хешей
- [ ] Docker-образ пересобран и протестирован
- [ ] `SECRET_KEY`, `POSTGRES_PASSWORD` заменены на надёжные значения
- [ ] `.initial_credentials` удалён после первого входа
- [ ] Nginx + Let's Encrypt настроен для HTTPS (опционально)
- [ ] Telegram-бот настроен для критических алёртов (опционально)
