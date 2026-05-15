// Пакет main — точка входа Go-сервиса РАДАР.
//
// Этап 0: подключение к общей PostgreSQL + Redis, отдача /healthz и /readyz.
// Python-сервис продолжает обрабатывать все прикладные маршруты.
package main

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"

	"radar/internal/config"
	"radar/internal/db"
	"radar/internal/health"
	goredis "radar/internal/redis"
	"radar/internal/sensor"
	"radar/internal/sse"
)

// redisPingAdapter оборачивает *redis.Client для соответствия интерфейсу health.Pinger.
// go-redis Ping() возвращает *StatusCmd, а не error.
type redisPingAdapter struct {
	*goredis.Client
}

func (a redisPingAdapter) Ping(ctx context.Context) error {
	return a.Client.Ping(ctx).Err()
}

func main() {
	cfg := config.Load()

	// Структурное логирование: JSON для production, текст для разработки.
	if cfg.LogFormat == "json" {
		slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stdout, nil)))
	} else {
		slog.SetDefault(slog.New(slog.NewTextHandler(os.Stdout, nil)))
	}

	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	// ── PostgreSQL ─────────────────────────────────────────────────────────────
	if cfg.DatabaseURL == "" {
		slog.Error("DATABASE_URL обязательна")
		os.Exit(1)
	}
	pool, err := db.NewPool(ctx, cfg.DatabaseURL)
	if err != nil {
		slog.Error("ошибка подключения к PostgreSQL", "error", err)
		os.Exit(1)
	}
	defer pool.Close()
	slog.Info("подключено к PostgreSQL")

	// ── Redis (опционально) ────────────────────────────────────────────────────
	rdb, err := goredis.NewClient(ctx, cfg.RedisURL)
	if err != nil {
		slog.Error("ошибка подключения к Redis", "error", err)
		os.Exit(1)
	}

	var redisPinger health.Pinger
	if rdb != nil {
		defer func() { _ = rdb.Close() }()
		slog.Info("подключено к Redis")
		redisPinger = redisPingAdapter{rdb}
	} else {
		slog.Warn("REDIS_URL не задан, работа без Redis")
	}

	// ── HTTP ───────────────────────────────────────────────────────────────────
	mux := http.NewServeMux()
	h := health.New(pool, redisPinger)
	h.Register(mux)

	// ── Приём данных сенсоров ─────────────────────────────────────────────────
	sensorDB := sensor.NewDBStore(pool)
	var sensorRedis sensor.RedisPublisher
	if rdb != nil {
		sensorRedis = sensor.NewRedisStore(rdb)
	}
	sensorH := sensor.NewHandler(sensorDB, sensorRedis, cfg.PumpID)
	sensorH.Register(mux)

	// ── SSE-стриминг ──────────────────────────────────────────────────────────
	var sseSub sse.RedisSubscriber
	if rdb != nil {
		sseSub = sse.NewRedisSub(rdb)
	}
	sseH := sse.NewHandler(sseSub, cfg.PumpID, cfg.MaxSSEPerIP, cfg.MaxSSETotal)
	sseH.Register(mux)
	sensorH.SetSSEBroadcaster(sseH)
	sseH.Start()

	addr := ":8080"
	srv := &http.Server{Addr: addr, Handler: mux}

	go func() {
		slog.Info("слушаю", "addr", addr)
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			slog.Error("HTTP-сервер", "error", err)
			os.Exit(1)
		}
	}()

	// Ожидание сигнала завершения (SIGINT / SIGTERM).
	<-ctx.Done()
	slog.Info("завершение...")

	// Graceful shutdown с таймаутом 5 секунд.
	shutdownCtx, shutdownCancel := context.WithTimeout(context.Background(), 5)
	defer shutdownCancel()
	if err := srv.Shutdown(shutdownCtx); err != nil {
		slog.Error("ошибка shutdown", "error", err)
	}

	fmt.Println("остановлен")
}
