// Пакет redis оборачивает go-redis для проекта РАДАР.
//
// Шаблоны ключей (общие с Python radar/redis_client.py):
//
//	radar:history:{pump_id}          — List, кольцевой буфер (RPUSH + LTRIM, maxlen 200)
//	radar:alert_counts:{pump_id}     — Hash, HINCRBY по уровню алерта
//	radar:sse:{pump_id}              — Pub/Sub канал для межподовых SSE-событий
package redis

import (
	"context"
	"fmt"

	goredis "github.com/redis/go-redis/v9"
)

// Client — алиас для go-redis.Client, реэкспортируется для удобства.
type Client = goredis.Client

// NewClient подключается к Redis. Возвращает nil, если redisURL пуст (режим in-memory).
func NewClient(ctx context.Context, redisURL string) (*Client, error) {
	if redisURL == "" {
		return nil, nil
	}

	opts, err := goredis.ParseURL(redisURL)
	if err != nil {
		return nil, fmt.Errorf("ошибка разбора REDIS_URL: %w", err)
	}

	rdb := goredis.NewClient(opts)
	if err := rdb.Ping(ctx).Err(); err != nil {
		_ = rdb.Close()
		return nil, fmt.Errorf("ошибка ping Redis: %w", err)
	}
	return rdb, nil
}
