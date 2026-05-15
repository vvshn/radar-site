// Пакет sse реализует Server-Sent Events для стриминга данных сенсоров клиентам.
//
// Эндпоинт GET /stream подписывается на Redis Pub/Sub (или получает данные
// напрямую от sensor handler) и стримит SSE-события подключённым клиентам.
// Формат сообщений идентичен radar/sse.py для совместимости с static/sse.js.
package sse

import (
	"encoding/json"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
)

// Клиентский буфер: максимум сообщений в очереди на каждого клиента.
const clientBufSize = 50

// Интервал heartbeat при отсутствии данных.
const heartbeatInterval = 15 * time.Second

// SSEBroadcaster — интерфейс для рассылки SSE-сообщений. Реализуется Handler.
type SSEBroadcaster interface {
	Broadcast(msg string)
}

// RedisSubscriber — интерфейс подписки на Redis Pub/Sub. Используется для мокирования.
type RedisSubscriber interface {
	Subscribe(channel string) (<-chan string, error)
}

// Handler управляет SSE-клиентами и рассылкой сообщений.
type Handler struct {
	subscriber RedisSubscriber // может быть nil
	pumpID     string
	maxPerIP   int
	maxTotal   int

	mu       sync.Mutex
	clients  map[chan string]struct{}
	ipCounts map[string]int
}

// NewHandler создаёт SSE-обработчик.
func NewHandler(subscriber RedisSubscriber, pumpID string, maxPerIP, maxTotal int) *Handler {
	return &Handler{
		subscriber: subscriber,
		pumpID:     pumpID,
		maxPerIP:   maxPerIP,
		maxTotal:   maxTotal,
		clients:    make(map[chan string]struct{}),
		ipCounts:   make(map[string]int),
	}
}

// Register добавляет маршрут /stream в mux.
func (h *Handler) Register(mux *http.ServeMux) {
	mux.HandleFunc("/stream", h.ServeHTTP)
}

// Start запускает подписку на Redis Pub/Sub и трансляцию сообщений клиентам.
// Вызывается один раз при старте приложения.
func (h *Handler) Start() {
	if h.subscriber == nil {
		return
	}
	channel := "radar:sse:" + h.pumpID
	msgs, err := h.subscriber.Subscribe(channel)
	if err != nil {
		slog.Error("ошибка подписки на Redis Pub/Sub", "channel", channel, "error", err)
		return
	}
	slog.Info("подписка на SSE-канал", "channel", channel)

	go func() {
		for msg := range msgs {
			h.Broadcast(msg)
		}
		slog.Info("SSE-подписка завершена", "channel", channel)
	}()
}

// Broadcast отправляет сообщение всем подключённым SSE-клиентам.
// Если канал клиента переполнен — сливается половина буфера и отправляется overflow event.
func (h *Handler) Broadcast(msg string) {
	h.mu.Lock()
	defer h.mu.Unlock()

	for ch := range h.clients {
		select {
		case ch <- msg:
		default:
			// Канал переполнен — слить половину буфера.
			drainHalf(ch)
			// Отправить overflow event.
			overflow := "event: overflow\ndata: {\"reason\":\"slow_client\"}\n\n"
			select {
			case ch <- overflow:
			default:
			}
		}
	}
}

// ServeHTTP обрабатывает GET /stream — SSE-эндпоинт.
func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		w.Header().Set("Allow", http.MethodGet)
		http.Error(w, "метод не разрешён", http.StatusMethodNotAllowed)
		return
	}

	// Проверка поддержки flushing.
	flusher, ok := w.(http.Flusher)
	if !ok {
		http.Error(w, "-streaming не поддерживается", http.StatusInternalServerError)
		return
	}

	// Проверка лимитов соединений.
	ip := clientIP(r)
	if !h.addClient(ip) {
		http.Error(w, "слишком много SSE-подключений", http.StatusTooManyRequests)
		return
	}

	// SSE-заголовки.
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(http.StatusOK)

	// Начальное событие подключения.
	_, _ = fmt.Fprintf(w, "data: %s\n\n", mustJSON(map[string]string{"type": "connected"}))
	flusher.Flush()

	// Клиентский канал.
	ch := make(chan string, clientBufSize)
	h.registerClient(ch, ip)
	defer h.removeClient(ch, ip)

	// Heartbeat ticker.
	ticker := time.NewTicker(heartbeatInterval)
	defer ticker.Stop()

	for {
		select {
		case msg, ok := <-ch:
			if !ok {
				return
			}
			_, _ = fmt.Fprint(w, msg)
			flusher.Flush()
		case <-ticker.C:
			_, _ = fmt.Fprint(w, ": heartbeat\n\n")
			flusher.Flush()
		case <-r.Context().Done():
			return
		}
	}
}

// ClientCount возвращает количество подключённых клиентов (для метрик).
func (h *Handler) ClientCount() int {
	h.mu.Lock()
	defer h.mu.Unlock()
	return len(h.clients)
}

// Shutdown уведомляет всех клиентов о завершении и очищает состояние.
func (h *Handler) Shutdown() {
	h.mu.Lock()
	defer h.mu.Unlock()

	closeMsg := "event: close\ndata: shutdown\n\n"
	for ch := range h.clients {
		select {
		case ch <- closeMsg:
		default:
		}
		close(ch)
	}
	h.clients = make(map[chan string]struct{})
	h.ipCounts = make(map[string]int)
}

// ── Внутренние методы ─────────────────────────────────────────────────────────

// addClient проверяет лимиты и увеличивает счётчик. Возвращает false при превышении.
func (h *Handler) addClient(ip string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()

	if len(h.clients) >= h.maxTotal {
		return false
	}
	if h.ipCounts[ip] >= h.maxPerIP {
		return false
	}
	return true
}

func (h *Handler) registerClient(ch chan string, ip string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.clients[ch] = struct{}{}
	h.ipCounts[ip]++
}

func (h *Handler) removeClient(ch chan string, ip string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	delete(h.clients, ch)
	h.ipCounts[ip]--
	if h.ipCounts[ip] <= 0 {
		delete(h.ipCounts, ip)
	}
}

// clientIP извлекает IP-адрес клиента из запроса.
func clientIP(r *http.Request) string {
	if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
		if ip := strings.TrimSpace(strings.SplitN(xff, ",", 2)[0]); ip != "" {
			return ip
		}
	}
	host, _, _ := net.SplitHostPort(r.RemoteAddr)
	return host
}

// drainHalf сливает половину сообщений из переполненного канала.
func drainHalf(ch chan string) {
	n := len(ch) / 2
	for i := 0; i < n; i++ {
		select {
		case <-ch:
		default:
			return
		}
	}
}

func mustJSON(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}
