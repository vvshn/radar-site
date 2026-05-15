package sensor

import (
	"testing"
)

// floatPtr — хелпер для создания *float64 в литералах.
func floatPtr(v float64) *float64 { return &v }

// strPtr — хелпер для создания *string в литералах.
func strPtr(v string) *string { return &v }

func validRequest() SensorRequest {
	return SensorRequest{
		Vibration:       2.15,
		Temperature:     55.8,
		Pressure:        16.75,
		SuctionPressure: 2.05,
		Current:         67.2,
	}
}

func TestValidate_ВсеПоляВДиапазоне(t *testing.T) {
	data, errs := Validate(validRequest())
	if len(errs) != 0 {
		t.Fatalf("ожидалось 0 ошибок, получено %d: %v", len(errs), errs)
	}
	if data.Health != DefaultHealth {
		t.Errorf("Health: получено %v, ожидалось %v", data.Health, DefaultHealth)
	}
	if data.Status != DefaultStatus {
		t.Errorf("Status: получено %q, ожидалось %q", data.Status, DefaultStatus)
	}
	if data.TimeStr == "" {
		t.Error("TimeStr не должен быть пустым")
	}
	if data.Timestamp <= 0 {
		t.Error("Timestamp должен быть > 0")
	}
}

func TestValidate_ПоляНижеМинимума(t *testing.T) {
	cases := []struct {
		field string
		req   SensorRequest
	}{
		{"vibration", SensorRequest{Vibration: 0.1, Temperature: 50, Pressure: 10, SuctionPressure: 2, Current: 50}},
		{"temperature", SensorRequest{Vibration: 2, Temperature: 20.0, Pressure: 10, SuctionPressure: 2, Current: 50}},
		{"pressure", SensorRequest{Vibration: 2, Temperature: 50, Pressure: 3.0, SuctionPressure: 2, Current: 50}},
		{"suction_pressure", SensorRequest{Vibration: 2, Temperature: 50, Pressure: 10, SuctionPressure: 0.05, Current: 50}},
		{"current", SensorRequest{Vibration: 2, Temperature: 50, Pressure: 10, SuctionPressure: 2, Current: 10.0}},
	}
	for _, tc := range cases {
		_, errs := Validate(tc.req)
		found := false
		for _, e := range errs {
			if e.Field == tc.field {
				found = true
				break
			}
		}
		if !found {
			t.Errorf("поле %q: ожидалась ошибка валидации", tc.field)
		}
	}
}

func TestValidate_ПоляВышеМаксимума(t *testing.T) {
	cases := []struct {
		field string
		req   SensorRequest
	}{
		{"vibration", SensorRequest{Vibration: 20.0, Temperature: 50, Pressure: 10, SuctionPressure: 2, Current: 50}},
		{"temperature", SensorRequest{Vibration: 2, Temperature: 150.0, Pressure: 10, SuctionPressure: 2, Current: 50}},
		{"pressure", SensorRequest{Vibration: 2, Temperature: 50, Pressure: 30.0, SuctionPressure: 2, Current: 50}},
		{"suction_pressure", SensorRequest{Vibration: 2, Temperature: 50, Pressure: 10, SuctionPressure: 10.0, Current: 50}},
		{"current", SensorRequest{Vibration: 2, Temperature: 50, Pressure: 10, SuctionPressure: 2, Current: 200.0}},
	}
	for _, tc := range cases {
		_, errs := Validate(tc.req)
		found := false
		for _, e := range errs {
			if e.Field == tc.field {
				found = true
				break
			}
		}
		if !found {
			t.Errorf("поле %q: ожидалась ошибка валидации", tc.field)
		}
	}
}

func TestValidate_DefaultHealthStatus(t *testing.T) {
	req := validRequest()
	// Health и Status не заданы.
	data, errs := Validate(req)
	if len(errs) != 0 {
		t.Fatalf("не ожидались ошибки: %v", errs)
	}
	if data.Health != 100.0 {
		t.Errorf("Health: получено %v, ожидалось 100.0", data.Health)
	}
	if data.Status != "Норма" {
		t.Errorf("Status: получено %q, ожидалось %q", data.Status, "Норма")
	}
}

func TestValidate_CustomHealthStatus(t *testing.T) {
	req := validRequest()
	req.Health = floatPtr(75.5)
	req.Status = strPtr("Предупреждение")

	data, errs := Validate(req)
	if len(errs) != 0 {
		t.Fatalf("не ожидались ошибки: %v", errs)
	}
	if data.Health != 75.5 {
		t.Errorf("Health: получено %v, ожидалось 75.5", data.Health)
	}
	if data.Status != "Предупреждение" {
		t.Errorf("Status: получено %q, ожидалось %q", data.Status, "Предупреждение")
	}
}

func TestValidate_HealthClamp(t *testing.T) {
	req := validRequest()

	// Свыше 100 → ограничивается до 100.
	req.Health = floatPtr(150.0)
	data, _ := Validate(req)
	if data.Health != 100.0 {
		t.Errorf("Health=150: получено %v, ожидалось 100", data.Health)
	}

	// Ниже 0 → ограничивается до 0.
	req.Health = floatPtr(-5.0)
	data, _ = Validate(req)
	if data.Health != 0 {
		t.Errorf("Health=-5: получено %v, ожидалось 0", data.Health)
	}
}

func TestValidate_StatusПустаяСтрока(t *testing.T) {
	req := validRequest()
	req.Status = strPtr("") // Пустая строка → fallback на "Норма".

	data, errs := Validate(req)
	if len(errs) != 0 {
		t.Fatalf("не ожидались ошибки: %v", errs)
	}
	if data.Status != "Норма" {
		t.Errorf("Status при пустой строке: получено %q, ожидалось %q", data.Status, "Норма")
	}
}
