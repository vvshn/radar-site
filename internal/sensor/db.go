package sensor

import (
	"context"
	"fmt"

	"radar/internal/db"
)

// DBWriter — интерфейс записи данных сенсора в БД. Используется для мокирования в тестах.
type DBWriter interface {
	InsertSensorData(ctx context.Context, pumpID string, data ValidatedSensor) error
}

// DBStore реализует DBWriter через pgxpool.
type DBStore struct {
	pool *db.Pool
}

// NewDBStore создаёт хранилище на основе пула соединений PostgreSQL.
func NewDBStore(pool *db.Pool) *DBStore {
	return &DBStore{pool: pool}
}

// historyInsertSQL — запрос INSERT в таблицу history.
// Совпадает с _HISTORY_INSERT_SQL из radar/state.py:108-111.
const historyInsertSQL = `
INSERT INTO history(ts, time, pump_id, vibration, temperature, pressure,
                    suction_pressure, current, health, status)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)`

// InsertSensorData записывает показания сенсора в таблицу history.
func (s *DBStore) InsertSensorData(ctx context.Context, pumpID string, data ValidatedSensor) error {
	_, err := s.pool.Exec(ctx, historyInsertSQL,
		data.Timestamp, data.TimeStr, pumpID,
		data.Vibration, data.Temperature, data.Pressure,
		data.SuctionPressure, data.Current, data.Health, data.Status,
	)
	if err != nil {
		return fmt.Errorf("ошибка INSERT history: %w", err)
	}
	return nil
}
