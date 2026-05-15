// Пакет sensor реализует приём данных с датчиков насосного агрегата.
//
// Эндпоинт POST /api/sensors принимает JSON с показаниями сенсоров,
// валидирует, записывает в PostgreSQL и публикует в Redis Pub/Sub
// для доставки клиентам через SSE.
package sensor

import "time"

// SensorRequest — тело POST /api/sensors.
// Поля vibration..current обязательны. Health и Status опциональны
// (определяются ML-пайплайном Python; по умолчанию 100.0/"Норма").
type SensorRequest struct {
	Vibration       float64  `json:"vibration"`
	Temperature     float64  `json:"temperature"`
	Pressure        float64  `json:"pressure"`
	SuctionPressure float64  `json:"suction_pressure"`
	Current         float64  `json:"current"`
	Health          *float64 `json:"health,omitempty"`
	Status          *string  `json:"status,omitempty"`
}

// ValidatedSensor — данные после валидации, готовые к записи в БД и Redis.
type ValidatedSensor struct {
	Vibration       float64
	Temperature     float64
	Pressure        float64
	SuctionPressure float64
	Current         float64
	Health          float64
	Status          string
	TimeStr         string  // "HH:MM:SS"
	Timestamp       float64 // Unix epoch float (аналог time.time() в Python)
}

// SSEPayload — формат JSON для публикации в Redis Pub/Sub.
// Поля совпадают с _broadcast в radar/workers.py.
type SSEPayload struct {
	PumpID          string  `json:"pump_id"`
	Time            string  `json:"time"`
	Vibration       float64 `json:"vibration"`
	Temperature     float64 `json:"temperature"`
	Pressure        float64 `json:"pressure"`
	SuctionPressure float64 `json:"suction_pressure"`
	Current         float64 `json:"current"`
	Health          float64 `json:"health"`
	Status          string  `json:"status"`
}

// ValidationError — информация об одной ошибке валидации.
type ValidationError struct {
	Field   string `json:"field"`
	Message string `json:"message"`
}

// successResponse — ответ при успешной записи (HTTP 201).
type successResponse struct {
	Status string `json:"status"`
	PumpID string `json:"pump_id"`
	Time   string `json:"time"`
}

// errorResponse — ответ при ошибке (HTTP 400/500).
type errorResponse struct {
	Error   string            `json:"error"`
	Details []ValidationError `json:"details,omitempty"`
}

// Диапазоны физических параметров — из radar/core/data_simulator.py _LIMITS.
const (
	VibrationMin, VibrationMax               = 0.3, 15.0
	TemperatureMin, TemperatureMax           = 25.0, 100.0
	PressureMin, PressureMax                 = 4.0, 22.0
	SuctionPressureMin, SuctionPressureMax   = 0.1, 5.0
	CurrentMin, CurrentMax                   = 15.0, 110.0
	DefaultHealth                            = 100.0
	DefaultStatus                            = "Норма"
)

// newTimestamp возвращает текущее время в форматах, совместимых с Python.
func newTimestamp() (timeStr string, ts float64) {
	now := time.Now()
	return now.Format("15:04:05"), float64(now.UnixMilli()) / 1000.0
}
