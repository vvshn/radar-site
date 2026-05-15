package sensor

import (
	"context"
	"encoding/json"
	"fmt"

	"radar/internal/redis"
)

// RedisPublisher — интерфейс публикации данных в Redis. Используется для мокирования в тестах.
type RedisPublisher interface {
	PublishSSE(ctx context.Context, channel string, payload []byte) error
	RingBufferAppend(ctx context.Context, key string, jsonRow []byte, maxlen int64) error
}

// RedisStore реализует RedisPublisher через go-redis.
type RedisStore struct {
	client *redis.Client
}

// NewRedisStore создаёт хранилище на основе клиента Redis.
func NewRedisStore(client *redis.Client) *RedisStore {
	return &RedisStore{client: client}
}

// PublishSSE публикует сообщение в канал radar:sse:{pumpID} для доставки SSE-клиентам.
func (s *RedisStore) PublishSSE(ctx context.Context, channel string, payload []byte) error {
	res := s.client.Publish(ctx, channel, payload)
	if err := res.Err(); err != nil {
		return fmt.Errorf("ошибка PUBLISH %s: %w", channel, err)
	}
	return nil
}

// RingBufferAppend добавляет запись в кольцевый буфер radar:history:{pumpID}.
// Использует pipeline RPUSH + LTRIM (аналог history_append в radar/redis_client.py).
func (s *RedisStore) RingBufferAppend(ctx context.Context, key string, jsonRow []byte, maxlen int64) error {
	pipe := s.client.Pipeline()
	pipe.RPush(ctx, key, jsonRow)
	pipe.LTrim(ctx, key, -maxlen, -1)
	if _, err := pipe.Exec(ctx); err != nil {
		return fmt.Errorf("ошибка RPUSH+LTRIM %s: %w", key, err)
	}
	return nil
}

// sseChannel формирует имя канала Redis Pub/Sub для SSE-событий.
func sseChannel(pumpID string) string {
	return "radar:sse:" + pumpID
}

// historyKey формирует имя ключа Redis для кольцевого буфера истории.
func historyKey(pumpID string) string {
	return "radar:history:" + pumpID
}

// buildSSEPayload создаёт JSON для публикации в Redis Pub/Sub.
func buildSSEPayload(pumpID string, data ValidatedSensor) ([]byte, error) {
	p := SSEPayload{
		PumpID:          pumpID,
		Time:            data.TimeStr,
		Vibration:       data.Vibration,
		Temperature:     data.Temperature,
		Pressure:        data.Pressure,
		SuctionPressure: data.SuctionPressure,
		Current:         data.Current,
		Health:          data.Health,
		Status:          data.Status,
	}
	b, err := json.Marshal(p)
	if err != nil {
		return nil, fmt.Errorf("ошибка кодирования SSE payload: %w", err)
	}
	return b, nil
}

// buildRingBufferRow создаёт JSON-массив для кольцевого буфера.
// Формат: [time, vibration, temperature, pressure, suction_pressure, current, health, status, null, null]
// Последние два элемента (if_score, prediction_hours) = null — ML-поля вычисляет Python.
func buildRingBufferRow(data ValidatedSensor) ([]byte, error) {
	row := []any{
		data.TimeStr, data.Vibration, data.Temperature, data.Pressure,
		data.SuctionPressure, data.Current, data.Health, data.Status,
		nil, nil, // if_score, prediction_hours — вычисляются в Python.
	}
	b, err := json.Marshal(row)
	if err != nil {
		return nil, fmt.Errorf("ошибка кодирования ring buffer row: %w", err)
	}
	return b, nil
}
