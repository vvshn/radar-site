package sensor

// Validate проверяет входные данные сенсора и возвращает структуру для записи.
// При ошибках возвращает ненулевой список ValidationError.
func Validate(req SensorRequest) (ValidatedSensor, []ValidationError) {
	var errs []ValidationError

	checkRange := func(field string, val, lo, hi float64) {
		if val < lo || val > hi {
			errs = append(errs, ValidationError{
				Field:   field,
				Message: rangeMsg(field, lo, hi),
			})
		}
	}

	checkRange("vibration", req.Vibration, VibrationMin, VibrationMax)
	checkRange("temperature", req.Temperature, TemperatureMin, TemperatureMax)
	checkRange("pressure", req.Pressure, PressureMin, PressureMax)
	checkRange("suction_pressure", req.SuctionPressure, SuctionPressureMin, SuctionPressureMax)
	checkRange("current", req.Current, CurrentMin, CurrentMax)

	// Health: nil → 100.0, иначе ограничить [0, 100].
	health := DefaultHealth
	if req.Health != nil {
		health = *req.Health
		if health < 0 {
			health = 0
		}
		if health > 100 {
			health = 100
		}
	}

	// Status: nil → "Норма".
	status := DefaultStatus
	if req.Status != nil && *req.Status != "" {
		status = *req.Status
	}

	timeStr, ts := newTimestamp()

	return ValidatedSensor{
		Vibration:       req.Vibration,
		Temperature:     req.Temperature,
		Pressure:        req.Pressure,
		SuctionPressure: req.SuctionPressure,
		Current:         req.Current,
		Health:          health,
		Status:          status,
		TimeStr:         timeStr,
		Timestamp:       ts,
	}, errs
}

func rangeMsg(field string, lo, hi float64) string {
	// Имена полей для сообщений на русском.
	names := map[string]string{
		"vibration":        "вибрация",
		"temperature":      "температура",
		"pressure":         "давление",
		"suction_pressure": "давление всасывания",
		"current":          "ток",
	}
	n := names[field]
	if n == "" {
		n = field
	}
	// Используем формат с одним знаком после запятой для читаемости.
	return n + " вне диапазона"
}
