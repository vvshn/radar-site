package config

import (
	"testing"
)

func TestLoad_defaults(t *testing.T) {
	// t.Setenv автоматически очищает переменные после теста.
	t.Setenv("DATABASE_URL", "")
	t.Setenv("REDIS_URL", "")
	t.Setenv("LOG_FORMAT", "")
	t.Setenv("PUMP_ID", "")
	t.Setenv("PUMP_NAME", "")

	cfg := Load()

	if cfg.DatabaseURL != "" {
		t.Errorf("DatabaseURL: получено %q, ожидалась пустая строка", cfg.DatabaseURL)
	}
	if cfg.RedisURL != "" {
		t.Errorf("RedisURL: получено %q, ожидалась пустая строка", cfg.RedisURL)
	}
	if cfg.LogFormat != "text" {
		t.Errorf("LogFormat: получено %q, ожидалось %q", cfg.LogFormat, "text")
	}
	if cfg.PumpID != "cn1000-180-3" {
		t.Errorf("PumpID: получено %q, ожидалось %q", cfg.PumpID, "cn1000-180-3")
	}
	if cfg.PumpName != "ЦН-1000-180-3" {
		t.Errorf("PumpName: получено %q, ожидалось %q", cfg.PumpName, "ЦН-1000-180-3")
	}
}

func TestLoad_fromEnv(t *testing.T) {
	t.Setenv("DATABASE_URL", "postgresql://user:pass@host:5432/testdb")
	t.Setenv("REDIS_URL", "redis://localhost:6379/1")
	t.Setenv("LOG_FORMAT", "json")
	t.Setenv("PUMP_ID", "pump-42")
	t.Setenv("PUMP_NAME", "Test Pump")

	cfg := Load()

	if cfg.DatabaseURL != "postgresql://user:pass@host:5432/testdb" {
		t.Errorf("DatabaseURL: получено %q", cfg.DatabaseURL)
	}
	if cfg.RedisURL != "redis://localhost:6379/1" {
		t.Errorf("RedisURL: получено %q", cfg.RedisURL)
	}
	if cfg.LogFormat != "json" {
		t.Errorf("LogFormat: получено %q", cfg.LogFormat)
	}
	if cfg.PumpID != "pump-42" {
		t.Errorf("PumpID: получено %q", cfg.PumpID)
	}
	if cfg.PumpName != "Test Pump" {
		t.Errorf("PumpName: получено %q", cfg.PumpName)
	}
}

func TestEnvOr(t *testing.T) {
	// Незаданная переменная возвращает fallback.
	t.Setenv("TEST_MISSING_KEY", "")
	if got := envOr("TEST_MISSING_KEY", "fallback"); got != "fallback" {
		t.Errorf("незаданный ключ: получено %q, ожидалось %q", got, "fallback")
	}

	// Заданная переменная возвращает значение.
	t.Setenv("TEST_PRESENT_KEY", "value")
	if got := envOr("TEST_PRESENT_KEY", "fallback"); got != "value" {
		t.Errorf("заданный ключ: получено %q, ожидалось %q", got, "value")
	}

	// Пустая строка также возвращает fallback.
	t.Setenv("TEST_EMPTY_KEY", "")
	if got := envOr("TEST_EMPTY_KEY", "fallback"); got != "fallback" {
		t.Errorf("пустой ключ: получено %q, ожидалось %q", got, "fallback")
	}
}
