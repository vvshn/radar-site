// Пакет db предоставляет пул соединений PostgreSQL на базе pgx.
//
// Размер пула совпадает с Python-сервисом (psycopg2.pool: min=2, max=15).
// Go-сервис НЕ запускает миграции Alembic — предполагается, что схема уже
// создана (Python-сервис инициализирует её при старте).
package db

import (
	"context"
	"fmt"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Pool — алиас для pgxpool.Pool, реэкспортируется для удобства.
type Pool = pgxpool.Pool

// NewPool создаёт пул соединений и проверяет связность через Ping.
func NewPool(ctx context.Context, databaseURL string) (*Pool, error) {
	cfg, err := pgxpool.ParseConfig(databaseURL)
	if err != nil {
		return nil, fmt.Errorf("ошибка разбора DATABASE_URL: %w", err)
	}
	cfg.MinConns = 2
	cfg.MaxConns = 15

	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, fmt.Errorf("ошибка создания пула: %w", err)
	}

	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("ошибка ping БД: %w", err)
	}
	return pool, nil
}
