// Пакет health реализует эндпоинты /healthz и /readyz с форматом ответа,
// идентичным Python-сервису, чтобы Prometheus, Grafana и K8s probes
// работали одинаково с обоими контейнерами.
package health

import (
	"context"
	"encoding/json"
	"net/http"
)

// Pinger — интерфейс проверки связности. Реализуется *pgxpool.Pool и *redis.Client.
type Pinger interface {
	Ping(ctx context.Context) error
}

// checker описывает одну проверку готовности (БД, Redis и т.д.).
type checker struct {
	Name string
	Ping func(ctx context.Context) checkResult
}

// checkResult — результат одной проверки для JSON-ответа.
type checkResult struct {
	Status string `json:"status"`
	Error  string `json:"error,omitempty"`
}

// Handler обслуживает /healthz и /readyz.
type Handler struct {
	checkers []checker
}

// New создаёт Handler с проверками БД и опционально Redis.
// db может быть nil (нет подключения); rdb может быть nil (режим in-memory).
func New(db Pinger, rdb Pinger) *Handler {
	h := &Handler{}

	if db != nil {
		p := db
		h.checkers = append(h.checkers, checker{
			Name: "db",
			Ping: func(ctx context.Context) checkResult {
				if err := p.Ping(ctx); err != nil {
					return checkResult{Status: "fail", Error: err.Error()}
				}
				return checkResult{Status: "ok"}
			},
		})
	}

	if rdb != nil {
		p := rdb
		h.checkers = append(h.checkers, checker{
			Name: "redis",
			Ping: func(ctx context.Context) checkResult {
				if err := p.Ping(ctx); err != nil {
					return checkResult{Status: "fail", Error: err.Error()}
				}
				return checkResult{Status: "ok"}
			},
		})
	}

	return h
}

// Register добавляет маршруты /healthz и /readyz в mux.
func (h *Handler) Register(mux *http.ServeMux) {
	mux.HandleFunc("/healthz", h.handleHealthz)
	mux.HandleFunc("/readyz", h.handleReadyz)
}

// handleHealthz — liveness probe: процесс жив.
func (h *Handler) handleHealthz(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

// handleReadyz — readiness probe: проверяет БД и Redis (если настроен).
// Возвращает 503 при провале любой проверки.
func (h *Handler) handleReadyz(w http.ResponseWriter, r *http.Request) {
	if len(h.checkers) == 0 {
		writeJSON(w, http.StatusOK, map[string]any{
			"status": "ok",
			"checks": map[string]any{},
		})
		return
	}

	ctx := r.Context()
	checks := make(map[string]checkResult, len(h.checkers))
	failed := false

	for _, c := range h.checkers {
		res := c.Ping(ctx)
		checks[c.Name] = res
		if res.Status == "fail" {
			failed = true
		}
	}

	status := http.StatusOK
	s := "ok"
	if failed {
		status = http.StatusServiceUnavailable
		s = "fail"
	}

	writeJSON(w, status, map[string]any{
		"status": s,
		"checks": checks,
	})
}

// writeJSON записывает JSON-ответ с указанным HTTP-статусом.
func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}
