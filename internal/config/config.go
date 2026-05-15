// Пакет config читает переменные окружения, общие с Python-сервисом.
//
// Имена переменных и значения по умолчанию совпадают с radar/config.py,
// чтобы оба контейнера могли использовать один .env-файл
// и блок environment в docker-compose.
package config

import (
	"os"
	"strconv"
)

// Config хранит все настройки Go-сервиса из окружения.
// Имена полей соответствуют переменным в radar/config.py.
type Config struct {
	// DatabaseURL — DSN PostgreSQL (напр. postgresql://user:pass@host:5432/radar).
	DatabaseURL string
	// RedisURL — адрес Redis (напр. redis://redis:6379/0). Пусто = режим in-memory.
	RedisURL string
	// LogFormat управляет форматом логов: "json" для production, "text" для разработки.
	LogFormat string
	// PumpID — уникальный идентификатор насосного агрегата. Совпадает с PUMP_ID в Python.
	PumpID string
	// PumpName — читаемое имя насоса для отображения в дашборде.
	PumpName string
	// MaxSSEPerIP — макс. SSE-соединений с одного IP. Совпадает с MAX_SSE_PER_IP в Python.
	MaxSSEPerIP int
	// MaxSSETotal — макс. общее число SSE-соединений. Совпадает с MAX_SSE_TOTAL в Python.
	MaxSSETotal int
}

// Load читает конфигурацию из переменных окружения.
// Значения по умолчанию совпадают с radar/config.py.
func Load() Config {
	return Config{
		DatabaseURL: envOr("DATABASE_URL", ""),
		RedisURL:    envOr("REDIS_URL", ""),
		LogFormat:   envOr("LOG_FORMAT", "text"),
		PumpID:      envOr("PUMP_ID", "cn1000-180-3"),
		PumpName:    envOr("PUMP_NAME", "ЦН-1000-180-3"),
		MaxSSEPerIP: envInt("MAX_SSE_PER_IP", 3),
		MaxSSETotal: envInt("MAX_SSE_TOTAL", 100),
	}
}

// envOr возвращает значение переменной окружения или fallback, если не задана/пуста.
func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

// envInt возвращает целочисленное значение переменной окружения или fallback.
func envInt(key string, fallback int) int {
	if v := os.Getenv(key); v != "" {
		if n, err := strconv.Atoi(v); err == nil {
			return n
		}
	}
	return fallback
}
