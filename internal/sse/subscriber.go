package sse

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"os"
	"time"

	goredis "github.com/redis/go-redis/v9"
)

// processID уникально идентифицирует процесс для защиты от echo в Pub/Sub.
// Формат: {pid}_{timestamp}, аналогично _PROCESS_ID в radar/redis_client.py.
var processID = fmt.Sprintf("%d_%d", os.Getpid(), time.Now().UnixMilli())

// RedisSub реализует RedisSubscriber через go-redis.
type RedisSub struct {
	client *goredis.Client
}

// NewRedisSub создаёт подписчика на основе клиента Redis.
func NewRedisSub(client *goredis.Client) *RedisSub {
	return &RedisSub{client: client}
}

// Subscribe подписывается на Redis Pub/Sub канал и возвращает канал сообщений.
// Сообщения с _source == processID (собственные) фильтруются.
// Канал закрывается при отмене контекста или разрыве соединения.
func (s *RedisSub) Subscribe(channel string) (<-chan string, error) {
	ctx := context.Background()
	pubsub := s.client.Subscribe(ctx, channel)

	// Проверка подписки.
	if _, err := pubsub.Receive(ctx); err != nil {
		_ = pubsub.Close()
		return nil, fmt.Errorf("ошибка подписки на %s: %w", channel, err)
	}

	out := make(chan string, 100)
	go func() {
		defer close(out)
		defer func() { _ = pubsub.Close() }()

		ch := pubsub.Channel()
		for msg := range ch {
			data, err := decodeAndStripSource(msg.Payload)
			if err != nil {
				slog.Error("ошибка декодирования SSE-сообщения", "error", err)
				continue
			}
			if data == "" {
				// Собственное сообщение — пропустить (echo protection).
				continue
			}
			select {
			case out <- data:
			default:
				// Выходной канал переполнен — пропускаем сообщение.
				slog.Warn("SSE out channel переполнен, сообщение пропущено")
			}
		}
	}()

	return out, nil
}

// StripSourceSubscriber — обёртка для тестирования, убирает _source из payload.

// decodeAndStripSource парсит JSON payload, удаляет поле _source.
// Возвращает пустую строку, если _source совпадает с processID (echo).
func decodeAndStripSource(payload string) (string, error) {
	var m map[string]any
	if err := json.Unmarshal([]byte(payload), &m); err != nil {
		return "", fmt.Errorf("ошибка JSON: %w", err)
	}

	source, _ := m["_source"].(string)
	delete(m, "_source")

	// Echo protection: пропускаем собственные сообщения.
	if source == processID {
		return "", nil
	}

	b, err := json.Marshal(m)
	if err != nil {
		return "", fmt.Errorf("ошибка маршалинга: %w", err)
	}
	return string(b), nil
}
