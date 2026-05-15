package sensor

import (
	"encoding/json"
	"log/slog"
	"net/http"
)

// SSEBroadcaster — интерфейс для прямой рассылки SSE-сообщений клиентам.
type SSEBroadcaster interface {
	Broadcast(msg string)
}

// Handler обслуживает POST /api/sensors — приём данных с датчиков.
type Handler struct {
	db       DBWriter
	redis    RedisPublisher   // может быть nil (режим без Redis)
	broadcaster SSEBroadcaster // может быть nil (SSE не запущен)
	pumpID   string
}

// NewHandler создаёт обработчик с привязкой к хранилищам и идентификатору насоса.
func NewHandler(db DBWriter, redis RedisPublisher, pumpID string) *Handler {
	return &Handler{db: db, redis: redis, pumpID: pumpID}
}

// SetSSEBroadcaster подключает SSE-рассыльщик для прямой передачи данных клиентам.
func (h *Handler) SetSSEBroadcaster(b SSEBroadcaster) {
	h.broadcaster = b
}

// Register добавляет маршрут /api/sensors в mux.
func (h *Handler) Register(mux *http.ServeMux) {
	mux.HandleFunc("/api/sensors", h.ServeHTTP)
}

// ServeHTTP обрабатывает запросы к /api/sensors.
func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		writeJSON(w, http.StatusMethodNotAllowed, errorResponse{Error: "метод не разрешён"})
		return
	}

	// Ограничение размера тела — 4 КБ (одно показание ~200 байт).
	r.Body = http.MaxBytesReader(w, r.Body, 4096)

	var req SensorRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "невалидный JSON"})
		return
	}

	data, errs := Validate(req)
	if len(errs) > 0 {
		writeJSON(w, http.StatusBadRequest, errorResponse{
			Error:   "ошибка валидации",
			Details: errs,
		})
		return
	}

	// Запись в PostgreSQL — критичная операция.
	if err := h.db.InsertSensorData(r.Context(), h.pumpID, data); err != nil {
		slog.Error("ошибка записи в БД", "error", err)
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "ошибка записи в БД"})
		return
	}

	// Публикация в Redis — fire-and-forget: ошибки логируются, но не блокируют ответ.
	if h.redis != nil {
		h.publishToRedis(r, data)
	}

	// Прямая рассылка SSE-клиентам (минуя Redis — для локальных клиентов).
	if h.broadcaster != nil {
		if payload, err := buildSSEPayload(h.pumpID, data); err == nil {
			msg := "data: " + string(payload) + "\n\n"
			h.broadcaster.Broadcast(msg)
		}
	}

	writeJSON(w, http.StatusCreated, successResponse{
		Status: "ok",
		PumpID: h.pumpID,
		Time:   data.TimeStr,
	})
}

// publishToRedis отправляет данные в SSE-канал и кольцевый буфер.
// Ошибки логируются, но не влияют на HTTP-ответ.
func (h *Handler) publishToRedis(r *http.Request, data ValidatedSensor) {
	ctx := r.Context()

	// SSE Pub/Sub.
	if payload, err := buildSSEPayload(h.pumpID, data); err != nil {
		slog.Error("ошибка формирования SSE payload", "error", err)
	} else if err := h.redis.PublishSSE(ctx, sseChannel(h.pumpID), payload); err != nil {
		slog.Error("ошибка PUBLISH SSE", "error", err)
	}

	// Кольцевый буфер истории.
	if row, err := buildRingBufferRow(data); err != nil {
		slog.Error("ошибка формирования ring buffer row", "error", err)
	} else if err := h.redis.RingBufferAppend(ctx, historyKey(h.pumpID), row, 200); err != nil {
		slog.Error("ошибка RPUSH+LTRIM", "error", err)
	}
}

// writeJSON записывает JSON-ответ с указанным HTTP-статусом.
func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}
